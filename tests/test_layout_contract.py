"""Synthetic cases for the investor stamp and its PDF-level verification."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_investor_pdf import HAS_PDF, words

SCRIPTS = Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/scripts'
sys.path.insert(0, str(SCRIPTS))
if HAS_PDF:
    from PIL import Image
    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfgen.canvas import Canvas
    from investor_pdf import build, check_rendered_pdf, expected_sections, verify_sequence
    from render_report import example, W, H, load_assets
    from report_schema import normalize, ReportError


@unittest.skipUnless(HAS_PDF, 'PDF dependencies are not installed')
class LayoutContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.raw = example()

    def fact(self, value, unit=None, **extra):
        result = {'status': 'confirmed', 'value': value, 'sources': ['D01'], **extra}
        if unit:
            result['unit'] = unit
        return result

    def prepared(self):
        data = normalize(self.raw)
        data['investor_view'] = {'persons': {
            person['id']: {'organizations': [], 'checks': [
                {'key':'bki_overdue','label':'Просрочка по БКИ','display':'0 ₽',
                 'date':data['as_of'],'scope':'По ИНН'}]} for person in data['persons']}, 'hidden': []}
        return data

    def pdf(self, data):
        unchanged = deepcopy(data)
        content = build(data, self.base)
        self.assertEqual(data, unchanged)
        return PdfReader(BytesIO(content), strict=True)

    def texts(self, pdf):
        return [words(page.extract_text()) for page in pdf.pages]

    def test_unsecured_working_ip_keeps_confirmed_amounts_and_documentary_zero(self):
        self.raw['properties'] = []
        self.raw['persons'] = self.raw['persons'][:1]
        self.raw['persons'][0].update(kind='ip', score=None)
        self.raw['publication_version'] = 1
        self.raw['sections']['financial'] = {
            'kind': 'ip',
            'cashflow': {'revenue': self.fact(1234567, '₽')},
            'current_debt': {'bank_principal': self.fact(0, '₽', as_of='2026-10-25')},
        }
        self.raw['working_copy'] = {
            'balances': {'payment': self.fact(345678, '₽', as_of='2026-10-31')},
        }
        data = self.prepared()
        pdf = self.pdf(data)
        texts = self.texts(pdf)
        self.assertEqual(len(pdf.pages), 4)
        self.assertEqual([entry.title for entry in pdf.outline], [data['title'], 'Финансирование проекта',
            'Участники сделки', 'Финансовый отчёт', 'Результаты проверки · '+data['persons'][0]['name']])
        self.assertNotIn('Залоговая стоимость', texts[0])
        finance = texts[pdf.get_destination_page_number(pdf.outline[3])]
        self.assertIn('Выручка 1 234 567 ₽', finance)
        self.assertIn('Банковские 0 ₽ 25.10.2026', finance)
        self.assertIn('Платёж 345 678 ₽ 31.10.2026', finance)
        self.assertNotIn('Небанковские', finance)
        self.assertNotIn('Подтверждённые финансовые показатели не представлены.', finance)
        self.assertTrue(all('РАБОЧАЯ РЕДАКЦИЯ' in text for text in texts))

    def test_financial_kind_inferred_only_from_unambiguous_ip_borrower(self):
        self.raw['sections']['financial'] = {}
        ip = self.raw['persons'][0]
        ip.update(kind='ip', score=None, roles=['заёмщик'])
        ip['checks'] = {}
        original = deepcopy(self.raw)
        from report_questionnaire import prepare_seed

        self.assertEqual(normalize(self.raw)['sections']['financial']['kind'], 'company')
        self.assertEqual(normalize(prepare_seed(self.raw))['sections']['financial']['kind'], 'ip')
        self.assertEqual(self.raw, original)
        self.raw['sections']['financial']['kind'] = 'company'
        self.assertEqual(normalize(prepare_seed(self.raw))['sections']['financial']['kind'], 'company')
        self.raw['sections']['financial'].pop('kind')
        ip['roles'] = ['созаёмщик']
        self.assertEqual(normalize(prepare_seed(self.raw))['sections']['financial']['kind'], 'company')
        ip['roles'] = ['borrower']
        self.raw['persons'][1]['roles'] = ['co-borrower']
        self.assertEqual(normalize(prepare_seed(self.raw))['sections']['financial']['kind'], 'company')
        self.raw['persons'][1]['roles'] = ['guarantor']
        self.raw['financial_receipt'] = {'schema_version': 1, 'sha256': 'a' * 64}
        self.assertNotIn('kind', prepare_seed(self.raw)['sections']['financial'])

    def test_missing_financial_evidence_has_no_empty_section_or_link(self):
        self.raw['properties'] = []
        self.raw['sections']['financial'] = {'kind': 'ip'}
        data = self.prepared()
        pdf = self.pdf(data)
        text = ' '.join(self.texts(pdf))
        self.assertNotIn('Финансовый отчёт', text)
        self.assertNotIn('Денежная выручка', text)
        self.assertEqual(len(pdf.pages[0]['/Annots']), 1)
        self.assertNotIn('Финансовый отчёт', [mark.title for mark in pdf.outline])

    def test_company_working_fallback_keeps_saved_year_and_document_totals(self):
        self.raw['publication_version'] = 1
        self.raw['sections']['financial'] = {'kind': 'company'}
        self.raw['working_copy'] = {'accounts': {'2025': {'revenue': self.fact(7654321, '₽')}}}
        data = self.prepared()
        pdf = self.pdf(data)
        finance = next(text for text in self.texts(pdf) if 'Бухгалтерская отчётность' in text)
        self.assertIn('Выручка 7 654 321 ₽ 2025', finance)

    def test_multiple_photo_objects_and_cover_continuation_keep_unique_destinations(self):
        first = self.raw['properties'][0]
        second = deepcopy(first)
        second.update(id='another', name='Второй учебный объект')
        self.raw['properties'].append(second)
        for idx in range(10):
            filename = f'photo-{idx}.png'
            Image.new('RGB', (250+idx*30, 600 if idx%2 else 160), (10*idx, 70, 120)).save(self.base/filename)
            item = first if idx < 2 else second
            item.setdefault('photos', []).append({'path': filename, 'kind': 'photo', 'sources': ['D01'],
                                                    'caption': f'Проверочный снимок {idx:02d}'})
        self.raw['sections']['cover']['documents'] = [self.fact(f'Условный документ {idx:03d}') for idx in range(34)]
        self.raw['requested_qualifications'] = ['По отдельному поручению включена согласованная оговорка.']
        data = self.prepared()
        pdf = self.pdf(data)
        texts = self.texts(pdf)
        titles = [entry.title for entry in pdf.outline]
        self.assertTrue(any(title.startswith(data['title']+' · продолжение') for title in titles))
        second_titles = [title for title in titles if second['name'] in title]
        self.assertGreater(len(second_titles), 1)
        for idx in range(10):
            index, = [i for i, text in enumerate(texts) if f'Проверочный снимок {idx:02d}' in text]
            self.assertTrue(any((first['name'] if idx < 2 else second['name']) in mark.title
                                and pdf.get_destination_page_number(mark) == index for mark in pdf.outline))
        self.assertIn('Оговорки по сделке', ' '.join(texts[:titles.index('Финансирование проекта')]))
        links = [annotation.get_object() for page, title in zip(pdf.pages, titles)
                 if title.startswith(data['title']) for annotation in page.get('/Annots', [])]
        self.assertEqual(len(links), 2)
        self.assertEqual([pdf.get_page_number(link['/Dest'][0].get_object()) for link in links],
                         [next(pdf.get_destination_page_number(mark) for mark in pdf.outline
                               if mark.title.startswith(title)) for title in ('Финансовый отчёт','Результаты проверки')])

    def test_photos_reproduce_across_directories_without_mixing_dimensions(self):
        first = self.base / 'original deal'
        second = self.base / 'moved deal'
        first.mkdir()
        second.mkdir()
        photo_specs = [('wide.png', (300, 200)), ('tall.png', (200, 300))]
        for name, dimensions in photo_specs + [('cover.jpg', (640, 360))]:
            Image.new('RGB', dimensions, (20, 70, 120)).save(first / name)
            (second / name).write_bytes((first / name).read_bytes())
        self.raw['properties'][0]['photos'] = [
            {'path': name, 'kind': 'photo', 'sources': ['D01'], 'caption': 'Кадр ' + name}
            for name, _ in photo_specs]
        self.raw['sections']['cover']['image'] = {
            'path': 'cover.jpg', 'kind': 'photo', 'sources': ['D01'], 'caption': 'Учебная обложка'}
        data = self.prepared()
        first_pdf = build(data, first)
        self.assertEqual(first_pdf, build(data, second))
        reader = PdfReader(BytesIO(first_pdf), strict=True)
        dimensions = set()
        for page in reader.pages:
            for ref in page['/Resources'].get('/XObject', {}).values():
                image = ref.get_object()
                if image.get('/Subtype') == '/Image':
                    dimensions.add((image['/Width'], image['/Height']))
        self.assertTrue({size for _, size in photo_specs} <= dimensions)
        self.assertIn((640, 360), dimensions)

    def native_sheet(self, data):
        load_assets()
        path = self.base/'native.pdf'
        c = Canvas(str(path), pagesize=(W, H))
        c.setFont('BodyBold', 7.5)
        c.drawRightString(559, H-33, 'ОБРАЗЕЦ / УСЛОВНЫЕ ДАННЫЕ / '+data['as_of'])
        c.setFont('BodyBold', 22)
        c.drawString(36, H-79, 'Анализ финансового состояния')
        c.setFont('Body', 10)
        c.drawString(36, H-100, data['subject']+', ИНН 123456789012')
        c.drawString(36, H-125, 'Документированная сумма: 1 845 321 ₽')
        c.save()
        return {'path':path.name, 'sha256':sha256(path.read_bytes()).hexdigest(),
                'subject':data['subject'], 'as_of':data['as_of']}

    def test_native_ip_keeps_content_with_visible_working_stamp_and_number(self):
        self.raw['publication_version'] = 1
        self.raw['working_copy'] = {}
        self.raw['persons'][0]['identifier'] = self.fact('ИНН 123456789012')
        data = self.prepared()
        data['sections']['financial']['investor_sheet'] = self.native_sheet(data)
        pdf = self.pdf(data)
        position = next(pdf.get_destination_page_number(mark) for mark in pdf.outline if mark.title == 'Финансовый отчёт')
        finance = self.texts(pdf)[position]
        self.assertIn('Документированная сумма: 1 845 321 ₽', finance)
        self.assertIn('ОБРАЗЕЦ / РАБОЧАЯ РЕДАКЦИЯ', finance)
        self.assertIn(f'{position+1} / {len(pdf.pages)}', finance)
        source = self.base/'native.pdf'
        self.assertEqual(sha256(source.read_bytes()).hexdigest(), data['sections']['financial']['investor_sheet']['sha256'])
        source.write_bytes(source.read_bytes()+b'\n')
        with self.assertRaisesRegex(ReportError, 'контрольная сумма'):
            build(data, self.base)

    def test_escrow_anonymous_contract_is_in_project_section(self):
        data = self.prepared()
        data['escrow'] = {'numbers': {'test': 2}, 'private_terms': ['Учебный заказчик']}
        data['sections']['turnover']['contracts'] = [{
            'counterparty': self.fact('Договор № 2'), 'amount': self.fact(1234567, '₽'),
            'received': self.fact(100000, '₽'), 'balance': self.fact(1134567, '₽'),
            'due': self.fact('2027-01-31'), 'contract_id': 'test',
        }]
        pdf = self.pdf(data)
        for title, text in zip((item.title for item in pdf.outline), self.texts(pdf)):
            if 'Договор № 2' in text:
                self.assertTrue(title.startswith('Финансирование проекта'))
                self.assertIn('1 234 567 ₽', text)
                self.assertNotIn('Учебный заказчик', text)
                break
        else:
            self.fail('Анонимизированный договор отсутствует в PDF')

    def test_sequence_rejects_split_section_and_wrong_continuation(self):
        sections = expected_sections(self.prepared(), False)
        entries = [{'key': key, 'title': title} for key, title, _ in sections]
        invalid = deepcopy(entries)
        invalid.insert(2, {**entries[0], 'title': entries[0]['title']+' · продолжение'})
        with self.assertRaisesRegex(ReportError, 'Продолжение раздела'):
            verify_sequence(invalid, sections)
        invalid = deepcopy(entries)
        invalid.insert(1, entries[0])
        with self.assertRaisesRegex(ReportError, 'заголовок'):
            verify_sequence(invalid, sections)

    def test_serialized_pdf_rejects_misrouted_link(self):
        data = self.prepared()
        with patch('investor_pdf.check_rendered_pdf', wraps=check_rendered_pdf) as checked:
            content = build(data, self.base)
        _, prepared, entries, sections, bookmarks, links, destinations = checked.call_args.args
        writer = PdfWriter(clone_from=BytesIO(content))
        writer.pages[0]['/Annots'][0].get_object()['/Dest'][0] = writer.pages[-1].indirect_reference
        output = BytesIO()
        writer.write(output)
        with self.assertRaisesRegex(ReportError, 'неверные переходы'):
            check_rendered_pdf(output.getvalue(), prepared, entries, sections, bookmarks, links, destinations)
