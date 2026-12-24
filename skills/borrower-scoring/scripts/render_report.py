#!/usr/bin/env python3
"""Render the fixed four-mode VBeton v0.8 report from evidence-tagged JSON.

Usage: python render_report.py input.json report.pdf
       python render_report.py --example > example.json
Input image paths resolve against input.json, never the current working directory.
The previous destination is preserved on every validation or rendering failure.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import html
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from report_schema import (VERSION, STATEMENTS, CASHFLOW, CURRENT_DEBT, RATIOS, ROUTES,
                           ReportError, normalize)

W,H=595.28,841.89
L,R,A=36,W-36,W-72
INK,BLUE,GRAY,PANEL,GRID,PALE='#23282D','#0072EF','#515D67','#F3F3F3','#E1E5E9','#E9F5FF'
LIMIT=786
PAGE_LINK_RESERVE=49
SKILL=Path(__file__).resolve().parents[1]
FONT_HASHES={'Body':('RobotoFlex-Text.ttf','1ea45867601ead14da44818408a8d6af5c28e643b345258ede8e3b2873bd21f8'),
             'BodyBold':('RobotoFlex-Heading.ttf','751b033f8cc4fae744b18675dc777281a10a440fbda2711b0187cf3f6bb5a8da')}
LOGO_HASH='33d4ebd4c516e49244922dd5c345d4ff163033693cc345c215f6ea501bcd043e'
LABELS={
 'project_summary':'Проект','borrower_summary':'Заёмщик','amount':'Сумма займа','rate':'Ставка заёмщика',
 'term':'Срок и погашение','repayment':'Возврат основного долга','conclusion':'Заключение','purpose':'Назначение денег','budget':'Бюджет проекта',
 'own_funds':'Собственные средства','use_of_funds':'Использование средств','repayment_source':'Источник возврата',
 'dates':'Сроки проекта','offer':'Предложение по финансированию','raised_rate':'Повышенная ставка','owner':'Собственник по документам','summary':'Результаты анализа','risks':'Установленные риски',
 'period':'Период','type':'Тип объекта','address':'Адрес',
 'cadastral':'Кадастровый номер','area':'Площадь','condition':'Состояние','communications':'Коммуникации',
 'encumbrances':'Обременения на дату выписки','valuation_date':'Дата оценки','market_value':'Рыночная оценка',
 'pledge_value':'Договорная залоговая стоимость','goal':'Задача оценки','method':'Метод и допущения',
 'original_median':'Исходная медиана','adjusted_median':'Скорректированная медиана',
 'realistic':'Реалистичный сценарий','pessimistic':'Пессимистичный сценарий',
 'optimistic':'Оптимистичный сценарий','liquidation':'Ликвидационная стоимость','sale_period':'Срок реализации'}
COL_LABELS={'item':'Статья','amount':'Сумма','source':'Основание','creditor':'Кредитор','principal':'Основной долг',
 'due':'Срок','security':'Обеспечение и статус','month':'Месяц','receipts':'Поступления',
 'principal_paid':'Основной долг','interest_paid':'Проценты','counterparty':'Заказчик','received':'Получено',
 'balance':'Остаток','id':'Аналог','address':'Адрес / ссылка','area':'Площадь','price':'Цена',
 'unit_price':'Цена единицы','analog':'Аналог','factor':'Фактор','percent':'Проценты','basis':'Основание',
 'period':'Период','event':'Что должно произойти','original_unit':'Исходная цена единицы','adjusted_unit':'После поправок'}


def number(value,decimals=2):
    value=Decimal(str(value)).quantize(Decimal(1).scaleb(-decimals),rounding=ROUND_HALF_UP)
    return f'{value:,.{decimals}f}'.replace(',',' ').replace('.',',')


def value(f, *, money=False):
    v = f['value']
    if v is None:
        result = '—'
    elif isinstance(v, (int, float)):
        if money:
            # Keep a small confirmed amount visibly distinct from zero.
            n = 1 if v == 0 or abs(v) >= 100000 else min(6, max(2, 7-int(math.log10(abs(v)))))
            result = number(v/1000000, n)
        else:
            result = number(v, 0 if v == int(v) else 2)
    else:
        result = str(v)
    if f.get('unit') and not money and result != '—':
        result += ' ' + f['unit']
    return result


def loan_amount(fact, million_decimals):
    amount = fact['value']
    if not isinstance(amount, (int, float)):
        return value(fact)
    rubles = Decimal(str(amount))
    millions = rubles / 1_000_000
    if abs(rubles) >= 100_000 and millions == round(millions, million_decimals):
        return number(millions, million_decimals).removesuffix(',0') + ' млн ₽'
    return value({**fact, 'unit': '₽'})


def load_assets():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    base=SKILL/'modules/financial/assets'
    for name,(filename,digest) in FONT_HASHES.items():
        path=base/'fonts'/filename
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            raise ReportError('Не найден или изменён шрифт '+filename)
        if name not in pdfmetrics.getRegisteredFontNames():pdfmetrics.registerFont(TTFont(name,str(path)))
    logo=base/'brand/vbeton-logo.pdfpath'
    if not logo.is_file() or hashlib.sha256(logo.read_bytes()).hexdigest()!=LOGO_HASH:
        raise ReportError('Не найден проверенный векторный логотип ВБетон')
    return logo.read_text(encoding='ascii')



def validate_images(data,base_dir):
    images=[]
    if data['sections']['cover']['image']:images.append(data['sections']['cover']['image'])
    for p in data['properties']:images+=p['photos']
    from PIL import Image
    for item in images:
        path=Path(item['path']);path=path if path.is_absolute() else base_dir/path
        try:
            with Image.open(path) as img:
                width, height = img.size
                if width <= 0 or height <= 0 or width*height > 60000000:
                    raise ValueError()
                img.verify()
        except (OSError,ValueError) as e:raise ReportError('Непригодное изображение: '+item['path']) from e
        item['path']=str(path.resolve())
        item['pixel_size'] = width, height


def inspection_image(item, sources):
    if item['kind'] == 'inspection':
        return True
    caption = item['caption'].casefold()
    if item['kind'] != 'render' or 'схем' not in caption or any(
            stem in caption for stem in ('будущ', 'проектн', 'планируем')):
        return False
    return 'осмотр' in caption or any('осмотр' in sources[ref]['title'].casefold() for ref in item['sources'])


def inspection_pixels(path):
    from PIL import Image, ImageChops

    with Image.open(path) as original:
        image = original.convert('RGBA')
    background = Image.new('RGBA', image.size, image.getpixel((0, 0)))
    differences = ImageChops.difference(image, background)
    # A uniform outer canvas can be removed when laying out an inspection scheme.
    red, green, blue, alpha = differences.split()
    color = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    bounds = ImageChops.lighter(color, alpha).getbbox()
    # Comparison also ignores near-uniform margins added for a different output frame.
    edges = differences.convert('L').point([0]*13 + [255]*243).getbbox()
    content = image.crop(edges) if edges else image
    identity = content.size, hashlib.sha256(content.tobytes()).digest()
    return identity, bounds


def prepare_picture_layout(data):
    sources = {source['id']: source for source in data['sources']}
    seen = {}
    links = {}
    cover = data['sections']['cover']
    properties = data['properties']
    images = [image for item in properties for image in item['photos']]
    if cover['image']:
        images.append(cover['image'])
    fingerprints = {}
    for image in images:
        if inspection_image(image, sources):
            image['kind'] = 'inspection'
            path = image['path']
            if path not in fingerprints:
                fingerprints[path] = inspection_pixels(path)
            image['inspection_pixels'], image['inspection_bounds'] = fingerprints[path]

    for item in properties:
        photos = []
        key = 'photos-'+item['id']
        for image in item['photos']:
            identity = image.get('inspection_pixels')
            matched = next((seen[(identity, ref)] for ref in image['sources']
                            if (identity, ref) in seen), None)
            if matched is None:
                photos.append(image)
                if identity is not None:
                    for ref in image['sources']:
                        seen[(identity, ref)] = key
            elif matched != key:
                targets = links.setdefault(item['id'], [])
                if matched not in targets:
                    targets.append(matched)
        item['photos'] = photos

    image = cover['image']
    if image and any((image.get('inspection_pixels'), ref) in seen for ref in image['sources']):
        cover['image'] = None
    return links


class Pages:
    """The approved v0.8 drawing primitives with bounded, whole-row pagination."""
    def __init__(self,data,logo,*,image_reader=None):
        from reportlab.lib.colors import HexColor
        from reportlab.pdfbase.pdfmetrics import stringWidth
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.platypus import Paragraph
        from reportlab.lib.enums import TA_JUSTIFY,TA_LEFT,TA_RIGHT
        from reportlab.pdfgen.canvas import Canvas
        self.HexColor,self.stringWidth=HexColor,stringWidth
        self.ParagraphStyle,self.Paragraph=ParagraphStyle,Paragraph
        self.TA_JUSTIFY,self.TA_LEFT,self.TA_RIGHT=TA_JUSTIFY,TA_LEFT,TA_RIGHT
        self.Canvas=Canvas
        self.data,self.logo=data,logo
        self.image_reader=image_reader
        self.pages=[];self.c=None;self.t=0;self.links=[];self.numbered_links={};self.chart_destinations={};self.chart_link=None;self.title='';self.key='';self.pending_section=None

    def rect(self,x,top,w,h,color=PANEL):
        self.c.setFillColor(self.HexColor(color));self.c.rect(x,H-top-h,w,h,fill=1,stroke=0)

    def rule(self,x,top,x2,color=GRID,width=.5):
        self.c.setStrokeColor(self.HexColor(color));self.c.setLineWidth(width);self.c.line(x,H-top,x2,H-top)

    def lab(self,text,x,top,size=9.5,bold=False,color=INK,right=False):
        self.c.setFillColor(self.HexColor(color));self.c.setFont('BodyBold' if bold else 'Body',size)
        (self.c.drawRightString if right else self.c.drawString)(x,H-top,str(text))

    def para(self,text,x,top,width,size=10.6,bold=False,color=INK,justify=True,right=False,url=None):
        if width<=14:raise ReportError('Недостаточная ширина поля')
        text=str(text)
        text=re.sub(r'(?<=\d) (?=\d{3}(?:\D|$))','\u00a0',text)
        text=re.sub(r'(?<=\d) +(млн +₽|тыс\. +₽|₽(?:/м²)?|м²|дней)',lambda m:'\u00a0'+m[1].replace(' ','\u00a0'),text)
        st=self.ParagraphStyle('p',fontName='BodyBold' if bold else 'Body',fontSize=size,leading=size*1.27,
            textColor=self.HexColor(color),alignment=self.TA_RIGHT if right else self.TA_JUSTIFY if justify else self.TA_LEFT,
            splitLongWords=True)
        markup=html.escape(text).replace('\n','<br/>')
        if url:
            markup='<link href="'+html.escape(url,quote=True)+'" color="'+BLUE+'">'+markup+'</link>'
        p=self.Paragraph(markup,st)
        _,height=p.wrap(width,H)
        if top is not None:
            if top+height>LIMIT+.01:raise ReportError('Текст не помещается в отведённое поле: '+text[:60])
            p.drawOn(self.c,x,H-top-height)
        return height

    def logo_draw(self):
        self.c.beginForm('VBetonLogo',0,0,585.0041,120.317)
        self.c.addLiteral(self.logo);self.c.endForm()
        self.c.saveState()
        self.c.translate(36,H-23-120.317*100/585.0041);self.c.scale(100/585.0041,100/585.0041)
        self.c.doForm('VBetonLogo');self.c.restoreState()

    def group(self, draw, *args):
        draw(self, *args)

    def new(self,key,title,subtitle=None,category=''):
        self.end()
        self.buffer=io.BytesIO();self.c=self.Canvas(self.buffer,pagesize=(W,H),invariant=1,pageCompression=1)
        self.c.setAuthor('ВБетон');self.c.setTitle(self.data['title'])
        self.key,self.title,self.category=key,title,category
        self.subtitle_base=subtitle or self.data['subject']+' / '+self.data['as_of']
        self.logo_draw()
        if not getattr(self,'layout08',False) and ('working_copy' in self.data or getattr(self,'chart_pending',False)):
            label = 'ОБРАЗЕЦ / РАБОЧАЯ РЕДАКЦИЯ' if self.data['demo'] else 'РАБОЧАЯ РЕДАКЦИЯ'
            self.lab(label,R,33,8,True,BLUE,right=True)
        elif self.data['demo']:self.lab('ОБРАЗЕЦ / УСЛОВНЫЕ ДАННЫЕ',R,33,8,True,right=True)
        self.rule(L,56,R)
        if category:self.lab(category.upper(),L,76,8.5,True,BLUE)
        top=83 if category else 66
        rating=self.financial_rating() if key=='financial' else None
        title_width=A-218 if rating else A
        self.t=top+self.para(title,L,top,title_width,25,True,justify=False)+5
        if rating:
            self.draw_financial_rating(rating)
            self.t=max(self.t,112)
        self.t+=self.para(self.subtitle_base,L,self.t,A,10,color=GRAY,justify=False)+18
        if self.t>310:raise ReportError('Слишком длинный заголовок страницы')

    def end(self):
        if self.c is not None:
            self.c.showPage();self.c.save()
            self.pages.append({'data':self.buffer.getvalue(),'key':self.key,'title':self.title})
            self.c=None

    def continuation(self):
        key,title,sub,cat=self.key,self.title,self.subtitle_base,self.category
        if not title.endswith(' · продолжение'):title+=' · продолжение'
        self.new(key,title,sub,cat)

    def ensure(self,height):
        # Delay section ink until the next block's real height is known. A section
        # travels with its table header and first complete row, including long rows.
        pending=self.pending_section;self.pending_section=None
        extra=23 if pending else 0
        if self.t+extra+height>LIMIT:self.continuation()
        if self.t+extra+height>LIMIT:raise ReportError('Одна строка или блок превышает полезную высоту страницы')
        if pending:
            title,hint=pending
            self.lab(title,L,self.t+14,14,True)
            if hint:
                if self.stringWidth(hint,'Body',8.6)>A-self.stringWidth(title,'BodyBold',14)-14:
                    raise ReportError('Слишком длинная подпись раздела')
                self.lab(hint,R,self.t+14,8.6,color=GRAY,right=True)
            self.t+=23

    def sec(self,title,hint=''):
        if self.pending_section is not None:raise ReportError('Раздел не содержит блока данных')
        self.pending_section=(title,hint)

    def body(self,text,size=10.6,gap=10,color=INK):
        h=self.para(text,L,None,A,size,color=color);self.ensure(h+gap)
        self.para(text,L,self.t,A,size,color=color);self.t+=h+gap

    def band(self,title,text):
        h=27+self.para(title,L+12,None,A-24,12,True)+self.para(text,L+12,None,A-24)
        self.ensure(h+10);self.rect(L,self.t,A,h);self.rect(L,self.t,3,h,BLUE)
        self.t+=10;self.t+=self.para(title,L+12,self.t,A-24,12,True)+4
        self.t+=self.para(text,L+12,self.t,A-24)+24

    def metrics(self,values,*,detail=False):
        gap=8;width=(A-gap*(len(values)-1))/len(values);height=56 if detail else 48
        self.ensure(height+14)
        for i,(amount,label,*notes) in enumerate(values):
            x=L+i*(width+gap);self.rect(x,self.t,width,height)
            if self.stringWidth(amount,'BodyBold',14.2)>width-20:raise ReportError('Значение метрики не помещается')
            self.lab(amount,x+10,self.t+20,14.2,True)
            lh=self.para(label,x+10,self.t+25,width-20,9.1,color=GRAY,justify=False)
            if notes:self.para(notes[0],x+10,self.t+27+lh,width-20,8.2,color=GRAY,justify=False)
        self.t+=height+14

    def tab(self,headers,rows,widths,*,size=10,pad=4.6,nums=(),highlight=None,scores=None,gap=11,justify_second=True,compact_scores=False):
        if abs(sum(widths)-A)>.1:raise ReportError('Неверная ширина таблицы')
        def height(row,bold=False):
            if len(row)!=len(widths):raise ReportError('Неверное число ячеек')
            return max(self.para(v,0,None,w-14,size,bold,justify=justify_second and j==1 and not bold,right=j in nums)
                       for j,(v,w) in enumerate(zip(row,widths)))+2*pad
        hh=height(headers,True)
        def paint(row,bold=False,score=None):
            h=height(row,bold)
            if score is not None:h=max(h,44)
            if bold:self.rect(L,self.t,A,h)
            else:self.rule(L,self.t+h,R)
            if bold and highlight is not None:self.rect(L+sum(widths[:highlight]),self.t,widths[highlight],h,PALE)
            x=L
            for j,(v,w) in enumerate(zip(row,widths)):
                if score is not None and j==len(widths)-1:self.score(score,x+w/2,self.t+h/2)
                else:self.para(v,x+7,self.t+pad,w-14,size,bold,justify=justify_second and j==1 and not bold,right=j in nums)
                x+=w
            self.t+=h
        rows=rows or [['—']+['']*(len(headers)-1)]
        def minimum_score_height(index):
            return 44 if scores and (not compact_scores or scores[index] is not None) else 0

        first=max(height(rows[0]),minimum_score_height(0))
        self.ensure(hh+first+8);paint(headers,True)
        for i,row in enumerate(rows):
            h=max(height(row),minimum_score_height(i))
            if self.t+h+8>LIMIT:
                self.continuation()
                if self.t+hh+h+8>LIMIT:raise ReportError('Строка таблицы не помещается на странице')
                paint(headers,True)
            paint(row,score=scores[i] if scores else None)
        self.t+=gap

    def pairs(self,rows):self.tab(['Показатель','Значение'],rows,[148,A-148])

    def field_pairs(self,fields,keys=None):
        self.pairs([(LABELS.get(k,k),value(fields[k])) for k in (keys or fields)
                    if k not in {'limitations', 'requests', 'footnote'}])

    def score(self,f,x,top,*,financial=False):
        v=f['value']
        if v is None or f['status'] != 'confirmed':
            if not financial and f.get('bureau_without_score'):
                self.c.saveState()
                self.c.setFillColor(self.HexColor(PANEL))
                self.c.setStrokeColor(self.HexColor('#BCD2E5'))
                self.c.setLineWidth(2.15)
                self.c.circle(x,H-top,16.5,fill=1,stroke=1)
                self.c.setFillColor(self.HexColor(GRAY))
                self.c.setFont('BodyBold',7.4)
                self.c.drawCentredString(x,H-top+1,'Нет')
                self.c.drawCentredString(x,H-top-7,'балла')
                self.c.restoreState()
                return
            self.para('—',x-33,top-10,66,8.2,color=GRAY,justify=False);return
        r=15 if financial else 16.5;maximum=f.get('maximum',999)
        self.c.saveState()
        self.c.setFillColor(self.HexColor(PANEL));self.c.setStrokeColor(self.HexColor('#D7EAFB'))
        self.c.setLineWidth(6 if financial else 2.15);self.c.circle(x,H-top,r,fill=not financial,stroke=1)
        self.c.setStrokeColor(self.HexColor(BLUE));self.c.setLineCap(0 if financial else 1)
        if v>0:self.c.arc(x-r,H-top-r,x+r,H-top+r,startAng=90,extent=-360*v/maximum)
        self.c.setLineCap(0)
        self.c.setFillColor(self.HexColor(INK));self.c.setFont('BodyBold',10.5)
        if financial:
            self.c.setFont('BodyBold',11)
            self.c.drawCentredString(x,H-top-3.8,number(v,0))
        else:
            self.c.drawCentredString(x,H-top-1,number(v,0));self.c.setFillColor(self.HexColor(GRAY));self.c.setFont('Body',6.5)
            self.c.drawCentredString(x,H-top-9,'из '+str(maximum))
        self.c.restoreState()

    def financial_rating(self):
        scored=[person for person in self.data['persons']
                if person['score']['value'] is not None and person['score']['status']=='confirmed']
        return next((person for person in scored if any(
            role.strip().casefold().replace('ё','е') in {'заемщик','borrower'}
            for role in person['roles'])), None)

    def draw_financial_rating(self,person):
        score={**person['score'],'maximum':person['score_max']}
        source=next(source for source in self.data['sources'] if source['id']==score['sources'][0])
        x=R-18;top=88;right=R-44;width=174
        self.score(score,x,top,financial=True)
        self.lab('Рейтинг кредитной истории',right,79,9.5,True,right=True)
        bureau=source['credit_report']['bureau']
        dated=score['as_of']
        caption=bureau+' · '+dated
        if self.stringWidth(caption,'Body',8.5)<=width:
            height=self.para(caption,right-width,85,width,8.5,color=GRAY,right=True,justify=False,url=source.get('url'))
        else:
            height=self.para(bureau,right-width,None,width,8.5,right=True,justify=False)
            if height>24:raise ReportError('Слишком длинная подпись рейтинга бюро в шапке')
            self.para(bureau,right-width,85,width,8.5,color=GRAY,right=True,justify=False)
            height+=self.para(dated,right-width,85+height,width,8.5,color=GRAY,right=True,justify=False,url=source.get('url'))
        self.t=max(self.t,85+height+6)
        # The report subject identifies the borrower; other participants need a name.
        if 'borrower' not in person['roles']:
            self.t+=self.para(person['name'],right-width,self.t,width,8,color=GRAY,right=True,justify=False)

    def picture(self,item,x,top,width,height,*,contain=False,focus=.5):
        drawable = item['path']
        iw, ih = item['pixel_size']
        bounds = item.get('inspection_bounds')
        if self.image_reader is not None:
            drawable, (iw, ih) = self.image_reader(drawable, bounds if contain else None)
        elif contain and bounds:
            from PIL import Image
            from reportlab.lib.utils import ImageReader

            with Image.open(drawable) as source:
                cropped = source.crop(bounds)
            iw, ih = cropped.size
            drawable = ImageReader(cropped)
        scale = (min if contain else max)(width/iw,height/ih)
        rw, rh = iw*scale, ih*scale
        left = x+(width-rw)*focus
        if contain:
            self.c.drawImage(drawable,left,H-top-rh,width=rw,height=rh,mask='auto')
            return rh
        self.c.saveState();p=self.c.beginPath();p.rect(x,H-top-height,width,height)
        self.c.clipPath(p,stroke=0,fill=0)
        self.c.drawImage(drawable,left,H-top-height-(rh-height)*focus,width=rw,height=rh,mask='auto')
        self.c.restoreState()
        return height

    def link(self,title,target,x,top,*,numbered=False):
        width=self.stringWidth(title,'Body',9.7)
        reserved = PAGE_LINK_RESERVE if numbered else 0
        if x+width+reserved>R:raise ReportError('Ссылка не помещается')
        self.lab(title,x,top,9.7,color=BLUE);self.rule(x,top+2,x+width,BLUE,.35)
        origin = len(self.pages)
        if numbered:
            self.numbered_links.setdefault(origin, []).append((target,x+width,top))
        self.links.append((origin,(x-2,H-top-5,x+width+reserved+2,H-top+10),target))

    def table_data(self,section,key,widths):
        from report_schema import TABLES
        cols=TABLES[key]
        numeric={'amount','principal','receipts','principal_paid','interest_paid','received','balance',
                 'area','price','unit_price','percent','original_unit','adjusted_unit'}
        self.tab([COL_LABELS[k] for k in cols],[[value(row[k]) for k in cols] for row in section[key]],widths,
                 nums=tuple(i for i,k in enumerate(cols) if k in numeric))


def funding_warnings(data):
    details = data.get('working_copy', {})
    request = details.get('request', {}).get('amount')
    register = details.get('register', {})
    total = register.get('amount')
    if not total:
        return {}
    def amount(field):
        return Decimal(str(field['value']))
    def rub(n):
        return number(n, 0 if n == int(n) else 2) + ' ₽'
    warnings = []
    def compare(code, label, left, sources, action):
        delta = abs(left - amount(total))
        if delta:
            warnings.append({'code':code, 'sources':list(dict.fromkeys(sources + total['sources'])),
                             'difference_rub':str(delta),
                             'message':f'{label} {rub(left)}, по расчёту заёмщика {rub(amount(total))}. Разница {rub(delta)}.',
                             'question':action})
    if request:
        compare('funding_amount_mismatch', 'В анкете', amount(request), request['sources'],
                'Какую сумму займа и какую комиссию считать окончательными? Просим привести анкету и расчёт к единым условиям.')
    keys = ('first','second','third')
    if all(k in register for k in keys):
        compare('tranche_total_mismatch', 'Сумма траншей', sum(amount(register[k]) for k in keys),
                [ref for k in keys for ref in register[k]['sources']],
                'Проверьте разбивку по траншам и подтвердите итоговую сумму.')
    return {'warnings':warnings} if warnings else {}


def report_contents(data):
    """Count only sections with printable evidence, after publication checks."""
    finance = data['sections']['financial']
    if finance.get('investor_sheet'):
        kind = 'saved-sheet'
    elif finance.get('review') or finance.get('ip_input'):
        kind = 'review' if (finance.get('review') or {}).get('complete') else 'partial'
    elif any(data.get('working_copy', {}).get('accounts', {}).values()):
        kind = 'statements'
    else:
        kind = 'missing'
    appraisals = [item['id'] for item in data['properties']
                  if item['valuation'].get('verified_calculation')]
    participants = [person['id'] for person in data['persons']
                    if any(key != 'extra_report' and step['result']['value'] is not None
                           for key,step in person['checks'].items())]
    result = {'finance': kind, 'appraisals': appraisals, 'participants': participants}
    result.update(funding_warnings(data))
    if data.get('composition') == 'investor':
        view = data['investor_view']
        documented = [pid for pid, card in view['persons'].items()
                      if card['organizations'] or any(row['date'] and row['scope'] for row in card['checks'])]
        result.update(layout='investor-1', participants=documented,
                      investor_participants=list(view['persons']), data_status=data['data_status'],
                      investor_hidden=view['hidden'])
    if data['mode'] in {'full','property'} and data['properties']:
        from collateral_chart import coverage_inputs
        _, missing = coverage_inputs(data)
        result['collateral_chart'] = {'ready':not missing,'missing':missing}
    if 'archive_tables' in data:
        tables = data['archive_tables']
        result['document_checks'] = [(pid, day, len(rows)) for pid,day,rows in tables['checks']]
        result['credit_reports'] = [(pid, day, len(rows)) for pid,day,rows,_ in tables['credit']]
        result['bank_months'] = len(tables['months'])
    if 'escrow_layout' in data.get('working_copy', {}):
        result['layout'] = 'escrow-working-1'
    if 'working_copy' in data:
        docs = data['working_copy'].get('documents', {})
        selected = set(docs.get('checks', []) + docs.get('credit', []))
        rated = {ref for person in data['persons'] for ref in person['score']['sources']
                 if person['score']['value'] is not None}
        unhandled = [s['id'] for s in data['sources'] if s['id'] not in selected | rated
                     and ('credit_report' in s or 'проверка контрагента' in s['title'].casefold())]
        if unhandled:
            result['unprocessed_documents'] = unhandled
        for source in data['sources']:
            title = source['title'].casefold().replace('_',' ')
            if (source['id'] not in selected | rated and re.search(r'\d{2}\.\d{2}\.\d{4}\.pdf$',title)
                    and any(person['name'].casefold() in title for person in data['persons'])):
                result.setdefault('review_named_pdfs',[]).append(source['id'])
    return result


def working_terms(p, fields):
    details = p.data['working_copy']
    rows = []
    for label, group in [('Анкета заёмщика', details['request']),
                         ('Расчёт заёмщика', details['register']),
                         ('Условия расчёта', fields)]:
        parts = []
        for key, name in [('amount','Сумма'), ('months','Срок'), ('term','Срок'),
                          ('rate','Ставка'), ('commission','Комиссия'), ('repayment','Погашение')]:
            if key in group and group[key]['value'] is not None and group[key]['status'] == 'confirmed':
                parts.append(name + ' ' + value(group[key]))
        if group is details['register'] and 'escrow_total' in group:
            parts = [value(group['share'])+' от '+value(group['escrow_total'])+' на счетах эскроу = '+value(group['basis'])+
                     '\nС комиссией '+value(group['commission'])+' сумма составляет '+value(group['amount'])]
        if parts:
            rows.append([label, ' · '.join(parts)])
    if rows:
        p.sec('Условия финансирования')
        p.tab(['Основание', 'Параметры'], rows, [126, A-126], size=9.6, pad=3.5)


def cover(p):
    s=p.data['sections']['cover'];f=s['fields']
    p.new('cover',p.data['title'])
    p.sec('Суть проекта');p.body(value(f['project_summary']),10.55,10)
    if 'working_copy' in p.data:
        working_terms(p, f)
    else:
        p.sec('Условия займа')
        p.ensure(76)
        width=(A-24)/4;top=p.t
        for i,key in enumerate(('amount','rate','term','repayment')):
            x=L+i*(width+8);p.rect(x,top,width,62)
            txt = loan_amount(f[key], 1) if key == 'amount' else value(f[key])
            if key == 'rate' and isinstance(f[key]['value'], (int, float)) and not f[key].get('unit'):
                txt += ' % годовых'
            if p.para(txt,x+10,None,width-20,12,True,justify=False)>31:
                raise ReportError('Сократите условие займа на обложке: '+key)
            p.para(txt,x+10,top+7,width-20,12,True,justify=False)
            label={'amount':'Сумма займа','rate':'Ставка','term':'Срок','repayment':'Погашение'}[key]
            p.para(label,x+10,top+43,width-20,9.1,color=GRAY,justify=False)
        p.t+=76
    p.sec('Залог')
    tile=(A-14)/2;rx=L+tile+14
    image = s['image']
    panel_width = tile if image else A
    prop=p.data['properties'][0] if p.data['properties'] else None
    lines=[]
    if len(p.data['properties']) > 1 and 'working_copy' in p.data:
        items = p.data['properties']
        lines = [f'Объектов в обеспечении: {len(items)}']
        areas = [item['fields']['area'] for item in items]
        if all(a['status'] == 'confirmed' and a.get('unit') == 'м²' and isinstance(a['value'], (int, float)) for a in areas):
            lines.insert(1, 'Общая площадь: ' + value({'value':sum(a['value'] for a in areas), 'unit':'м²'}))
    elif prop:
        lines=[value(prop['fields'][key]) for key in ('type','address','area','market_value','pledge_value')]
        lines[3]='Рыночная оценка: '+lines[3];lines[4]='Залоговая стоимость: '+lines[4]
    else:lines=['—']
    paneltext='\n'.join(lines)
    panel_height = p.para(paneltext,L+10,None,panel_width-20,9.8)
    if panel_height>121:raise ReportError('Слишком длинная сводка залога на обложке')
    height = 142 if image else panel_height+20
    p.ensure(height+16);top=p.t
    p.rect(L,top,panel_width,height);p.para(paneltext,L+10,top+10,panel_width-20,9.8)
    if image:
        p.picture(image,rx,top,tile,112)
        caption = image['caption']
        if image['kind'] != 'inspection':
            caption += ' · '+('Визуализация' if image['kind']=='render' else 'Фотография')
        if p.para(caption,rx,None,tile,8.3,justify=False)>27:raise ReportError('Слишком длинная подпись обложки')
        p.para(caption,rx,top+118,tile,8.3,color=GRAY,justify=False)
    p.t += height+12
    p.sec('Участники сделки')
    parties=p.data['persons']
    selected=[]
    for kind in ('legal','person'):
        person=next((x for x in parties if (x['kind']=='legal')==(kind=='legal')),None)
        if person:selected.append(person)
    rows=selected or [None]
    desc=value(f['borrower_summary'])
    dh=p.para(desc,rx,None,tile,10.55)
    identifier = ''
    if len(parties)==1 and parties[0]['score']['value'] is None and parties[0]['identifier']['value'] is not None:
        identifier = value(parties[0]['identifier'])
    panel_heights=[]
    for person in rows:
        title=person['name'] if person else '—'
        role=', '.join(person['roles']) if person else ''
        roleh=p.para(role,L+10,None,tile-20,8.1,True,justify=False)
        id_height = p.para(identifier,L+10,None,tile-20,8.4,justify=False) if identifier else 0
        panel_heights.append(19+roleh+id_height+p.para(title,L+10,None,tile-20,10.8,True,justify=False))
    block_height=max(sum(panel_heights)+5*(len(rows)-1),dh)+12
    p.ensure(block_height);top=p.t;yy=top
    for person,height in zip(rows,panel_heights):
        p.rect(L,yy,tile,height)
        role=', '.join(person['roles']) if person else ''
        roleh=p.para(role,L+10,yy+7,tile-20,8.1,True,color=BLUE,justify=False)
        name_height = p.para(person['name'] if person else '—',L+10,yy+11+roleh,tile-20,10.8,True,justify=False)
        if identifier:
            p.para(identifier,L+10,yy+13+roleh+name_height,tile-20,8.4,color=GRAY,justify=False)
        yy+=height+5
    p.para(desc,rx,top+4,tile,10.55);p.t+=block_height
    if 'presented_documents' in s:
        documents = [' · '.join(filter(None, (entry['title'], entry.get('issuer'))))
                     for entry in s['presented_documents']]
    else:
        documents = [value(entry) for entry in s['documents']]
    cover_documents(p, documents or ['—'], value(f['conclusion']), rx, tile)


def cover_documents(p, documents, verdict, right, width):
    verdict_height = p.para(verdict,right+10,None,width-20,10)
    # Reserve space for the section headings, bottom padding, and navigation links.
    p.ensure(max(verdict_height, 18)+80)
    top = p.t
    available = LIMIT-top-80
    visible = []
    height = 0
    for label in documents:
        label_height = p.para(label,L,None,width,10,justify=False)
        if height+label_height > available:
            break
        visible.append((label, label_height))
        height += label_height
    if len(visible) < len(documents):
        while visible and height+18 > available:
            height -= visible.pop()[1]
        height += 18
    overflow = documents[len(visible):]

    block_height = max(height, verdict_height)+48
    p.rect(right,top-6,width,block_height)
    p.lab('Основные документы' if 'working_copy' in p.data else 'Документы',L,top+12,14,True)
    p.lab('Заключение',right+10,top+12,14,True)
    position = top+21
    for label, label_height in visible:
        p.para(label,L,position,width,10,justify=False)
        position += label_height
    if overflow:
        p.link('Продолжение списка документов','cover-documents',L,position+10)
    p.para(verdict,right+10,top+21,width-20,10)
    p.t += block_height+8
    if 'working_copy' not in p.data or p.contents['finance'] != 'missing':
        label = 'Бухгалтерская отчётность' if p.contents['finance'] == 'statements' else 'Финансовый отчёт'
        p.link(label,'financial',L,p.t+9)
    p.link('Результаты анализа','conclusion',right,p.t+9)
    p.t += 24
    if overflow:
        p.new('cover-documents','Документы · продолжение')
        for label in overflow:
            p.body(label,10,4)


def scenario_value(f):
    if f['value'] is not None and isinstance(f['value'],(int,float)):
        return number(f['value']/1000000,2)+' млн ₽'
    return value(f)


def project_result(data):
    from project_return import calculate
    from report_schema import fact
    return calculate(data['project_return'],{s['id']:s for s in data['sources']},fact)


def return_summary(p, result):
    if 'scheduled_repayments' in p.data['project_return']:
        keys = ('debt', 'available', 'balance', 'scheduled_due', 'uncovered_payment')
        p.tab(['Сценарий / дата', 'Долг, ₽', 'Доступно, ₽', 'Остаток с учётом долга, ₽',
               'К уплате по графику, ₽', 'Непокрытый платёж, ₽'],
              [[(scenario['label'] or scenario['id']) + '\n' + (scenario['date'] or '—'),
                *[value({**scenario[key], 'unit': ''}) for key in keys]]
               for scenario in result['scenarios']],
              [143, 75, 75, 75, 75, A-443], size=9, pad=4, nums=(1, 2, 3, 4, 5))
        return
    p.tab(['Сценарий / дата','Долг, ₽','Доступно, ₽','Остаток, ₽'],
          [[(s['label'] or s['id'])+' / '+(s['date'] or '—'),
            *[value(s[k]) for k in ('debt','available','balance')]] for s in result['scenarios']],
          [164,119,119,A-402],size=9,pad=4,nums=(1,2,3))


def project(p):
    s=p.data['sections']['project'];p.new('project','На что привлекают деньги')
    p.sec('Условия и назначение средств')
    keys = ('purpose','repayment_source','dates','offer','raised_rate')
    if 'working_copy' in p.data:
        keys = [key for key in keys if s['fields'][key]['value'] is not None]
    if keys:
        p.field_pairs(s['fields'],keys)
    else:
        p.body('Условия проекта уточняются.')
    fields = s['fields']
    working = 'working_copy' in p.data
    if working:
        allocations = p.data['working_copy'].get('allocations')
        if allocations:
            amounts = {}
            for row in allocations:
                label = value(row['item'])
                amounts[label] = amounts.get(label, Decimal(0)) + Decimal(str(row['amount']['value']))
            rows = [[label, number(amount)] for label, amount in amounts.items()]
            rows.append(['Всего без комиссии', number(sum(amounts.values()))])
            p.sec('План расходов заёмщика')
            p.tab(['Статья расходов','Сумма без комиссии, ₽'], rows, [A-157,157], nums=(1,), size=9.6, pad=3.5)
        budget = [label + value(fields[key]) for label, key in (
            ('Бюджет: ', 'budget'), ('Собственные средства: ', 'own_funds'), ('', 'use_of_funds'))
            if fields[key]['value'] is not None]
        if budget or s['budget']:
            if not allocations or s['budget']:
                p.sec('Расходы по проекту')
            if budget:
                p.body(' · '.join(budget),10.6,7)
        if s['budget'] and all(row['amount']['value'] is None for row in s['budget']):
            labels = [value(row['item']) for row in s['budget'] if row['item']['value'] is not None]
            p.body('Суммы по статьям не указаны. ' + '. '.join(labels), 10, 7)
        elif s['budget']:
            rows = [[value(row['item']), value(row['amount']) if row['amount']['value'] is not None
                     else 'Сумма не указана'] for row in s['budget']]
            p.tab(['Статья расходов','Сумма'],rows,[A-150,150],nums=(1,))
    else:
        p.sec('Бюджет проекта')
        p.body('Всего: '+value(fields['budget'])+'. Собственные средства: '+value(fields['own_funds'])+'. '+value(fields['use_of_funds']),10.6,7)
        p.table_data(s,'budget',[208,90,A-298])
    if not working or s['milestones']:
        p.sec('План работ' if working else 'План работ и продажи')
        p.table_data(s,'milestones',[148,A-148])
    if 'project_return' in p.data:
        p.ensure(24);p.link('Расчёт возврата по сценариям','project-return',L,p.t+9);p.t+=24


def project_return_details(p):
    result=project_result(p.data);raw=p.data['project_return']
    p.new('project-return','Расчёт возврата по проектной сделке',category='Расчётное приложение')
    return_summary(p, result)
    p.sec('Стоимость по разным основаниям')
    valuations = raw['valuations']
    basis = raw.get('cost_basis')
    cost_label = 'Затраты по данным источника'
    if basis:
        cost_label = {'construction_estimate': 'Строительная смета',
                      'full_project_cost': 'Полная себестоимость проекта'}[basis['kind']]
    rows = [('Рыночная стоимость', value(valuations['market'])),
            ('Договорная залоговая стоимость', value(valuations['pledge'])),
            (cost_label, value(valuations['cost']))]
    if basis:
        rows.append(('Состав затрат', value(basis['scope'])))
        if 'included_land' in basis:
            rows.append(('В том числе земля', value(basis['included_land'])))
    p.pairs(rows)
    p.sec('Условия начисления и начальные деньги')
    terms_labels={'actual_365_fixed':'Фактические дни / 365','actual_366_fixed':'Фактические дни / 366',
                  'actual_actual':'Фактические дни / дни в году','include':'Включён','exclude':'Исключён'}
    p.pairs([[label,value({**raw[key],'value':terms_labels.get(raw[key].get('value'),raw[key].get('value'))})] for key,label in
             [('day_count','База дней'),('issue_day','День выдачи'),('repayment_day','День погашения'),('opening_cash','Начальный остаток, ₽')]])
    for group,label in [('tranches','Транши'),('repayments','Подтверждённые погашения'),('rates','Ставки, включая повышенные'),
                        ('debt_charges','Удержания в составе долга'),('costs','Расходы из денег проекта'),('receipts','Прочие поступления'),
                        ('scheduled_repayments','План погашения по договору')]:
        if not raw.get(group):
            continue
        p.sec(label)
        for row in raw[group]:
            labels={'date':'Дата','amount':'Сумма, ₽','principal':'Основной долг, ₽','interest':'Проценты, ₽',
                    'charges':'Удержания, ₽','annual_percent':'Годовая ставка, %','basis':'Основание'}
            p.body('; '.join(labels[k]+': '+value(v) for k,v in row.items()),9.5,7)
    has_schedule = 'scheduled_repayments' in raw
    p.sec('Как посчитаны долг и остаток')
    # The calculation retains its verification status; the PDF uses the standard empty value.
    formula = result['scenarios'][0]['derivation'].replace('не подтверждено', '—')
    if has_schedule:
        # In this version of the calculation the conditional follow-up closes the derivation.
        arithmetic, separator, last_sentence = formula.rpartition('. ')
        if separator and last_sentence.startswith('При расхождении '):
            formula = arithmetic + '.'
    p.body(formula, 9, 7)
    for scenario in result['scenarios']:
        p.sec(scenario['label'] or scenario['id'])
        if has_schedule:
            fields = [('date', 'Дата расчёта')]
            if scenario['id'] != 'late':
                fields += [('sale_date', 'Дата продажи'), ('sale_amount', 'Поступление от продажи, ₽'),
                           ('sale_expenses', 'Расходы продажи, ₽')]
            p.body('\n'.join(label + ': ' + value({'value': scenario[key]}) for key, label in fields), 9.5, 7)
            p.body('Погашение в сценарии: ' + value(scenario['modeled_payment']), 9.5, 7)
        else:
            raw_s=next(s for s in raw['scenarios'] if s['id']==scenario['id'])
            p.body('; '.join(label+': '+value(raw_s[k]) for k,label in
                            [('date','Дата расчёта'),('sale_date','Дата продажи'),('sale_amount','Поступление от продажи, ₽'),('sale_expenses','Расходы продажи, ₽')]),9.5,7)
        if scenario['trace']:
            p.tab(['Дата','Ставка, %','Основной долг, ₽','Неупл. проценты, ₽','Удержания, ₽'],
                  [[r['date'],number(r['annual_percent']),number(r['principal']),number(r['unpaid_interest']),number(r['charges'])]
                   for r in scenario['trace']], [78,65,130,130,A-403],size=9,pad=4,nums=(1,2,3,4))


def collateral(p,item,inspection_links=(), *, package=None, package_mode=False):
    p.new('collateral-'+item['id'],'Объект и обеспечение',item['name'],'Обеспечение')
    fields = item['fields']
    if 'working_copy' in p.data:
        fields = {k: v for k, v in fields.items() if v['value'] is not None}
    if fields:
        if item['photos']:
            p.tab(['Показатель','Значение'], [(LABELS.get(k,k),value(v)) for k,v in fields.items()],
                  [148,A-148], size=9.6, pad=2.5, gap=9)
        else:
            p.field_pairs(fields)
    for index, target in enumerate(inspection_links, 1):
        label = 'Схема осмотра в фототаблице'
        if len(inspection_links) > 1:
            label += f' {index}'
        p.ensure(22);p.link(label,target,L,p.t+9);p.t+=22
    if item['photos']:
        photos(p, item)
    elif p.data['mode'] == 'property' and 'working_copy' not in p.data:
        p.sec('Фототаблица объекта')
        p.body('—')
    if p.coverage:
        return
    from collateral_chart import dated_series, has_points, rows_from_property

    chart_key = 'collateral-chart-' + item['id']
    if package is not None and has_points(package):
        draw_sparse_chart(p, package, chart_key, planned=True)
    if package is not None and len(p.data['properties']) == 1:
        return
    rows = dated_series(rows_from_property(item, include_debt=not package_mode, add_observations=False))
    if not package_mode and rows and all(value is not None for _, values in rows for value in values.values()):
        draw_complete_chart(p, rows, chart_key)
        return
    rows = dated_series(rows_from_property(item, include_debt=not package_mode,
                                           observed_by=p.data['as_of'] if package_mode else None))
    combined = dict(package or [])
    has_separate_point = any(value is not None and combined.get(day, {}).get(name) != value
                             for day, values in rows for name, value in values.items())
    if has_separate_point:
        draw_sparse_chart(p, rows, chart_key + '-object')


def mark_chart(p, key, label):
    p.chart_destinations[key] = len(p.pages)
    if p.chart_link is None:
        p.chart_link = (label, key)


def draw_coverage(p, scenario):
    rows,due,market,pledge = scenario
    p.sec('Долг и стоимость залога','млн ₽')
    p.ensure(329)
    mark_chart(p,'coverage','Долг и стоимость залога')
    left,right=L+36,R-8
    top=p.t+32
    bottom=top+151
    peak=max(market,pledge,max(max(row[1:]) for row in rows))
    x=lambda m:left+(right-left)*m/rows[-1][0]
    y=lambda v:bottom-151*v/peak
    def money(n):
        return number(n/1e6,2).rstrip('0').rstrip(',')+' млн ₽' if n>=100000 else number(n)+' ₽'
    def line(x1,y1,x2,y2,c,w=1,dash=False):
        p.c.saveState()
        p.c.setStrokeColor(p.HexColor(c));p.c.setLineWidth(w)
        if dash:p.c.setDash(4,3)
        p.c.line(x1,H-y1,x2,H-y2);p.c.restoreState()
    teal='#28799A'
    for i,(name,c) in enumerate([('Рыночная оценка',GRAY),('Залоговая стоимость',teal)]):
        xx=L+i*259
        line(xx,p.t+8,xx+20,p.t+8,c,1.3,i==1)
        p.lab(name+'  '+money((market,pledge)[i]),xx+25,p.t+11,9.6,True,c)
    for i in range(5):
        h=y(peak*i/4)
        p.rule(left,h,right)
        p.lab(number(peak*i/4e6,2).rstrip('0').rstrip(','),left-4,h+3,8.5,color=GRAY,right=True)
    last=rows[-1][0]
    for m in sorted(set(range(0,last+1,max(1,math.ceil(last/6))))|{due,last}):
        if m not in (0,due,last) and min(abs(x(m)-x(k)) for k in (due,last))<22:continue
        line(x(m),top,x(m),bottom,GRAY if m==due else GRID,.6,m==due)
        if m==due or abs(x(m)-x(due))>=17:
            p.lab(str(m),x(m)-4,bottom+13,9,m==due,BLUE if m==due else GRAY)
    line(left,y(market),right,y(market),GRAY,1.2)
    line(left,y(pledge),right,y(pledge),teal,1.2,True)
    for m,before,plan,late in rows:
        if m:
            prev=rows[m-1]
            line(x(m-1),y(prev[3]),x(m),y(late),INK,1.8,True)
            if m<=due:line(x(m-1),y(prev[2]),x(m),y(before),BLUE,2)
        if m<=due:line(x(m),y(before),x(m),y(plan),BLUE,2)
    for m,n,c in [(due,0,BLUE),(due,rows[due][3],INK),(last,rows[-1][3],INK)]:
        p.c.setFillColor(p.HexColor(c));p.c.circle(x(m),H-y(n),2.6,fill=1,stroke=0)
    if x(due)-left>135:
        p.lab('При просрочке '+money(rows[due][3]),x(due)-7,y(rows[due][3])-10,9,True,INK,right=True)
    if right-x(due)>75:
        p.lab(money(rows[-1][3]),right-4,y(rows[-1][3])-10,9,True,INK,right=True)
    p.lab('Срок погашения · '+str(due)+' мес.',L,bottom+30,9.5,True,BLUE)
    p.lab('Месяцы с выдачи',R,bottom+30,9,color=GRAY,right=True)
    p.t=bottom+40
    p.lab('Выдача '+money(rows[0][2])+'   /   По графику 0 ₽ к концу срока',L,p.t+10,10,True,BLUE)
    p.t+=17
    rate=p.data['sections']['project']['fields']['raised_rate']
    if rate['status'] in {'confirmed','calculated'} and rate['value'] is not None:
        p.body('Ставка при просрочке — '+value(rate)+'.',9.5,4)
    p.body('При просрочке к сроку погашения долг составит '+money(rows[due][3])+
           ', к концу '+str(last)+'-го месяца — '+money(rows[-1][3])+'.',10,10)


    for threshold,label in [(pledge,'залоговой стоимости'),(market,'рыночной оценки')]:
        hit = next((m for m,_,_,v in rows if v >= threshold),None)
        if hit is not None:
            when = 'при выдаче' if not hit else 'на конец '+str(hit)+'-го месяца'
            p.body('Первое значение долга на уровне '+label+' или выше — '+when+'.',9.4,4,GRAY)


def draw_complete_chart(p, series, key):
    p.sec('Долг и стоимость обеспечения')
    dates, rows = zip(*series)
    p.ensure(250)
    mark_chart(p, key, 'График долга и обеспечения')
    top=p.t+14;bottom=top+185;left=L+47;right=R-12
    low=min(0,min(r[k] for r in rows for k in ('debt','market','pledge')))
    high=max(r[k] for r in rows for k in ('debt','market','pledge'));high=max(high,1)
    x=lambda i:left+(right-left)*((dates[i]-dates[0]).days/max(1,(dates[-1]-dates[0]).days))
    y=lambda v:bottom-(v-low)/(high-low)*(bottom-top)
    for i in range(5):
        v=low+(high-low)*i/4;yy=y(v);p.rule(left,yy,right)
        p.lab(number(v/1000000,1),left-5,yy+3,8.5,right=True)
    p.lab('млн ₽',L,top-7,9)
    labels=[]
    for key,color in [('market',GRAY),('pledge','#8A949D'),('debt',BLUE)]:
        p.c.setStrokeColor(p.HexColor(color));p.c.setLineWidth(1.5)
        if key=='debt' and low==0:
            p.c.line(x(0),H-y(0),x(0),H-y(rows[0][key]))
        for i in range(1,len(rows)):
            p.c.line(x(i-1),H-y(rows[i-1][key]),x(i),H-y(rows[i-1][key]))
            p.c.line(x(i),H-y(rows[i-1][key]),x(i),H-y(rows[i][key]))
        label={'market':'Рыночная оценка','pledge':'Залоговая стоимость','debt':'Долг'}[key]
        actual=y(rows[-1][key])
        desired=actual+({'market':-7,'pledge':16,'debt':-9}[key])
        labels.append([desired,label+' '+number(rows[-1][key]/1000000,2)+' млн ₽',color,actual])
    labels.sort(key=lambda item:item[0])
    for i,item in enumerate(labels):item[0]=max(item[0],top-7 if i==0 else labels[i-1][0]+15)
    if labels[-1][0]>bottom-6:
        shift=labels[-1][0]-(bottom-6)
        for item in labels:item[0]-=shift
    for label_y,label,color,actual in labels:
        p.lab(label,right-4,label_y,9,True,color,right=True)
        if abs(label_y-actual)>12:
            p.c.setStrokeColor(p.HexColor(color));p.c.setLineWidth(.5)
            p.c.line(right+2,H-actual,right+2,H-label_y+3)
    for i in sorted({0,len(rows)//2,len(rows)-1}):p.lab(dates[i].strftime('%d.%m.%Y'),x(i),bottom+16,8,right=i==len(rows)-1)
    p.t=bottom+36


def draw_sparse_chart(p, series, key, *, planned=False):
    dates, rows = zip(*series)
    labels = {'debt': 'Плановый основной долг' if planned else 'Долг',
              'market': 'Рыночная оценка', 'pledge': 'Договорная залоговая стоимость'}
    colors = {'debt': BLUE, 'market': GRAY, 'pledge': '#8A949D'}
    keys = [key for key in labels if any(row.get(key) is not None for row in rows)]
    coins = [row[key] for key in keys for row in rows if row.get(key) is not None]
    only_value = 'debt' not in keys
    only_debt = keys == ['debt']
    if only_value:
        title, link = 'Стоимость обеспечения', 'График стоимости обеспечения'
    elif only_debt:
        title, link = ('Плановый долг по пакету обеспечения', 'График планового долга') if planned else ('Долг', 'График долга')
    else:
        title, link = 'Долг и стоимость обеспечения', 'График долга и обеспечения'
    p.sec(title)
    p.ensure(208 + 17 * len(keys))
    mark_chart(p, key, link)
    top, bottom = p.t + 15, p.t + 165
    left, right = L + 54, R - 25
    span = (dates[-1] - dates[0]).days
    low, high = min(0, *coins), max(1, *coins)
    scale = 1_000_000 if high - low >= 1_000_000 else 1
    x = lambda i: left + (right-left) * ((dates[i]-dates[0]).days / span if span else .5)
    y = lambda value: bottom - (value-low) / (high-low) * (bottom-top)
    for i in range(5):
        tick = low + (high-low) * i / 4
        yy = y(tick)
        p.rule(left, yy, right)
        p.lab(number(tick/scale, 2), left-6, yy+3, 8, right=True)
    p.lab('млн ₽' if scale == 1_000_000 else '₽', L, top-6, 8)

    for key in keys:
        color = p.HexColor(colors[key])
        p.c.setStrokeColor(color);p.c.setFillColor(color);p.c.setLineWidth(1.6)
        previous_point = None
        for i, entry in enumerate(rows):
            if key not in entry:
                continue
            current = entry[key]
            if current is None:
                previous_point = None
                continue
            if key == 'debt' and previous_point is not None:
                previous = rows[previous_point][key]
                p.c.line(x(previous_point), H-y(previous), x(i), H-y(previous))
                p.c.line(x(i), H-y(previous), x(i), H-y(current))
            p.c.circle(x(i), H-y(current), 3, fill=1, stroke=0)
            previous_point = i
    plan_dates = [i for i, row in enumerate(rows) if 'debt' in row] if planned else []
    axis_dates = plan_dates or list(range(len(dates)))
    ticks = [axis_dates[0]]
    for i in axis_dates[1:-1]:
        if x(i) - x(ticks[-1]) >= 66 and x(axis_dates[-1]) - x(i) >= 66:
            ticks.append(i)
    if len(axis_dates) > 1:
        if x(axis_dates[-1]) - x(ticks[-1]) < 66:
            ticks.pop()
        ticks.append(axis_dates[-1])
    for i in ticks:
        p.lab(dates[i].strftime('%d.%m.%Y'), x(i), bottom+15, 8, right=i==axis_dates[-1])
    known_plan = [i for i in plan_dates if rows[i]['debt'] is not None]
    if 1 < len(known_plan) <= 4 and all(x(b)-x(a) >= 66 for a,b in zip(known_plan,known_plan[1:])):
        for i in known_plan:
            align_right = i == axis_dates[-1]
            amount = number(rows[i]['debt']/scale, 2)
            p.lab(amount, x(i)-5 if align_right else x(i)+5, y(rows[i]['debt'])-5, 8,
                  color=colors['debt'], right=align_right)
    p.t = bottom + 26
    for key in keys:
        last = max(i for i, row in enumerate(rows) if row.get(key) is not None)
        day = dates[last].strftime('%d.%m.%Y')
        amount = rows[last][key]
        display = number(amount, 0 if amount == int(amount) else 2) + ' ₽'
        label = f'{labels[key]}: {display} на {day}'
        p.lab(label, L, p.t+10, 8.7, True, colors[key])
        p.t += 17
    p.t += 8


def append_if_fits(p, draw):
    probe = Pages(p.data,p.logo)
    probe.new(p.key,p.title)
    probe.t = p.t
    draw(probe)
    if probe.pages or probe.t > LIMIT:
        return False
    draw(p)
    return True


def compact_register(p, items):
    # Preserve individual cards when there are charts or extra fields.
    common = ('address', 'condition')
    columns = ('cadastral', 'area', 'owner', 'encumbrances')
    for item in items:
        fields = item['fields']
        if item['debt_chart'] or any(fields[k]['value'] != items[0]['fields'][k]['value'] for k in common):
            return False
        if not fields['cadastral']['value'] or any(
                entry['value'] is not None for key, entry in fields.items()
                if key not in common + columns + ('type',)):
            return False
    rows = []
    for item in items:
        fields = item['fields']
        row = [value(fields[k]) for k in columns]
        kind = value(fields['type']) if fields['type']['value'] is not None else ''
        if kind:
            row[0] = kind if row[0] in kind else kind + '\n' + row[0]
        rows.append(row)
    p.new('collateral-summary', 'Состав обеспечения', category='Обеспечение')
    for key in common:
        entry = items[0]['fields'][key]
        if entry['value'] is not None:
            p.body(value(entry), 10, 7)
    p.tab(['Объект', 'Площадь', 'Собственник', 'Ограничения по выписке'], rows,
          [122, 60, 110, A-292], nums=(1,), size=9, pad=4)
    if len(p.data['persons']) > 1 and len(p.data.get('archive_tables',{}).get('credit',[])) <= 1:
        def participants(page):
            page.t += 4
            page.ensure(23)
            page.lab('Участники сделки',L,page.t+14,14,True)
            if page.data.get('archive_tables',{}).get('checks'):
                page.link('Проверка сторон','findings',L+160,page.t+14)
            credit = page.data.get('archive_tables',{}).get('credit',[])
            if len(credit)==1:
                pid,day,_,_ = credit[0]
                page.link('Договоры по отчёту ОКБ от '+day,'history-'+pid+'-'+day,L+284,page.t+14)
            page.t += 23
            parties(page, inline=True)
        p.parties_shown = append_if_fits(p, participants)
    return True


def photos(p, item):
    """Fit the current property's images below its facts before starting another page."""
    gap = 10
    rows = []
    identity = item['fields']['cadastral']['value'] or item['name']
    labels = {'render':'Проектная визуализация', 'photo':'Фотография объекта', 'inspection':'Схема осмотра'}
    for img in item['photos']:
        iw, ih = img['pixel_size']
        if img.get('inspection_bounds'):
            left, top, right, bottom = img['inspection_bounds']
            iw, ih = right-left, bottom-top
        wide = iw >= 2*ih and img['kind'] != 'inspection'
        if img.get('scope') == 'building':
            caption = {'photo':'Общий вид здания', 'render':'Проектная визуализация здания',
                       'inspection':'Схема осмотра здания'}[img['kind']] + '\n' + img['caption']
        else:
            caption = f"{labels[img['kind']]} · {identity}\n{img['caption']}"
        if (wide or not rows or rows[-1][0] or len(rows[-1][1]) == 2
                or rows[-1][1][0][0]['kind'] != img['kind']):
            rows.append((wide, []))
        rows[-1][1].append((img, caption))

    blocks = []
    for _, row in rows:
        width = A if len(row) == 1 else (A-gap)/2
        extra = max(p.para(c,L,None,width,8.5,justify=False) for _,c in row)+11
        blocks.append((row, width, extra))
    first = True
    while blocks:
        p.sec('Фототаблица объекта' if first else 'Фототаблица · продолжение')
        p.ensure(108+blocks[0][2])
        space = LIMIT-p.t
        count = 0
        for _, _, extra in blocks:
            if space-extra < (count+1)*108:
                break
            space -= extra
            count += 1
        if not count:
            raise ReportError("Фотография с подписью не помещается на странице")
        height = min(188, space/count)
        for row, width, extra in blocks[:count]:
            drawn = 0
            for col, (img, caption) in enumerate(row):
                if first or img['kind'] == 'inspection':
                    p.photo_destinations['photos-'+item['id']] = len(p.pages)
                    first = False
                x = L+col*(width+gap)
                focus = img.get('album_focus')
                h = p.picture(img,x,p.t,width,height,contain=focus is None,
                              focus=.5 if focus is None else focus)
                p.para(caption,x,p.t+h+3,width,8.5,justify=False)
                drawn = max(drawn,h)
            p.t += drawn+extra
        blocks = blocks[count:]
        if blocks:
            p.continuation()


