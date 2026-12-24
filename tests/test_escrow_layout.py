"""Reproduce the escrow working form with generated synthetic evidence."""
from copy import deepcopy
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_collateral_chart import HAS_PDF

SKILL = Path(__file__).resolve().parents[1] / 'skills/borrower-scoring'
LAYOUT = '/working_copy/escrow_layout'
SCRIPTS = SKILL / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from report_publication import facts
from render_report import load_assets


@unittest.skipUnless(HAS_PDF, 'PDF runtime unavailable')
class EscrowLayoutTests(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        from reportlab.pdfgen.canvas import Canvas
        from openpyxl import Workbook

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input = self.root / 'input.json'
        self.agreed = self.root / 'agreed-inputs.json'
        self.pdf = self.root / 'report.pdf'
        self.layout = json.loads((SKILL / 'modules/full-report/examples/escrow-working-layout.json').read_text())
        self.raw = {'schema_version': 1, 'publication_version': 1, 'mode': 'full', 'demo': True,
                    'report_id': 'INTERNAL-DEMO-ESCROW', 'title': 'Учебный проект «Липа»',
                    'subject': 'Учебное ООО «Мастерская»', 'as_of': '2026-10-20'}
        self.checks = []
        self.calculation_files = []
        self.sources = []
        for label in ('APPLICATION', 'CONTRACT', 'EGRN', 'ACCOUNTS', 'STATEMENT'):
            path = self.root / (label.lower()+'.txt')
            path.write_text('Учебный подтверждающий документ '+label, encoding='utf-8')
            self.source(label, path, document_date='2026-10-11' if label == 'EGRN' else None)
        photo = self.root / 'photo.png'
        Image.new('RGB', (400, 300), '#d4e4ee').save(photo)
        self.source('PHOTO', photo)
        cover_image = {'path': photo.name, 'caption': 'Участок под индивидуальный дом',
                       'kind': 'photo', 'sources': ['PHOTO']}
        self.raw['properties'] = [{
            'id': 'property', 'name': 'Учебный участок',
            'fields': {'owner': self.fact('Учебное ООО «Мастерская»', 'EGRN'),
                       'area': self.fact(940, 'EGRN', unit='м²'),
                       'cadastral': self.fact('00:00:0000000:1', 'EGRN')},
            'photos': [cover_image],
        }]
        self.raw['persons'] = [{
            'id': 'borrower', 'name': 'Учебное ООО «Мастерская»', 'kind': 'legal',
            'roles': ['заёмщик'], 'identifier': self.fact('ИНН 1234567890', 'APPLICATION'),
        }]
        self.raw['sections'] = {
            'cover': {'image': cover_image, 'presented_documents': [
                {'source': 'APPLICATION', 'title': 'Анкета заёмщика'},
                {'source': 'CONTRACT', 'title': 'Договор подряда'},
            ]},
            'turnover': {'contracts': [{
                'contract_id': 'contract-a',
                'counterparty': self.fact('{{escrow:/contract-a}}', 'CONTRACT'),
                'amount': self.fact(1600000, 'CONTRACT', unit='₽'),
                'due': self.fact('2027-01-31', 'CONTRACT'),
            }]},
        }
        self.raw['escrow'] = {'numbers': {'contract-a': 1}, 'private_terms': ['Учебный заказчик']}

        workbook = Workbook()
        for row in [
            [None, 'ИНН', '1234567890'],
            [None, 'Дата проверки: 11 октября 2026 года'],
            [None, 'Шаг', 'Источник', 'Результат', 'Ответ'],
            [None, 1, 'ФССП', 'Совпадений не найдено'],
            [None, 2, 'Арбитражные суды', 'Учебное дело'],
        ]:
            workbook.active.append(row)
        checks_file = self.root / 'checks.xlsx'
        workbook.save(checks_file)
        workbook.close()
        self.source('CHECKS', checks_file)

        load_assets()
        credit_file = self.root / 'credit.pdf'
        canvas = Canvas(str(credit_file))
        for lines in [
            ['ОБЪЕДИНЕННОЕ КРЕДИТНОЕ БЮРО 11 октября 2026'], ['Учебный документ'],
            ['ИНН 1234567890 Худший статус платежа 1 1 0 100 ₽ 90 ₽ 0 ₽',
             'Активные обязательства с негативом Факты Просроченная задолженность 0 0'],
            ['Учебный документ'],
            ['Заемщик 100 ₽ 01.01.2026 01.01.2027 Номер сделки Кредитор',
             'Тип Общая задолженность Просроченная задолженность DEMO Банк Договор займа (кредита) 90 ₽ 0 ₽'],
        ]:
            canvas.setFont('Body', 9)
            for i, line in enumerate(lines):
                canvas.drawString(20, 800-i*12, line)
            canvas.showPage()
        canvas.save()
        self.source('CREDIT', credit_file, title='Учебный отчёт ОКБ', document_date='2026-10-11',
                    credit_report={'bureau': 'ОКБ', 'person_id': 'borrower'})
        rows = []
        for i in range(12):
            month = date(2025, 10+i, 1) if i < 3 else date(2026, i-2, 1)
            rows.extend([['S', 1, 2*i+1, month.isoformat(), 'A', 'in', 5_500_000],
                         ['S', 1, 2*i+2, month.isoformat(), 'A', 'out', 2_500_000]])
        ledger = self.root / 'ledger.json'
        ledger.write_text(json.dumps(rows), encoding='utf-8')
        self.source('LEDGER', ledger)
        self.raw['sources'] = self.sources
        self.raw['working_copy'] = {
            'request': {'amount': self.fact(1240000, 'APPLICATION', unit='₽'),
                        'months': self.fact(5, 'APPLICATION', unit='мес.'),
                        'repayment': self.fact('В конце срока', 'APPLICATION')},
            'register': {key: self.fact(value, 'CONTRACT', unit=('%' if key in {'share','commission'} else '₽'))
                         for key,value in {'amount':1272000, 'basis':1200000, 'commission':6, 'escrow_total':1600000,
                                           'share':75, 'first':900000, 'second':300000, 'third':72000.5}.items()},
            'accounts': {'2025': {key:self.fact(value,'ACCOUNTS',unit='₽') for key,value in
                                  {'revenue':2500000, 'net_profit':410000}.items()}},
            'balances': {key: self.fact(value, 'ACCOUNTS', unit='₽', as_of='2026-09-30')
                         for key,value in {'sales':615000, 'vat':12000, 'debt':370000, 'detail':350000}.items()},
            'allocations': [
                {'item': self.fact('Фундамент', 'CONTRACT'), 'amount': self.fact(900000, 'CONTRACT', unit='₽')},
                {'item': self.fact('Кровля', 'CONTRACT'), 'amount': self.fact(300000, 'CONTRACT', unit='₽')},
            ],
            'documents': {'checks': ['CHECKS'], 'credit': ['CREDIT'], 'ledger': 'LEDGER', 'statements': {'S':'STATEMENT'}},
            'escrow_layout': self.layout,
        }

    def source(self, label, file, **details):
        digest = sha256(file.read_bytes()).hexdigest()
        self.calculation_files.append({'path': file.name, 'sha256': digest})
        self.sources.append({'id': label, 'title': 'Учебный источник '+label, 'locator': file.name,
                             'revision': digest, **details})

    @staticmethod
    def fact(value, source, **other):
        return {'status': 'confirmed', 'value': value, 'sources': [source], **other}

    def write(self):
        checks = [self.check('/escrow', self.raw['escrow']),
                  self.check('/working_copy/documents', self.raw['working_copy']['documents']),
                  self.check(LAYOUT, self.layout)]
        checks += [self.check(path, entry) for path, entry in facts(self.raw) if entry['status']=='confirmed']
        self.input.write_text(json.dumps(self.raw, ensure_ascii=False), encoding='utf-8')
        self.agreed.write_text(json.dumps({'schema_version':1, 'checks':checks,
                                          'calculation_files':self.calculation_files}, ensure_ascii=False), encoding='utf-8')

    @staticmethod
    def check(path, value):
        return {'path': path, 'value': value, 'decision': 'Учебная фиксация исходного значения'}

    def run_report(self, *args, error=None):
        result = subprocess.run([sys.executable, str(SCRIPTS/'render_report.py'), str(self.input), str(self.pdf), *args],
                                text=True, capture_output=True, timeout=60)
        if error is not None:
            self.assertEqual(result.returncode, 2, result.stdout+result.stderr)
            self.assertIn(error, result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        return json.loads(result.stdout)

    def test_synthetic_input_draws_eight_pages_and_changes_with_pledge(self):
        from pypdf import PdfReader

        self.write()
        result = self.run_report()
        self.assertEqual(result['pages'], 8)
        self.assertTrue({'funding_amount_mismatch','tranche_total_mismatch'} <= {w['code'] for w in result['warnings']})
        reader = PdfReader(self.pdf)
        page = lambda i: ' '.join(reader.pages[i].extract_text().split())
        for marker, index in [('1 460 000 ₽',0), ('00:00:0000000:1',2), ('А00-102/2026',4),
                              ('Небанковский долг',5), ('Кредитная история',5),
                              ('Залоговая стоимость 1 460 000 ₽',6), ('31.01.2027',7)]:
            self.assertIn(marker, page(index))
        self.assertNotIn(self.raw['report_id'], ' '.join(page(i) for i in range(8)))
        self.assertIsNotNone(reader.pages[0].get('/Annots'))
        self.assertIn('· стр. 5', page(0))
        previous = sha256(self.pdf.read_bytes()).hexdigest()
        self.run_report('--final', error='рабочей редакции')
        self.assertEqual(sha256(self.pdf.read_bytes()).hexdigest(), previous)

        self.layout['collateral']['pledge_value'] = 1_550_000
        self.pdf = self.root/'updated.pdf'
        self.write()
        self.run_report()
        a = reader.pages[6].get_contents().get_data()
        self.assertNotEqual(a, PdfReader(self.pdf).pages[6].get_contents().get_data())

        self.raw['properties'][0]['photos'] *= 15
        self.pdf = self.root/'long-album.pdf'
        self.write()
        self.run_report()
        replay = PdfReader(self.pdf)
        party_index = next(i for i, p in enumerate(replay.pages) if 'Стороны сделки' in p.extract_text())
        self.assertGreater(party_index, 4)
        self.assertIn('· стр. '+str(party_index+1), ' '.join(replay.pages[0].extract_text().split()))
        targets = {ref.get_object()['/Dest'][0].idnum for ref in replay.pages[0]['/Annots']}
        self.assertIn(replay.pages[party_index].indirect_reference.idnum, targets)

    def test_tampering_private_labels_and_incomplete_layout_fail(self):
        self.write()
        copy = deepcopy(self.raw)
        copy['working_copy']['escrow_layout']['collateral']['pledge_value'] += 1
        self.input.write_text(json.dumps(copy, ensure_ascii=False), encoding='utf-8')
        self.run_report(error='Изменено согласованное значение')
        self.layout['pages']['photos']['subtitle'] = 'Учебный заказчик'
        self.write()
        self.run_report(error='данные заказчика')
        self.layout['pages']['photos']['subtitle'] = 'Учебные фотографии'
        self.layout['lawsuits'].append(deepcopy(self.layout['lawsuits'][0]))
        self.write()
        self.run_report('--preflight', error='Повтор или пустой номер')
        self.assertFalse(self.pdf.exists())
