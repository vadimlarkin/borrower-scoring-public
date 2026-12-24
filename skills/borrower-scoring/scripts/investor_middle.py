"""Collateral, its photo table and the parties in the seven-page investor form."""
from datetime import date
from decimal import Decimal
from math import floor, log10

from collateral_chart import coverage_inputs
from investor_end import place
from investor_middle_inputs import (BFO_METRICS, CHECKS, RIGHTS, fact_amount, field_values, money,
                                    related_bfo,
                                    same_amount, validate_middle, value_for)
from investor_pdf import day, known, show
from render_report import A, BLUE, GRAY, GRID, H, INK, L, LIMIT, R, ReportError, draw_coverage, number, project_result


TEAL = '#217895'


def collateral_title(data):
    return 'Обеспечение займа'


def section(p, key):
    return getattr(p, 'seven', {}).get(key, {})


def fallback_points(data):
    if data.get('project_return'):
        return project_result(data)['principal_schedule']
    observations = {}
    for item in data['properties']:
        for row in item['debt_chart']:
            balance = fact_amount(row['debt'])
            stamp = show(row['date'])
            if stamp and balance is not None:
                same_amount(balance, observations.get(stamp), 'Основной долг')
                observations[stamp] = balance
    return [{'date':stamp,'principal':balance} for stamp,balance in sorted(observations.items())]


def normalized_debt(p, debt):
    data = p.data
    existing = fallback_points(data)
    points = debt.get('points', [])
    if existing and points:
        if [(point['date'], point['principal']) for point in points] != [
                (point['date'], point['principal']) for point in existing]:
            raise ReportError('График основного долга расходится с подтверждённым проектным расчётом')
    points = points or existing
    if not points or any(point.get('date') is None or point.get('principal') is None for point in points):
        return {}
    if len(points)<2 or points[0]['principal']<=0 or points[-1]['principal']!=0:
        return {}
    result = {**debt, 'points':points}
    coverage = data['sections']['project'].get('coverage', [])
    if coverage:
        coverage_inputs(data)
        if not debt.get('kind'):
            return {}
        first = fact_amount(coverage[0]['plan'])
        due = next((i for i,row in enumerate(coverage) if fact_amount(row['plan'])==0 and i), None)
        same_amount(points[0]['principal'], first, 'Долг при выдаче')
        if due is not None:
            same_amount(debt.get('due_amount'), fact_amount(coverage[due]['before']), 'Долг к погашению')
            same_amount(debt.get('late', {}).get('amount'), fact_amount(coverage[-1]['late']), 'Долг при просрочке')
            if debt and debt.get('kind') != 'interest':
                raise ReportError('Подтверждённый график включает проценты и просрочку')
    if debt.get('scope') == 'loan':
        same_amount(points[0]['principal'], fact_amount(data['sections']['cover']['fields']['amount']), 'Выдача')
    return result


def metric_cards(p, price, pledge, debt):
    width = (A-14)/3
    principal = debt.get('points', [{}])[0].get('principal')
    total = pledge.get('value')
    percent = number(Decimal(str(total))*100/Decimal(str(principal)), 1)+'%' if total and principal else None
    notes = money(total)+' / '+money(principal) if total and principal else ''
    rows = [(price.get('label') or 'Рыночная оценка', money(price['value']) if price.get('value') else None, price.get('note')),
            ('Залоговая стоимость', money(total) if total else None, pledge.get('note')),
            ('Покрытие долга', percent, notes)]
    height = max(57, max(28+p.para(label,0,None,width-20,9.5)+
                         p.para(note or '',0,None,width-20,8) for label,_,note in rows))+5
    for i,(label,val,note) in enumerate(rows):
        x=L+i*(width+7)
        p.rect(x,p.t,width,height)
        p.lab(val or 'Нет данных',x+10,p.t+20,14.2 if val else 11,True,INK if val else GRAY)
        top = p.t+25+p.para(label,x+10,p.t+25,width-20,9.5,color=GRAY,justify=False)
        if note:
            p.para(note,x+10,top+2,width-20,8,color=GRAY,justify=False)
    p.t += height+14