def property_details(p,item):
    v=item['valuation'];p.new('valuation-'+item['id'],'Основания оценки стоимости',item['name'],'Оценка недвижимости')
    p.field_pairs(v['fields'],('goal','method'))
    p.sec('Аналоги продажи');p.table_data(v,'analogs',[55,174,75,106,A-410])
    p.sec('Поправки по каждому аналогу');p.table_data(v,'adjustments',[55,136,75,90,A-356])
    p.sec('Расчёт цены единицы');p.table_data(v,'calculations',[58,125,75,95,A-353])
    p.sec('Медианы и итоговые сценарии')
    p.field_pairs(v['fields'],('original_median','adjusted_median','realistic','pessimistic','optimistic','liquidation','sale_period'))


def paired_blocks(p, first, second):
    """Trial-render both blocks with real fonts before committing any ink or links."""
    probe = Pages(p.data, p.logo)
    probe.contents = p.contents
    probe.chart_link = p.chart_link
    first(probe, joined=True)
    second(probe, joined=True)
    if not probe.pages and probe.t <= LIMIT:
        first(p, joined=True)
        second(p, joined=True)
    else:
        first(p)
        second(p)


def parties(p, joined=False, inline=False, *, compact=False):
    if not inline:
        p.new('parties','Участники сделки',category='Проверка лиц')
    rows=[];scores=[]
    for person in p.data['persons']:
        ident=value(person['identifier'])
        rows.append([person['name'],', '.join(person['roles'])+'\n'+ident,''])
        score = person['score']
        if inline:
            if score['value'] is not None:
                source = next(src for src in p.data['sources'] if src['id']==score['sources'][0])
                rows[-1][1] += '\n'+source['credit_report']['bureau']+' · '+score['as_of']
            else:
                for pid,day,_,_ in p.data.get('archive_tables',{}).get('credit',[]):
                    if pid == person['id']:
                        rows[-1][1] += '\nОКБ · '+day+' · Обязательства без числового рейтинга'
        scores.append({**score, 'maximum': person['score_max']} if score['value'] is not None else None)
        if score['value'] is None:
            rows[-1][-1] = '—'
            if 'working_copy' in p.data:
                archived = any(pid == person['id'] for pid, *_ in p.data.get('archive_tables', {}).get('credit', []))
                if archived:
                    scores[-1] = {**score, 'bureau_without_score': True}
                    rows[-1][-1] = ''
                else:
                    rows[-1][-1] = 'Не указан'
    p.tab(['Участник сделки','Роль и идентификация','Рейтинг БКИ'],rows,[141,290,A-431],
          scores=scores,pad=2 if compact else 3 if inline else 4.6,gap=5 if inline else 11,
          compact_scores=compact)
    tables = p.data.get('archive_tables', {})
    if tables.get('checks') and not joined and not inline:
        p.ensure(22)
        p.link('Проверка сторон','findings',L,p.t+9)
        p.t += 22
    if inline:
        return
    for pid,day,_,_ in tables.get('credit', []):
        p.ensure(21)
        p.link('Договоры по отчёту ОКБ от '+day,'history-'+pid+'-'+day,L,p.t+9)
        p.t += 21
        person = next(person for person in p.data['persons'] if person['id']==pid)
        if person['score']['value'] is None:
            p.body(person['name']+' · В отчёте ОКБ приведены обязательства без числового рейтинга.',9,6,GRAY)
    source_map = {source['id']: source for source in p.data['sources']}
    for person in p.data['persons']:
        score = person['score']
        if score['value'] is not None:
            bureau = source_map[score['sources'][0]]['credit_report']['bureau']
            p.body(person['name']+' · '+bureau+' · '+score['as_of'],9,5,GRAY)


