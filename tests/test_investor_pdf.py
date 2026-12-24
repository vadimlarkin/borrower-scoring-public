"""Investor PDF layout, independent from the evidence-import and calculation tests."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest

try:
    from PIL import Image
    from pypdf import PdfReader
    from reportlab.pdfgen.canvas import Canvas
    HAS_PDF = True
except ImportError:
    HAS_PDF = False

SCRIPTS = Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/scripts'
sys.path.insert(0, str(SCRIPTS))
if HAS_PDF:
    from investor_pdf import build, checked_financial_sheet
    from render_report import example, W, H, load_assets
    from report_schema import normalize, ReportError


def words(text):
    return ' '.join(text.split())


@unittest.skipUnless(HAS_PDF, 'PDF dependencies are not installed')
class InvestorPdfTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.base = Path(self.folder.name)
        self.raw = example()

    def prepare(self):
        data = normalize(self.raw)
        data['investor_view'] = {'persons': {
            person['id']: {'organizations': [], 'checks': [
                {'key':'bki_overdue','label':'Просрочка по БКИ','display':'0 ₽',
                 'date':data['as_of'],'scope':'По ИНН'}]}
            for person in data['persons']}, 'hidden': []}
        return data

    def fact(self, value, unit=None):
        result = {'status': 'confirmed', 'value': value, 'sources': ['D01']}
        if unit:
            result['unit'] = unit
        return result

    def pdf(self, data):
        previous = deepcopy(data)
        output = build(data, self.base)
        self.assertEqual(data, previous)
        return PdfReader(BytesIO(output), strict=True)

    def navigation(self, pdf):
        self.assertFalse(pdf.attachments)
        destinations = [pdf.get_destination_page_number(bookmark) for bookmark in pdf.outline]
        self.assertEqual(sorted(destinations), destinations)
        self.assertEqual(set(destinations), set(range(len(pdf.pages))))
        texts = [words(page.extract_text()) for page in pdf.pages]
        for index, text in enumerate(texts, 1):
            self.assertIn(f'стр. {index} / {len(texts)}', text)
            self.assertNotIn('Основания оценки стоимости', text)
            self.assertNotIn('Действующие обязательства', text)
            self.assertNotIn('Поступления и расчёты', text)
            self.assertNotIn('Погашение займа', text)
        links = [annotation.get_object() for annotation in pdf.pages[0].get('/Annots', [])]
        self.assertEqual(len(links), 2)
        targets = [pdf.get_page_number(link['/Dest'][0].get_object()) for link in links]
        self.assertIn('Финансовый отчёт', texts[targets[0]])
        self.assertIn('Результаты проверки', texts[targets[1]])
        self.assertTrue(all(0 <= target < len(pdf.pages) for target in targets))
        return texts

    def test_composition_keeps_objects_participants_and_finance_in_order(self):
        data = self.prepare()
        data['sections']['cover']['fields']['security_terms'] = self.fact('Снятие залога после полного исполнения обязательств.')
        pdf = self.pdf(data)
        self.assertLess(len(pdf.pages), len(pdf.outline))
        texts = self.navigation(pdf)
        self.assertIn('Ставка по займу',texts[0])
        self.assertIn('Снятие залога после полного исполнения обязательств.',texts[0])
        self.assertIn('Финансирование проекта', texts[1])
        self.assertIn('Предмет залога', texts[2])
        self.assertIn('Участники сделки', texts[2])
        self.assertIn('Финансовый отчёт', texts[3])
        self.assertEqual(texts[-1].count('Результаты проверки'), 2)
        self.assertTrue(all(person['name'] in texts[-1] for person in data['persons']))
        self.assertNotIn('Повышенная ставка', ' '.join(texts))
        self.assertNotIn(data['report_id'], ' '.join(texts))

    def test_package_chart_precedes_participants_and_moves_both_links(self):
        data = self.prepare()
        for index in (2, 3):
            item = deepcopy(data['properties'][0])
            item.update(id=f'asset{index}', name=f'Объект {index}')
            data['properties'].append(item)
        data['project_return'] = {'valuations': {
            'market': self.fact(24000000), 'pledge': self.fact(16800000)}}
        data['sections']['cover']['fields']['term'] = self.fact(2, 'мес.')
        data['sections']['project']['coverage'] = [
            dict(month=self.fact(i), before=self.fact(before, '₽'),
                 plan=self.fact(plan, '₽'), late=self.fact(late, '₽'))
            for i, (before, plan, late) in enumerate([
                (0, 8000000, 8000000), (8100000, 12000000, 12000000),
                (12200000, 0, 12200000), (0, 0, 12500000)])]
        texts = self.navigation(self.pdf(data))
        self.assertEqual([i for i, text in enumerate(texts, 1)
                          if 'Долг и стоимость залога' in text], [5])
        self.assertEqual(texts[2].count('Предмет залога'), 2)
        self.assertIn('Объект 3', texts[3])
        self.assertIn('При просрочке', texts[4])
        self.assertIn('Участники сделки', texts[4])
        self.assertIn('Финансовый отчёт', texts[5])
        self.assertIn('Результаты проверки', texts[-1])

    def test_second_configuration_changes_amounts_roles_and_photo_pages(self):
        self.raw['sections']['cover']['fields']['amount'] = self.fact(1200000, '₽')
        self.raw['persons'] = self.raw['persons'][:1]
        self.raw['persons'][0]['roles'] = ['заёмщик']
        first = self.raw['properties'][0]
        second = deepcopy(first)
        second['id'] = 'another-property'
        second['name'] = 'Объект с названием, которое должно полностью помещаться в строках заголовка и закладки'
        second['fields']['address'] = self.fact('Учебный адрес другого объекта')
        second['fields']['pledge_value'] = self.fact(1234567, '₽')
        first['fields']['pledge_value'] = self.fact(1000000, '₽')
        self.raw['properties'] = [first, second]
        second['photos'] = []
        for idx in range(10):
            name = f'photo-{idx}.png'
            dimensions = (1000,130) if idx % 3 == 0 else (120,900) if idx % 3 == 1 else (480,360)
            Image.new('RGB', dimensions, (20*idx, 90, 130)).save(self.base/name)
            second['photos'].append({'path':name,'kind':'photo','sources':['D01'],
                                     'caption':f'Проверочный снимок {idx:02d}. '+('Подпись. '*6)})
        data = self.prepare()
        person = data['persons'][0]
        data['investor_view']['persons'][person['id']]['checks'] = [
            {'key':'bki_overdue','label':'Просрочка по БКИ','display':'0 ₽','date':data['as_of'],'scope':'По ИНН'}]
        # A recorded market valuation and an absent model value are distinct.
        fields = data['properties'][1]['fields']
        fields['market_value'] = {'value':None,'status':'missing','sources':[]}
        fields['valuation_date'] = self.fact('2026-01-03')
        fields['reported_market_value'] = self.fact(1440000, '₽')
        fields['reported_valuation_date'] = self.fact('2026-01-05')
        pdf = self.pdf(data)
        texts = self.navigation(pdf)
        self.assertGreater(len(pdf.pages),7)
        self.assertIn('1,2 млн ₽',texts[0])
        self.assertIn('2 234 567 ₽',texts[0])
        self.assertNotIn('поручитель',texts[0].lower())
        self.assertIn('1 440 000 ₽',' '.join(texts))
        self.assertIn('05.01.2026',' '.join(texts))
        self.assertNotIn('03.01.2026',' '.join(texts))
        captions = [f'Проверочный снимок {idx:02d}' for idx in range(10)]
        photo_pages = []
        for caption in captions:
            indices = [index for index,text in enumerate(texts) if caption in text]
            self.assertEqual(len(indices),1)
            self.assertIn(second['name'],texts[indices[0]])
            photo_pages += indices
        self.assertGreater(len(set(photo_pages)),1)
        # PDF image XObjects retain both dimensions, without adding cropped assets.
        images = [image.image.size for index in set(photo_pages) for image in pdf.pages[index].images]
        self.assertIn((1000,130),images)
        self.assertIn((120,900),images)
        self.assertIn('0 ₽',texts[-1])

    def test_plan_amount_and_term_keep_their_own_sources_and_dates(self):
        data = self.prepare()
        fields = data['sections']['project']['fields']
        fields['planned_amount'] = {**self.fact(2100000,'₽'),'as_of':'2026-01-05'}
        fields['planned_term'] = {**self.fact('7 месяцев'),'as_of':'2026-01-06'}
        pdf = self.pdf(data)
        text = words(pdf.pages[1].extract_text())
        self.assertIn('Финансовый план заёмщика от 05.01.2026',text)
        self.assertIn('Финансовый план заёмщика от 06.01.2026',text)
        self.assertIn('2,1 млн ₽',text)
        self.assertIn('7 месяцев',text)
        self.assertNotIn('—',text)

    def test_verified_financial_sheet_requires_hash_subject_date_and_single_a4(self):
        data = self.prepare()
        data['subject'] = 'Synthetic borrower'
        data['persons'][0]['identifier'] = self.fact('ИНН 123456789012')
        load_assets()
        path = self.base/'financial.pdf'
        c = Canvas(str(path),pagesize=(W,H))
        c.setFont('Body', 10)
        c.drawString(30, 780, 'ОБРАЗЕЦ / УСЛОВНЫЕ ДАННЫЕ / '+data['as_of'])
        c.drawString(30, 750, data['subject']+', ИНН 123456789012')
        c.save()
        ref = {'path':path.name,'sha256':sha256(path.read_bytes()).hexdigest(),
               'subject':data['subject'],'as_of':data['as_of']}
        self.assertEqual(checked_financial_sheet(data,ref,self.base),path.read_bytes())
        with self.assertRaises(ReportError):
            checked_financial_sheet(data,{**ref,'subject':'Other subject'},self.base)
        with self.assertRaises(ReportError):
            checked_financial_sheet(data,{**ref,'as_of':'2099-12-31'},self.base)
        with self.assertRaises(ReportError):
            checked_financial_sheet(data,{**ref,'as_of':'2000-01-01'},self.base)
        other = deepcopy(data)
        other['persons'][0]['identifier'] = self.fact('ИНН 123456789013')
        with self.assertRaisesRegex(ReportError,'ИНН заёмщика в финансовом листе'):
            checked_financial_sheet(other,ref,self.base)
        c = Canvas(str(path),pagesize=(W,H))
        c.setFont('Body',10)
        c.drawString(30,750,data['subject']+', ИНН 123456789013 / '+data['as_of'])
        c.drawString(30,720,'Кредитор: ИНН 123456789012')
        c.save()
        with self.assertRaisesRegex(ReportError,'ИНН заёмщика в финансовом листе'):
            checked_financial_sheet(data,{**ref,'sha256':sha256(path.read_bytes()).hexdigest()},self.base)
        c = Canvas(str(path),pagesize=(W,H))
        c.setFont('Body',10)
        c.drawString(30,780,'ФИНАНСОВЫЙ АНАЛИЗ / 01.01.2000')
        c.drawString(30,750,data['subject']+', ИНН 123456789012')
        c.drawString(30,720,'Кредитный отчёт от '+data['as_of'])
        c.save()
        with self.assertRaisesRegex(ReportError,'Дата среза в финансовом листе'):
            checked_financial_sheet(data,{**ref,'sha256':sha256(path.read_bytes()).hexdigest()},self.base)
        c = Canvas(str(path),pagesize=(W,H))
        for name in ('First','Second'):
            c.drawString(30,750,name)
            c.showPage()
        c.save()
        with self.assertRaises(ReportError):
            checked_financial_sheet(data,ref,self.base)
        with self.assertRaises(ReportError):
            checked_financial_sheet(data,{**ref,'sha256':sha256(path.read_bytes()).hexdigest()},self.base)


if __name__ == '__main__':
    unittest.main()