def table_heights(p, headers, rows, widths, size, minimums, padding):
    heights = [max(p.para(text,0,None,w-12,size,i==0,justify=False) for text,w in zip(row,widths))+padding
               for i,row in enumerate([headers, *rows])]
    heights[0] = max(heights[0],19)
    heights[1:] = [max(h,min_h) for h,min_h in zip(heights[1:],minimums)]
    return heights


def fixed_table(p, headers, rows, widths, preferred, *, minimums=None, maximum=None, padding=6):
    """Keep every row on the sheet, shrinking only to the readable minimum."""
    minimums = minimums or [0]*len(rows)
    for size in (preferred,9.5,9,8.5,8):
        heights = table_heights(p, headers, rows, widths, size, minimums, padding)
        if p.t+23+sum(heights)+8 <= (LIMIT if maximum is None else maximum):
            break
    else:
        title = p.pending_section[0] if p.pending_section else None
        p.pending_section=None
        detail = ' «'+title+'»' if title else ''
        p.gaps.append('Не помещается таблица'+detail+' на странице «'+p.title+'»')
        return
    p.ensure(sum(heights)+8)
    for i,(row,h) in enumerate(zip([headers,*rows],heights)):
        if i==0:
            p.rect(L,p.t,A,h)
        x=L
        for text,width in zip(row,widths):
            line_height=p.para(text,0,None,width-12,size,i==0,justify=False)
            p.para(text,x+6,p.t+(h-line_height)/2,width-12,size,i==0,justify=False)
            x+=width
        p.t+=h
        p.rule(L,p.t,R)
    p.t+=8


def draw_collateral(p):
    item = section(p, 'collateral')
    properties = p.data['properties']
    address = item.get('address') or field_values(properties,'address')
    p.new('collateral',collateral_title(p.data),subtitle=' / '.join(filter(None,[p.data['subject'],address.replace('\n',' · ')])),category='Обеспечение')
    market = value_for(p.data,'market')
    pledge_value = value_for(p.data,'pledge')
    price = item.get('price',{})
    pledge = item.get('pledge',{})
    if price.get('kind') == 'market':
        same_amount(price.get('value'),market,'Рыночная оценка')
    same_amount(pledge.get('value'),pledge_value,'Залоговая стоимость')
    price = {'kind':'market','label':'Рыночная оценка','chart_label':'Рыночная оценка','value':market,
             **{k:v for k,v in price.items() if v is not None}}
    pledge = {'value':pledge_value,**{k:v for k,v in pledge.items() if v is not None}}
    debt = normalized_debt(p,item.get('debt',{}))
    fallback_amount = fact_amount(p.data['sections']['cover']['fields']['amount'])
    metric_debt = debt or ({'points':[{'principal':fallback_amount}]} if fallback_amount else {})
    metric_cards(p,price,pledge,metric_debt)
    rights = {
        'subject':'\n'.join(' · '.join(filter(None,[prop['name'],show(prop['fields'].get('area',{})),show(prop['fields'].get('cadastral',{}))])) for prop in properties),
        'owner':field_values(properties,'owner'),
        'encumbrances':field_values(properties,'encumbrances'),
        'registration':show(p.data['sections']['cover']['fields'].get('security_terms',{})),
        'guarantor':', '.join(person['name'] for person in p.data['persons'] if any('поручител' in role.lower() or role=='guarantor' for role in person['roles'])),
        **{key:value for key,value in item.get('rights',{}).items() if value is not None}}
    rows = [[label,rights.get(key) or 'Нет данных'] for key,label in RIGHTS.items()]
    p.sec('Объект и право')
    fixed_table(p,['Показатель','Значение'],rows,[146,A-146],10,minimums=[31]*5,maximum=464)
    if debt and (price.get('value') is not None or pledge.get('value') is not None):
        if debt.get('kind')=='interest' and (debt.get('due_amount') is None or debt.get('late',{}).get('amount') is None or debt.get('late',{}).get('date') is None):
            p.gaps.append('Нет законченного сценария долга с процентами')
        else:
            if price.get('value') is None or pledge.get('value') is None:
                p.gaps.append('Не указаны обе стоимости для сравнения с долгом')
            draw_graph(p,price,pledge,debt,item.get('comment'))
            return
    scenario,_ = coverage_inputs(p.data)
    if scenario:
        place(p,'Долг и стоимость залога',draw_coverage,scenario)
    else:
        p.sec('Долг и стоимость залога')
        p.ensure(172)
        p.rect(L,p.t,A,162,'#F5F7F9')
        p.lab('Нет данных для графика',L+22,p.t+70,14,True,GRAY)
        p.para('Нужны сумма займа, график погашения и стоимость залога.',L+22,p.t+84,A-44,10,color=GRAY,justify=False)
        p.t += 172
        p.gaps.append('Нет данных для графика долга и стоимости залога')