def bank_chart(p, months, *, compact=False):
    # All aggregation is in kopecks, including the signed difference.
    count, incoming, outgoing = (sum(row[j] for _,row in months) for j in range(3))
    def rub(n):
        return number(Decimal(n)/100)+' ₽'
    p.metrics([(rub(incoming),'Поступления'),(rub(outgoing),'Списания'),
               (rub(incoming-outgoing),'Разница за период')])
    names = 'янв фев мар апр май июн июл авг сен окт ноя дек'.split()
    def label(day):
        return names[int(day[-2:])-1]+' '+day[2:4]
    def centered(s,x,y,color=GRAY,size=8,bold=False):
        w = p.stringWidth(s,'BodyBold' if bold else 'Body',size)
        p.lab(s,x-w/2,y,size,bold,color)
    scale = 100_000_000
    series = [(label(day), n, a/scale, b/scale, (a-b)/scale) for day,(n,a,b) in months]
    step = (A-40)/len(series)
    left = L+40
    blue, slate, negative = BLUE, '#556A82', '#B94831'
    p.sec('Поступления и списания','млн ₽')
    chart_height = 117 if compact else 143
    p.ensure(chart_height+95)
    top = p.t+12
    base = top+chart_height
    peak = max(max(row[2:4]) for row in series)
    unit = 10**math.floor(math.log10(peak or 1))
    ceiling = math.ceil(peak/unit)*unit or 1
    for j in range(5):
        y = base-chart_height*j/4
        p.rule(left,y,R)
        p.lab(number(ceiling*j/4, max(2, 2-int(math.floor(math.log10(ceiling))))).rstrip('0').rstrip(','),left-5,y+3,8,color=GRAY,right=True)
    for j,(day,n,a,b,delta) in enumerate(series):
        x = left+(j+.5)*step
        for offset,amount,color in [(-12,a,blue),(1,b,slate)]:
            h = chart_height*amount/ceiling
            p.rect(x+offset,base-h,11,h,color)
        centered(day,x,base+14,INK,8.2,True)
        centered(number(a,1),x,base+30,blue,8.5,True)
        centered(number(b,1),x,base+44,slate,8.5,True)
        centered(str(n),x,base+59)
    for name,color,y in [('Приход',blue,30),('Расход',slate,44),('Опер.',GRAY,59)]:
        p.lab(name,L,base+y,8.2,True,color)
    p.t = base+80
    p.sec('Разница за месяц','млн ₽')
    p.ensure(149 if compact else 172)
    zero = p.t+(61 if compact else 73)
    extent = max(abs(row[4]) for row in series) or 1
    p.rule(left,zero,R,GRAY,.8)
    p.lab('0',left-6,zero+3,8,color=GRAY,right=True)
    for j,(day,n,a,b,delta) in enumerate(series):
        x = left+(j+.5)*step
        h = (44 if compact else 55)*delta/extent
        color = blue if delta>=0 else negative
        p.rect(x-9,min(zero,zero-h),18,abs(h),color)
        caption = ('+' if delta>0 else '')+number(delta,1 if abs(delta)>=1 else 2)
        centered(caption,x,zero-h+(-5 if delta>=0 else 11),color,8.2,True)
        centered(day,x,zero+(69 if compact else 82),INK,8.2,True)
    p.t = zero+(88 if compact else 101)
    p.body('За период проведено '+number(count,0)+' операций. Обороты включают переводы между своими счетами и заёмные средства.',9.8,6,GRAY)


