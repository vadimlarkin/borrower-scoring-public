"""Observable report guarantees; synthetic inputs, no network or client documents."""
from copy import deepcopy
from datetime import date
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from report_fixtures import archive_args

ROOT=Path(__file__).resolve().parents[1]
SKILL=ROOT/'skills/borrower-scoring'
SCRIPTS=SKILL/'scripts'
# Rendering dependencies are optional for the legacy collector; CI/release checks install them.
try:
    import pypdf
    import reportlab
    from PIL import Image, ImageDraw
    HAS_PDF=True
except ImportError:
    HAS_PDF=False
sys.path.insert(0,str(SCRIPTS))
from report_schema import normalize, ReportError, ROUTES, STATEMENTS
if HAS_PDF:
    from render_report import example,render


@unittest.skipUnless(HAS_PDF,'PDF dependencies are not installed in this interpreter')
class UnifiedReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.base=Path(self.tmp.name)
        self.raw=example();self.out=self.base/'report.pdf'
    def tearDown(self):self.tmp.cleanup()
    def result(self,raw=None):
        render(raw or self.raw,self.out,base_dir=self.base)
        reader=pypdf.PdfReader(self.out)
        return reader,'\n'.join(page.extract_text() for page in reader.pages)
    def fact(self,v):return {'status':'confirmed','value':v,'sources':['D01']}

    def test_four_modes_keep_mandatory_sections_and_finance_one_page(self):
        expected={'financial':('Финансовое состояние','Влияние нового займа'),
                  'property':('Фототаблица','Аналоги продажи','Поправки','Ликвидационная'),
                  'borrower':('Участники сделки','Проверка участника','Справка МВД','Приостановления'),
                  'full':('Суть проекта','Бюджет проекта','Объект и обеспечение','Финансовое состояние',
                          'Действующие обязательства','Контракты и расчёты','Аналоги продажи','Справка МВД','Собственник по документам','Предложение по финансированию','Повышенная ставка')}
        for mode,terms in expected.items():
            with self.subTest(mode=mode):
                self.raw['mode']=mode;reader,text=self.result()
                normalized_text = ' '.join(text.split())
                for term in terms:
                    self.assertIn(term, normalized_text)
                self.assertNotIn('Недостаточно данных',text)
                if mode=='financial':self.assertEqual(len(reader.pages),1)
                if mode == 'full':
                    cover = reader.pages[0].extract_text()
                    self.assertIn('Участники сделки', cover)
                    self.assertIn('руководитель', cover)
                    self.assertNotIn('поручители', cover)
                self.assertNotIn('report-data.json',reader.attachments)

    def test_financial_header_never_borrows_a_guarantor_rating(self):
        self.raw['mode'] = 'financial'
        self.raw['persons'][0]['roles'] = ['поручитель']
        _, text = self.result()
        self.assertNotIn('Рейтинг кредитной истории', text)

    def test_financial_header_supports_zero_maximum_and_absent_rating(self):
        self.raw['mode']='financial'
        for score in (0,999):
            with self.subTest(score=score):
                self.raw['persons'][0]['score']['value']=score
                reader,text=self.result()
                self.assertEqual(len(reader.pages),1)
                self.assertIn('Рейтинг кредитной истории',text)
                self.assertNotIn('из 999',text)
        self.raw['persons'][0]['score']={'status':'missing','value':None,'sources':[]}
        reader,text=self.result()
        self.assertEqual(len(reader.pages),1)
        self.assertNotIn('Рейтинг кредитной истории',text)
        self.assertIn('Финансовое состояние',text)

    def test_every_person_has_full_route_even_if_nothing_was_supplied(self):
        self.raw['mode']='borrower';self.raw['persons'][0]['checks']={'egrul':{'result':self.fact('Действующая организация')}}
        reader,text=self.result();normal=normalize(self.raw)
        self.assertEqual(len(normal['persons'][0]['checks']),11)
        self.assertEqual(len(normal['persons'][1]['checks']),14)
        self.assertIn('11. Телефоны',text);self.assertNotIn('14. Дополнительный',text)
        self.assertIn('Охват',text);self.assertIn('Действующая организация',text)
        self.assertNotIn('Открытый вопрос',text)
        self.assertNotIn('Нет источника',text)

    def test_route_identifiers_match_collection_catalog(self):
        spec=importlib.util.spec_from_file_location('collection_catalog',ROOT/'src/borrower_scoring/catalog.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        for kind in ('legal','person'):
            self.assertEqual([k for k,_ in ROUTES[kind]],[k for k,_,_ in module.ROUTES[kind]])

    def test_long_table_continues_whole_rows_and_repeats_headers(self):
        self.raw['mode']='property'
        self.raw['properties'][0].setdefault('valuation',{})['analogs']=[{
            'id':self.fact(f'R{i:03d}'),
            'address':self.fact('Учебный адрес. '+('Характеристики проверены по объявлению. '*3)),
            'area':self.fact(100),'price':self.fact(1000000),'unit_price':self.fact(10000)} for i in range(30)]
        reader,text=self.result()
        for i in range(30):
            token=f'R{i:03d}'
            pages=[p.extract_text() for p in reader.pages if token in p.extract_text()]
            # No duplicate, missing, or split row.
            self.assertEqual(len(pages),1,token)
            self.assertIn('Характеристики проверены',pages[0]);self.assertIn('Цена единицы',pages[0])
        self.assertGreater(text.count('Цена единицы'),1)

    def test_all_failures_preserve_existing_output(self):
        self.out.write_bytes(b'previous report')
        cases=[]
        raw=deepcopy(self.raw);raw['mode']='not-a-mode';cases.append(raw)
        raw=deepcopy(self.raw);raw['sections']['cover']['fields']['conclusion']=self.fact('Рекомендуем выдать заём.');cases.append(raw)
        raw=deepcopy(self.raw);raw['sections']['cover']['fields']['amount']['sources']=['UNKNOWN'];cases.append(raw)
        raw=deepcopy(self.raw);raw['sections']['financial']['statements']['revenue'][0]['value']='1000000';cases.append(raw)
        raw=deepcopy(self.raw);raw['sections']['financial']['fields']['summary']=self.fact('Очень длинный текст. '*100);cases.append(raw)
        raw=deepcopy(self.raw);raw['sections']['cover']['image']={'path':'missing.png','caption':'Фото','kind':'photo','sources':['D01']};cases.append(raw)
        for raw in cases:
            with self.subTest(case=str(raw)[:100]):
                with self.assertRaises(ReportError):render(raw,self.out,base_dir=self.base)
                self.assertEqual(self.out.read_bytes(),b'previous report')
        self.assertEqual(list(self.base.glob('.report.pdf-*')),[])

    def test_source_observation_and_fact_dates_are_not_future(self):
        for mutate in [lambda d:d['sources'][0].update(document_date='2026-11-18'),
                       lambda d:d['sources'][0].update(obtained_at='2026-11-18T00:00:00+03:00'),
                       lambda d:d['sections']['financial']['cashflow']['revenue'].update(as_of='2026-11-18')]:
            raw=deepcopy(self.raw);mutate(raw)
            with self.assertRaises(ReportError):normalize(raw)
        self.raw['sources'][0]['obtained_at']='2026-11-10T00:00:00'
        with self.assertRaises(ReportError):normalize(self.raw)

    def test_statuses_cannot_turn_unknown_into_zero_or_confirmed(self):
        field=self.raw['sections']['financial']['cashflow']['revenue']
        field.update(status='missing',value=0)
        with self.assertRaises(ReportError):normalize(self.raw)
        field.update(status='calculated',value=100)
        with self.assertRaises(ReportError):normalize(self.raw)
        field['derivation']='Сумма двух подтверждённых операций 40 + 60'
        self.assertEqual(normalize(self.raw)['sections']['financial']['cashflow']['revenue']['value'],100)
        field.update(status='not_applicable',value=None,reason='Бухгалтерская выручка не применяется к этому потоку')
        self.assertEqual(normalize(self.raw)['sections']['financial']['cashflow']['revenue']['status'],'not_applicable')

    def test_financial_period_and_balance_dates_remain_distinct(self):
        self.raw['mode']='financial';reader,text=self.result()
        self.assertIn('2024-12-31',text);self.assertIn('10 мес. 2026',text)
        self.assertIn('01.11.2025',text);self.assertIn('31.10.2026',text)
        self.assertIn('Процентный долг / капитал 31.10.2026', ' '.join(text.split()))
        self.assertEqual(len(reader.pages),1)

    def test_photo_crop_rejects_invalid_focus_and_inspection(self):
        from report_schema import image
        data = {'kind':'photo','caption':'Участок','path':'land.jpg','sources':['S'],'album_focus':0}
        self.assertEqual(image(data,{'S'},'photo')['album_focus'],0)
        self.assertEqual(image(dict(data,scope='building'),{'S'},'photo')['scope'], 'building')
        for override in ({'scope':'unknown'}, {'kind':'inspection'}, {'album_focus':1.2}, {'album_focus':True}):
            with self.assertRaises(ReportError):
                image({**data,**override},{'S'},'photo')

    def test_six_properties_keep_their_own_photos_on_their_fact_pages(self):
        self.raw['mode'] = 'full'
        objects = []
        for i in range(6):
            item = {'id': f'land-{i}', 'name': f'Участок {i}', 'photos': [],
                    'fields': {'cadastral': self.fact(f'00:00:0000000:{400+i}')}}
            for j in range(2):
                path = f'land-{i}-{j}.png'
                Image.new('RGB',(90,60),(30*i,100*j,40)).save(self.base/path)
                item['photos'].append({'path':path,'caption':'Общий вид','kind':'photo','sources':['D01']})
            objects.append(item)
        self.raw['properties'] = objects
        reader, _ = self.result()
        cards = [page for page in reader.pages if 'Фототаблица' in page.extract_text()]
        self.assertEqual(len(cards), 6)
        for i, card in enumerate(cards):
            self.assertIn('Объект и обеспечение', card.extract_text())
            self.assertEqual(len(card.images), 2)
            self.assertIn(f'00:00:0000000:{400+i}', card.extract_text())
            self.assertEqual({image.image.getpixel((0,0)) for image in card.images},
                             {(30*i,0,40), (30*i,100,40)})

    def test_scenario_label_and_empty_months_keep_confirmed_zero(self):
        from render_report import financial_value
        from unittest.mock import Mock
        from render_report import working_terms
        page = Mock(data={'working_copy': {'request': {}, 'register': {}}})
        working_terms(page, {'amount': self.fact(500)})
        self.assertEqual(page.tab.call_args.args[1][0][0], 'Условия расчёта')
        section = self.raw['sections']['turnover']
        section.update(monthly_complete=False, monthly=[{'month': self.fact('2026-03')}])
        section.pop('receipts_average', None)
        _, text = self.result()
        self.assertNotIn('Согласовано', text)
        self.assertNotIn('Помесячные суммы', text)
        self.assertNotIn('Поступления от покупателей по месяцам', text)
        section['monthly'][0]['interest_paid'] = self.fact(0)
        _, text = self.result()
        self.assertIn('Помесячные суммы', text)
        self.assertNotIn('Поступления от покупателей по месяцам', text)
        for v, expected in [(0,'0'), (1,'<0,01'), (-1,'>−0,01'), (5000,'0,01'),
                            (-28605377.92,'-28,61'), (1000000,'1')]:
            self.assertEqual(financial_value(self.fact(v), millions=True), expected)

    def test_relative_images_resolve_from_input_directory_and_preserve_kind(self):
        img=self.base/'photo.png';Image.new('RGB',(120,80),'#EEE').save(img)
        self.raw['mode']='property';self.raw['properties'][0]['photos']=[
            {'path':'photo.png','caption':'Учебный фасад','kind':'photo','sources':['D01']},
            {'path':'photo.png','caption':'Учебный проект','kind':'render','sources':['D01']}]
        _,text=self.result();self.assertIn('Фотография объекта',text);self.assertIn('Проектная визуализация',text)

    def test_photo_table_fits_wide_and_portrait_images_with_captions(self):
        wide = 'wide.png'
        portrait = 'portrait.png'
        landscape = 'landscape.png'
        for name, size in ((wide, (980, 310)), (portrait, (180, 390)), (landscape, (320, 240))):
            Image.new('RGB', size, '#D7EAFB').save(self.base/name)

        def item(name, caption, kind='photo'):
            return {'path': name, 'caption': caption, 'kind': kind, 'sources': ['D01']}

        self.raw['sections']['cover']['image'] = item(wide, 'На обложке', 'render')
        self.raw['properties'][0]['photos'] = [
            item(portrait, 'Вертикальный снимок'),
            item(wide, 'Широкая схема', 'render'),
            item(landscape, 'Горизонтальный снимок'),
            item(portrait, 'Второй вертикальный снимок'),
            item(wide, 'Вторая широкая схема', 'render'),
        ]
        reader, _ = self.result()

        def placements(page):
            resources = page['/Resources']['/XObject']
            for arguments, operator in page.get_contents().operations:
                if operator == b'cm':
                    matrix = tuple(float(value) for value in arguments)
                if operator == b'Do' and resources[arguments[0]]['/Subtype'] == '/Image':
                    yield matrix

        cover, = placements(reader.pages[0])
        # The same wide image still fills and clips the original cover frame.
        self.assertAlmostEqual(cover[0], 980 * 112 / 310, places=2)
        self.assertAlmostEqual(cover[3], 112, places=2)

        photo_pages = [page for page in reader.pages if 'Фототаблица' in page.extract_text()]
        self.assertEqual(len(photo_pages), 2)
        self.assertIn('Фототаблица · продолжение', photo_pages[1].extract_text())
        for page, captions, ratios in (
                (photo_pages[0], ('Вертикальный снимок', 'Широкая схема'), (180/390, 980/310)),
                (photo_pages[1], ('Горизонтальный снимок', 'Второй вертикальный снимок', 'Вторая широкая схема'),
                 (320/240, 180/390, 980/310))):
            frames = list(placements(page))
            self.assertEqual(len(frames), len(captions))
            caption_positions = {}
            def capture(text, cm, tm, font, size):
                caption = text.strip()
                if caption in captions:
                    caption_positions[caption] = cm[5] + tm[5]
            page.extract_text(visitor_text=capture)
            for caption, ratio, (width, _, _, height, left, bottom) in zip(captions, ratios, frames):
                with self.subTest(caption=caption):
                    self.assertAlmostEqual(width/height, ratio, places=4)
                    self.assertLessEqual(height, 188.01)
                    self.assertLessEqual(left+width, 559.29)
                    self.assertGreater(left, 35.99)
                    self.assertIn(caption, caption_positions)
                    self.assertGreater(bottom-caption_positions[caption], 0)
                    self.assertLess(bottom-caption_positions[caption], 40)
                    if ratio > 3:
                        self.assertGreater(width, 500)

    def test_full_report_keeps_one_inspection_scheme_and_names_a_single_participant(self):
        scheme = Image.new('RGB', (980, 310), '#F4F7F7')
        draw = ImageDraw.Draw(scheme)
        draw.rectangle((28, 20, 950, 285), outline='#224356', width=4)
        draw.polygon(((100, 220), (200, 65), (420, 220)), fill='#224356')
        cover_image = Image.new('RGB', (1100, 485), '#F4F7F7')
        cover_image.paste(scheme, (60, 80))
        cover_image.save(self.base/'cover-frame.png', compress_level=0)
        scheme.save(self.base/'inspection.png', compress_level=9)
        detail = scheme.copy()
        ImageDraw.Draw(detail).ellipse((500, 60, 700, 175), fill='#024943')
        detail.save(self.base/'detail.png')

        self.raw['sources'].append({'id': 'INSPECTION', 'title': 'Акт осмотра залога', 'locator': 'Учебная страница 1'})
        def image(path, caption, kind='render'):
            return {'path': path, 'caption': caption, 'kind': kind, 'sources': ['INSPECTION']}
        self.raw['sections']['cover']['image'] = image('cover-frame.png', 'Схема залога из акта осмотра')
        self.raw['sections']['project']['fields']['purpose'] = self.fact('Новый дом на участке :402')
        house = self.raw['properties'][0]
        house['name'] = 'Готовый залоговый дом'
        house['fields']['cadastral'] = self.fact('00:00:0000000:401')
        house['photos'] = [
            image('inspection.png', 'Схема залогового дома из акта осмотра'),
            image('detail.png', 'Схема залогового дома из акта осмотра'),
        ]
        self.raw['properties'].append({
            'id': 'land', 'name': 'Участок под залогом',
            'fields': {'cadastral': self.fact('00:00:0000000:400')},
            'photos': [image('inspection.png', 'Участок на схеме осмотра', 'inspection')],
        })
        self.raw['properties'].append({
            'id': 'future', 'name': 'Проектный участок',
            'fields': {'cadastral': self.fact('00:00:0000000:402')},
            'photos': [image('inspection.png', 'Схема будущего дома')],
        })
        person = self.raw['persons'][1]
        person.update(roles=['Заёмщик', 'Подписант', 'Залогодатель'],
                      identifier=self.fact('000000000004'))
        self.raw['persons'] = [person]
        submitted = deepcopy(self.raw)
        reader, _ = self.result()
        self.assertEqual(self.raw, submitted)

        pages = [' '.join(page.extract_text().split()) for page in reader.pages]
        cover = pages[0]
        for label in ('Учебный Участник', 'Заёмщик, Подписант, Залогодатель', '000000000004'):
            self.assertIn(label, cover)
        self.assertNotIn('Схема залога из акта осмотра', cover)
        self.assertFalse(reader.pages[0].images)
        self.assertEqual(sum('Участники сделки' in page for page in pages), 1)

        house_index = next(i for i,page in enumerate(pages) if 'Схема залогового дома из акта осмотра' in page)
        self.assertEqual(len(reader.pages[house_index].images), 2)
        self.assertNotIn('Проектная визуализация', pages[house_index])
        land_index = next(i for i,page in enumerate(pages) if 'Схема осмотра в фототаблице' in page)
        self.assertIn('00:00:0000000:400', pages[land_index])
        link, = reader.pages[land_index]['/Annots']
        self.assertEqual(link.get_object()['/Dest'][0].idnum,
                         reader.pages[house_index].indirect_reference.idnum)
        self.assertFalse(any('Участок на схеме осмотра' in page for page in pages))
        self.assertTrue(any('Проектная визуализация' in page and 'Схема будущего дома' in page for page in pages))
        for parcel in (':400', ':401', ':402'):
            self.assertIn(parcel, ' '.join(pages))

        checks, = [page for page in pages if 'Проверка участника' in page]
        for index, (key, label) in enumerate(ROUTES['person'], 1):
            if key == 'extra_report':
                self.assertNotIn(label, checks)
            else:
                self.assertIn(f'{index}. {label}', checks)

    def test_cover_names_presented_documents_and_retains_old_and_empty_inputs(self):
        cover = self.raw['sections']['cover']
        cover['documents'] = [self.fact('Прежняя запись о документах')]
        reader, _ = self.result()
        self.assertIn('Прежняя запись о документах', reader.pages[0].extract_text())
        cover['presented_documents'] = []
        reader, _ = self.result()
        self.assertIn('Документы Заключение —', ' '.join(reader.pages[0].extract_text().split()))
        self.assertNotIn('Прежняя запись о документах', reader.pages[0].extract_text())

        self.raw['sources'].extend([
            {'id': 'BANK-A', 'title': 'Банковская выписка', 'locator': 'Учебная выписка, счёт …0041'},
            {'id': 'BANK-B', 'title': 'Банковская выписка', 'locator': 'Учебная выписка, счёт …0042'},
        ])
        cover['presented_documents'] = [
            {'source': 'D01', 'title': 'Предложение по финансированию'},
            {'source': 'BANK-A', 'title': 'Банковская выписка по счёту …0041', 'issuer': 'Банк «Макетный»'},
            {'source': 'BANK-B', 'title': 'Банковская выписка по счёту …0042', 'issuer': 'Банк «Макетный»'},
            {'source': 'BKI-DEMO', 'title': 'Кредитный отчёт заёмщика'},
        ]
        normalized = normalize(self.raw)
        self.assertEqual(normalize(normalized), normalized)
        self.assertEqual(normalized['sections']['cover']['presented_documents'][-1]['issuer'], 'Учебное БКИ')
        reader, _ = self.result()
        text = ' '.join(reader.pages[0].extract_text().split())
        for line in ('Предложение по финансированию', 'Банковская выписка по счёту …0041 · Банк «Макетный»',
                     'Банковская выписка по счёту …0042 · Банк «Макетный»',
                     'Кредитный отчёт заёмщика · Учебное БКИ'):
            self.assertIn(line, text)
        for hidden in ('Прежняя запись о документах', 'BANK-A', 'BKI-DEMO', 'Учебная выписка, счёт'):
            self.assertNotIn(hidden, text)

    def test_presented_documents_require_unique_sources_and_plain_names(self):
        cover = self.raw['sections']['cover']
        accepted = {'source': 'D01', 'title': 'Предложение по финансированию'}
        for invalid in (
                [{**accepted, 'source': 'UNKNOWN'}],
                [accepted, accepted],
                [{**accepted, 'title': 'Предложение [D01]'}],
                [{**accepted, 'title': 'См. https://example.test/internal'}],
                [{'source': 'BKI-DEMO', 'title': 'Кредитный отчёт', 'issuer': 'Другое бюро'}]):
            with self.subTest(invalid=invalid):
                cover['presented_documents'] = invalid
                with self.assertRaisesRegex(ReportError, 'cover.presented_documents'):
                    normalize(self.raw)

    def test_long_cover_documents_continue_without_truncating_names(self):
        documents = []
        for index in range(1, 71):
            ref = f'DOC-{index}'
            title = f'Заключение по исполнению контракта, учебный экземпляр № {index:03}'
            self.raw['sources'].append({'id': ref, 'title': title, 'locator': 'Учебная папка, страница 1'})
            documents.append({'source': ref, 'title': title})
        self.raw['sections']['cover']['presented_documents'] = documents
        reader, _ = self.result()
        pages = [' '.join(page.extract_text().split()) for page in reader.pages]
        self.assertIn('Продолжение списка документов', pages[0])
        self.assertIn('№ 001', pages[0])
        self.assertIn('Финансовый отчёт', pages[0])
        self.assertIn('Документы · продолжение', pages[1])
        self.assertNotIn('№ 070', pages[0])
        cover_section = ' '.join(pages[:next(i for i, page in enumerate(pages) if 'На что привлекают деньги' in page)])
        for document in documents:
            self.assertEqual(cover_section.count(document['title']), 1)
        link = reader.pages[0]['/Annots'][0].get_object()['/Dest'][0]
        self.assertEqual(link.idnum, reader.pages[1].indirect_reference.idnum)

    def test_installed_copy_needs_no_checkout_or_home_documents(self):
        target=self.base/'isolated skill';shutil.copytree(SKILL,target,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        raw=deepcopy(self.raw);raw['mode']='financial'
        src=self.base/'input.json';src.write_text(json.dumps(raw,ensure_ascii=False))
        result=subprocess.run([sys.executable,str(target/'scripts/render_report.py'),str(src),str(self.out),*archive_args(src)],cwd=self.base,
                              env={**os.environ,'PYTHONPATH':'','HOME':str(self.base/'empty-home')},capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(len(pypdf.PdfReader(self.out).pages),1)

    def test_preserved_ip_form_renders_one_page_and_uses_registry(self):
        native=json.loads((SKILL/'modules/financial/assets/report/ip-investor-one-page-3.2.input.json').read_text())
        raw=deepcopy(self.raw);raw['mode']='financial';raw['as_of']=native['assessment_date'];raw['subject']=native['borrower_name']
        raw['sources']=[{'id':s['id'],'title':s['file'],'locator':s['locator'],'document_date':'2026-11-01',
                        'obtained_at':'2026-11-04T12:00:00+03:00'} for s in native['sources']]
        raw['sections']={'financial':{'kind':'ip','ip_input':native}};raw.pop('properties');raw.pop('persons');raw.pop('methodology')
        reader,text=self.result(raw)
        self.assertEqual(len(reader.pages),1);self.assertIn('Анализ финансового состояния',text)
        self.assertIn('ВБетон',text)
        self.assertNotIn('Выплаты по займам не разделены',text)
        self.assertNotIn('Выручка: денежные оплаты',text)
        self.assertNotIn('по имеющимся данным',text)
        other = deepcopy(raw)
        native = other['sections']['financial']['ip_input']
        native['conclusions'][0]['text'] = 'ВНУТРЕННЕЕ ЗАМЕЧАНИЕ'
        other['requested_qualifications'] = ['Условия расчёта приведены на 17 ноября.']
        reader,text=self.result(other)
        self.assertEqual(len(reader.pages),2)
        self.assertIn('Условия расчёта приведены на 17 ноября.',reader.pages[1].extract_text())
        self.assertNotIn('ВНУТРЕННЕЕ ЗАМЕЧАНИЕ',text)
        raw['sources']=raw['sources'][:1]
        with self.assertRaises(ReportError):normalize(raw)

    def test_ip_without_documents_is_one_page_and_does_not_invent_numbers(self):
        self.raw['mode']='financial';self.raw['sections']={'financial':{'kind':'ip'}}
        reader,text=self.result()
        self.assertEqual(len(reader.pages),1)
        for term in ('Денежные потоки','История ВБетон','Календарный план'):
            self.assertIn(term,text)
        self.assertNotIn('0 млн',text);self.assertNotIn('Проанализировано 0 операций',text)
        self.assertNotIn('12000000',text)

    def test_tranche_chart_uses_numeric_points_and_direct_labels(self):
        self.raw['mode']='property'
        self.raw['properties'][0]['debt_chart']=[{'date':self.fact(d),'debt':self.fact(v),
             'market':self.fact(20000000),'pledge':self.fact(15000000)} for d,v in
             [('2026-10-01',5000000),('2026-11-01',10000000),('2026-11-17',11000000)]]
        _,text=self.result();self.assertIn('Рыночная оценка 20,00 млн ₽',text);self.assertIn('Долг 11,00 млн ₽',text)
        self.raw['properties'][0]['debt_chart'][1]['debt']['value']='10000000'
        with self.assertRaises(ReportError):normalize(self.raw)

    def test_continuation_keeps_same_person_without_status(self):
        self.raw['mode']='borrower';reader,text=self.result()
        for page in reader.pages:
            text=page.extract_text()
            self.assertNotIn('Недостаточно данных',text)
            if 'продолжение' in text:
                self.assertTrue('ООО «Пример Демо»' in text or 'Учебный Участник' in text)

    def test_bureau_date_stays_clickable_without_technical_citation_or_attachment(self):
        self.raw['mode']='financial';self.raw['sources'][1]['url']='https://example.org/source'
        reader,text=self.result()
        links=[ref.get_object().get('/A',{}).get('/URI') for page in reader.pages for ref in page.get('/Annots',[])]
        self.assertIn('https://example.org/source',links)
        self.assertNotIn('[BKI-DEMO]',text)
        self.assertFalse(reader.attachments)

    def test_cli_rejects_duplicate_keys_and_nan_preserving_pdf(self):
        from render_report import load_json
        path=self.base/'bad.json'
        for content in ('{"mode":"financial","mode":"full"}','{"value":NaN}'):
            path.write_text(content)
            with self.assertRaises(ReportError):load_json(path)
        self.out.write_bytes(b'old PDF')
        result=subprocess.run([sys.executable,str(SCRIPTS/'render_report.py'),str(path),str(self.out)],
                              cwd=self.base,capture_output=True,text=True)
        self.assertEqual(result.returncode,2);self.assertEqual(self.out.read_bytes(),b'old PDF')

    def test_render_cannot_overwrite_image_alias_or_non_pdf_destination(self):
        img=self.base/'source.png';Image.new('RGB',(30,20),'white').save(img)
        self.raw['sections']['cover']['image']={'path':str(img),'caption':'Учебный проект','kind':'render','sources':['D01']}
        os.link(img,self.out);before=img.read_bytes()
        with self.assertRaises(ReportError):render(self.raw,self.out,base_dir=self.base)
        self.assertEqual(img.read_bytes(),before)
        with self.assertRaises(ReportError):render(self.raw,self.base/'not-pdf.json')

    def test_normalized_collection_input_can_be_rendered_again(self):
        self.raw['mode']='borrower';normalized=normalize(self.raw)
        self.assertEqual(normalize(normalized),normalized)
        reader,text=self.result(normalized);self.assertIn('Проверка участника',text)

    def test_core_composition_keeps_cards_scenarios_milestones_and_monthly_graph(self):
        reader,text=self.result()
        pages=[p.extract_text() for p in reader.pages]
        appendix=next(i for i,t in enumerate(pages) if 'Основания оценки стоимости' in t)
        core='\n'.join(pages[:appendix])
        self.assertGreaterEqual(appendix,7)
        self.assertEqual(core.count('Остаток при продаже в срок'), 1)
        for term in ('Погашение','Участники сделки','План работ и продажи',
                     'Остаток при продаже в срок','Среднее 6,10 млн ₽',
                     'Помесячные суммы и погашения','Срок'):
            self.assertIn(term,core)
        self.assertEqual(len([p for p in reader.pages if 'Среднее 6,10 млн ₽' in p.extract_text()]),1)

    def test_section_heading_stays_with_its_first_complete_table_row(self):
        self.raw['mode']='property';reader,text=self.result()
        for heading,next_text in [('Поправки по каждому аналогу','Аналог'),
                                 ('Медианы и итоговые сценарии','Показатель')]:
            pages=[p.extract_text() for p in reader.pages if heading in p.extract_text()]
            self.assertTrue(pages,heading)
            for page in pages:
                self.assertIn(next_text,page.split(heading,1)[1])
    def test_four_modes_only_render_the_explicitly_requested_paragraph(self):
        self.raw['report_notes'] = ['РАБОЧЕЕ ЗАМЕЧАНИЕ']
        self.raw['generated_at'] = '2026-11-17T10:00:00+03:00'
        self.raw['sections']['conclusion']['fields']['limitations'] = self.fact('ВНУТРЕННЕЕ ОГРАНИЧЕНИЕ')
        self.raw['sections']['conclusion']['fields']['requests'] = self.fact('ВНУТРЕННИЙ ДОЗАПРОС')
        self.raw['sections']['financial']['fields']['footnote'] = self.fact('СТАРАЯ СНОСКА')
        self.raw['properties'][0].setdefault('valuation',{}).setdefault('fields',{})['limitations'] = self.fact('ОГРАНИЧЕНИЕ ОЦЕНКИ')
        self.raw['persons'][0]['checks']['egrul'] = {
            'result': {**self.fact('СВЕДЕНИЕ ИЗ ДОКУМЕНТА'), 'status':'unverified', 'reason':'ВНУТРЕННЯЯ ПРИЧИНА'},
            'question': self.fact('РАБОЧИЙ ВОПРОС'),
        }
        hidden = ('РАБОЧЕЕ ЗАМЕЧАНИЕ', 'ВНУТРЕННЕЕ ОГРАНИЧЕНИЕ', 'ВНУТРЕННИЙ ДОЗАПРОС',
                  'СТАРАЯ СНОСКА', 'ОГРАНИЧЕНИЕ ОЦЕНКИ', 'ВНУТРЕННЯЯ ПРИЧИНА', 'РАБОЧИЙ ВОПРОС',
                  'Недостаточно данных', 'Не подтверждено', 'полный охват', 'Дата формирования', 'Источники', '[D01]', '[BKI-DEMO]')
        qualification = 'Объявление датировано 12 ноября.'
        for mode in ('financial', 'property', 'borrower', 'full'):
            with self.subTest(mode=mode):
                self.raw['mode'] = mode
                default = normalize(self.raw)
                reader, text = self.result(default)
                self.assertNotIn('Оговорки', text)
                if mode in {'borrower', 'full'}:
                    self.assertIn('СВЕДЕНИЕ ИЗ ДОКУМЕНТА', text)
                for item in hidden:
                    self.assertNotIn(item, text)
                def page_content(page):
                    return re.sub(r'(?m)^\d+ / \d+\n','',page.extract_text())
                pages = [page_content(page) for page in reader.pages]
                requested = {**default, 'requested_qualifications':[qualification]}
                updated, with_qualification = self.result(requested)
                self.assertEqual([page_content(p) for p in updated.pages[:-1]], pages)
                self.assertIn('Оговорки', updated.pages[-1].extract_text())
                self.assertEqual(with_qualification.count(qualification), 1)
                for item in hidden:
                    self.assertNotIn(item, with_qualification)
                self.assertEqual(normalize(requested)['report_notes'], ['РАБОЧЕЕ ЗАМЕЧАНИЕ'])
                self.assertEqual(normalize(requested)['sources'], default['sources'])
                self.assertEqual(normalize(requested)['data_status'], default['data_status'])

    def test_qualification_schema_rejects_switch_and_invalid_elements(self):
        for value in (True, False):
            with self.subTest(old_switch=value), self.assertRaisesRegex(ReportError, 'include_qualifications'):
                normalize({**self.raw, 'include_qualifications': value})
        for value in (None, True, 'Строка', [' '], [False], [{'text':'Примечание'}], ['Абзац\nДалее'], ['а'*2001]):
            with self.subTest(requested_qualifications=value), self.assertRaisesRegex(ReportError, 'requested_qualifications'):
                normalize({**self.raw, 'requested_qualifications': value})
        _, text = self.result({**self.raw, 'requested_qualifications': []})
        self.assertNotIn('Оговорки', text)

    def test_project_appendix_keeps_calculations_and_suppresses_generated_reasons(self):
        raw = json.loads((ROOT/'examples/project-return.json').read_text())
        terms = raw['project_return']
        terms['scenarios'][1]['sale_date'] = {'status':'missing','value':None,'sources':[],'reason':'РАБОЧАЯ ПРИЧИНА'}
        reader, text = self.result(raw)
        pages = [page.extract_text() for page in reader.pages]
        appendix = next(content for content in pages if 'Расчёт возврата по проектной сделке' in content)
        self.assertIn('436 900 ₽', appendix)
        self.assertIn('1 549 900 ₽', appendix)
        self.assertIn('—', appendix)
        for item in ('РАБОЧАЯ ПРИЧИНА', 'получение не гарантировано', 'Не подтверждены дата продажи',
                     'Не определены долг либо', 'Отсутствие результата проверки'):
            self.assertNotIn(item, text)
        self.assertEqual(normalize(raw)['project_return']['scenarios'][1]['sale_date']['reason'], 'РАБОЧАЯ ПРИЧИНА')

    def test_repeated_identical_input_is_deterministic(self):
        self.raw['mode']='financial';self.result();first=self.out.read_bytes();self.result()
        self.assertEqual(first,self.out.read_bytes())


if __name__=='__main__':unittest.main()