def draw_graph(p, price, pledge, debt, comment):
    points = debt['points']
    dates = [date.fromisoformat(point['date']) for point in points]
    balances = [point['principal'] for point in points]
    market,total = price.get('value'),pledge.get('value')
    with_interest = debt.get('kind')=='interest'
    due = debt.get('due_amount') if with_interest else None
    late = debt.get('late',{}) if with_interest else {}
    end = date.fromisoformat(late['date']) if late else dates[-1]
    p.sec('Долг и стоимость залога')
    p.ensure(246)
    start = p.t
    p.lab('млн ₽',L,start+6,9,color=GRAY)
    p.lab('Долг с процентами по графику' if with_interest else 'Основной долг по графику',R,start+6,10,True,BLUE,right=True)
    # Leave room for annotations on both axes, including a date for the last payment.
    left,right,bottom = L+30,R-8,start+207
    last = right-30
    x = lambda stamp: left+(last-left)*(stamp-dates[0]).days/(end-dates[0]).days
    maximum=max(market or 0,total or 0,*balances,late.get('amount',0),due or 0)*1.1
    magnitude=10**floor(log10(maximum/5))
    tick=next(i*magnitude for i in (1,2,2.5,5,10) if i*magnitude>=maximum/5)
    # Keep labels in a separate band. Equal values and steep curves cannot cross text.
    legend = []
    if market is not None and market != total:
        legend.append(((price.get('chart_label') or price['label'])+' '+money(market),GRAY,None))
    if total is not None:
        label=(price.get('chart_label') or price['label']) if market==total else 'Залоговая стоимость'
        legend.append((label+' '+money(total),TEAL,(7,4) if market!=total else None))
    legend.append(('Долг '+money(balances[0]),BLUE,None))
    if late:
        legend.append(('К погашению '+money(due),BLUE,None))
        legend.append(('Через '+str((end-dates[-1]).days)+' дней просрочки '+money(late['amount']),INK,(4,3)))

    def line(x1,y1,x2,y2,color=GRID,width=.6,dash=None):
        p.c.saveState()
        p.c.setStrokeColor(p.HexColor(color));p.c.setLineWidth(width)
        if dash:
            p.c.setDash(*dash)
        p.c.line(x1,H-y1,x2,H-y2)
        p.c.restoreState()

    cursor=L
    baseline=start+24
    for label,color,dash in legend:
        width=p.stringWidth(label,'BodyBold',9.8)
        if cursor>L and cursor+24+width>right:
            cursor=L
            baseline+=15
        if cursor+24+width>right:
            raise ReportError('Слишком длинная подпись графика обеспечения')
        line(cursor,baseline-3,cursor+18,baseline-3,color,2,dash)
        p.lab(label,cursor+24,baseline,9.8,True,color)
        cursor+=width+44
    top=baseline+13
    y=lambda amount: bottom-(bottom-top)*amount/maximum
    for j in range(int(maximum/tick)+1):
        level=j*tick
        p.rule(left,y(level),right)
        p.lab(number(level/1e6,2).rstrip('0').rstrip(',') or '0',left-5,y(level)+3,9,color=GRAY,right=True)
    for stamp in dates:
        line(x(stamp),top,x(stamp),bottom)
    if market is not None and market!=total:
        line(left,y(market),right,y(market),GRAY,1.6)
    if total is not None:
        line(left,y(total),right,y(total),TEAL,1.3,(7,4) if market!=total else None)
    previous=0
    for i,(stamp,balance) in enumerate(zip(dates,balances)):
        xx=x(stamp)
        before=due if with_interest and i==len(points)-1 else previous
        if i:
            preceding=x(dates[i-1])
            line(preceding,y(previous),xx,y(before),BLUE,2.4)
        line(xx,y(before),xx,y(balance),BLUE,2.4)
        p.c.setFillColor(p.HexColor(BLUE));p.c.circle(xx,H-y(balance),3,fill=1,stroke=0)
        p.lab(stamp.strftime('%d.%m.%y'),xx-18,bottom+14+(11 if i and xx-x(dates[i-1])<52 else 0),8.5,color=GRAY)
        if not balance:
            p.lab('0 ₽',xx-7,bottom-9,10,True,BLUE,right=True)
        elif i:
            p.lab(money(balance),xx-5,y(balance)+13,9.5,True,BLUE,right=True)
        previous=balance
    line(x(dates[-1]),bottom,right,bottom,BLUE,2.4)
    if late:
        xx=x(dates[-1]);lx=x(end);ly=y(late['amount'])
        line(xx,y(due),lx,ly,INK,1.7,(4,3))
        p.c.setFillColor(p.HexColor(INK));p.c.circle(lx,H-ly,3,fill=1,stroke=0)
        p.lab(end.strftime('%d.%m.%y'),lx-19,bottom+14,8.5,color=GRAY)
    p.t = bottom+39
    p.lab('Расчётная дата выдачи '+dates[0].strftime('%d.%m.%Y'),L,p.t+4,9,color=GRAY)
    p.lab('Срок погашения '+dates[-1].strftime('%d.%m.%Y'),R,p.t+4,9,True,BLUE,right=True)
    p.t+=14
    if comment:
        place(p,'Комментарий к графику',lambda page: page.body(comment,10.5,4))
    else:
        p.gaps.append('Нет комментария к графику долга')
    if p.t+12 <= LIMIT:
        p.lab('Фототаблица · стр. 4',R,p.t+10,10,color=BLUE,right=True)