def combine_credit(p, borrower, headers, rows, widths):
    if (p.key != 'financial' or p.contents['finance'] != 'statements' or p.credit_targets
            or not any(role.strip().casefold().replace('ё','е') in {'заемщик','borrower'}
                       for role in borrower['roles'])):
        return False
    height = sum(max(p.para(cell,0,None,w-14,9,i==0,justify=False) for cell,w in zip(row,widths))+9.2
                 for i,row in enumerate([headers,*rows]))
    return p.t + height + 90 <= LIMIT


def document_tables(p):
    tables = p.data.get('archive_tables')
    if not tables:
        return
    names = {person['id']: person['name'] for person in p.data['persons']}
    for pid, day, entries, negative in tables['credit']:
        target = 'history-'+pid+'-'+day
        rows = [[ref.replace('_', '_\n', 1), due, *[number(n) for n in amounts]] for ref,due,*amounts in entries]
        rows.append(['Всего', '', *[number(sum(row[j] for row in entries)) for j in (2,3,4)]])
        headers = ['Договор','Окончание','Сумма','Задолженность','Просрочено']
        widths = [132,76,108,116,A-432]
        borrower = next(person for person in p.data['persons'] if person['id']==pid)
        if combine_credit(p, borrower, headers, rows, widths):
            p.credit_targets[target] = len(p.pages)
            p.t += 12
            p.sec('Кредитная история', 'ОКБ от '+datetime.fromisoformat(day).strftime('%d.%m.%Y')+' · ₽')
        else:
            p.new(target,'Кредитная история',names[pid]+' / ОКБ от '+day,'Обязательства')
            p.sec('Действовавшие на дату отчёта договоры','₽')
        p.tab(headers,rows,widths,nums=(2,3,4),size=9)
        p.body(f'Активных обязательств с негативной историей по сводке ОКБ: {negative}.',10)
    if tables['months']:
        p.new('bank-movements','Обороты по выпискам',category='Движение денег')
        bank_chart(p,tables['months'])


