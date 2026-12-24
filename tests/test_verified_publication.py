"""Offline publication and replay through the normal user-facing commands."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from borrower_scoring.workflow import Workflow
import test_financial_page as finance_fixture
import test_verified_appraisal as appraisal_fixture
from test_workflow import plan, result
from report_fixtures import archive_args


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skills/borrower-scoring'
DAY = '2026-11-17'
RENDER = 'scripts/render_report.py'
RUNNER = 'modules/financial/scripts/run_local_analysis.py'


def put(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return path


def load(path):
    return json.loads(path.read_bytes())


def provenance(path, base):
    return {'path': path.relative_to(base).as_posix(), 'sha256': sha256(path.read_bytes()).hexdigest()}


def pages(path):
    from pypdf import PdfReader

    return [' '.join(page.extract_text().split()) for page in PdfReader(path).pages]


@unittest.skipUnless(appraisal_fixture.HAS_PDF, 'PDF runtime unavailable')
class VerifiedPublicationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.installed = self.root / 'installed'
        shutil.copytree(SKILL, self.installed, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))

    def run_cli(self, script, *arguments, expected=None, isolated=False):
        program = (self.installed if isolated else SKILL) / script
        process = subprocess.run([sys.executable, str(program), *map(str, arguments)], cwd=self.root,
                                 env={**os.environ, 'PYTHONPATH': '', 'HOME': str(self.root/'empty-home')},
                                 text=True, capture_output=True, timeout=25)
        self.assertEqual(process.returncode, 0 if expected is None else 2, process.stdout + process.stderr)
        if expected is None:
            return json.loads(process.stdout)
        self.assertIn(expected, process.stdout + process.stderr)

    def finance(self, mode='corporate', full=False):
        fixture = finance_fixture.FinancialPageTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        fixture.page_fixture(mode, full=full, complete=True)
        return fixture

    def appraisal(self, report_base):
        folder = report_base / 'appraisal'
        folder.mkdir()
        fixture = appraisal_fixture.VerifiedAppraisalTests()
        fixture.folder = folder
        fixture.model = fixture.house_input()
        fixture.model['as_of'] = DAY
        for comparable in fixture.model['comparables']:
            comparable['observed_on'] = DAY
        fixture.input_path = folder / 'appraisal-input.json'
        fixture.result_path = folder / 'appraisal-result.json'
        self.assertEqual(fixture.calculate()['totals']['realistic_price'], '9850000.00')
        raw = fixture.report('property')
        raw['as_of'] = DAY
        calculation = raw['properties'][0]['valuation']['verified_calculation']
        for descriptor in calculation.values():
            descriptor['path'] = 'appraisal/' + descriptor['path']
        return raw

    def checks(self, base, finance):
        def collector(participant, task, **options):
            coverage = {'complete': True, 'query': {'inn': participant['inn']},
                        'scope': {'registry': 'all'}, 'pages': 1}
            if task['step'] == 1:
                return result(options['evidence_dir'], coverage=coverage, status='ok',
                              summary='Посторонний итог: 99 совпадений',
                              records=[{'record_id': name, 'identity': 'confirmed'} for name in ('A', 'B')])
            if task['step'] > 2:
                coverage['complete'] = False
            return result(options['evidence_dir'], coverage=coverage,
                          status='no_data' if task['step'] == 2 else 'partial')
        proposed = plan(base)
        proposed['output_format'] = 'json'
        proposed['deal_id'] = finance.raw['report_id']
        proposed['participants'][0].update(id='borrower', name=finance.raw['subject'],
                                           inn=finance.case['borrower']['inn'], roles=['borrower'])
        path = base / 'collection'
        workflow = Workflow(path, collector=collector)
        workflow.confirm(workflow.create_plan(proposed)['plan_hash'])
        workflow.run()
        command = ['--run-dir', path, '--as-of', DAY]
        saved = self.run_cli('scripts/prepare_collection.py', *command, '--report-dir', base/'checked-reports')
        source = base/'checks-report.json'
        process = subprocess.run([sys.executable, str(SKILL/'scripts/prepare_collection.py'), *map(str, command),
                                  '--output', str(source), '--verified'], text=True, capture_output=True)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        return saved, load(source)

    def test_uncertain_evidence_is_not_published_as_a_fact(self):
        raw = {'schema_version': 1, 'publication_version': 1, 'report_id': 'AUDIT',
               'title': 'Отчёт', 'subject': 'Учебная сделка', 'as_of': DAY,
               'sources': [{'id': 'DOC', 'title': 'Документы объекта', 'locator': 'Выписка'}]}
        uncertain = {'status': 'unverified', 'value': 'Исполнительные производства отсутствуют.',
                     'sources': [], 'reason': 'Поиск не завершён'}
        raw['persons'] = [{'id': 'company', 'name': 'ООО «Пример»', 'kind': 'legal',
                           'roles': ['заёмщик'], 'checks': {'fssp': {'result': uncertain}}}]
        raw['properties'] = [{'id': 'premises', 'name': 'Помещение', 'fields': {
            'owner': {**uncertain, 'status': 'conflicting', 'value': 'Спорный собственник'},
            'address': {'status': 'confirmed', 'value': 'Учебная улица', 'sources': ['DOC']}}},
            {'id': 'annex', 'name': 'Пристройка', 'fields': {
                'owner': {'status': 'confirmed', 'value': 'Подтверждённый собственник', 'sources': ['DOC']}}}]
        for mode in ('borrower', 'property', 'full'):
            with self.subTest(mode=mode):
                source = put(self.root / 'input.json', {**raw, 'mode': mode})
                pdf = self.root / (mode + '.pdf')
                result = self.run_cli(RENDER, source, pdf)
                text = ' '.join(pages(pdf))
                if mode in ('borrower', 'full'):
                    if mode == 'borrower':
                        self.assertIn('ФССП', text)
                    else:
                        self.assertEqual(result['composition'], 'investor')
                        self.assertTrue(any(row.get('path', '').endswith('/fssp') for row in result['investor_hidden']))
                    self.assertNotIn(uncertain['value'], text)
                if mode in ('property', 'full'):
                    self.assertIn('Правообладатель' if mode == 'full' else 'Собственник по документам', text)
                    self.assertIn('Подтверждённый собственник', text)
                    self.assertNotIn('Спорный собственник', text)
                self.assertEqual(load(source)['persons'][0]['checks']['fssp']['result'], uncertain)

    def test_escrow_numbers_follow_contracts_and_pdf_rejects_names(self):
        from report_publication import check_escrow, check_private_pdf, render_text
        from types import SimpleNamespace
        config = {'numbers':{'A':1,'B':2},'private_terms':['Тестов']}
        contracts = [{'contract_id':key, 'counterparty':{'value':'{{escrow:/'+key+'}}'}}
                     for key in ('B','A')]
        data = {'escrow':config,'sections':{'turnover':{'contracts':contracts}}}
        agreement = {'checks':[{'path':'/escrow','value':config,'decision':'По договорам'}]}
        check_escrow(data,agreement)
        self.assertEqual([render_text(r['counterparty']['value'],'',data,None,set(),set(),None)
                          for r in contracts],['Эскроу 2','Эскроу 1'])
        contracts[0]['counterparty']['value']='{{escrow:/A}}'
        with self.assertRaisesRegex(ValueError,'ссылку'):
            check_escrow(data,agreement)
        pdf = SimpleNamespace(metadata={},outline=[],attachments={},pages=[])
        check_private_pdf(pdf,config)
        pdf.outline = ['ТЕСТ ОВА']
        with self.assertRaisesRegex(ValueError,'данные заказчика'):
            check_private_pdf(pdf,config)

    def test_escrow_link_geometry_does_not_hide_private_text(self):
        from report_publication import check_private_pdf
        from types import SimpleNamespace
        from pypdf.generic import RectangleObject
        config = {'private_terms': ['81/93']}
        annotation = {'/Subtype': '/Link', '/Rect': RectangleObject([0, 0, 81.93, 120])}
        ref = SimpleNamespace(get_object=lambda: annotation)
        class Page(dict):
            def extract_text(self):
                return ''
        pdf = SimpleNamespace(metadata={}, outline=[], attachments={}, pages=[Page({'/Annots': [ref]})])
        check_private_pdf(pdf, config)
        for changes in ({'/Contents': '81/93'}, {'/T': '81/93'}, {'/A': {'/URI': 'https://example.org/81%2F93'}},
                        {'/Subtype': '/Text'}, {'/Rect': [0, 0, '81/93', 120]}, {'/Rect': [0, 81.93, 120]}):
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(ValueError, 'данные заказчика'):
                    ref.get_object = lambda: {**annotation, **changes}
                    check_private_pdf(pdf, config)

    def test_escrow_ignores_pdf_reference_identity_but_checks_indirect_text(self):
        from io import BytesIO
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import DictionaryObject, NameObject, RectangleObject, TextStringObject
        from report_publication import check_private_pdf

        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.add_outline_item('Раздел', 0)
        writer.add_metadata({'/Subject': 'Учебный протокол'})
        writer.add_annotation(0, DictionaryObject({
            NameObject('/Type'): NameObject('/Annot'),
            NameObject('/Subtype'): NameObject('/Link'),
            NameObject('/Rect'): RectangleObject([0, 0, 10, 10]),
            NameObject('/A'): writer._add_object(DictionaryObject({
                NameObject('/S'): NameObject('/URI'),
                NameObject('/URI'): writer._add_object(TextStringObject('TEST%2FONLY')),
            })),
        }))
        pdf_data = BytesIO()
        writer.write(pdf_data)
        reader = PdfReader(pdf_data)
        check_private_pdf(reader, {'private_terms': [str(id(reader))]})

        for term in ('test/only', 'раздел', 'учебныйпротокол'):
            with self.subTest(term=term):
                with self.assertRaisesRegex(ValueError, 'данные заказчика'):
                    check_private_pdf(reader, {'private_terms': [term]})

    def test_escrow_requires_aliases_even_without_a_config(self):
        from report_publication import check_escrow
        with self.assertRaisesRegex(ValueError,'обезличенные'):
            check_escrow({'title':'Сделка с эскроу','sections':{'turnover':{'contracts':[{}]}}}, {})

    def test_escrow_basis_and_fee_must_reconcile(self):
        from report_schema import working_copy, ReportError
        reg = {k:{'status':'confirmed','value':v,'sources':['R'],
                  'unit':'%' if k in ('share','commission') else '₽'}
               for k,v in dict(share=75,escrow_total=1000,basis=750,commission=6,amount=795).items()}
        data = {'mode':'full','publication_version':1,'working_copy':{'register':reg}}
        self.assertEqual(working_copy(data,{'R':{}})['register']['basis']['value'],750)
        for key in ('basis','amount','share'):
            with self.subTest(key=key):
                bad = deepcopy(data)
                bad['working_copy']['register'][key]['value'] += 1
                with self.assertRaisesRegex(ReportError,'долю эскроу'):
                    working_copy(bad,{'R':{}})

    def test_result_wording_preserves_scope_and_dates(self):
        from render_report import check_result
        for topic,left,right in [('ФССП','Совпадений по исполнительным производствам нет','Исполнительных производств не найдено'),
                                 ('Суды общей юрисдикции','Совпадений нет','Дел не найдено'),
                                 ('Федресурс','Действующей процедуры банкротства нет','Действующих процедур банкротства не выявлено')]:
            self.assertEqual(check_result(topic,left),check_result(topic,right))
        for result in ('', 'Найдено 4 дела', 'На 01.01.2026 дел не найдено.', 'Проверка не завершена'):
            self.assertEqual(check_result('Арбитражные суды',result),result)

    def test_funding_discrepancies_have_distinct_sources_and_questions(self):
        from render_report import funding_warnings
        def money(n,src='B'):
            return {'value':n,'sources':[src]}
        reg = {'amount':money(100),'first':money(50),'second':money(30),'third':money(20.01)}
        data = {'working_copy':{'request':{'amount':money(101,'A')},'register':reg}}
        a,b = funding_warnings(data)['warnings']
        self.assertEqual((a['code'],a['difference_rub'],a['sources']),('funding_amount_mismatch','1',['A','B']))
        self.assertIn('комиссию',a['question'])
        self.assertEqual((b['code'],b['difference_rub']),('tranche_total_mismatch','0.01'))
        reg['third'] = money(20)
        data['working_copy']['request']['amount']=money(100,'A')
        self.assertEqual(funding_warnings(data),{})
        del reg['amount']
        self.assertEqual(funding_warnings(data),{})

    def test_block_fit_preserves_links_and_avoids_partial_tables(self):
        from render_report import Pages, load_assets, append_if_fits, LIMIT, A
        p = Pages({'title':'Тест','subject':'Компания','as_of':DAY,'demo':True},load_assets())
        p.new('summary','Сведения')
        def draw(page):
            page.link('Ссылка','summary',36,page.t+8)
            page.t += 20
            page.tab(['Поле','Факт'],[['Сведения','Данные']],[120,A-120])
        self.assertTrue(append_if_fits(p,draw))
        p.t = LIMIT-25
        self.assertFalse(append_if_fits(p,draw))
        self.assertEqual(len(p.links),1)
        self.assertEqual(p.pages,[])
        self.assertEqual(p.t,LIMIT-25)

    def test_credit_shares_only_the_borrower_statement_page_when_it_fits(self):
        from types import SimpleNamespace
        from render_report import combine_credit
        page = SimpleNamespace(key='financial',contents={'finance':'statements'},credit_targets={},
                               t=400,para=lambda *args,**kwargs:12)
        def fits(role,count):
            return combine_credit(page,{'roles':[role]},['Договор'],[['Образец']]*count,[120])
        self.assertTrue(fits('Заёмщик',4))
        self.assertFalse(fits('Поручитель',4))
        self.assertFalse(fits('Заёмщик',25))
        page.contents['finance']='review'
        self.assertFalse(fits('Заёмщик',4))

    def test_allocations_reconcile_before_publication(self):
        from report_schema import working_copy, ReportError
        def amount(n):
            return {'status':'confirmed','value':n,'unit':'₽','sources':['R']}
        item = {'status':'confirmed','value':'Окна','sources':['R']}
        rows = [{'item':item,'amount':amount(10.01)},{'item':item,'amount':amount(20)}]
        raw = {'mode':'full','publication_version':1,'working_copy':{
            'allocations':rows,'register':{'basis':amount(30.01)}}}
        self.assertEqual(len(working_copy(raw,{'R':{}})['allocations']),2)
        rows[0]['amount']=amount(10)
        with self.assertRaisesRegex(ReportError,'не сходится'):
            working_copy(raw,{'R':{}})

    def test_document_ledger_rejects_duplicate_rows_and_missing_months(self):
        from report_documents import movements
        path = self.root / 'ledger.json'
        rows = [[1,1,n,f'2025-{n:02d}-10','1234','in',1205] for n in range(1,13)]
        def read(items):
            return movements(put(path,items),{'1':'bank'},'2026-01-03')
        self.assertEqual(read(rows)[-1], ('2025-12',[1,1205,0]))
        with self.assertRaisesRegex(ValueError,'Повтор'):
            read(rows+[rows[-1]])
        with self.assertRaisesRegex(ValueError,'охват'):
            read(rows[1:])

    def test_credit_sheet_reconciles_identity_and_amounts(self):
        from report_documents import credit_sheet
        from unittest.mock import patch, Mock
        source = {'document_date':'2026-11-01','credit_report':{'bureau':'ОКБ','person_id':'firm'}}
        person = {'id':'firm','identifier':{'status':'confirmed','value':'ИНН 1234567890'}}
        with patch('pypdf.PdfReader') as pdf:
            sheet = [Mock() for _ in range(5)]
            pdf.return_value.pages = sheet
            sheet[0].extract_text.return_value = 'ОБЪЕДИНЕННОЕ КРЕДИТНОЕ БЮРО 1 ноября 2026'
            sheet[2].extract_text.return_value = ('ИНН 1234567890 Худший статус платежа 1 1 0 100 ₽ 90 ₽ 0 ₽ '
                'Активные обязательства с негативом Факты Просроченная задолженность 0 0')
            sheet[4].extract_text.return_value = ('Заемщик 100 ₽ 01.01.2026 01.01.2027 Номер сделки Кредитор '
                'Тип Общая задолженность Просроченная задолженность DEMO Банк Договор займа (кредита) 90 ₽ 0 ₽')
            def read():
                return credit_sheet(self.root/'demo.pdf',source,{'persons':[person]})
            self.assertEqual(read()[2][0][3],90)
            source['credit_report']['person_id']='other'
            with self.assertRaisesRegex(ValueError,'ИНН'):
                read()
            source['credit_report']['person_id']='firm'
            sheet[4].extract_text.return_value = sheet[4].extract_text.return_value.replace('90 ₽','89 ₽')
            with self.assertRaisesRegex(ValueError,'сводкой'):
                read()

    def test_dated_workbook_is_not_a_current_check(self):
        import openpyxl
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.append([None, 'ИНН', '1234567890'])
        sheet.append([None, 'Дата проверки: 10 ноября 2026 года'])
        sheet.append([None, 'Шаг', 'Источник', 'Результат', 'Ответ'])
        sheet.append([None, 5, 'КАД', 'Дело № А00-123/2026', 'Сверить акт'])
        sheet.append([None, 7, 'ФССП', 'Совпадений не найдено', None])
        path = self.root / 'checks.xlsx'
        sheet.append([None, 12, 'Дополнительный отчёт', 'Отчет в папке', None])
        book.save(path)
        doc = provenance(path, self.root)
        config = {'checks':['BOOK']}
        raw = {'schema_version':1, 'publication_version':1, 'report_id':'TEST',
               'title':'Отчёт', 'subject':'Учебное ООО', 'mode':'full', 'as_of':DAY,
               'sources':[{'id':'BOOK','title':'Проверка контрагента','locator':path.name,'revision':doc['sha256']}],
               'persons':[{'id':'firm','name':'Учебное ООО','kind':'legal','roles':['заёмщик'],
                           'identifier':{'status':'confirmed','value':'ИНН 1234567890','sources':['BOOK']}}],
               'working_copy':{'documents':config}}
        source = put(self.root/'input.json',raw)
        put(self.root/'agreed-inputs.json',{'schema_version':1,'calculation_files':[doc],
            'checks':[{'path':'/working_copy/documents','value':config,'decision':'Сверка книги'}]})
        pdf = self.root/'report.pdf'
        status = self.run_cli(RENDER,source,pdf,'--extended','--preflight')
        self.assertEqual(status['participants'],[])
        self.assertEqual(status['document_checks'],[['firm','2026-11-10',2]])
        self.run_cli(RENDER,source,pdf,'--extended',expected='Подготовьте выводы')
        finding = {'person':'firm'}
        agreement = load(self.root/'agreed-inputs.json')
        for key,content in [('topic','Судебный спор'),('conclusion','Нужно сверить сумму требований до расчёта долга.')]:
            finding[key] = {'status':'confirmed','value':content,'sources':['BOOK']}
            agreement['checks'].append({'path':'/working_copy/findings/0/'+key,
                                        'value':finding[key],'decision':'По проверенной таблице'})
        raw['working_copy']['findings'] = [finding]
        put(source,raw)
        put(self.root/'agreed-inputs.json',agreement)
        self.run_cli(RENDER,source,pdf,'--extended',expected='ФССП')
        other = {'person':'firm'}
        for key,content in [('topic','ФССП'),('conclusion','Совпадений не найдено.')]:
            other[key] = {'status':'confirmed','value':content,'sources':['BOOK']}
            agreement['checks'].append({'path':'/working_copy/findings/1/'+key,
                                        'value':other[key],'decision':'По проверенной таблице'})
        raw['working_copy']['findings'].append(other)
        put(source,raw)
        put(self.root/'agreed-inputs.json',agreement)
        self.run_cli(RENDER,source,pdf,'--extended')
        result = ' '.join(pages(pdf))
        for label in ('Проверка сторон','Что проверили','ФССП','Исполнительных производств не найдено','10.11.2026'):
            self.assertIn(label,result)
        self.assertIn('Нужно сверить сумму требований',result)
        self.assertNotIn('Отчет в папке',result)
        self.assertNotIn('Шаг проверки',result)
        original = pdf.read_bytes()
        raw['persons'][0]['identifier']['value']='ИНН 1234567891'
        put(source,raw)
        self.run_cli(RENDER,source,pdf,'--extended',expected='ИНН')
        self.assertEqual(original,pdf.read_bytes())

    def test_working_copy_requires_pins_and_skips_empty_appendices(self):
        file = self.root / 'application.txt'
        file.write_text('Запрос 40000. Выручка 0.', encoding='utf-8')
        reference = provenance(file, self.root)
        amount = {'status': 'confirmed', 'value': 40000, 'unit': '₽', 'sources': ['DOC']}
        revenue = {**amount, 'value': 0}
        raw = {'schema_version': 1, 'publication_version': 1, 'report_id': 'WORK',
               'title': 'Отчёт', 'subject': 'Учебная сделка', 'mode': 'full', 'as_of': DAY,
               'sources': [{'id': 'DOC', 'title': 'Документ', 'locator': file.name,
                            'revision': reference['sha256']}],
               'working_copy': {'request': {'amount': amount}, 'accounts': {'2024': {'revenue': revenue}}}}
        source = put(self.root / 'input.json', raw)
        pdf = self.root / 'work.pdf'
        agreement = {'schema_version': 1, 'calculation_files': [reference], 'checks': [
            {'path': '/working_copy/request/amount', 'value': amount, 'decision': 'По анкете'}]}
        path = put(self.root / 'agreed-inputs.json', agreement)
        self.run_cli(RENDER, source, pdf, '--extended', '--preflight', expected='привязки к документу')
        agreement['checks'].append({'path': '/working_copy/accounts/2024/revenue',
                                    'value': revenue, 'decision': 'По отчётности'})
        put(path, agreement)
        preview = self.run_cli(RENDER, source, pdf, '--extended', '--preflight')
        self.assertEqual(preview['finance'], 'statements')
        self.assertEqual(preview['appraisals'], [])
        self.assertEqual(preview['participants'], [])
        self.assertEqual(preview['route'], 'extended')
        self.assertFalse(pdf.exists())
        self.run_cli(RENDER, source, pdf, '--extended')
        document = pages(pdf)
        self.assertIn('40 000 ₽', document[0])
        self.assertIn('Анкета заёмщика', document[0])
        self.assertNotIn('Согласовано', document[0])
        self.assertTrue(all('РАБОЧАЯ РЕДАКЦИЯ' in page for page in document))
        self.assertRegex(next(page for page in document if 'Выручка' in page), r'Выручка\s+0')
        self.assertNotIn('Основания оценки стоимости', ''.join(document))

    def test_full_report_preserves_the_agreed_loan_amount_on_both_pages(self):
        for amount, display in ((40_000, '40 000 ₽'), (1_234_567.89, '1 234 567,89 ₽')):
            with self.subTest(amount=amount):
                folder = self.root / str(amount)
                folder.mkdir()
                offer = folder / 'offer.txt'
                offer.write_text('Согласованная сумма займа ' + display, encoding='utf-8')
                reference = provenance(offer, folder)
                fact = {'status': 'confirmed', 'value': amount, 'unit': '₽', 'sources': ['OFFER']}
                sections = ('cover', 'financial')
                raw = {'schema_version': 1, 'publication_version': 1, 'report_id': 'AUDIT',
                       'title': 'Отчёт', 'subject': 'Учебная сделка', 'mode': 'full', 'as_of': DAY,
                       'sources': [{'id': 'OFFER', 'title': 'Оферта', 'locator': offer.name,
                                    'revision': reference['sha256']}],
                       'sections': {section: {'fields': {'amount': fact}} for section in sections}}
                source = put(folder / 'input.json', raw)
                put(folder / 'agreed-inputs.json', {'schema_version': 1, 'calculation_files': [reference],
                    'checks': [{'path': f'/sections/{section}/fields/amount', 'value': fact,
                                'decision': 'По подписанной оферте'} for section in sections]})
                pdf = folder / 'report.pdf'
                self.run_cli(RENDER, source, pdf)
                document = pages(pdf)
                self.assertIn(display, document[0])
                self.assertIn(display, next(text for text in document[1:] if 'Финансовый отчёт' in text))

    def test_combined_full_and_each_mode_replay_in_an_isolated_copy(self):
        finance = self.finance(full=True)
        property_input = self.appraisal(finance.base)
        publication, checks = self.checks(finance.base, finance)
        borrower_pdf = Path(publication['pdf'])
        self.assertEqual(sum(page.count('Подтверждённых совпадений: 2') for page in pages(borrower_pdf)), 1)
        self.assertTrue(any('Подтверждённых совпадений: 0' in page for page in pages(borrower_pdf)))
        borrower_replay = self.root / 'borrower-replay.pdf'
        self.run_cli(RENDER, publication['input'], borrower_replay, isolated=True)
        self.assertEqual(pages(borrower_pdf), pages(borrower_replay))

        property_path = put(finance.base/'property.json', property_input)
        property_pdf = self.root/'property.pdf'
        self.run_cli(RENDER, property_path, property_pdf, isolated=True)
        self.run_cli(RENDER, property_path, self.root/'property-replay.pdf', isolated=True)
        self.assertEqual(pages(property_pdf), pages(self.root/'property-replay.pdf'))
        self.assertIn('9 850 000', ' '.join(pages(property_pdf)))
        prior = property_pdf.read_bytes()
        for path, value in ((('title',), 'Рыночная оценка 99 млн ₽'),
                            (('title',), 'Стоимость ₽99'),
                            (('title',), 'Учебный расчёт 7 * 9'),
                            (('title',), 'Задолженность на отчётную дату — 99 000 000'),
                            (('title',), 'Справка о задолженности: 99\u00a0000\u202f000'),
                            (('properties', 0, 'photos'), [{'path': 'documentary-photo.png',
                              'kind': 'photo', 'caption': 'Покрытие 99,99×', 'sources': ['EGRN']}]),
                            (('properties', 0, 'name'), 'Дом, доходность 99,99×'),
                            (('properties', 0, 'fields'), {'cadastral': {
                                'status': 'confirmed', 'sources': ['EGRN'], 'value': 'Долг 999 млн'}})):
            altered = deepcopy(property_input)
            target = altered
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            self.run_cli(RENDER, put(property_path, altered), property_pdf,
                         expected='Неверный формат идентификатора' if isinstance(value, dict) else 'Число в заголовке')
            self.assertEqual(property_pdf.read_bytes(), prior)
        typed = deepcopy(property_input)
        typed['title'] = 'Тестовые усадьбы 4'
        typed['properties'][0]['fields'] = {'cadastral': {
            'status': 'confirmed', 'sources': ['EGRN'], 'value': '50:01:1234567:4; 50:01:1234567:5'}}
        cadastral_pdf = self.root/'cadastral.pdf'
        self.run_cli(RENDER, put(property_path, typed), cadastral_pdf)
        self.assertIn('50:01:1234567:4; 50:01:1234567:5', ' '.join(pages(cadastral_pdf)))

        project = load(ROOT/'examples/project-return.json')
        project.update(as_of=DAY, report_id=finance.raw['report_id'], subject=finance.raw['subject'])
        project['properties'] = property_input['properties']
        project['sources'] += property_input['sources']
        project['appraisal_calculations_version'] = 1
        project_file = put(finance.base/'project.json', project)
        preview = self.run_cli('scripts/prepare_project_return.py', project_file, '--run-dir', finance.base/'projects')
        approved_project = load(Path(preview['checked_input']))

        raw = finance.raw
        raw.update(properties=property_input['properties'], appraisal_calculations_version=1,
                   verified_project=approved_project['verified_project'], project_return=project['project_return'],
                   verified_checks=checks['verified_checks'])
        raw['persons'][0]['checks'] = checks['persons'][0]['checks']
        raw['sources'] += project['sources'] + checks['sources']
        doc = finance.base/'loan-clause.txt'
        clause = 'Номер договора ФН-2026/17'
        number = 'ФН-2026/17'
        doc.write_text('Учебный договор\n' + clause, encoding='utf-8')
        attachment = provenance(doc, finance.base)
        raw['sources'].append({'id': 'DOCUMENT', 'title': 'Учебный договор', 'locator': 'п. A',
                               'revision': attachment['sha256']})
        quote = {'status': 'confirmed', 'value': clause, 'sources': ['DOCUMENT']}
        identifier = {'status': 'confirmed', 'value': number, 'sources': ['DOCUMENT']}
        raw['sections']['project'] = {'fields': {'offer': quote}}
        raw['sections']['cover'] = {'fields': {'repayment': identifier}}
        raw['sections']['conclusion'] = {'fields': {'summary': {
            'status': 'confirmed', 'sources': ['DEAL'],
            'value': 'На 17.11.2026 расчётный остаток {{num:/sections/conclusion/fields/sale_on_time_balance}}. '
                     'Реквизит {{id:/sections/cover/fields/repayment}}. '
                     'Дата оценки {{date:/properties/0/fields/valuation_date}}. '
                     '{{quote:/sections/project/fields/offer}}.'}}}
        raw['sections']['financial']['fields']['summary'] = {
            'status': 'confirmed', 'sources': ['PRIMARY'],
            'value': 'Покрытие {{num:/sections/financial/review/metrics/coverage_ratio}}.'}
        put(finance.base/'agreed-inputs.json', {'schema_version': 1, 'checks': [
            {'path': '/sections/project/fields/offer', 'value': quote, 'decision': 'Точная выдержка из учебного договора',
             'kind': 'quote', 'source': 'DOCUMENT'},
            {'path': '/sections/cover/fields/repayment', 'value': identifier, 'decision': 'Реквизит учебного договора',
             'kind': 'id', 'source': 'DOCUMENT'}], 'calculation_files': [attachment]})
        source = put(finance.base/'report.json', raw)
        result_ = finance.call()
        self.assertEqual(result_['status'], 'success', result_)
        current = finance.work/'current'
        standard = ' '.join(pages(current/'report.pdf'))
        self.assertIn('Финансирование проекта', standard)
        self.assertNotIn('99 совпадений', standard)
        detailed = self.root/'full-extended.pdf'
        self.run_cli(RENDER, current/'unified-input.json', detailed, '--extended')
        combined = ' '.join(pages(detailed))
        for expected in ('436 900', '9 850 000', 'Подтверждённых совпадений: 2',
                         'Подтверждённых совпадений: 0', 'Число совпадений не установлено.',
                         '«'+clause+'»', '17.11.2026', 'Реквизит '+number, 'Дата оценки '+DAY):
            self.assertIn(expected, combined)
        self.assertNotIn('99 совпадений', combined)

        retained = self.root/'full-retained'
        shutil.copytree(current, retained)
        for path in ['appraisal/appraisal-input.json', checks['verified_checks']['path'], doc.name]:
            self.assertEqual((retained/path).read_bytes(), (finance.base/path).read_bytes())
        for temporary in (finance.base/'appraisal', finance.base/checks['verified_checks']['path'].split('/')[0],
                          finance.base/'collection'):
            shutil.rmtree(temporary)
        source.unlink()
        doc.unlink()
        self.run_cli(RENDER, retained/'unified-input.json', retained/'replayed.pdf', isolated=True)
        self.assertEqual(pages(retained/'report.pdf'), pages(retained/'replayed.pdf'))
        self.assertEqual(load(current/'unified-input.json'), load(retained/'unified-input.json'))

    def test_financial_summary_mutations_fail_for_company_and_ip(self):
        for mode in ('corporate', 'ip'):
            with self.subTest(mode=mode):
                finance = self.finance(mode)
                finance.raw['title'] = 'Учебный отчёт VB-TEST-04'
                finance.raw['report_id'] = 'VB-TEST-04'
                finance.raw['sections']['financial']['fields']['summary'] = {
                    'status': 'confirmed', 'sources': ['PRIMARY'],
                    'value': 'Покрытие {{num:/sections/financial/review/metrics/coverage_ratio}}.'}
                source = put(finance.base/'report.json', finance.raw)
                success = finance.call()
                self.assertEqual(success['status'], 'success', success)
                stage = finance.work/'current'
                pdf = stage/'report.pdf'
                original = pdf.read_bytes()
                manifest = (stage/'manifest.json').read_bytes()
                proof = load(stage/'unified-input.json')
                ratio = proof['sections']['financial']['review']['metrics']['coverage_ratio']['value']
                self.assertEqual(ratio, 8.4)
                self.assertIn('8,40 раз', pages(pdf)[0])
                self.assertIn('VB-TEST-04', pages(pdf)[0])
                replay = self.root/f'{mode}-replay.pdf'
                self.run_cli(RENDER, stage/'unified-input.json', replay, isolated=True)
                self.assertEqual(pages(pdf), pages(replay))
                clean_raw = deepcopy(finance.raw)
                for value, error in (('Покрытие 99.99×.', 'Число в тексте'),
                                     ('Покрытие {{num:/sections/financial/review/metrics/unknown}}.',
                                      'Пропало согласованное поле')):
                    finance.raw['sections']['financial']['fields']['summary']['value'] = value
                    put(source, finance.raw)
                    rejected = finance.call()
                    self.assertEqual(rejected['status'], 'failed', rejected)
                    self.assertIn(error, rejected['message'])
                    self.assertEqual(pdf.read_bytes(), original)
                    self.assertEqual((stage/'manifest.json').read_bytes(), manifest)
                for path, unsafe_value, error in (
                        (('sections', 'financial', 'fields', 'term', 'value'), '18 мес. / покрытие 99,99×', 'Требуется срок'),
                        (('sections', 'financial', 'fields', 'rate', 'value'), '24% / покрытие 99,99×', 'Ставку нужно передать числом'),
                        (('sections', 'financial', 'periods', 0, 'value'), '2024 · 99,99×', 'Требуется отчётный период'),
                        (('title',), 'Сумма 99 млн ₽', 'Число в заголовке или подписи')):
                    raw_edit = deepcopy(clean_raw)
                    target = raw_edit
                    for key in path[:-1]:
                        target = target[key]
                    target[path[-1]] = unsafe_value
                    put(source, raw_edit)
                    rejected = finance.call()
                    self.assertEqual(rejected['status'], 'failed', rejected)
                    self.assertIn(error, rejected['message'])
                    self.assertEqual(pdf.read_bytes(), original)
                    self.assertEqual((stage/'manifest.json').read_bytes(), manifest)
                stripped = deepcopy(proof)
                del stripped['publication_version']
                edit = put(stage/'edited.json', stripped)
                self.run_cli(RENDER, edit, pdf, *archive_args(edit), expected='контракт публикации')
                self.assertEqual(pdf.read_bytes(), original)

    def test_concurrent_different_proofs_keep_only_one_publication(self):
        from pypdf import PdfReader

        common = {'schema_version': 1, 'mode': 'property', 'report_id': 'VB-TEST-04', 'publication_version': 1,
                  'title': 'Учебная редакция 4', 'subject': 'Учебный объект', 'as_of': DAY, 'demo': True}
        first = put(self.root/'first.json', common)
        second = put(self.root/'second.json', {**common, 'title': 'Учебная редакция 5',
                                              'appraisal_calculations_version': 1})
        output = self.root/'shared.pdf'
        processes = [subprocess.Popen([sys.executable, str(SKILL/RENDER), str(source), str(output)],
                                      text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                     for source in (first, second)]
        reports = [process.communicate(timeout=20) for process in processes]
        self.assertEqual(sorted(process.returncode for process in processes), [0, 2], reports)
        winner = first if processes[0].returncode == 0 else second
        self.assertEqual(PdfReader(output).metadata.title, load(winner)['title'])
        self.assertIn('контракт публикации', reports[1 if winner == first else 0][1])

    def test_archive_hash_is_required_and_previous_pdf_is_preserved(self):
        example = load(SKILL/'scripts/unified_report.example.json')
        source = put(self.root/'archive.json', example)
        pdf = self.root/'archive.pdf'
        self.run_cli(RENDER, source, pdf, expected='манифест --archive')
        archive = archive_args(source)
        manifest_path = Path(archive[-1])
        manifest = load(manifest_path)
        retained = self.root/manifest['archived_pdf']
        original_retained = retained.read_bytes()
        self.run_cli(RENDER, source, retained, *archive, expected='не может заменить')
        self.assertEqual(retained.read_bytes(), original_retained)
        forged = {'kind': manifest['kind'], 'sha256': {source.name: provenance(source, self.root)['sha256']}}
        put(manifest_path, forged)
        self.run_cli(RENDER, source, pdf, *archive, expected='ранее сохранённый PDF')
        put(manifest_path, manifest)
        self.run_cli(RENDER, source, pdf, *archive)
        original = pdf.read_bytes()
        retained.write_bytes(original_retained + b'\n')
        self.run_cli(RENDER, source, pdf, *archive, expected='PDF не совпадает с контрольной суммой')
        retained.write_bytes(original_retained)
        self.assertEqual(pdf.read_bytes(), original)
        source.write_bytes(source.read_bytes() + b'\n')
        self.run_cli(RENDER, source, pdf, *archive, expected='контрольной суммой')
        self.assertEqual(pdf.read_bytes(), original)