def album_groups(data, seven):
    album = seven.get('album', {})
    groups = album.get('groups')
    if groups is None:
        refs = [(prop['name'], {'property_id':prop['id'],'photo_index':i,'caption':photo['caption']})
                for prop in data['properties'] for i,photo in enumerate(prop['photos']) if photo['kind']=='photo']
        groups=[]
        for start in range(0,min(len(refs),6),3):
            chunk=refs[start:start+3]
            title=chunk[0][0] if all(name==chunk[0][0] for name,_ in chunk) else 'Фотографии объекта'
            groups.append({'title':title,'photos':[ref for _,ref in chunk]})
    properties={prop['id']:prop for prop in data['properties']}
    resolved=[]
    for i in range(2):
        group=groups[i] if i<len(groups) else {}
        title=group.get('title') or ('Внешний вид объекта' if i==0 else 'Внутренние помещения')
        pictures=[]
        photos=group.get('photos',[])
        for j in range(3):
            ref=photos[j] if j<len(photos) else None
            if not ref or ref.get('property_id') is None or ref.get('photo_index') is None:
                pictures.append(None)
                continue
            prop=properties.get(ref['property_id'])
            index=ref['photo_index']
            if prop is None or index>=len(prop['photos']) or prop['photos'][index]['kind']!='photo':
                raise ReportError('Фототаблица: фотография не найдена в указанном объекте отчёта')
            photo=prop['photos'][index]
            pictures.append({**photo,'caption':ref.get('caption') or photo['caption']})
        resolved.append((title,pictures))
    return resolved


def selected_album_photos(data, seven):
    return [photo for _,photos in album_groups(data,seven) for photo in photos if photo]