def check_result(topic, result):
    """Use a shared vocabulary only for explicit, unqualified negative findings."""
    key = topic.strip().casefold()
    phrase = result.strip().rstrip('.').casefold()
    choices = {
        'росфинмониторинг': ('Совпадений не найдено', {'совпадений нет'}),
        'федресурс': ('Действующих процедур банкротства не выявлено',
                      {'действующей процедуры банкротства нет','действующей процедуры банкротства не выявлено'}),
        'фссп': ('Исполнительных производств не найдено',
                 {'совпадений по исполнительным производствам нет','совпадений не найдено','не найдено'}),
        'суды общей юрисдикции': ('Дел не найдено', {'совпадений нет','совпадений не найдено','дела не найдены'}),
        'арбитражные суды': ('Дел не найдено', {'дела не найдены','совпадений не найдено'}),
    }
    if key in choices:
        display, variants = choices[key]
        if phrase == display.casefold() or phrase in variants:
            return display
    return result


def previous_checks(p, joined=False):
    history = p.data.get('archive_tables',{}).get('checks',[])
    if not history:
        return
    findings = p.data['working_copy'].get('findings',[])
    if not findings:
        raise ReportError('Подготовьте выводы по каждому участнику с результатами проверок')
    if joined:
        p.t += 5
        p.ensure(23)
        p.lab('Проверка сторон',L,p.t+14,14,True)
        p.t += 23
    else:
        p.new('findings','Проверка сторон',category='Проверка лиц')
    for person in p.data['persons']:
        rows = [[value(row['topic']),check_result(value(row['topic']),value(row['conclusion']))] for row in findings
                if row['person'] == person['id']]
        if rows:
            dates = [datetime.fromisoformat(day).strftime('%d.%m.%Y')
                     for pid,day,_ in history if pid == person['id']]
            p.sec(person['name'], 'Дата проверки '+dates[0] if len(dates)==1 else '')
            p.tab(['Что проверили','Результат'],rows,[154,A-154],size=9.7,pad=3.2,justify_second=False)


def checks(p):
    working = 'working_copy' in p.data
    if working and not p.contents['participants']:
        return
    from collection_scope import display_scope

    if not p.data['persons']:
        p.new('checks','Проверка участников сделки',category='Проверка лиц')
        p.body('—')
        return
    public = 'publication_version' in p.data and 'verified_checks' in p.data
    for person in p.data['persons']:
        if working and person['id'] not in p.contents['participants']:
            continue
        p.new('checks-'+person['id'],'Проверка участника',person['name']+' / '+', '.join(person['roles']),'Проверка лиц')
        route=ROUTES['legal' if person['kind']=='legal' else 'person'];rows=[]
        for i,(key,label) in enumerate(route,1):
            if key == 'extra_report':
                continue
            fields=person['checks'][key]
            result, scope = (fields[k] for k in ('result', 'scope'))
            if working and result['value'] is None:
                continue
            receipted = fields.get('match_count')
            displayed = value(result)
            if receipted is not None and 'verified_checks' in p.data:
                displayed += '\nПодтверждённых совпадений: ' + value(receipted)
            scope_text = display_scope(scope, person) if public else value(scope)
            rows.append([f'{i}. {label}', displayed, scope_text, result.get('as_of') or '—'])
        p.tab(['Шаг','Результат','Охват','Дата проверки'],rows,[126,186,124,A-436],size=10,pad=4.1)


def statement_page(p):
    accounts = p.data['working_copy']['accounts']
    years = [year for year, rows in accounts.items() if rows]
    p.new('financial', 'Бухгалтерская отчётность')
    p.sec('Годовые показатели', 'тыс. ₽')
    rows = []
    for key, label in STATEMENTS:
        if any(key in accounts[year] for year in years):
            cells = []
            for year in years:
                entry = accounts[year].get(key)
                if entry is None:
                    cells.append('Не выделено')
                else:
                    amount = Decimal(str(entry['value'])) / 1000
                    cells.append(number(amount, max(0, -amount.normalize().as_tuple().exponent)))
            rows.append([label, *cells])
    p.tab(['Показатель', *years], rows, [230] + [(A-230)/len(years)]*len(years),
          nums=tuple(range(1, len(years)+1)))
    if {'bank','account51'} <= p.data['working_copy']['balances'].keys():
        p.body('Выполнена сверка с предоставленными банковскими выписками.',10,8)


def financial(p):
    s=p.data['sections']['financial']
    if s.get('review') is not None:
        financial_review(p);return
    if s['kind']=='ip':
        if s['ip_input'] is None:ip_placeholder(p);return
        p.end();p.pages+=getattr(p,'native_ip_pages',None) or ip_pages(s['ip_input'],p.data);return
    p.new('financial','Финансовый отчёт')
    start_count=len(p.pages);f=s['fields']
    summary=value(f['summary'])
    if p.para(summary,L+12,None,A-24,10.3)>28:raise ReportError('Сократите финансовый вывод до двух строк')
    p.rect(L,p.t,A,38);p.rect(L,p.t,3,38,BLUE)
    p.para(summary,L+12,p.t+5,A-24,10.3);p.t+=47
    for x,k in [(L,'amount'),(L+175,'rate'),(L+350,'term')]:
        p.lab(LABELS[k],x,p.t+9,8.5,color=GRAY)
        txt=value(f[k])
        if p.para(txt,x,None,169,10.4,True,justify=False)>27:raise ReportError('Слишком длинное условие займа в финансовом листе')
        p.para(txt,x,p.t+14,169,10.4,True,justify=False)
    p.t+=43
    p.sec('Финансовое состояние','млн ₽')
    headers=['Результаты']+[value(x) for x in s['periods']]
    widths=[256,87,87,A-430]
    rows=[[label]+[value(v,money=True) for v in s['statements'][k]] for k,label in STATEMENTS[:3]]
    p.tab(headers,rows,widths,pad=2.3,nums=(1,2,3),highlight=3,gap=7)
    rows=[[label]+[value(v,money=True) for v in s['statements'][k]] for k,label in STATEMENTS[3:]]
    p.tab(['Активы и обязательства']+[value(x) for x in s['balance_dates']],rows,widths,pad=2.1,nums=(1,2,3),highlight=3)
    # Same two-column chart/debt composition as accepted page 6.
    p.ensure(111);top=p.t;split=L+272
    p.lab('Поступления и погашения',L,top+11,12,True);p.lab('Кредитная нагрузка',split,top+11,12,True)
    for x,width,caption in [(L,260,value(f['chart_period'])),(split,A-272,value(f['debt_date']))]:
        if p.para(caption,x,None,width,8.7,justify=False)>23:raise ReportError('Слишком длинный период финансового блока')
        p.para(caption,x,top+17,width,8.7,color=GRAY,justify=False)
    valid=all(s['cashflow'][k]['status'] in {'confirmed','calculated'} and isinstance(s['cashflow'][k]['value'],(int,float)) for k,_ in CASHFLOW)
    cash_values=[s['cashflow'][k]['value'] for k,_ in CASHFLOW] if valid else [0]
    cash_min=min(0,min(cash_values));cash_max=max(0,max(cash_values));cash_span=max(1,cash_max-cash_min)
    cash_x=lambda v:L+130+72*(v-cash_min)/cash_span
    for i,(k,label) in enumerate(CASHFLOW):
        yy=top+51+i*14.7;p.lab(label,L,yy,8.4)
        fact=s['cashflow'][k]
        if valid:
            p.rect(L+130,yy-8,72,8,PALE)
            a,b=cash_x(0),cash_x(fact['value'])
            p.rect(min(a,b),yy-8,abs(b-a),8,BLUE)
            if cash_min<0:
                p.c.setStrokeColor(p.HexColor(GRAY));p.c.setLineWidth(.5)
                p.c.line(cash_x(0),H-yy+10,cash_x(0),H-yy-2)
        p.lab(value(fact,money=True),L+258,yy,8.6,True,right=True)
    for i,(k,label) in enumerate(CURRENT_DEBT):
        yy=top+51+i*14.7
        p.lab(label,split,yy,8.4);p.lab(value(s['current_debt'][k],money=True),R,yy,8.6,True,right=True)
        p.rule(split,yy+4,R)
    p.t=top+111
    p.sec('Влияние нового займа')
    period=value(f['ratio_period'])
    rows=[[label+'\n'+(period if k=='interest_coverage' else value(f['debt_date']).split('·',1)[0].strip()),value(s['ratios'][k]['before']),value(s['ratios'][k]['after'])] for k,label in RATIOS]
    p.tab(['Соотношение','До займа','После займа'],rows,[302,102,A-404],pad=3.4,nums=(1,2),gap=7)
    if len(p.pages)!=start_count:raise ReportError('Финансовая форма должна помещаться на одном листе. Сократите тексты полей.')


def financial_value(f, *, money=False, millions=False):
    v = f['value']
    if v is None:
        return '—'
    if not isinstance(v, (int, float)):
        return str(v)
    if millions:
        amount = Decimal(str(v)) / Decimal(1_000_000)
        if 0 < abs(amount) < Decimal('0.005'):
            return '<0,01' if amount > 0 else '>−0,01'
        return number(amount, 2).removesuffix(',00')
    if money:
        return number(v/1000000,2)+' млн ₽' if abs(v)>=100000 else number(v,2)+' ₽'
    return number(v,2)+(' '+f['unit'] if f.get('unit') else '')


def annual_table(section, header, period_facts, statements, *, gap, p):
    rows = [[label] + [financial_value(entry, millions=True) for entry in section['statements'][key]]
            for key, label in statements]
    p.tab([header] + [value(period) for period in period_facts], rows, [218,108,108,A-434],
          size=8.2, pad=1.5, gap=gap, nums=(1, 2, 3))


def financial_review(p):
    """One v0.8 page, shared by financial-only and full outputs."""
    s=p.data['sections']['financial'];r=s['review'];f=s['fields']
    p.new('financial','Финансовый отчёт')
    count=len(p.pages)
    if p.t>160:raise ReportError('Сократите заголовок финансовой страницы')
    horizon=r['horizon']['start']+' — '+(datetime.fromisoformat(r['horizon']['end_exclusive']).date()-timedelta(days=1)).isoformat()
    p.rect(L,p.t,A,31);p.rect(L,p.t,3,31,BLUE)
    p.lab('Покрытие прежних обязательств',L+10,p.t+12,10,True)
    p.lab('Прежние обязательства / '+horizon,L+10,p.t+25,8.3,color=GRAY);p.t+=39
    terms_height = 0
    source_map = {source['id']: source for source in p.data['sources']}
    term_keys = ['amount', 'rate', 'term']
    if f.get('commission', {}).get('value') is not None:
        term_keys.append('commission')
    for i, key in enumerate(term_keys):
        x = L + i*A/len(term_keys)
        width = A/len(term_keys) - 8
        label = {'amount': LABELS['amount'], 'rate': 'Годовая ставка', 'term': 'Срок', 'commission': 'Комиссия'}[key]
        p.lab(label, x, p.t+9, 8, color=GRAY)
        entry = f[key]
        if key == 'rate' and not entry.get('unit'):
            entry = {**entry, 'unit': '% годовых'}
        text = loan_amount(entry, 2) if key == 'amount' else financial_value(entry)
        height = p.para(text, x, None, width, 9.7, True, justify=False)
        if height > 25:
            raise ReportError('Слишком длинные условия финансовой формы')
        p.para(text, x, p.t+13, width, 9.7, True, justify=False)
        if entry['value'] is not None and ('credit_limitations' in r or entry['status'] in {'unverified', 'conflicting'}):
            status = {'confirmed': 'Подтверждено', 'unverified': 'Требует подтверждения',
                      'conflicting': 'Есть расхождения', 'calculated': 'Расчёт'}[entry['status']]
            caption = [status, *(source_map[ref]['title'] for ref in entry['sources'])]
            if entry.get('as_of'):
                caption.append(entry['as_of'])
            height += p.para(' · '.join(caption), x, p.t+13+height, width, 7.8, color=GRAY, justify=False)
        elif entry.get('as_of'):
            height += p.para(entry['as_of'], x, p.t+13+height, width, 7.8, color=GRAY, justify=False)
        terms_height = max(terms_height, height)
    p.t += max(39, 17 + terms_height)
    if 'credit_limitations' in r:
        notice = 'Информационный финансовый лист. ' + ' '.join(r['credit_limitations'])
        p.body(notice.rstrip(), 8.4, 5, GRAY)
    if r['accounting_mode']=='corporate':
        p.sec('Краткая финансовая история','млн ₽')
        annual_table(s,'Результаты',s['periods'],STATEMENTS[:3],gap=3,p=p)
        annual_table(s,'Активы и обязательства',s['balance_dates'],STATEMENTS[3:],gap=7,p=p)
        if s.get('verified_calculations'):
            ratio = s['ratios']['debt_equity']['before']
            parts = ('Процентный долг / капитал до займа', ratio['as_of'], financial_value(ratio))
            p.body(' · '.join(filter(None, parts)), 8.4, 4, GRAY)
    else:
        p.sec('Денежные потоки ИП','млн ₽, если не указано иное')
        labels=[('business_flow','Поток бизнеса до выплат кредиторам'),('creditor_payments','Выплаты по накопленным обязательствам'),
                ('external_receipts','Внешние поступления'),('borrowed_receipts','Кредиты и займы, включая займы собственника'),
                ('owner_contributions','Взносы собственника'),('historical_coverage','Историческое покрытие, раз'),('borrowed_share','Заимствования во внешних поступлениях, %')]
        rows=[]
        for key,label in labels:
            cells = [label]
            for window in ('12m', '6m'):
                history = r['history'][window]
                known = history.get('known_subtotals', {}).get(key)
                if known is not None:
                    cells.append(financial_value(known, millions=True) + '*')
                else:
                    cells.append(financial_value(history['fields'][key],
                                                 millions=key not in {'historical_coverage', 'borrowed_share'}))
            rows.append(cells)
        p.tab(['Показатель','Последние 12 месяцев','Последние 6 месяцев'],rows,[269,127,A-396],size=8.8,pad=2.3,gap=6,nums=(1,2))
        periods=[r['history'][w]['period']['start']+' — '+r['history'][w]['period']['end'] for w in ('12m','6m')]
        p.body('Периоды: '+periods[0]+' / '+periods[1],8.2,5,GRAY)
        if any(w.get('known_subtotals') for w in r['history'].values()):
            p.body('* По сверенным операциям при неполном охвате периода.', 8.2, 4, GRAY)
    p.sec('Прежние обязательства на шесть месяцев')
    p.ensure(118);top=p.t;gap=10;width=(A-gap)/2
    cards=[('coverage_ratio','Покрытие обязательств',False),('payments','Платежи за полгода',True),
           ('max_dated_deficit','Максимальный дефицит',True),('relative_deficit','Дефицит / рассматриваемый заём',False)]
    for i,(key,label,cash) in enumerate(cards):
        x=L+(i%2)*(width+gap);y=top+(i//2)*57
        metric = r['metrics'][key]
        basis = r.get('payment_basis', {})
        show_coverage_scenario = (key == 'coverage_ratio' and
                                  basis.get('scenario_coverage', {}).get('value') is not None)
        if show_coverage_scenario:
            metric = basis['scenario_coverage']
        if metric.get('scenario_only'):
            label += ', сценарий'
        p.rect(x,y,width,51);p.lab(label,x+9,y+12,8.6,color=GRAY)
        text=financial_value(metric,money=cash)
        size=16
        while p.stringWidth(text,'BodyBold',size)>width-18 and size>10:size-=.5
        if p.stringWidth(text,'BodyBold',size)>width-18:raise ReportError('Число финансовой формы не помещается')
        payments = r.get('payment_basis') if key == 'payments' else None
        if payments is None:
            p.lab(text,x+9,y+32,size,True)
            if show_coverage_scenario:
                p.lab('Полное покрытие неизвестно', x+9, y+45, 7.5)
        else:
            p.lab('Полный объём неизвестен', x+9, y+23, 8.6, True)
            if payments['documented']['value'] is not None:
                contract_count = payments['contract_count']
                known = loan_amount(payments['documented'], 2)
                p.lab(f'Подтверждённые платежи: {known} · договоров: {contract_count}', x+9, y+35, 7.5)
            if payments.get('scenario', {}).get('value') is not None:
                scenario = loan_amount(payments['scenario'], 2)
                p.lab('Сценарные платежи: '+scenario, x+9, y+46, 7.5)
    p.t=top+116
    maximum=r['metrics']['max_dated_deficit']['value']
    at='Не возникает' if maximum==0 else r['maximum_date'] or '—'
    if r['maximum_month_index'] is not None:
        at += ' · месяц '+str(r['maximum_month_index'])+' из 6'
    p.body('Дата максимального разрыва: '+at,8.4,5,GRAY)
    p.body('Доступно для прежних обязательств на начало: '+financial_value(r['metrics']['opening_money'],money=True)+'.',8.4,3,GRAY)
    base = r['history']['6m']['period']
    p.body('База покрытия по выпискам '+base['start']+' — '+base['end']+
           '. Продолжение потока на горизонте покрытия: '+financial_value(r['metrics']['forecast_flow'],money=True)+'.',8.4,5,GRAY)
    if 'borrower_budget' in r:
        budget = r['borrower_budget']
        period = budget['period']
        p.body('Отдельный прогноз заёмщика '+period['start']+' — '+period['end']+
               ': '+financial_value(budget['flow'],money=True)+'.',8.4,5,GRAY)
    if 'debt_balance' in r:
        balance = r['debt_balance']
        label = 'Остаток по последним записям'
        entry = balance['total']
        if entry['value'] is None and balance['known_subtotal']['value'] is not None:
            label = 'Остаток по последним записям, известная часть'
            entry = balance['known_subtotal']
        p.body(label+' '+financial_value(entry,money=True)+'.',8.4,3,GRAY)
    if 'loan_schedule' in r:
        schedule = r['loan_schedule']
        label = 'Новый заём по графику' if not schedule['scenario_assumptions'] else 'Отдельный сценарий нового займа'
        p.body(label+'. Погашение основного долга до '+schedule['last_principal_date']+
               '. За первые 12 мес. проценты '+financial_value(schedule['interest_accrued'],money=True)+
               ', комиссии '+financial_value(schedule['fees'],money=True)+'.',8.4,3,GRAY)
    if 'ip_load' in r:
        load = r['ip_load']
        period = load['period']
        label = 'Нагрузка ИП, сценарий'
        if load['status'] == 'partial':
            label += ', известная часть'
        p.body(label+' '+period['start_month']+' — '+period['end_month']+' '+
               financial_value(load['payments'],money=True)+'.',8.4,3,GRAY)
    header_rating=p.financial_rating()
    scored = [person for person in p.data['persons'] if person['score']['value'] is not None and person is not header_rating]
    if len(scored)>5:raise ReportError('Более пяти рейтингов не помещаются на финансовом A4; сохраните их в разделе участников')
    if scored:
        p.ensure(45)
        width=A/len(scored);top=p.t
        for i,person in enumerate(scored):
            x=L+i*width
            score={**person['score'],'maximum':person['score_max']}
            p.score(score,x+21,top+19,financial=True)
            source = source_map[score['sources'][0]]
            bureau = source['credit_report']['bureau']
            caption = person['name']+' / '+bureau+'\n'+score['as_of']
            if p.para(caption,x+43,None,width-47,7.8,justify=False)>42:raise ReportError('Слишком длинная подпись рейтинга бюро')
            p.para(caption,x+43,top+2,width-47,7.8,color=GRAY,justify=False,url=source.get('url'))
        p.t+=45
    if f['summary']['value'] is not None:
        p.body(value(f['summary']),9.2,5)
    if len(p.pages)!=count or p.t>LIMIT:raise ReportError('Финансовая форма должна помещаться на одном A4; сократите подписи и комментарии')


def ip_placeholder(p):
    """The IP form stays complete when its documentary input has not arrived."""
    p.new('financial','Анализ финансового состояния')
    start_count=len(p.pages)
    f=p.data['sections']['financial']['fields']
    p.tab(['Сумма займа','Ставка','Срок и погашение'],[[value(f[k]) for k in ('amount','rate','term')]],
          [175,175,A-350],size=9,pad=3,gap=6)
    p.metrics([('—','Денежная выручка'),('—','Долг по кредитному отчёту'),('—','Просроченный долг')])
    p.sec('Денежные потоки')
    p.tab(['Поступления','Сумма','Списания','Сумма'],[
        ['Выручка','—','Выплаты по кредитам и займам','—'],
        ['Полученные кредиты и займы','—','Заработная плата','—'],
        ['Собственные средства и переводы','—','Поставщики','—'],
        ['Прочие поступления','—','Налоги','—'],
        ['Итого поступлений','—','Переводы на свои счета','—'],
        ['','', 'Прочие списания','—'],
        ['','', 'Итого списаний','—'],
    ],[169,90,174,A-433],size=8.7,pad=2.3,gap=6)
    p.sec('Выплаты кредиторам и история ВБетон')
    p.tab(['Банковские кредиторы','Небанковские кредиторы','История ВБетон'],
          [['—','—','—']],[175,175,A-350],size=9,pad=3,gap=6)
    p.sec('Нагрузка на срок нового займа')
    p.metrics([('—','Регулярные платежи'),('—','Всего за период')])
    p.sec('Календарный план погашения')
    p.body('—')
    if len(p.pages)!=start_count:raise ReportError('Форма ИП должна помещаться на одном листе. Сократите входные подписи.')


def ip_pages(ip_input,report):
    """Use the preserved IP methodology in an isolated process, then apply v0.8 panel fills."""
    from pypdf import PdfReader,PdfWriter
    from pypdf.generic import FloatObject
    script=SKILL/'modules/financial/scripts/render_ip_dashboard.py'
    if not script.is_file():raise ReportError('Не установлен генератор финансовой формы ИП')
    if ip_input.get('assessment_date')!=report['as_of']:raise ReportError('Дата формы ИП должна совпадать с датой отчёта')
    if ip_input.get('borrower_name')!=report['subject']:raise ReportError('Заёмщик формы ИП должен совпадать с subject')
    if ip_input.get('fictional',False)!=report['demo']:raise ReportError('Условность формы ИП должна совпадать с demo отчёта')
    # Reject recommendations anywhere in native input as well.
    from report_schema import text
    def inspect(x):
        if isinstance(x,str):text(x,'ip_input',empty=True)
        elif isinstance(x,dict):
            for v in x.values():inspect(v)
        elif isinstance(x,list):
            for v in x:inspect(v)
    inspect(ip_input)
    with tempfile.TemporaryDirectory(prefix='borrower-ip-') as folder:
        folder=Path(folder);src=folder/'input.json';dst=folder/'report.pdf';audit=folder/'audit.json'
        src.write_text(json.dumps(ip_input,ensure_ascii=False,allow_nan=False))
        result=subprocess.run([sys.executable,str(script),str(src),str(dst),'--audit-json',str(audit)],cwd=folder,text=True,capture_output=True,
                              env={**os.environ,'PYTHONPATH':''},timeout=90)
        if result.returncode or not dst.is_file():raise ReportError('Форма ИП: '+(result.stderr or result.stdout)[-1800:])
        def absent(x):
            if isinstance(x,dict):return x.get('status') in {'missing','unverified','conflicting'} or any(absent(v) for v in x.values())
            if isinstance(x,list):return any(absent(v) for v in x)
            return False
        if audit.is_file() and absent(json.loads(audit.read_text())):report['data_status']='insufficient'
        reader=PdfReader(dst)
        if len(reader.pages)!=1:raise ReportError('Форма ИП должна занимать один лист')
        writer=PdfWriter();writer.add_page(reader.pages[0])
        page=writer.pages[0];content=page.get_contents()
        for args,op in content.operations:
            if op==b'rg' and len(args)==3 and all(abs(float(a)-b)<.00001 for a,b in zip(args,(.913725,.960784,1))):
                args[:]=[FloatObject(243/255)]*3
        page.replace_contents(content)
        buf=io.BytesIO();writer.write(buf)
        return [{'data':buf.getvalue(),'key':'financial','title':'Анализ финансового состояния ИП','native_ip':True}]


def conclusion(p, joined=False):
    s=p.data['sections']['conclusion'];f=s['fields']
    p.new('conclusion','Заключение и обязательства',category='Результаты анализа')
    if ('working_copy' in p.data and p.contents['finance'] != 'statements'
            and {'bank','account51'} <= p.data['working_copy']['balances'].keys()):
        p.body('Выполнена сверка с предоставленными банковскими выписками.',10,8)
    p.sec('Источник и условия возврата')
    p.body(value(f['summary']),11,9)
    if 'project_return' not in p.data and ('working_copy' not in p.data or any(
            f[key]['value'] is not None for key in ('sale_on_time_balance', 'late_sale_balance'))):
        p.metrics([(scenario_value(f['sale_on_time_balance']),'Остаток при продаже в срок','На дату погашения, после выплат'),
                   (scenario_value(f['late_sale_balance']),'Остаток при задержке продажи','На дату погашения, без продажи')],detail=True)
    if p.chart_link is not None:
        label, target = p.chart_link
        p.ensure(24);p.link(label,target,L,p.t+9);p.t+=24
    if 'project_return' in p.data:
        p.ensure(24);p.link('Условия и арифметика проектного возврата','project-return',L,p.t+9);p.t+=24
    project_source = p.data['sections']['project']['fields']['repayment_source']
    keys = [key for key in ('repayment_source','risks') if f[key]['value'] is not None]
    if 'repayment_source' in keys and f['repayment_source']['value'] == project_source['value']:
        keys.remove('repayment_source')
    if keys:
        p.sec('Что влияет на возврат')
        p.field_pairs(f,keys)
    if s['obligations'] or 'working_copy' not in p.data:
        p.sec('Действующие обязательства')
        p.table_data(s,'obligations',[126,101,68,A-295])
    if show_turnover(p) and not joined:
        p.ensure(24);p.link('Обороты и контракты','turnover',L,p.t+9);p.t+=24


def monthly_activity(rows):
    # The runner always emits calendar slots. A documented zero still counts.
    return any(row[key]['value'] is not None
               for row in rows for key in ('receipts', 'principal_paid', 'interest_paid'))


def show_turnover(p):
    section = p.data['sections']['turnover']
    return ('working_copy' not in p.data or set(p.data['working_copy']['register']) - {'area','price'} or monthly_activity(section['monthly']) or section['contracts']
            or section['fields']['summary']['value'] is not None)


def receipts_chart(p,s):
    rows=s['monthly']
    valid=bool(rows) and all(r['receipts']['status'] in {'confirmed','calculated'} and isinstance(r['receipts']['value'],(int,float)) for r in rows)
    if not valid:
        return
    p.sec('Поступления от покупателей по месяцам')
    mean = s['receipts_average']['value']
    if not p.data.get('financial_receipt') and s['monthly_complete'] and mean is None:
        # Archived report inputs did not store their historical average.
        mean = sum(r['receipts']['value'] for r in rows) / len(rows)
    for start in range(0,len(rows),12):
        if start:
            if p.key == 'project':p.continuation()
            else:p.new('turnover','Движение денег · продолжение',category='Обороты и расчёты')
        block=rows[start:start+12];p.ensure(169);top=p.t+10;bottom=top+112;left=L+32;right=R-4
        vals=[r['receipts']['value'] for r in block]
        lo=min(0,min(vals));hi=max(0,max(vals),mean or 0);spread=max(1,hi-lo);hi+=spread*.18
        yy=lambda v:bottom-(v-lo)/(hi-lo)*(bottom-top)
        p.lab('млн ₽',L,top-6,8,color=GRAY)
        if mean is not None:
            p.lab('Среднее '+number(mean/1000000,2)+' млн ₽',R,top-6,8.6,True,right=True)
        for i in range(5):
            tick=lo+(hi-lo)*i/4;y=yy(tick);p.rule(left,y,right,PALE,.55)
            p.lab(number(tick/1000000,1),left-5,y+3,8,color=GRAY,right=True)
        step=(right-left)/len(block);bar=min(20,step*.65)
        for i,row in enumerate(block):
            x=left+(i+.5)*step-bar/2;v=row['receipts']['value'];y=yy(v);zero=yy(0)
            p.rect(x,min(y,zero),bar,max(.2,abs(zero-y)),BLUE)
            label=number(v/1000000,1);label_y=y-4 if v>=0 else y+11
            if mean is not None and abs(label_y-yy(mean))<9:label_y=yy(mean)-8
            p.lab(label,x,label_y,7.6,True)
            month=value(row['month'])
            if re.fullmatch(r'\d{4}-\d{2}',month):month=month[5:]+'.'+month[2:4]
            if p.stringWidth(month,'Body',7.6)>step-2:raise ReportError('Слишком длинная подпись месяца')
            p.lab(month,x-1,bottom+13,7.6,color=GRAY)
        if mean is not None:
            y=yy(mean);p.c.setDash(5,3);p.rule(left,y,right,'#FFFFFF',2.8);p.rule(left,y,right,INK,1.1);p.c.setDash()
        p.t=bottom+27


def investor_turnover(data):
    section = data['sections']['turnover']
    register = data.get('working_copy', {}).get('register', {})
    return (monthly_activity(section['monthly']) or section['contracts'] or
            section['fields']['summary']['value'] is not None or
            set(register).intersection({'basis','first','second','third'}) or
            ('amount' in register and 'amount' in data['working_copy']['request']))


def turnover(p, joined=False, *, investor=False):
    s=p.data['sections']['turnover']
    if investor and not investor_turnover(p.data):
        return
    if joined:
        p.t += 6
        p.ensure(23)
        p.lab('Движение денег и контракты',L,p.t+14,14,True)
        p.t += 23
    else:
        p.new('turnover','Движение денег и контракты',category='Обороты и расчёты')
    show_months = monthly_activity(s['monthly'])
    if show_months:
        if not investor or s['fields']['period']['value'] is not None:
            p.body(value(s['fields']['period']),10,8,GRAY)
        receipts_chart(p,s)
    if (not investor and 'working_copy' not in p.data) or s['fields']['summary']['value'] is not None:
        p.body(value(s['fields']['summary']),10.2,12)
    if s['contracts'] or (not investor and 'working_copy' not in p.data):
        p.sec('Контракты и расчёты с заказчиками')
    if 'working_copy' in p.data and s['contracts'] and all(
            row[k]['value'] is None for row in s['contracts'] for k in ('received','balance')):
        rows = [[value(row[k]) for k in ('counterparty','amount','due')] for row in s['contracts']]
        amounts = [row['amount'] for row in s['contracts']]
        if all(item['status'] == 'confirmed' and item.get('unit') == '₽' and isinstance(item['value'], (int, float)) for item in amounts):
            total = sum(Decimal(str(item['value'])) for item in amounts)
            rows.append(['Всего по договорам', number(total, 2) + ' ₽', ''])
        p.tab(['Договор' if 'escrow' in p.data else 'Заказчик','Цена договора','Срок'], rows, [228,150,A-378], nums=(1,), pad=3 if joined else 4.6)
    elif s['contracts'] or (not investor and 'working_copy' not in p.data):
        p.table_data(s,'contracts',[177,65,70,91,A-403])
    if 'working_copy' in p.data:
        details = p.data['working_copy']
        register = details['register']
        rows = [[label, value(register[key])] for key,label in (
            ('basis','База для расчёта до комиссии'),('first','Первый транш с комиссией'),
            ('second','Второй транш с комиссией'),('third','Третий транш с комиссией'))
            if key in register]
        if 'amount' in register and 'amount' in details['request']:
            delta = Decimal(str(register['amount']['value'])) - Decimal(str(details['request']['amount']['value']))
            rows.append(['Разница между расчётом и анкетой', number(delta)+' ₽'])
        if all(k in register for k in ('first','second','third','amount')):
            total = sum(Decimal(str(register[key]['value'])) for key in ('first','second','third'))
            rows.append(['Итого по траншам', number(total)+' ₽'])
            rows.append(['Разница между суммой траншей и расчётом заёмщика',number(total-Decimal(str(register['amount']['value'])))+' ₽'])
        if rows:
            p.sec('Расчёт финансирования')
            p.tab(['Показатель','Значение'],rows,[324,A-324],nums=(1,),size=9.6,pad=3 if joined else 4.6)
    if show_months:
        p.sec('Помесячные суммы и погашения')
        p.table_data(s,'monthly',[100,141,141,A-382])


def requested_qualifications(p):
    if not p.data['requested_qualifications']:
        return
    p.new('qualifications','Оговорки')
    for paragraph in p.data['requested_qualifications']:
        p.body(paragraph)


def draw_standard(data, p):
    # Validate native IP facts and determine incompleteness before drawing the cover.
    f=data['sections']['financial'];mode=data['mode']
    inspection_links = prepare_picture_layout(data) if mode in {'full','property'} else {}
    native_ip=ip_pages(f['ip_input'],data) if mode in {'financial','full'} and f['kind']=='ip' and f['ip_input'] is not None and f.get('review') is None else None
    p.native_ip_pages = native_ip
    working = 'working_copy' in data
    p.parties_shown = False
    props=data['properties']
    # A missing subject is represented by a complete placeholder, never a silently omitted module.
    if mode in {'property','full'} and not props and not working:
        placeholder=normalize({**{k:data[k] for k in ('schema_version','mode','report_id','title','subject','as_of','sources')},
                               'properties':[{'id':'missing-object','name':'Объект'}]})
        props=placeholder['properties']
    if mode=='full':
        cover(p)
        project(p)
    p.photo_destinations = {}
    if mode in {'property','full'}:
        from collateral_chart import dated_series, package_rows

        from collateral_chart import coverage_inputs
        p.coverage, _ = coverage_inputs(data)
        package_mode = mode == 'full' and 'project_return' in data
        package = dated_series(package_rows(data, props, project_result(data)['principal_schedule'])) if package_mode else None
        combined = (working and len(props) > 1 and not package_mode and not inspection_links
                    and not any(item["photos"] for item in props) and compact_register(p, props))
        if not combined:
            for index, item in enumerate(props):
                collateral(p,item,inspection_links.get(item['id'], ()),
                           package=package if index == 0 else None, package_mode=package_mode)
                if p.coverage and index == len(props)-1:
                    draw_coverage(p,p.coverage)
        if combined and p.coverage:
            draw_coverage(p,p.coverage)
    paired_findings = p.parties_shown
    if paired_findings:
        previous_checks(p)
    if mode=='borrower' or mode=='full' and not p.parties_shown and (
            len(data['persons']) > 1 or any(person['score']['value'] is not None for person in data['persons'])):
        paired_findings = working and bool(data.get('archive_tables', {}).get('checks'))
        if paired_findings:
            paired_blocks(p, parties, previous_checks)
        else:
            parties(p)
    if working and p.contents['finance'] == 'statements':
        statement_page(p)
    elif mode == 'financial' or mode == 'full' and (not working or p.contents['finance'] != 'missing'):
        financial(p)
    if mode=='full':
        document_tables(p)
        if working and show_turnover(p):
            paired_blocks(p, conclusion, turnover)
        else:
            conclusion(p)
            if show_turnover(p):
                turnover(p)
    if mode in {'property','full'}:
        for item in props:
            if not working or item['id'] in p.contents['appraisals']:
                property_details(p,item)
    if mode in {'borrower','full'}:
        checks(p)
        if not paired_findings:
            previous_checks(p)
    if mode=='full' and 'project_return' in data:project_return_details(p)
    requested_qualifications(p)
    return p.photo_destinations


def build(data,base_dir):
    from pypdf import PdfReader,PdfWriter
    from pypdf.annotations import Link
    from pypdf.generic import ArrayObject,NumberObject

    validate_images(data,base_dir)
    if data.get('composition') == 'investor':
        from investor_pdf import build as build_investor
        return build_investor(data, base_dir)
    p = Pages(data, load_assets())
    p.contents = report_contents(data)
    p.chart_pending = not p.contents.get('collateral_chart', {}).get('ready', True) and not data['demo']
    p.credit_targets = {}
    layout = data.get('working_copy', {}).get('escrow_layout')
    working = 'working_copy' in data
    photo_destinations = {}
    if layout:
        from render_escrow import draw_escrow
        draw_escrow(p, layout)
        requested_qualifications(p)
    else:
        photo_destinations = draw_standard(data, p)
    p.end();writer=PdfWriter();mapping={}
    for i,page in enumerate(p.pages):
        reader=PdfReader(io.BytesIO(page['data']));writer.add_page(reader.pages[0]);mapping.setdefault(page['key'],i)
        writer.add_outline_item(page['title'],i)
    mapping.update(p.chart_destinations)
    mapping.update(p.credit_targets)
    mapping.update(photo_destinations)
    # Common footer and linked page numbers use the finished pagination.
    for i,page in enumerate(writer.pages):
        buf=io.BytesIO();c=p.Canvas(buf,pagesize=(W,H),invariant=1)
        p.c=c
        if p.pages[i].get('native_ip'):
            # The native layouts reserve the header strip for shared numbering.
            p.lab(f'{i+1} / {len(p.pages)}',R,47,7.5,True,right=True)
            c.save();buf.seek(0);page.merge_page(PdfReader(buf).pages[0]);continue
        for target,x,top in p.numbered_links.get(i, []):
            suffix = ' · стр. '+str(mapping[target]+1)
            width = p.stringWidth(suffix,'Body',9.7)
            if width > PAGE_LINK_RESERVE:
                raise ReportError('Номер страницы не помещается в ссылку')
            p.lab(suffix,x,top,9.7,color=BLUE)
            p.rule(x,top+2,x+width,BLUE,.35)
        p.rule(L,797,R)
        if layout:
            published = datetime.fromisoformat(layout['report_date']).strftime('%d.%m.%Y')
            cutoff = datetime.fromisoformat(data['as_of']).strftime('%d.%m.%Y')
            footer = layout['report_name']+' / '+published+' / Срез '+cutoff
        else:
            footer = data['as_of']+' / '+data['report_id']
        if p.stringWidth(footer,'Body',8)>A-45:raise ReportError('Идентификатор отчёта слишком длинный для колонтитула')
        note = (layout or {}).get('pages', {}).get(p.pages[i]['key'], {}).get('footer')
        if note:
            if p.stringWidth(note, 'Body', 8) > A-45:
                raise ReportError('Слишком длинная ссылка на документы внизу страницы')
            p.lab(note,L,811,8,color=GRAY)
        p.lab(footer,L,824 if note else 811,8,color=GRAY)
        p.lab(f'{i+1} / {len(p.pages)}',R,811,8,True,right=True)
        if not working:
            p.lab('Оформление по принятому макету 0.8 / '+VERSION,L,823,7.8,color=GRAY)
        c.save();buf.seek(0);page.merge_page(PdfReader(buf).pages[0])
    for origin,rect,target in p.links:
        if target in mapping:
            ann=writer.add_annotation(origin,Link(rect=rect,target_page_index=mapping[target],border=ArrayObject([NumberObject(0)]*3)))
            ann['/Dest'][0]=writer.pages[mapping[target]].indirect_reference
    writer.add_metadata({'/Title':data['title'],'/Author':'ВБетон','/Subject':VERSION+' / '+data['mode'],
                         '/Keywords':'Информационный отчёт; '+data['as_of']})
    out=io.BytesIO();writer.write(out)
    return out.getvalue()


def render(raw,destination,*,base_dir=None,legacy_financial=False,_financial_staging=False,_conclusion_draft=False,preflight=False,no_placeholders=False,final=False,full_route=None,layout08=False,investor_fields=None,legacy_investor_replay=False):
    """Validate JSON text or decoded input and atomically replace the inspected PDF."""
    from pypdf import PdfReader
    destination=Path(destination);base_dir=Path(base_dir or '.').resolve()
    if destination.suffix.lower()!='.pdf':raise ReportError('Выход должен иметь расширение .pdf')
    from full_standard import readiness, route
    from report_acceptance import verify_saved
    from report_publication import output_lock, prepare, publication_file, require_current, write_stamp
    from verified_appraisal import prepare as prepare_appraisal
    from verified_sections import verify_checks
    input_text = raw if isinstance(raw, str) else None
    if input_text is not None:
        raw = parse_json(input_text)
    try:
        agreement = verify_saved(raw, base_dir, input_text=input_text)
        selected = route(raw, full_route or ('standard' if layout08 else None))
        if layout08 and selected != 'investor':
            raise ReportError('Форма 0.8 требует полный отчёт investor')
        data = normalize(raw, default_investor=selected == 'investor')
        appraisal_data = prepare_appraisal(data, base_dir, destination.resolve(), parse_json)
        if appraisal_data is not data:
            data = normalize(appraisal_data)
        verify_checks(data, base_dir, destination.resolve(), parse_json)
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, subprocess.TimeoutExpired) as error:
        raise ReportError(str(error)) from error
    if data['mode'] in {'financial', 'full'}:
        from financial_receipt import PATH as receipt_path, verify as verify_financial, needs_replay

        marker = data.get('financial_receipt')
        if marker:
            try:
                verify_financial(base_dir, marker, data, parse_json, staging=_financial_staging,
                                 conclusion_draft=_conclusion_draft)
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise ReportError(str(error)) from error
        elif (base_dir / receipt_path).exists():
            raise ReportError('Из сохранённого отчёта удалена ссылка на финансовый расчёт')
        elif needs_replay(data) and not (legacy_financial or data.get('financial_compatibility') == 'archived' and data['demo']):
            raise ReportError('Финансовые расчёты требуют сохранённого снимка. Для архивного отчёта используйте --archive с сохранённым манифестом')
    if data['sections']['financial'].get('verified_calculations'):
        from verified_calculation import RULE, verify_bundle

        try:
            verify_bundle(base_dir, parse_json, data['sections']['financial']['verified_calculations'][RULE])
        except (OSError, ValueError) as error:
            raise ReportError(str(error)) from error
    try:
        require_current(raw, base_dir, destination, parse_json,
                        investor=selected == 'investor' if selected else None)
        if data.get('composition') == 'investor':
            from investor_facts import verify as verify_investor
            if 'publication_version' not in raw:
                raise ReportError('Состав investor требует контракт проверяемой публикации')
            verify_investor(data, raw, agreement, base_dir, destination.resolve())
        if 'publication_version' in raw:
            data = prepare(data, agreement, value, base_dir, draft=_conclusion_draft)
        if data.get('composition') == 'investor':
            from investor_facts import prepare as prepare_investor
            data = prepare_investor(data)
            from investor_pdf import cover_targets, has_project
            keys = {key for _,key in cover_targets(data)}
            hidden = data['investor_view']['hidden']
            for present, path, reason in (
                (has_project(data), '/sections/project', 'Нет подтверждённых условий и сведений о проекте'),
                ('financial' in keys, '/sections/financial', 'Нет финансовых данных для отчёта'),
                ('checks' in keys, '/persons', 'Нет результатов проверок для отчёта'),
            ):
                if not present:
                    hidden.append({'path':path, 'reason':reason})
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ReportError(str(error)) from error
    images=([data['sections']['cover']['image']] if data['sections']['cover']['image'] else [])
    images += [img for prop in data['properties'] for img in prop['photos']]
    for image in images:
        src=Path(image['path']);src=src if src.is_absolute() else base_dir/src
        if src.resolve()==destination.resolve() or (src.exists() and destination.exists() and os.path.samefile(src,destination)):
            raise ReportError('Выход совпадает с исходным изображением')
    if selected == 'investor':
        section = data['sections']['financial']
        if section.get('investor_sheet'):
            if preflight:
                from investor_pdf import checked_financial_sheet
                checked_financial_sheet(data, section['investor_sheet'], base_dir)
        elif section['kind'] == 'ip' and section.get('ip_input') is not None and section.get('review') is None:
            data['native_ip_pages'] = ip_pages(section['ip_input'], data)
        if preflight:
            validate_images(data, base_dir)
    contents = report_contents(data)
    route_status = readiness(data, contents, selected) if selected else {}
    chart = contents.get('collateral_chart')
    if final and 'escrow_layout' in data.get('working_copy', {}):
        raise ReportError('Макет эскроу предназначен для рабочей редакции. Для финала используйте штатную форму')
    if final and chart and not chart['ready']:
        raise ReportError('Для графика «Долг и стоимость залога» нужны ' + ', '.join(chart['missing']) + '.')
    if final and 'document_findings_missing' in route_status.get('final_blockers', []):
        raise ReportError('Подготовьте выводы по каждому участнику с результатами проверок')
    if layout08 and final and (not route_status['ready'] or 'working_copy' in data):
        raise ReportError('Для финальной формы 0.8 нужны полные подтверждённые данные без рабочей отметки')
    if preflight and not layout08:
        if data['mode'] != 'full':
            raise ReportError('Проверка состава доступна для полного отчёта')
        return {**contents, **route_status} if full_route is not None else contents
    if 'document_findings_missing' in route_status.get('final_blockers', []):
        raise ReportError('Подготовьте выводы по каждому участнику с результатами проверок')
    if no_placeholders and contents.get('unprocessed_documents'):
        raise ReportError('Проверьте неразобранные документы через --preflight')
    alerts = funding_warnings(data)
    if chart and not chart['ready']:
        message = 'Для графика «Долг и стоимость залога» нужны ' + ', '.join(chart['missing']) + '.'
        alerts.setdefault('warnings',[]).append({'code':'collateral_chart_missing','message':message,
            'question':'Дополните расчёт до передачи инвестору.'})
    for warning in alerts.get('warnings', []):
        print('Требуется сверка. '+warning['message']+' '+warning['question'], file=sys.stderr)
    if layout08:
        from investor_layout08 import build as build08, build_current
        from investor_review24 import current, empty, LAYOUT_VERSION
        if current(investor_fields) or investor_fields is None and not legacy_investor_replay:
            pdf, gaps = build_current(data, base_dir, final=final, review=investor_fields or empty())
            route_status.update(layout_version=LAYOUT_VERSION, layout_gaps=gaps)
        elif legacy_investor_replay:
            pdf, gaps = build08(data, base_dir, final=final, seven=investor_fields)
            route_status.update(layout_version='investor-0.8', layout_gaps=gaps)
        else:
            raise ReportError('Прежняя форма 0.8 доступна только при проверке сохранённой редакции')
        if gaps:
            route_status.update(ready=False, final_checks_pass=False)
            route_status['final_blockers'].append('layout_gaps')
    else:
        pdf=build(data,base_dir)
    reader=PdfReader(io.BytesIO(pdf),strict=True)
    if not reader.pages or any(not page.extract_text().strip() for page in reader.pages):
        raise ReportError('Проверка PDF: пустая страница')
    if 'escrow' in data:
        from report_publication import check_private_pdf
        check_private_pdf(reader,data['escrow'])
    from report_documents import excluded
    for index,page in enumerate(reader.pages,1):
        if excluded(page.extract_text()):
            raise ReportError(f'На странице {index} обнаружено недопустимое упоминание')
        if no_placeholders and re.search(r'(?m)^\s*[—–-]\s*$',page.extract_text()):
            raise ReportError(f'На странице {index} остался прочерк. Сверьте источник и заполнение формы')
        if abs(float(page.mediabox.width)-W)>.1 or abs(float(page.mediabox.height)-H)>.1:
            raise ReportError('Проверка PDF: требуется A4')
    if layout08 and preflight:
        return {**contents, **route_status}
    destination.parent.mkdir(parents=True,exist_ok=True)
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent,prefix='.'+destination.name+'-',suffix='.tmp',delete=False) as handle:
            tmp=Path(handle.name);handle.write(pdf);handle.flush();os.fsync(handle.fileno())
        with output_lock(destination.parent):
            require_current(raw, base_dir, destination, parse_json,
                            investor=selected == 'investor' if selected else None)
            if data.get('composition') == 'investor':
                checked_agreement = verify_saved(raw, base_dir, input_text=input_text)
                if checked_agreement != agreement:
                    raise ReportError('Согласованные входы изменились во время сборки отчёта')
                verify_investor(data, raw, checked_agreement, base_dir, destination.resolve())
            created = 'publication_version' in raw and write_stamp(
                raw, destination, base_dir, investor_view=data.get('investor_view'))
            try:
                os.replace(tmp,destination)
            except OSError:
                if created:
                    publication_file(destination).unlink(missing_ok=True)
                raise
    finally:
        if tmp is not None:tmp.unlink(missing_ok=True)
    result = {**alerts,'layout_version':VERSION,'mode':data['mode'],'pages':len(reader.pages),
              'pdf':str(destination.resolve()),'sha256':hashlib.sha256(pdf).hexdigest()}
    if data.get('composition') == 'investor':
        result.update(composition='investor', layout_version='investor-1', data_status=data['data_status'],
                      investor_hidden=data['investor_view']['hidden'])
    if full_route is not None and selected:
        result.update(route_status)
        if selected == 'escrow-working':
            result['layout_version'] = 'escrow-working-1'
    if layout08:
        result.update(route_status)
    return result