def draw_album(p):
    album=section(p,'album')
    items=p.data['properties']
    address=album.get('address') or field_values(items,'address').replace('\n',' · ')
    p.new('album','Фототаблица объекта залога',subtitle=address or p.data['subject'],category='Обеспечение')
    details=album.get('details') or field_values(items,'type').replace('\n',' · ')
    if details:
        place(p,'Характеристики объекта залога',lambda page: page.body(details,10,5))
    p.t=max(p.t,166)
    groups=album_groups(p.data,getattr(p,'seven',{}))
    ratios=(4/3,.75,.75)
    height=(A-16)/sum(ratios)
    for index,(title,photos) in enumerate(groups):
        p.sec(title)
        p.ensure(height+28)
        x=L
        labels=[]
        for j,(ratio,photo) in enumerate(zip(ratios,photos)):
            width=ratio*height
            label=(photo or {}).get('caption') or ''
            labels.append(p.para(label,0,None,width-18,9.5,True,justify=False))
            if photo:
                p.picture(photo,x,p.t,width,height,focus=.5)
            else:
                p.rect(x,p.t,width,height,'#F2F4F6')
                marker='ОБРАЗЕЦ'
                p.lab(marker,x+(width-p.stringWidth(marker,'BodyBold',12))/2,p.t+height/2+4,12,True,'#CB3030')
            x+=width+8
        x=L
        for j,(ratio,photo) in enumerate(zip(ratios,photos)):
            width=ratio*height
            p.lab(f'{index*3+j+1:02}',x,p.t+height+15,9,True,BLUE)
            if photo:
                p.para(photo['caption'],x+18,p.t+height+5,width-18,9.5,True,justify=False)
            x+=width+8
        p.t+=height+max(22,max(labels)+7)+9
    if any(photo is None for _,photos in groups for photo in photos):
        p.gaps.append('Нет фотографий залога для всех шести позиций')
    note=album.get('note') or field_values(items,'condition')
    title=album.get('note_title') or 'Состояние объекта'
    if note:
        p.t=max(p.t,654)
        place(p,'Описание объекта',lambda page: page.band(title,note))


CHECK_KEYS={
    'egrul':'registration','egrip':'registration','suspensions':'registration','focus':'registration','focus_no_matches':'registration',
    'fedresurs':'bankruptcy','bankruptcy':'bankruptcy','fssp':'enforcement','kad':'arbitration','subsidiary':'arbitration',
    'courts':'civil','rfm':'registries','criminal_record':'registries','identity':'registries','disqualified':'registries',
    'bki_overdue':'credit'}


def fallback_checks(data):
    results={}
    for person in data['persons']:
        view=data.get('investor_view',{}).get('persons',{}).get(person['id'],{})
        for record in view.get('checks',[]):
            category=CHECK_KEYS.get(record['key'])
            if not category:
                continue
            result=results.setdefault(category,{'result':[],'source':[]})
            details=' · '.join(filter(None,[person['name'],record['display'],record.get('scope'),day(record['date']) if record.get('date') else '']))
            if details not in result['result']:
                result['result'].append(details)
            if record['label'] not in result['source']:
                result['source'].append(record['label'])
    return {key:{'result':'\n'.join(item['result']),'source':'\n'.join(item['source'])} for key,item in results.items()}


def parties_table(p, people, roles, *, compact=False):
    widths=(144,A-231,87)
    headers=('Лицо','Роли и сведения','Рейтинг БКИ')
    prepared=[]
    for person in people:
        name=person['name']
        if person.get('kind')=='ip' and not name.startswith('ИП '):
            name='ИП '+name
        identifier=show(person['identifier'])
        if identifier.isascii() and identifier.isdigit():
            identifier='ИНН '+identifier
        details='\n'.join(filter(None,[roles.get(person['id']) or ', '.join(person['roles']),identifier]))
        score={**person['score'],'maximum':person['score_max']}
        prepared.append((name,details,score))
    if not prepared:
        p.gaps.append('Нет сведений об участниках сделки')
        return
    for size in (10,9.5,9,8.5,8):
        heights=[max(39 if compact else 44,0 if compact else 148/len(prepared),p.para(name,0,None,widths[0]-12,size)+6,
                     p.para(details,0,None,widths[1]-12,size)+6) for name,details,_ in prepared]
        if sum(heights)<=184:
            break
    else:
        p.pending_section=None
        p.gaps.append('Не помещаются сведения об участниках сделки')
        return
    p.ensure(20+sum(heights)+4)
    p.rect(L,p.t,A,20)
    x=L
    for label,width in zip(headers,widths):
        p.para(label,x+6,p.t+3,width-12,9.7,True,justify=False)
        x+=width
    p.t+=20
    for (name,details,score),height in zip(prepared,heights):
        for x,width,value in [(L,widths[0],name),(L+widths[0],widths[1],details)]:
            h=p.para(value,0,None,width-12,size,justify=False)
            p.para(value,x+6,p.t+(height-h)/2,width-12,size,justify=False)
        x=R-widths[-1]/2
        if known(score):
            p.score(score,x,p.t+height/2)
        else:
            p.lab('Нет балла',x-22,p.t+height/2+3,9,color=GRAY)
        p.t+=height
        p.rule(L,p.t,R)
    p.t+=4