def example():
    source={'id':'D01','title':'Условный комплект исходных данных','document_date':'2026-11-10',
            'obtained_at':'2026-11-10T12:00:00+03:00','locator':'Учебный пример, страница 1','revision':'demo-1'}
    def f(v,unit=None):
        return {'status':'confirmed','value':v,'sources':['D01'],**({'unit':unit} if unit else {})}
    raw={'schema_version':1,'mode':'full','report_id':'DEMO-001','title':'Заём на учебный проект',
         'subject':'ООО «Пример Демо»','as_of':'2026-11-17','demo':True,'sources':[source, {'id':'BKI-DEMO','title':'Учебный кредитный отчёт',
             'document_date':'2026-11-10','locator':'Учебный отчёт, страница 1',
             'credit_report':{'bureau':'Учебное БКИ','person_id':'company'}}],
         'sections':{'cover':{'fields':{'project_summary':f('Ремонт помещения для последующей продажи.'),
             'borrower_summary':f('Демонстрационная компания. Все данные вымышлены.'),
             'amount':f(12000000,'₽'),'rate':f(24,'% годовых'),'term':f('12 месяцев'),'repayment':f('В конце срока'),
             'conclusion':f('Возврат основного долга зависит от продажи объекта. Фактический покупатель пока не установлен.')},
             'documents':[f('Условная финансовая модель и сведения о сделке')]},
         'financial':{'fields':{'summary':f('Данные ниже являются учебными. Отдельные показатели отсутствуют.'),
            'amount':f(12000000,'₽'),'rate':f(24,'% годовых'),'term':f('12 месяцев · в конце срока'),
            'chart_period':f('01.01.2026–31.10.2026 · млн ₽'),'debt_date':f('31.10.2026 · млн ₽'),
            'ratio_period':f('01.11.2025–31.10.2026'),'footnote':f('Текущий основной долг показан без рассматриваемого нового займа.')},
            'periods':[f('2024'),f('2025'),f('10 мес. 2026')],
            'balance_dates':[f('2024-12-31'),f('2025-12-31'),f('2026-10-31')],
            'statements':{k:[f(1000000+i*100000),f(1200000+i*100000),None] for i,(k,_) in enumerate(STATEMENTS)},
            'cashflow':{k:f((i+1)*1000000) for i,(k,_) in enumerate(CASHFLOW)},
            'current_debt':{k:f((i+1)*1000000) for i,(k,_) in enumerate(CURRENT_DEBT)}},
         'conclusion':{'fields':{'summary':f('Подтверждённые факты и недостающие сведения указаны по разделам. Решение принимает инвестор.')}}},
         'properties':[{'id':'P1','name':'Учебное помещение','fields':{'type':f('Нежилое помещение'),'area':f(100,'м²')}}],
         'persons':[{'id':'company','name':'ООО «Пример Демо»','kind':'legal','roles':['заёмщик'],'identifier':f('DEMO-INN'),
                    'score':{**f(742),'sources':['BKI-DEMO']},'checks':{}},
                    {'id':'person','name':'Учебный Участник','kind':'person','roles':['руководитель'],'identifier':None,
                     'score':None,'checks':{}}], 'methodology':{'legal':'D01','person':'D01'}}
    # A populated fictional core makes the accepted eight-page composition reviewable.
    raw['sections']['project']={'fields':{
        'purpose':f('Ремонт помещения и подготовка к продаже.'),'budget':f(20000000,'₽'),
        'own_funds':f(8000000,'₽'),'use_of_funds':f('Ремонт, инженерные работы и резерв.'),
        'repayment_source':f('Планируемая продажа готового помещения. Покупатель пока не установлен.'),
        'dates':f('Работы с декабря 2026 года, продажа до октября 2027 года.'),
        'sale_on_time_balance':f(22510000,'₽'),'late_sale_balance':f(-2290000,'₽')},
        'budget':[{'item':f(name),'amount':f(amount,'₽'),'source':f(origin)} for name,amount,origin in [
            ('Покупка помещения',8000000,'Собственные средства'),('Ремонт и отделка',7400000,'Новый заём'),
            ('Инженерные работы',3100000,'Новый заём'),('Резерв',1500000,'Новый заём')]],
        'milestones':[{'period':f(period),'event':f(event)} for period,event in [
            ('Декабрь 2026 – апрель 2027','Ремонт и инженерные работы'),
            ('Май – июнь 2027','Приёмка работ'),('Июль – октябрь 2027','Поиск покупателя и продажа'),
            ('30.11.2027','Возврат основного долга и процентов')]]}
    raw['sections']['conclusion']={'fields':{
        'summary':f('Возврат основного долга зависит от продажи помещения. В модели поступления после срока продажи создают дефицит на дату платежа.'),
        'repayment_source':f('Планируемая продажа помещения. Договор с покупателем пока отсутствует.'),
        'risks':f('Зависимость от срока продажи и фактической цены.'),
        'limitations':f('Условная модель. Будущие поступления не подтверждены.'),
        'requests':f('Подтвердить покупателя и условия расчётов.'),
        'sale_on_time_balance':f(22510000,'₽'),'late_sale_balance':f(-2290000,'₽')},
        'obligations':[{'creditor':f(name),'principal':f(amount,'₽'),'due':f(due),'security':f(security)} for name,amount,due,security in [
            ('Банк Демо',8000000,'2028 год','Залог оборудования'),
            ('Учебный небанковский кредитор',1200000,'Сентябрь 2027','Без залога'),
            ('Учебный Участник',2000000,'Декабрь 2028','Беспроцентный заём')]]}
    months=[f'2025-{m:02d}' for m in (11,12)]+[f'2026-{m:02d}' for m in range(1,11)]
    raw['sections']['turnover']={'fields':{'period':f('01.11.2025–31.10.2026, два расчётных счёта'),
        'summary':f('Показаны учебные поступления от покупателей. Собственные переводы и полученные займы исключены.')},
        'monthly_complete':True,
        'monthly':[{'month':f(month),'receipts':f(5000000+i*200000,'₽'),
                    'principal_paid':f(300000,'₽'),'interest_paid':f(120000,'₽')} for i,month in enumerate(months)],
        'contracts':[{'counterparty':f('Заказчик Демо'),'amount':f(12000000,'₽'),
                      'received':f(8000000,'₽'),'balance':f(4000000,'₽'),'due':f('Декабрь 2026')}]}
    raw['properties'][0]['fields']={k:f(v,unit) for k,v,unit in [
        ('type','Нежилое помещение',None),('address','Учебная улица, 14, помещение 2',None),
        ('cadastral','DEMO-CAD-01',None),('area',100,'м²'),('condition','Требуется ремонт',None),
        ('communications','Электричество, вода и отопление',None),('encumbrances','Учебная запись аренды на дату выписки',None),
        ('valuation_date','2026-11-10',None),('market_value',24000000,'₽'),('pledge_value',16800000,'₽')]}
    raw['properties'][0]['debt_chart']=[{'date':f(day),'debt':f(debt),'market':f(24000000),'pledge':f(16800000)}
         for day,debt in [('2026-11-30',12000000),('2027-05-31',13440000),('2027-11-30',14880000),('2028-05-31',17310000)]]
    raw['financial_compatibility'] = 'archived'
    return raw


def parse_json(content):
    def unique(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise ReportError('Повтор ключа JSON: '+key)
            result[key]=value
        return result
    def reject(value):raise ReportError('Недопустимое число JSON: '+value)
    return json.loads(content,object_pairs_hook=unique,parse_constant=reject)


def load_json(path):
    return parse_json(Path(path).read_text())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input_json',nargs='?');parser.add_argument('output_pdf',nargs='?')
    parser.add_argument('--example',action='store_true')
    full_mode = parser.add_mutually_exclusive_group()
    full_mode.add_argument('--archive',type=Path,help='Манифест сохранённой архивной редакции')
    full_mode.add_argument('--extended',action='store_true',help='Расширенный состав полного отчёта')
    parser.add_argument('--legacy-financial',action='store_true')
    parser.add_argument('--final',action='store_true',help='Потребовать полный график для отчёта с залогом')
    parser.add_argument('--no-placeholders', action='store_true', help='Остановить выпуск при строках с прочерками')
    parser.add_argument('--preflight', action='store_true', help='Проверить источники и состав без выпуска PDF')
    args=parser.parse_args()
    if args.example:print(json.dumps(example(),ensure_ascii=False,indent=2));return
    if not args.input_json or not args.output_pdf:parser.error('Нужны input_json и output_pdf')
    src=Path(args.input_json).resolve();dst=Path(args.output_pdf).resolve()
    if src==dst or (dst.exists() and os.path.samefile(src,dst)):parser.error('Исходник и PDF должны различаться')
    try:
        from report_publication import require_current, verify_archive

        contents = src.read_bytes()
        input_text = contents.decode('utf-8')
        raw = parse_json(input_text)
        if args.archive:
            require_current(raw, src.parent, dst, parse_json)
            verify_archive(args.archive.resolve(), src, dst, raw, parse_json, contents)
        elif 'publication_version' not in raw or args.legacy_financial:
            raise ReportError('Нужен контракт проверяемой публикации или манифест --archive')
        result=render(input_text,dst,base_dir=src.parent,legacy_financial=bool(args.archive),preflight=args.preflight,no_placeholders=args.no_placeholders,final=args.final,
                      full_route='archive' if args.archive else 'extended' if args.extended else 'standard')
    except (ReportError,OSError,ValueError,subprocess.TimeoutExpired) as e:
        print('Ошибка: '+str(e),file=sys.stderr);raise SystemExit(2)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