def draw_parties(p):
    parties=section(p,'parties')
    data=p.data
    statements=related_bfo(parties, data)
    period=parties.get('check_period')
    p.new('parties','Стороны сделки',subtitle=data['subject']+(' / Проверки за '+period if period else ''),category='Заёмщик и проверки')
    p.sec('Участники')
    roles=parties.get('roles',{})
    if set(roles)-{person['id'] for person in data['persons']}:
        raise ReportError('parties.roles: неизвестный идентификатор участника')
    if any(person['id'] not in roles for person in data['persons']):
        p.gaps.append('Не заполнены роли и сведения об участниках сделки')
    parties_table(p,data['persons'],roles,compact=bool(statements))
    if p.pending_section:
        p.pending_section=None
    score_date=parties.get('score_date')
    sources={src['id']:src for src in data['sources']}
    dates=set();bureaus=set();names=[]
    for person in data['persons']:
        score=person['score']
        if known(score):
            src=sources.get(score['sources'][0],{})
            stamp=score.get('as_of') or src.get('document_date')
            bureau=src.get('credit_report',{}).get('bureau')
            if stamp:
                dates.add(stamp)
            if bureau:
                bureaus.add(bureau)
            names.append(' · '.join(filter(None,[person['name'],bureau,day(stamp) if stamp else None])))
    if score_date:
        if dates and dates!={score_date}:
            raise ReportError('Дата рейтингов расходится с подтверждёнными сведениями БКИ')
        bureau=next(iter(bureaus)) if len(bureaus)==1 else 'БКИ'
        p.lab('Рейтинги по данным '+bureau+' на '+day(score_date),L,p.t+7,9,color=GRAY)
        p.t+=15
    elif names:
        place(p,'Даты рейтингов',lambda page: page.body('\n'.join(names),9,5,GRAY))
    activity=parties.get('activity') or show(data['sections']['cover']['fields'].get('borrower_summary',{}))
    p.sec('Чем занимается заёмщик')
    if activity:
        place(p,'Деятельность заёмщика',lambda page: page.body(activity,10.5,7))
    else:
        p.pending_section=None
        p.gaps.append('Нет сведений о деятельности заёмщика')
    if not statements:
        p.t=max(p.t,430)
    checks={**fallback_checks(data),**parties.get('checks',{})}
    rows=[[label,checks.get(key,{}).get('result') or 'Нет данных',checks.get(key,{}).get('source') or ''] for key,label in CHECKS.items()]
    if not all(checks.get(key,{}).get('result') and checks[key].get('source') for key in CHECKS):
        p.gaps.append('Не заполнены результаты проверок участников')
    headers=['Проверка','Результат','Источник']
    widths=[109,A-219,110]
    if statements:
        minimums=[0]*len(rows)
        reserve=23+sum(table_heights(p,headers,rows,widths,8,minimums,4))+8
        draw_related_bfo(p, statements, LIMIT-reserve)
        p.sec('Результаты проверок')
        fixed_table(p,headers,rows,widths,10,minimums=minimums,padding=4)
    else:
        p.sec('Результаты проверок')
        fixed_table(p,headers,rows,widths,10,minimums=[34,30,39,50,39,50,39])


def bfo_value(value):
    if value is None:
        return ''
    millions=Decimal(str(value))/Decimal('1000000')
    if not millions:
        return '0'
    if abs(millions)<Decimal('0.001'):
        return format(millions, 'f').rstrip('0').replace('.', ',')
    return number(millions, 3).rstrip('0').rstrip(',')


def draw_related_bfo(p, statements, maximum):
    metrics=[key for key in BFO_METRICS if any(row.get(key) is not None for row in statements)]
    headers=['Общество и связь', *(BFO_METRICS[key] for key in metrics)]
    width=76 if len(metrics)==4 else 87
    widths=[A-width*len(metrics)]+[width]*len(metrics)
    rows=[[record['name']+'\nИНН '+record['inn']+' · '+record['relation'],
           *(bfo_value(record.get(key)) for key in metrics)] for record in statements]
    p.sec(f'Связанные общества · БФО за {statements[0]["year"]} год', 'млн ₽')
    fixed_table(p,headers,rows,widths,9.5,maximum=maximum,padding=4)
