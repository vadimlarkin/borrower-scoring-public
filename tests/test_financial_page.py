"""Public unified financial-page acceptance, with synthetic evidence and real stages."""
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest

import test_coverage as coverage_tests
import test_financial_intake as intake_tests

ROOT=Path(__file__).resolve().parents[1]
SCRIPTS=ROOT/'skills/borrower-scoring/scripts'
sys.path.insert(0,str(SCRIPTS))
from report_schema import normalize,ReportError,STATEMENTS
from render_report import render
if intake_tests.HAS_PDF:
    from pypdf import PdfReader


@unittest.skipUnless(intake_tests.HAS_PDF,'PDF dependencies unavailable')
class FinancialPageTests(unittest.TestCase):
    setUp=intake_tests.FinancialIntakeTests.setUp
    tearDown=intake_tests.FinancialIntakeTests.tearDown
    call=intake_tests.FinancialIntakeTests.call
    row=coverage_tests.CoverageTests.row
    contract=coverage_tests.CoverageTests.contract
    setup_history=coverage_tests.CoverageTests.setup_history
    write_inputs=coverage_tests.CoverageTests.write_inputs
    write=coverage_tests.CoverageTests.write
    fixture=coverage_tests.CoverageTests.fixture

    def page_fixture(self,mode='corporate',full=False,complete=False):
        self.case['mode']=mode;self.case['fictional']=True
        if mode=='ip':
            self.case['borrower']={'name':'Учебный предприниматель','inn':'123456789012'}
            self.case['financial_documents'].pop('annual_statements',None)
        self.fixture()
        credit = self.case['financial_documents']
        credit['credit_reports'] = [{'bureau':'ОКБ','subject_inn':self.case['borrower']['inn'],
            'issued_on':'2026-11-16','status':'history','sources':['BKI']}]
        if complete:
            self.debt['records'][0]['payment_schedule']={'complete':True,'as_of':'2026-11-17','sources':['REVIEW'],
                'payments':[{'id':'payment','date':'2026-11-20','amount':'500000.00','sources':['REVIEW']}]}
            self.write_inputs()
        def fact(v,**extra):return {'status':'confirmed','value':v,'sources':['PRIMARY'],**extra}
        self.raw={'schema_version':1,'mode':'full' if full else 'financial','report_id':'SYNTHETIC-A4',
            'title':'Финансовый анализ учебного бизнеса','subject':self.case['borrower']['name'],
            'as_of':'2026-11-17','demo':True,'sources':[{'id':'PRIMARY','title':'Учебная отчётность и условия займа',
                'document_date':'2026-11-16','obtained_at':'2026-11-16T12:00:00+03:00','locator':'Учебный источник, страница1',
                'url':'https://example.com/synthetic-evidence'}],
            'sections':{'financial':{'fields':{'amount':fact(999999),'rate':fact(24),'term':fact('18 месяцев')},
                'periods':[fact('2024'),fact('2025'),None],
                'balance_dates':[fact('2024-12-31'),fact('2025-12-31'),None],
                'statements':{k:[fact(1000000+i*100000),fact(1200000+i*100000),None] for i,(k,_) in enumerate(STATEMENTS)}}},
            'persons':[{'id':'borrower','name':self.case['borrower']['name'],'kind':'ip' if mode=='ip' else 'legal',
                'roles':['borrower'],'identifier':fact(self.case['borrower']['inn']),
                'score':fact(742,as_of='2026-11-16',sources=['FIN-BKI']),'score_max':999}]}
        # Coherent synthetic balance and income statement; no real borrower data.
        annual=[10000000,2000000,1500000,8000000,3000000,1000000,1500000,1000000,500000,1000000,4000000,1500000,1000000,1500000]
        self.raw['sections']['financial']['statements']={key:[fact(annual[i]),fact(annual[i]*1.2),None] for i,(key,_) in enumerate(STATEMENTS)}
        self.write('report.json',self.raw);self.case['steps']['financial_report']={'input':'report.json'};self.case['render_pdf']=True

    def payload(self):return json.loads((self.work/'current/unified-input.json').read_text())
    def text(self):return '\n'.join(p.extract_text() for p in PdfReader(self.work/'current/report.pdf').pages)

    def lifetime_fixture(self):
        self.page_fixture('ip', full=True, complete=True)
        evidence = []
        for source_id, content in [
            ('ACCOUNT_REGISTER', 'Учебная справка ФНС: второй счёт открыт 11.02.2026, закрыт 31.08.2026.'),
            ('CLOSED_BANK', 'Учебная выписка по второму счёту за весь период его существования.'),
        ]:
            path = self.base/(source_id+'.txt')
            path.write_text(content, encoding='utf-8')
            evidence.append({'id': source_id, 'file': path.name, 'locator': 'стр. 1',
                             'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
        self.sources.extend(evidence)
        self.flow['sources'].extend(evidence)
        today = '2026-11-19'
        bank = self.case['financial_documents']['bank']
        self.case.update(case_id='VB-TEST-04-synthetic', assessment_date=today)
        self.case['financial_documents']['changes_review']['reviewed_on'] = today
        self.raw['as_of'] = today
        bank['sources'] = ['ACCOUNT_REGISTER']
        bank['accounts'][0]['periods'][0]['end'] = today
        bank['accounts'].append({
            'account': 'closed-account',
            'opened_on': {'date': '2026-02-11', 'sources': ['ACCOUNT_REGISTER']},
            'closed_on': {'date': '2026-08-31', 'sources': ['ACCOUNT_REGISTER']},
            'periods': [{'start': '2026-02-11', 'end': '2026-08-31', 'sources': ['CLOSED_BANK']}],
        })
        self.flow['period']['end'] = today
        self.flow['accounts'].append({'account': 'closed-account', 'owner_id': self.case['borrower']['inn']})
        costs = []
        for receipt in self.flow['operations']:
            month = receipt['date'][:7]
            receipt['credit'] = '900000.00'
            if '2026-02' <= month <= '2026-08':
                receipt.update(account='closed-account', source='CLOSED_BANK')
                receipt['date'] = {'2026-02': '2026-02-11', '2026-08': '2026-08-31'}.get(month, receipt['date'])
            debit = '900000.00' if month >= '2026-09' else '800000.00'
            costs.append(self.row('cost-'+month, month+'-15', debit=debit, category='payroll'))
        self.flow['operations'].extend(costs)
        opening = self.case['steps']['coverage']['opening']
        opening['as_of'] = today
        opening['accounts'][0]['amount'] = '1600000.00'
        opening['accounts'].append({'account': 'closed-account', 'amount': '0.00', 'sources': ['CLOSED_BANK']})
        self.debt['records'][0]['payment_schedule']['payments'] = []
        self.write_inputs()
        self.write('report.json', self.raw)
        return bank['accounts'][1]

    def stage(self, name):
        return json.loads((self.work/'current/stages'/f'{name}.json').read_text())

    def assert_account_gap(self, required, gaps):
        intake = self.stage('financial_intake')
        account = next(a for a in intake['bank_accounts'] if a['account'] == 'closed-account')
        cashflow = self.stage('cashflow')
        checked = next(a for a in cashflow['document_coverage']['accounts'] if a['account'] == 'closed-account')
        for result in (account, checked):
            self.assertEqual(result['required_period'], required)
            self.assertEqual(result['missing_periods'], gaps)
            self.assertEqual(result['opened_on'], {'date': '2026-02-11', 'sources': ['ACCOUNT_REGISTER']})
            self.assertEqual(result['closed_on'], {'date': '2026-08-31', 'sources': ['ACCOUNT_REGISTER']})
        return cashflow

    def set_dated_borrower_budget(self):
        dates = ['2026-12-15', *[f'2027-{month:02}-15' for month in range(1, 6)]]
        self.case['steps']['coverage']['borrower_budget'] = {
            'scope_complete': True, 'reason': 'Учебный датированный бюджет исполнения контрактов.',
            'sources': ['REVIEW'],
            'events': [{'id': f'budget-{i}', 'date': day, 'receipts': '400000.00',
                        'operating_expenses': '250000.00', 'sources': ['REVIEW']}
                       for i, day in enumerate(dates)],
        }

    def assert_dated_borrower_budget_on_financial_page(self, historical_flow):
        pdf = PdfReader(self.work/'current/report.pdf')
        financial_pages = [page for page in pdf.pages if 'Прежние обязательства на шесть месяцев' in page.extract_text()]
        self.assertEqual(len(financial_pages), 1)
        text = ' '.join(financial_pages[0].extract_text().split())
        if self.payload()['mode'] == 'full':
            self.assertIn('Прогноз по выпискам за 2026-05-01 – 2026-10-31 ' + historical_flow, text)
            self.assertIn('Прогноз заёмщика', text)
            self.assertIn('Денежный поток 900 000 ₽ 15.12.2026 – 15.05.2027', text)
        else:
            self.assertIn('База покрытия по выпискам 2026-05-01 — 2026-10-31', text)
            self.assertIn('Продолжение потока на горизонте покрытия: '+historical_flow, text)
            self.assertIn('Отдельный прогноз заёмщика 2026-12-15 — 2027-05-15: 0,90 млн ₽', text)
        self.assertEqual(self.stage('coverage')['borrower_budget']['operating_flow']['value'], '900000.00')

    def test_corporate_financial_form_labels_dated_budget_separately_from_historical_coverage(self):
        for mode in ('financial', 'full'):
            with self.subTest(mode=mode):
                self.work = self.base/('dated-budget-'+mode)
                self.page_fixture('corporate', full=mode=='full')
                self.set_dated_borrower_budget()
                result = self.call()
                self.assertEqual(result['status'], 'success', result)
                self.assert_dated_borrower_budget_on_financial_page('3,60 млн ₽')
                self.assertIn('1,27 раз', self.text())

    def test_vb_test_04_account_lifetime_preserves_history_in_both_reports(self):
        self.lifetime_fixture()
        self.set_dated_borrower_budget()
        for mode in ('financial', 'full'):
            with self.subTest(mode=mode):
                self.work = self.base/('lifetime-'+mode)
                self.raw['mode'] = mode
                self.write('report.json', self.raw)
                result = self.call()
                self.assertEqual(result['status'], 'success', result)
                self.assertTrue(self.stage('financial_intake')['complete'])
                flow = self.assert_account_gap({'start': '2026-02-11', 'end': '2026-08-31'}, [])
                self.assertTrue(flow['complete'])
                history = self.stage('historical_cashflow')['windows']
                for window, receipts, flow_value in [('12m', '10800000.00', '1000000.00'), ('6m', '5400000.00', '400000.00')]:
                    self.assertTrue(history[window]['complete'])
                    self.assertEqual(history[window]['totals']['business_receipts']['value'], receipts)
                    self.assertEqual(history[window]['totals']['business_flow_before_creditors']['value'], flow_value)
                forecast = self.stage('coverage')
                self.assertEqual(forecast['opening']['unrestricted']['value'], '1600000.00')
                self.assertEqual(forecast['resources']['value'], '2000000.00')
                text = self.text()
                self.assert_dated_borrower_budget_on_financial_page('0,40 млн ₽')
                self.assertIn('1,60 млн ₽', text)

    def test_vb_test_04_one_day_gap_inside_account_lifetime_limits_history(self):
        closed = self.lifetime_fixture()
        closed['periods'] = [
            {'start': '2026-06-21', 'end': '2026-08-31', 'sources': ['CLOSED_BANK']},
            {'start': '2026-02-11', 'end': '2026-04-30', 'sources': ['CLOSED_BANK']},
            {'start': '2026-04-30', 'end': '2026-06-19', 'sources': ['CLOSED_BANK']},
        ]
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        flow = self.assert_account_gap({'start': '2026-02-11', 'end': '2026-08-31'},
                                       [{'start': '2026-06-20', 'end': '2026-06-20'}])
        self.assertEqual(flow['coverage'], {'complete': False, 'missing_months': ['2026-06']})
        for window in self.stage('historical_cashflow')['windows'].values():
            self.assertFalse(window['complete'])
        self.assertIsNone(self.stage('coverage')['resources']['value'])

    def test_vb_test_04_missing_closed_account_statement_limits_active_months(self):
        closed = self.lifetime_fixture()
        closed['periods'] = []
        self.flow['accounts'].pop()
        self.flow['operations'] = [row for row in self.flow['operations'] if row['account'] != 'closed-account']
        self.flow['sources'] = [s for s in self.flow['sources'] if s['id'] != 'CLOSED_BANK']
        self.sources[:] = [s for s in self.sources if s['id'] != 'CLOSED_BANK']
        self.case['steps']['coverage']['opening']['accounts'].pop()
        self.write_inputs()

        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        active = {'start': '2026-02-11', 'end': '2026-08-31'}
        flow = self.assert_account_gap(active, [active])
        self.assertEqual(flow['document_coverage']['omitted_accounts'], ['closed-account'])
        self.assertEqual(flow['coverage'], {'complete': False,
                                            'missing_months': [f'2026-{m:02d}' for m in range(2, 9)]})
        history = self.stage('historical_cashflow')
        for window in history['windows'].values():
            self.assertFalse(window['complete'])
            self.assertIsNone(window['totals']['business_receipts']['value'])
        self.assertEqual(history['windows']['12m']['totals']['business_receipts']['known_subtotal'], '4500000.00')
        self.assertIsNone(self.stage('coverage')['resources']['value'])

    def test_ip_pdf_shows_observed_subtotals_without_filling_unknown_metrics(self):
        self.lifetime_fixture()
        self.case['financial_documents']['bank']['accounts'][1]['periods'][0]['end'] = '2026-08-30'
        self.flow['operations'].extend([
            self.row('loan-october', '2026-10-21', credit='2000000.00', category='received_loan'),
            self.row('repayment-october', '2026-10-22', debit='120000.00', category='principal'),
        ])
        self.write_inputs()
        for mode in ('financial', 'full'):
            with self.subTest(mode=mode):
                self.work = self.base / ('partial-history-' + mode)
                self.raw['mode'] = mode
                self.write('report.json', self.raw)
                result = self.call()
                self.assertEqual(result['status'], 'success', result)
                text = ' '.join(self.text().split())
                if mode == 'full':
                    self.assertIn('По сверенным операциям за часть периода', text)
                    for start in ('01.11.2025', '01.05.2026'):
                        period = start + ' – 31.10.2026'
                        self.assertIn('Выплаты по прежним обязательствам 120 000 ₽ ' + period, text)
                        self.assertIn('Кредиты и займы, включая займы собственника 2 000 000 ₽ ' + period, text)
                    for absent in ('Взносы собственника', 'Историческое покрытие', 'Доля заимствований'):
                        self.assertNotIn(absent, text)
                else:
                    self.assertIn('Выплаты по накопленным обязательствам 0,12* 0,12*', text)
                    self.assertIn('Кредиты и займы, включая займы собственника 2* 2*', text)
                    self.assertIn('* По сверенным операциям', text)
                    self.assertIn('Взносы собственника — —', text)
                    self.assertIn('Историческое покрытие, раз — —', text)
                    self.assertIn('Заимствования во внешних поступлениях, % — —', text)
                history = self.payload()['sections']['financial']['review']['history']
                for window in history.values():
                    self.assertIsNone(window['fields']['creditor_payments']['value'])
                    self.assertEqual(window['known_subtotals']['creditor_payments']['value'], 120000)

    def test_corporate_and_ip_end_to_end_keep_single_page_values_and_original_rating(self):
        for mode in ('corporate','ip'):
            with self.subTest(mode=mode):
                self.work=self.base/('work-'+mode);self.page_fixture(mode)
                result=self.call();self.assertEqual(result['status'],'success',result)
                pdf=PdfReader(self.work/'current/report.pdf');self.assertEqual(len(pdf.pages),1)
                text=self.text();self.assertIn('1,27 раз',text);self.assertIn('3,30 млн ₽',text)
                self.assertIn('300 000',text.replace('0,30 млн','300 000'))
                self.assertNotIn('Установлено расчётным методом',text);self.assertNotIn('Консервативный сценарий',text)
                for note in ('Продолжение регулярных платежей допускает сценарий', 'Будущий поток является сценарием',
                             'Дефицит означает расчётную потребность в финансировании',
                             'Подробные расчёты сохранены в материалах проверки'):
                    self.assertNotIn(note, ' '.join(text.split()))
                self.assertNotIn('***',text);self.assertIn('742',text);self.assertIn('2026-11-16',text)

                if mode=='corporate':self.assertIn('2025-12-31',text)
                self.assertNotIn('999 999',text);self.assertIn('3,00 млн ₽',text)
                self.assertNotIn('Сценарный расчёт',text)
                payload=self.payload();review=payload['sections']['financial']['review']
                self.assertEqual(review['metrics']['max_dated_deficit']['value'],300000)
                self.assertEqual(review['metrics']['relative_deficit']['value'],10)
                self.assertEqual(payload['sections']['cover']['fields']['amount']['value'],3000000)
                self.assertEqual(payload['sources'][0]['document_date'],'2026-11-16')
                stages=json.loads((self.work/'current/manifest.json').read_text())['stages']
                self.assertTrue({'financial_intake','debt_register','historical_cashflow','obligation_calendar','coverage','financial_report'} <= {x['name'] for x in stages})

    def test_qualifications_require_explicit_opt_in_and_preserve_internal_limits(self):
        self.page_fixture('ip')
        self.assertEqual(self.call()['status'],'success')
        payload=self.payload()
        self.assertNotIn('requested_qualifications',payload)
        self.assertFalse(payload['sections']['financial']['review']['complete'])
        self.assertTrue(payload['sections']['financial']['review']['limitations'])
        text=self.text()
        for warning in ('Недостаточно данных','Сценарный расчёт','неполный охват','**Консервативный сценарий'):
            self.assertNotIn(warning,text)
        self.assertIn('1,27 раз',text)
        self.assertIn('3,30 млн ₽',text)
        metrics=deepcopy(payload['sections']['financial']['review']['metrics'])
        payload['requested_qualifications']=['Отдельно отмечаем дату банковской выписки.']
        path=self.base/'requested-qualifications.pdf'
        render(payload, path, base_dir=self.work/'current')
        explicit=' '.join(page.extract_text() for page in PdfReader(path).pages)
        self.assertIn('Отдельно отмечаем дату банковской выписки.',explicit)
        self.assertNotIn('Сценарный расчёт',explicit)
        self.assertNotIn('Консервативный сценарий',explicit)
        self.assertEqual(payload['sections']['financial']['review']['metrics'],metrics)

    def test_one_set_of_loan_terms_in_full_and_atomic_conflict(self):
        self.page_fixture(full=True)
        financial = self.raw['sections']['financial']['fields']
        rate = dict(financial.pop('rate'), value=19, unit='% годовых')
        term = dict(financial['term'], value='6 месяцев')
        self.raw['sections']['cover'] = {'fields': {'rate': rate}}
        self.write('report.json', self.raw)

        self.assertEqual(self.call()['status'], 'success')
        sections = self.payload()['sections']
        for key in ('rate', 'term'):
            self.assertEqual(sections['cover']['fields'][key], sections['financial']['fields'][key])
        pages = PdfReader(self.work/'current/report.pdf').pages
        for page in (pages[0], next(p for p in pages if 'Покрытие обязательств' in p.extract_text())):
            self.assertRegex(page.extract_text(), r'19(?:,00)? % годовых')
            self.assertIn('18 месяцев', page.extract_text())

        artifacts = ('report.pdf', 'manifest.json', 'unified-input.json')
        before = {name: (self.work/'current'/name).read_bytes() for name in artifacts}
        for key in ('rate', 'term'):
            with self.subTest(key=key):
                original = deepcopy(self.raw)
                if key == 'rate':
                    financial['rate'] = dict(rate, value=24)
                else:
                    self.raw['sections']['cover']['fields']['term'] = term
                self.write('report.json', self.raw)
                result = self.call()
                self.assertEqual(result['status'], 'failed', result)
                self.assertIn('Условия займа расходятся', str(result))
                self.assertEqual({name: (self.work/'current'/name).read_bytes() for name in artifacts}, before)
                self.raw = original
                financial = self.raw['sections']['financial']['fields']

    def test_rating_is_in_header_right_of_caption_and_above_financial_body(self):
        for mode,full in (('corporate',False),('ip',False),('corporate',True)):
            with self.subTest(mode=mode,full=full):
                self.work=self.base/('header-'+mode+str(full))
                self.page_fixture(mode,full=full)
                self.raw['persons'][0]['score_max']=1000
                self.write('report.json',self.raw)
                self.assertEqual(self.call()['status'],'success')
                pages=PdfReader(self.work/'current/report.pdf').pages
                page=next(p for p in pages if 'Покрытие обязательств' in p.extract_text())
                text=page.extract_text()
                self.assertEqual(text.count('742'),1)
                self.assertNotIn('из 1000',text)
                self.assertIn('ОКБ · 2026-11-16',text)
                self.assertIn('2026-11-16',text)
                positions={}
                def visit(text,cm,tm,font,size):
                    for token in ('742','Рейтинг кредитной истории','Прежние обязательства на шесть месяцев'):
                        if text.strip()==token:
                            positions[token]=(tm[4]*cm[0]+tm[5]*cm[2]+cm[4],
                                              tm[4]*cm[1]+tm[5]*cm[3]+cm[5])
                page.extract_text(visitor_text=visit)
                number=positions['742'];caption=positions['Рейтинг кредитной истории']
                self.assertGreater(number[0],520)
                self.assertGreater(number[0],caption[0])
                self.assertGreater(number[1],730)
                self.assertGreater(caption[1],positions['Прежние обязательства на шесть месяцев'][1])
                self.assertEqual(self.payload()['persons'][0]['score_max'],1000)
                if not full:self.assertEqual(len(pages),1)

    def rating_pages(self):
        pages = [p.extract_text() for p in PdfReader(self.work/'current/report.pdf').pages]
        return [next(page for page in pages if 'Участники сделки' in page and 'Рейтинг БКИ' in page),
                next(page for page in pages if 'Покрытие обязательств' in page)]

    def test_bureau_score_is_linked_to_borrower_document_date_in_both_full_pages(self):
        self.page_fixture(full=True)
        borrower = self.raw['persons'][0]
        source = {'id':'BKI-GUARANTOR','title':'Отчёт БКИ поручителя','document_date':'2026-11-15',
                  'locator':'Учебный отчёт, страница 1',
                  'credit_report':{'bureau':'Учебное БКИ поручителя','person_id':'guarantor'}}
        score = {'status':'confirmed','value':613,'sources':[source['id']]}
        self.raw['sources'].append(source)
        self.raw['persons'].append({'id':'guarantor','name':'Учебный поручитель','kind':'person',
                                    'roles':['поручитель'],'score':score})
        self.write('report.json', self.raw)
        self.assertEqual(self.call()['status'], 'success')
        parties, finance = self.rating_pages()
        self.assertIn('742', parties)
        self.assertIn('16.11.2026', parties)
        self.assertIn('613', parties)
        self.assertIn('15.11.2026', parties)
        self.assertIn('742', finance)
        self.assertIn('2026-11-16', finance)
        self.assertIn('613', finance)
        self.assertIn('2026-11-15', finance)

        original = borrower['score']
        for rating, message in (
            (dict(original, status='calculated', derivation='Внутренний расчёт'), 'Представлен расчёт'),
            (dict(original, derivation='Внутренний расчёт'), 'Представлен расчёт'),
            (dict(original, sources=['PRIMARY']), 'Нет однозначной ссылки'),
            (dict(original, as_of='2026-11-15'), 'Нет однозначной ссылки'),
        ):
            with self.subTest(rating=rating):
                borrower['score'] = rating
                self.write('report.json', self.raw)
                self.assertEqual(self.call()['status'], 'success')
                parties, finance = self.rating_pages()
                self.assertIn('613', parties)
                self.assertIn('613', finance)
                for text in (parties, finance):
                    self.assertNotIn('742', text)
                    self.assertNotIn(message, text)

        borrower['score'] = original
        self.write('report.json', self.raw)
        credit = self.case['financial_documents']
        for has_optional_report in (False, True):
            with self.subTest(has_optional_report=has_optional_report):
                credit['credit_reports'][0]['status'] = 'no_history'
                if has_optional_report:
                    sid = 'BKI-OTHER'
                    file = self.base/(sid+'.txt')
                    file.write_text('Synthetic second bureau report', encoding='utf-8')
                    self.case['sources'].append({'id':sid, 'file':file.name, 'locator':'page 1'})
                    credit['credit_reports'].append({
                        'bureau':'Другое учебное БКИ','subject_inn':self.case['borrower']['inn'],
                        'issued_on':'2026-11-16','status':'history','sources':[sid]})
                self.case['steps']['coverage']['review_id'] = 'no-history-' + str(has_optional_report)
                result = self.call()
                self.assertEqual(result['status'], 'success', result)
                parties, finance = self.rating_pages()
                self.assertIn('613', parties)
                self.assertIn('613', finance)
                for text in (parties, finance):
                    self.assertNotIn('742', text)
                    self.assertNotIn('В отчёте ОКБ подтверждено отсутствие кредитной истории', text)
                    self.assertNotIn('[FIN-BKI]', text)
                suppressed = self.payload()['persons'][0]['score']
                self.assertEqual(suppressed['status'], 'conflicting')
                self.assertEqual(suppressed['sources'], ['FIN-BKI'])

    def test_standalone_borrower_report_requires_bureau_source_for_same_person(self):
        from render_report import example

        raw = example()
        raw['mode'] = 'borrower'
        output = self.base/'borrower.pdf'
        def text():
            render(raw, output, base_dir=self.base)
            return PdfReader(output).pages[0].extract_text()

        valid = text()
        self.assertIn('742', valid)
        self.assertIn('2026-11-10', valid)
        raw['sources'][1]['credit_report']['person_id'] = 'person'
        mismatched = text()
        self.assertNotIn('742', mismatched)
        self.assertNotIn('Нет однозначной ссылки', mismatched)
        raw['sources'][1]['credit_report']['person_id'] = 'company'
        raw['persons'][0]['score'].update(status='calculated', derivation='Внутренний расчёт')
        calculated = text()
        self.assertNotIn('742', calculated)
        self.assertNotIn('Представлен расчёт', calculated)

    def test_full_payment_and_scenario_values_have_individual_card_labels(self):
        self.page_fixture()
        self.flow['coverage'] = {'complete': False, 'missing_months': ['2025-12']}
        self.debt['records'][0]['payment_schedule'] = {
            'complete': True, 'as_of': '2026-11-17', 'sources': ['REVIEW'],
            'payments': [{'id':'payment','date':'2026-12-17','amount':'2100000.00','sources':['REVIEW']}]}
        self.write_inputs()
        self.assertEqual(self.call()['status'], 'success')
        review = self.payload()['sections']['financial']['review']
        self.assertEqual(review['maximum_month_index'], 2)
        self.assertNotIn('scenario_only', review['metrics']['payments'])
        for key, expected in (('coverage_ratio', 2), ('max_dated_deficit', 300000), ('relative_deficit', 10)):
            metric = review['metrics'][key]
            self.assertEqual(metric['value'], expected)
            self.assertTrue(metric['scenario_only'])
            self.assertFalse(metric['conservative'])
        text = self.text()
        self.assertNotIn('Только сценарий · неполный охват', text)
        self.assertIn('2,10 млн ₽\nМаксимальный', text.replace('2,10\u00a0млн\u00a0₽', '2,10 млн ₽'))
        self.assertIn('2026-12-17 · месяц 2 из 6', text)

    def test_owned_turnover_proof_replays_payment_and_refund_totals_and_rejects_tampering(self):
        self.page_fixture('ip', full=True, complete=True)
        second = 'synthetic-second'
        today = self.case['assessment_date']
        borrower = self.case['borrower']['inn']
        self.case['financial_documents']['bank']['accounts'].append({
            'account': second, 'periods': [{'start': '2025-11-01', 'end': today, 'sources': ['BANK']}],
        })
        self.case['steps']['coverage']['opening']['accounts'].append({
            'account': second, 'amount': '0.00', 'sources': ['BANK'],
        })
        self.flow['accounts'].append({'account': second, 'owner_id': borrower})
        self.case['steps']['cashflow']['transfers'] = {'external_accounts': [], 'decisions': []}
        self.flow['operations'].extend([
            self.row('refund-oct', '2026-10-12', debit='100000.00', category='customer_refund'),
            self.row('debt-oct', '2026-10-21', debit='120000.00', category='debt_payment_unsplit'),
            self.row('own-debit', '2026-10-22', debit='5000000.00', category='own_transfer_matched',
                     counterparty_account=second, pair_id='own-oct'),
            self.row('own-credit', '2026-10-22', credit='5000000.00', category='own_transfer_matched',
                     account=second, counterparty_account='synthetic-account', pair_id='own-oct'),
        ])
        self.debt['records'][0]['settlements'] = [{
            'id': 'payment-'+component, 'date': '2026-10-21', 'component': component, 'amount': amount,
            'sources': ['REVIEW'], 'operation_id': 'debt-oct',
        } for component, amount in [('total', '120000.00'), ('principal', '100000.00'), ('interest', '20000.00')]]
        self.write_inputs()

        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        current = self.work/'current'
        report = self.payload()
        turnover = report['sections']['turnover']
        recent = turnover['monthly'][-1]
        self.assertEqual(recent['receipts']['value'], 500000)
        self.assertEqual(recent['principal_paid']['value'], 100000)
        self.assertEqual(recent['interest_paid']['value'], 20000)
        self.assertEqual(turnover['receipts_average']['value'], 591666.67)
        numeric = self.stage('historical_cashflow')['turnover']['months'][-1]
        self.assertEqual({row['operation_id'] for row in numeric['receipts']['terms']}, {'2026-10', 'refund-oct'})
        self.assertEqual(numeric['principal_paid']['terms'][0]['operation_id'], 'debt-oct')
        self.assertEqual(numeric['interest_paid']['terms'][0]['operation_id'], 'debt-oct')
        self.assertNotIn('Среднее 0,59 млн ₽', self.text())

        replay = self.base/'replay.pdf'
        render(report, replay, base_dir=current, full_route='extended')
        detailed = ' '.join(page.extract_text() for page in PdfReader(replay).pages)
        self.assertIn('Среднее 0,59 млн ₽', detailed)
        saved = replay.read_bytes()
        for field in ('review', 'monthly', 'average', 'source', 'marker'):
            edit = deepcopy(report)
            with self.subTest(field=field):
                if field == 'review':
                    edit['sections']['financial']['review']['metrics']['payments']['value'] = 7
                elif field == 'monthly':
                    edit['sections']['turnover']['monthly'][0]['receipts'].update(value=7, status='confirmed')
                elif field == 'average':
                    edit['sections']['turnover']['receipts_average']['value'] = 7
                elif field == 'source':
                    next(s for s in edit['sources'] if s['id'] == 'FIN-BANK')['locator'] = 'Unrelated evidence'
                else:
                    edit.pop('financial_receipt')
                with self.assertRaises(ReportError):
                    render(edit, replay, base_dir=current, legacy_financial=field == 'marker')
                self.assertEqual(replay.read_bytes(), saved)

        # Refreshing a receipt hash still cannot substitute the original bank rows.
        stage_path = current/'stages/financial_receipt.json'
        original_receipt = stage_path.read_bytes()
        manifest_path = current/'manifest.json'
        original_manifest = manifest_path.read_bytes()
        forged = json.loads(original_receipt)
        forged['ledger']['operations'][0]['credit'] = '750000.00'
        stage_path.write_text(json.dumps(forged))
        digest = hashlib.sha256(stage_path.read_bytes()).hexdigest()
        manifest = json.loads(original_manifest)
        manifest['artifacts']['stages/financial_receipt.json'] = digest
        manifest_path.write_text(json.dumps(manifest))
        edit = deepcopy(report)
        edit['financial_receipt']['sha256'] = digest
        with self.assertRaisesRegex(ReportError, 'Подготовленный реестр не совпадает'):
            render(edit, replay, base_dir=current)
        self.assertEqual(replay.read_bytes(), saved)
        stage_path.write_bytes(original_receipt)
        manifest_path.write_bytes(original_manifest)

        self.debt['records'][0]['settlements'].pop()
        self.flow['operations'].append(self.row('new-customer', '2026-10-28', credit='300.00'))
        self.case['steps']['coverage']['review_id'] = 'new-bank-row-and-incomplete-breakdown'
        self.write_inputs()
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        monthly = self.payload()['sections']['turnover']['monthly'][-1]
        self.assertEqual(monthly['receipts']['value'], 500300)
        self.assertIsNone(monthly['principal_paid']['value'])
        self.assertIsNone(monthly['interest_paid']['value'])
        self.assertEqual(self.stage('historical_cashflow')['turnover']['months'][-1]['unresolved_payment_ids'], ['debt-oct'])
        self.assertEqual(json.loads((self.work/result['backup']/'unified-input.json').read_text()), report)

    def test_contract_receipts_are_summed_from_distinct_reviewed_bank_rows(self):
        self.page_fixture('ip', full=True, complete=True)
        paper = self.base/'customer-contracts.txt'
        paper.write_text('Договоры А и Б. Сумма договора А 18 000 000 рублей. Сопоставление платежей.', encoding='utf-8')
        source_hash = hashlib.sha256(paper.read_bytes()).hexdigest()
        self.case['sources'].append({'id': 'MATCH', 'file': paper.name, 'locator': 'Реестр сверки договоров'})
        self.raw['sources'].append({'id': 'CONTRACT', 'title': 'Договоры с заказчиками', 'locator': 'Договор А',
                                    'revision': source_hash})
        price = {'value': 18000000, 'status': 'confirmed', 'sources': ['CONTRACT'], 'unit': '₽'}
        due = {'value': '2027-06-17', 'status': 'confirmed', 'sources': ['CONTRACT']}
        self.raw['sections']['turnover'] = {'contracts': [
            {'contract_id': 'A', 'amount': price, 'due': due}, {'contract_id': 'B'}, {'contract_id': 'C'},
        ]}
        self.write('report.json', self.raw)
        self.write('agreed-inputs.json', {'schema_version': 1, 'checks': [
            {'path': '/sections/turnover/contracts/0/amount', 'value': price,
             'decision': 'Сумма договора А, согласованная по договору'}],
            'calculation_files': [{'path': paper.name, 'sha256': source_hash}]})
        months = [row['date'][:7] for row in self.flow['operations']]
        allocations = [('A', '540000.00'), ('B', '360000.00')]
        self.flow['operations'] = [
            self.row(uid + '-' + month, month + '-15', credit=value) for uid, value in allocations for month in months
        ]
        self.flow['period']['end'] = self.case['assessment_date']
        self.write_inputs()
        basis = {'start': '2025-11-01', 'end': self.case['assessment_date']}
        config = {'schema_version': 'contract-receipts-1.0', 'contracts': [
            {'contract_id': uid, 'period': basis, 'scope_complete': True, 'sources': ['MATCH'],
             'reason': 'Сверены конкретные строки банка по каждому договору',
             'operation_ids': [uid + '-' + month for month in months],
             **({'balance_basis': 'contract_amount_less_receipts'} if uid == 'A' else {})}
            for uid, _ in allocations
        ]}
        self.case['steps']['financial_report']['contract_receipts'] = 'contract-matches.json'
        self.write('contract-matches.json', config)

        first = self.call()
        self.assertEqual(first['status'], 'success', first)
        current = self.work/'current'
        report = self.payload()
        rows = report['sections']['turnover']['contracts']
        self.assertEqual([row['received']['value'] for row in rows], [6480000, 4320000, None])
        self.assertEqual(rows[0]['amount'], price)
        self.assertEqual(rows[0]['due'], due)
        self.assertEqual(rows[0]['balance']['value'], 11520000)
        self.assertEqual(rows[0]['balance']['status'], 'calculated')
        self.assertIsNone(rows[1]['balance']['value'])
        self.assertNotIn('6 480 000 ₽', self.text())
        self.assertNotIn('4 320 000 ₽', self.text())
        stage = self.stage('contract_receipts')
        self.assertEqual(len(stage['contracts'][0]['operations']), 12)
        self.assertEqual(stage['contracts'][0]['period'], basis)
        self.assertEqual(stage['contracts'][0]['review_sources'], ['MATCH'])
        self.assertEqual(stage['contracts'][0]['known_subtotal'], '6480000.00')
        replay = self.base/'contracts-replay.pdf'
        # Pass the retained JSON text because it carries documentary approvals.
        render((current/'unified-input.json').read_text(), replay, base_dir=current, full_route='extended')
        detailed = ' '.join(page.extract_text() for page in PdfReader(replay).pages)
        self.assertIn('6 480 000 ₽', detailed)
        self.assertIn('4 320 000 ₽', detailed)
        previous = replay.read_bytes()
        modified = deepcopy(report)
        modified['sections']['turnover']['contracts'][0]['received']['value'] = 6480001
        with self.assertRaisesRegex(ReportError, 'повторным расчётом'):
            render(json.dumps(modified), replay, base_dir=current)
        self.assertEqual(replay.read_bytes(), previous)

        original = (current/'report.pdf').read_bytes()
        config['contracts'][1]['operation_ids'].append('A-'+months[0])
        self.write('contract-matches.json', config)
        duplicate = self.call()
        self.assertEqual(duplicate['status'], 'failed', duplicate)
        self.assertIn('только один раз', duplicate['message'])
        self.assertEqual((current/'report.pdf').read_bytes(), original)

        config['contracts'][1]['operation_ids'].pop()
        config['contracts'][1]['scope_complete'] = False
        self.write('contract-matches.json', config)
        partial = self.call()
        self.assertEqual(partial['status'], 'success', partial)
        self.assertIsNone(self.payload()['sections']['turnover']['contracts'][1]['received']['value'])
        self.assertEqual(self.stage('contract_receipts')['contracts'][1]['known_subtotal'], '4320000.00')
        backup = self.work/partial['backup']
        self.assertEqual((backup/'report.pdf').read_bytes(), original)

        self.raw['sections']['turnover']['contracts'][1]['received'] = {'value': 4320000, 'status': 'confirmed',
                                                                      'sources': ['CONTRACT']}
        self.write('report.json', self.raw)
        failure = self.call()
        self.assertEqual(failure['status'], 'failed', failure)
        self.assertIn('документированной сверки', failure['message'])
        self.assertIsNone(self.payload()['sections']['turnover']['contracts'][1]['received']['value'])

        self.raw['sections']['turnover']['contracts'][1].pop('received')
        self.write('report.json', self.raw)
        config['contracts'][0]['operation_ids'].append('A-refund')
        config['contracts'][1].update(scope_complete=True, period={**basis, 'start': '2025-10-01'})
        self.write('contract-matches.json', config)
        self.flow['operations'].append(self.row('A-refund', '2026-10-24', debit='20000.00', category='customer_refund'))
        self.write_inputs()
        self.case['steps']['coverage']['review_id'] = 'review-with-contract-refund'
        revised = self.call()
        self.assertEqual(revised['status'], 'success', revised)
        changed = self.payload()['sections']['turnover']['contracts']
        self.assertEqual(changed[0]['received']['value'], 6460000)
        self.assertEqual(changed[0]['balance']['value'], 11540000)
        self.assertIsNone(changed[1]['received']['value'])
        self.assertIn('не покрывают весь период', changed[1]['received']['reason'])

    def test_financial_receipt_replays_import_from_snapshots_after_originals_are_removed(self):
        self.page_fixture('ip', full=True, complete=True)
        csv = self.base/'bank-extra.csv'
        csv.write_text('Date;Purpose;Debit;Credit;Category\n2026-10-12;Customer payment;0;125000;Customer\n')
        profile = {
            'schema_version': 'local-statement-csv-1.0', 'encoding': 'utf-8', 'delimiter': ';',
            'date_format': '%Y-%m-%d', 'amount_format': {'decimal_separator': '.', 'group_separator': ' ', 'blank_is_zero': True},
            'direction': {'mode': 'separate', 'debit_column': 'Debit', 'credit_column': 'Credit'},
            'columns': {'date': 'Date', 'purpose': 'Purpose', 'category': 'Category'},
            'category_map': {'Customer': {'category': 'revenue', 'status': 'confirmed'}},
            'currency': 'RUB', 'account': self.flow['accounts'][0],
            'period': {'start': '2026-10-01', 'end': '2026-10-31'}, 'coverage': {'complete': True},
            'source_id': 'CSV-EXTRA', 'service_rows': [],
        }
        self.write('bank-profile.json', profile)
        self.case['steps']['cashflow']['imports'] = [{'path': csv.name, 'profile': 'bank-profile.json'}]
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        current = self.work/'current'
        report = self.payload()
        self.assertEqual(report['sections']['turnover']['monthly'][-1]['receipts']['value'], 725000)
        csv.unlink()
        (self.base/'bank-profile.json').unlink()
        replay = self.base/'csv-replay.pdf'
        render(report, replay, base_dir=current)
        self.assertTrue(replay.exists())

    def test_unmarked_archived_financial_payload_requires_explicit_compatibility(self):
        from render_report import example
        archived = example()
        archived.pop('financial_compatibility')
        output = self.base/'historical.pdf'
        with self.assertRaisesRegex(ReportError, 'сохранённого снимка'):
            render(archived, output, base_dir=self.base)
        render(archived, output, base_dir=self.base, legacy_financial=True)
        self.assertIn('Среднее', ' '.join(page.extract_text() for page in PdfReader(output).pages))

    def test_osv_subaccounts_are_rebuilt_from_rows_and_manual_calculation_is_rejected(self):
        self.page_fixture(complete=True)
        financial = self.raw['sections']['financial']
        fact = lambda v: {'status': 'confirmed', 'value': v, 'sources': ['PRIMARY']}
        financial['periods'][2] = fact('10 мес. 2026')
        financial['balance_dates'][2] = fact('2026-10-31')
        self.case['steps']['financial_report']['statement_facts'] = 'osv.json'
        ledger = {
            'as_of': '2026-10-31', 'scope': 'full_ledger', 'source': 'ANNUAL',
            'account_rows': [{'account': '66.01', 'closing_credit': '100.00'},
                             {'account': '66.03', 'closing_credit': '200.00'}],
            'complete_accounts': ['66'],
        }
        self.write('osv.json', {'schema_version': 'financial-statement-facts-1.0',
                                'borrower_id': self.case['borrower']['inn'], 'ledgers': [ledger]})
        self.write('report.json', self.raw)
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        shown = self.payload()['sections']['financial']['statements']['short_term_debt'][2]
        self.assertEqual(shown['value'], 300)
        self.assertEqual(shown['status'], 'calculated')
        self.assertEqual(shown['sources'], ['FIN-ANNUAL'])
        self.assertIn('66.01, 66.03', shown['derivation'])
        before = (self.work/'current/report.pdf').read_bytes()
        financial['statements']['short_term_debt'][2] = {
            'status': 'calculated', 'value': 1234, 'sources': ['PRIMARY'], 'derivation': 'Ручное сложение',
        }
        self.write('report.json', self.raw)
        result = self.call()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('первичные строки', result['message'])
        self.assertEqual((self.work/'current/report.pdf').read_bytes(), before)

    def test_statement_facts_keep_ledger_zero_and_one_profit_method_in_all_periods(self):
        self.page_fixture(complete=True)
        financial = self.raw['sections']['financial']
        fact = lambda v: {'status': 'confirmed', 'value': v, 'sources': ['PRIMARY']}
        financial['periods'][2] = fact('10 мес. 2026')
        financial['balance_dates'][2] = fact('2026-10-31')
        for key in ('revenue', 'operating_profit', 'net_profit'):
            financial['statements'][key] = [None, None, None]
        # A legacy number by itself cannot establish the balance in a shortened form.
        financial['statements']['long_term_debt'][2] = fact(0)
        for source_id in ('FORM23', 'LEDGER24'):
            source = self.base/(source_id+'.txt')
            source.write_text('Учебное подтверждение '+source_id, encoding='utf-8')
            self.sources.append({'id': source_id, 'file': source.name, 'locator': 'page 1',
                                 'sha256': hashlib.sha256(source.read_bytes()).hexdigest()})
        self.case['steps']['financial_report']['statement_facts'] = 'statements.json'
        forms = []
        for year, end, rev, cost, net in [
            (2024, '2024-12-31', 17_200_000, 15_450_000, 250_000),
            (2025, '2025-12-31', 18_000_000, 16_200_000, 300_000),
            (2026, '2026-10-31', 16_000_000, 14_500_000, 250_000),
        ]:
            forms.append({'period_start': f'{year}-01-01', 'period_end': end, 'source': 'FORM23',
                          'basis': 'all_operating_costs_in_2120',
                          'lines': {'2110': rev, '2120': cost, '2400': net}})
        ledger = {'as_of': '2026-10-31', 'scope': 'full_ledger', 'source': 'LEDGER24', 'closing_credit_67': '0.00'}
        descriptors = {'schema_version': 'financial-statement-facts-1.0',
                       'borrower_id': self.case['borrower']['inn'], 'profit_forms': forms, 'ledgers': [ledger]}
        self.write('report.json', self.raw)
        self.write('statements.json', descriptors)
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        data = self.payload()['sections']['financial']['statements']
        for index, value in enumerate([1_750_000, 1_800_000, 1_500_000]):
            result = data['operating_profit'][index]
            self.assertEqual(result['status'], 'calculated')
            self.assertEqual(result['value'], value)
            self.assertEqual(result['sources'], ['FIN-FORM23'])
            self.assertIn('2110', result['derivation'])
            self.assertIn('2120', result['derivation'])
            self.assertEqual(data['revenue'][index]['status'], 'confirmed')
            self.assertEqual(data['net_profit'][index]['status'], 'confirmed')
        self.assertEqual(data['long_term_debt'][2], {
            'as_of': '2026-10-31', 'sources': ['FIN-LEDGER24'], 'status': 'confirmed', 'value': 0,
        })
        source = self.stage('statement_facts')['sources']['LEDGER24']['file']
        self.assertEqual(hashlib.sha256((self.work/'current'/source['path']).read_bytes()).hexdigest(), source['sha256'])
        self.assertRegex(' '.join(self.text().split()), r'Долгосрочные кредиты и займы [\d,.]+ [\d,.]+ 0')
        prior = (self.work/'current/report.pdf').read_bytes()

        financial['statements']['long_term_debt'][2] = fact(100)
        self.write('report.json', self.raw)
        rejected = self.call()
        self.assertEqual(rejected['status'], 'failed')
        self.assertIn('расходится с документами', rejected['message'])
        self.assertEqual((self.work/'current/report.pdf').read_bytes(), prior)

        ledger['scope'] = 'simplified'
        ledger['source'] = 'FORM23'
        ledger.pop('closing_credit_67')
        forms[-1].pop('basis')
        self.write('statements.json', descriptors)
        self.write('report.json', self.raw)
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        data = self.payload()['sections']['financial']['statements']
        self.assertEqual(data['long_term_debt'][2]['status'], 'missing')
        self.assertIsNone(data['long_term_debt'][2]['value'])
        self.assertEqual(data['operating_profit'][2]['status'], 'missing')
        self.assertIsNone(data['operating_profit'][2]['value'])
        self.assertEqual(data['revenue'][2]['value'], 16_000_000)
        self.assertEqual(data['net_profit'][2]['value'], 250_000)

    def test_primary_terms_periods_and_values_preserve_internal_sources(self):
        self.page_fixture()
        for sid in ('OFFER', 'ANNUAL24', 'ANNUAL25', 'RESTATED'):
            self.raw['sources'].append({'id':sid, 'title':'Учебный документ '+sid,
                                        'url':'https://example.com/'+sid, 'locator':'Страница 1'})
        financial = self.raw['sections']['financial']
        financial['fields']['rate']['sources'] = ['OFFER']
        for index, sid in enumerate(('ANNUAL24', 'ANNUAL25')):
            for key in ('periods', 'balance_dates'):
                financial[key][index]['sources'] = [sid]
            for entries in financial['statements'].values():
                entries[index]['sources'] = [sid]
        financial['statements']['net_profit'][0]['sources'] = ['RESTATED']
        self.write('report.json', self.raw)
        self.assertEqual(self.call()['status'], 'success')
        page = PdfReader(self.work/'current/report.pdf').pages[0]
        text = page.extract_text()
        for value in ('24,00 % годовых', '2024', '2025-12-31', '1,5', '2026-11-16'):
            self.assertIn(value, text)
        for sid in ('OFFER', 'ANNUAL24', 'ANNUAL25', 'RESTATED', 'FIN-BKI'):
            self.assertNotIn('['+sid+']', text)
        section = self.payload()['sections']['financial']
        self.assertEqual(section['fields']['rate']['sources'], ['OFFER'])
        self.assertEqual(section['periods'][0]['sources'], ['ANNUAL24'])
        self.assertEqual(section['balance_dates'][1]['sources'], ['ANNUAL25'])
        self.assertEqual(section['statements']['net_profit'][0]['sources'], ['RESTATED'])

    def test_annual_figures_require_the_year_in_the_reviewed_package(self):
        evidence = b'Annual accounts for 2024 only. Revenue RUB 10000000.'
        (self.base / 'ANNUAL.txt').write_bytes(evidence)
        next(source for source in self.sources if source['id'] == 'ANNUAL')['sha256'] = hashlib.sha256(evidence).hexdigest()
        samples = (
            (False, 'Январь–декабрь 2025', 'Январь–октябрь 2026'),
            (True, '2025 г. (РСБУ)', '9 месяцев 2026'),
            (False, None, '10 мес. 2026'),
        )
        for number, (full, annual_label, interim_label) in enumerate(samples):
            with self.subTest(full=full, annual_label=annual_label, interim_label=interim_label):
                self.work = self.base / f'work-annual-{number}'
                self.page_fixture(full=full, complete=full)
                self.case['financial_documents']['annual_statements']['years'] = [
                    {'year': 2024, 'sources': ['ANNUAL']},
                ]
                history = self.raw['sections']['financial']
                history['periods'][1] = None if annual_label is None else {**history['periods'][1], 'value': annual_label}
                history['periods'][2] = {**history['periods'][0], 'value': interim_label}
                history['balance_dates'][2] = {**history['balance_dates'][0], 'value': '2026-10-31'}
                history['statements']['revenue'][2] = {**history['statements']['revenue'][0], 'value': 9000000}
                self.write('report.json', self.raw)
                self.assertEqual(self.call()['status'], 'success')
                financial = self.payload()['sections']['financial']
                self.assertFalse(financial['review']['complete'])
                self.assertEqual(financial['statements']['revenue'][0]['value'], 10000000)
                self.assertEqual(financial['statements']['revenue'][2]['value'], 9000000)
                for key in ('revenue', 'net_profit', 'total_assets'):
                    self.assertEqual(financial['statements'][key][1]['status'], 'missing')
                    self.assertIsNone(financial['statements'][key][1]['value'])
                pages = [page.extract_text() for page in PdfReader(self.work / 'current/report.pdf').pages]
                financial_pages = [page for page in pages if 'Краткая финансовая история' in page]
                self.assertEqual(len(financial_pages), 1)
                text = financial_pages[0]
                self.assertIn('2024-12-31', text)
                self.assertIn('2026-10-31', text)
                self.assertNotIn('2025-12-31', text)
                self.assertNotIn('Годовая отчётность за 2025 г. не получена', text)
                if not full:
                    self.assertEqual(len(pages), 1)

    def debt_equity_fixture(self):
        self.page_fixture()
        self.case['steps']['financial_report']['debt_equity'] = 'debt-equity.json'
        for sid, content in (
            ('DEBT24', '2026-11-16. Процентный долг до займа: 12 500 000,00 ₽.'),
            ('EQUITY24', '2026-11-16. Собственный капитал: 15 000 000,00 ₽.'),
        ):
            evidence = self.base / (sid + '.txt')
            evidence.write_text(content, encoding='utf-8')
            self.sources.append({'id': sid, 'file': evidence.name, 'locator': 'строка 1',
                                 'sha256': hashlib.sha256(evidence.read_bytes()).hexdigest()})

        def balance(amount, source):
            return {'status': 'confirmed', 'value': amount, 'unit': 'RUB',
                    'as_of': '2026-11-16', 'sources': [source]}
        return {'schema_version': 1, 'borrower_id': self.case['borrower']['inn'], 'as_of': '2026-11-16',
                'source_versions': {source['id']: source['sha256'] for source in self.sources
                                    if source['id'] in {'DEBT24', 'EQUITY24'}}, 'facts': {
            'interest_bearing_debt': balance('12500000.00', 'DEBT24'),
            'equity': balance('15000000.00', 'EQUITY24'),
        }}

    def test_debt_equity_replays_from_the_snapshot_and_preserves_the_prior_revision(self):
        facts = self.debt_equity_fixture()
        self.write('debt-equity.json', facts)
        self.assertEqual(self.call()['status'], 'success')
        bundle = self.work / 'current'
        files = ('stages/debt_equity.json', 'report.pdf', 'manifest.json')
        previous = {path: (bundle / path).read_bytes() for path in files}
        receipt = json.loads(previous[files[0]])
        expected = {'rounded': '0.83', 'exact': {'numerator': '5', 'denominator': '6'},
                    'status': 'calculated', 'issues': []}
        self.assertEqual(receipt['result'], expected)
        self.assertIn('Процентный долг / капитал до займа · 2026-11-16 · 0,83 раз', self.text())
        self.assertEqual(len(PdfReader(bundle / 'report.pdf').pages), 1)
        snapshot = receipt['snapshot']
        self.assertEqual(snapshot['assessment_date'], '2026-11-17')
        self.assertEqual(snapshot['inputs'], facts)
        self.assertEqual(set(snapshot['sources']), {'DEBT24', 'EQUITY24'})
        self.assertEqual(set(snapshot['versions']), {'code_sha256', 'method', 'method_sha256'})
        for entry in (snapshot['input_file'], *(source['file'] for source in snapshot['sources'].values())):
            self.assertEqual(hashlib.sha256((bundle / entry['path']).read_bytes()).hexdigest(), entry['sha256'])

        # Replaying uses saved files only, even after the working originals change.
        facts['facts']['interest_bearing_debt']['value'] = '22500000.00'
        self.write('debt-equity.json', facts)
        local = subprocess.run([sys.executable, str(SCRIPTS / 'verified_calculation.py'), str(bundle)],
                               capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(local.stdout), expected)
        replay_pdf = self.base / 'offline-replay.pdf'
        render(self.payload(), replay_pdf, base_dir=bundle)
        self.assertIn('0,83 раз', PdfReader(replay_pdf).pages[0].extract_text())
        full_pdf = self.base / 'full.pdf'
        render({**self.payload(), 'mode': 'full'}, full_pdf, base_dir=bundle)
        self.assertTrue(any('0,83 раз' in page.extract_text() for page in PdfReader(full_pdf).pages))

        revised = self.call()
        self.assertEqual(revised['status'], 'success')
        self.assertIn('Процентный долг / капитал до займа · 2026-11-16 · 1,50 раз', self.text())
        backup = self.work / revised['backup']
        self.assertEqual({path: (backup / path).read_bytes() for path in files}, previous)
        manifest = json.loads((bundle / 'manifest.json').read_text())
        changes = next(stage['changes'] for stage in manifest['stages'] if stage['name'] == 'debt_equity')
        self.assertEqual(changes['facts']['interest_bearing_debt']['before']['value'], '12500000.00')
        self.assertEqual(changes['facts']['interest_bearing_debt']['after']['value'], '22500000.00')
        self.assertEqual((changes['before']['rounded'], changes['after']['rounded']), ('0.83', '1.50'))

    def test_debt_equity_leaves_same_date_balance_conflict_uncalculated(self):
        facts = self.debt_equity_fixture()
        self.write('debt-equity.json', facts)
        financial = self.raw['sections']['financial']
        financial['balance_dates'][2] = {**financial['balance_dates'][1], 'value': facts['as_of']}
        financial['statements']['equity'][2] = {**financial['statements']['equity'][1], 'value': 15000000}
        self.write('report.json', self.raw)
        self.assertEqual(self.call()['status'], 'success')
        bundle = self.work / 'current'
        original = (bundle / 'report.pdf').read_bytes()
        self.assertIn('0,83 раз', self.text())

        edited = self.payload()
        edited['sections']['financial']['statements']['equity'][2]['value'] = 4800000
        with self.assertRaisesRegex(ReportError, 'Изменился капитал в финансовой таблице'):
            render(edited, bundle / 'report.pdf', base_dir=bundle)
        self.assertEqual((bundle / 'report.pdf').read_bytes(), original)

        financial['statements']['equity'][2]['value'] = 4800000
        self.write('report.json', self.raw)
        revised = self.call()
        self.assertEqual(revised['status'], 'success')
        financial_output = self.payload()['sections']['financial']
        ratio = financial_output['ratios']['debt_equity']['before']
        self.assertEqual(ratio['status'], 'conflicting')
        self.assertIsNone(ratio['value'])
        self.assertEqual(financial_output['statements']['equity'][2]['value'], 4800000)
        text = ' '.join(self.text().split())
        self.assertNotIn('Собственный капитал на 2026-11-16 расходится с финансовой таблицей', text)
        self.assertIn('1,27 раз', text)
        self.assertNotIn('0,83 раз', text)
        self.assertEqual((self.work / revised['backup'] / 'report.pdf').read_bytes(), original)
        offline = subprocess.run([sys.executable, str(SCRIPTS / 'verified_calculation.py'), str(bundle)],
                                 capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(offline.stdout)['status'], 'conflicting')

        financial['statements']['equity'][2].update(
            {'status': 'conflicting', 'value': None, 'reason': 'Остаток в двух источниках различается'},
        )
        self.write('report.json', self.raw)
        self.assertEqual(self.call()['status'], 'success')
        self.assertEqual(self.payload()['sections']['financial']['ratios']['debt_equity']['before']['status'],
                         'conflicting')

    def test_old_financial_template_runs_without_new_calculation(self):
        self.page_fixture(complete=True)
        financial = self.raw['sections']['financial']
        financial['ratios'] = {'debt_equity': {'before': {
            'status': 'confirmed', 'value': 999, 'sources': ['PRIMARY'],
        }}}
        self.case['steps']['coverage']['opening']['restrictions_complete'] = False
        self.write('report.json', self.raw)
        self.assertEqual(self.call()['status'], 'success')
        text = ' '.join(self.text().split())
        self.assertNotIn('999 раз', text)
        self.assertNotIn('Не проверена полнота ограничений денег.', text)
        self.assertNotIn('Будущий поток является сценарием', text)
        self.assertNotIn('Подробные расчёты сохранены в материалах проверки', text)

    def test_debt_equity_incomplete_facts_leave_independent_financial_results_available(self):
        template = self.debt_equity_fixture()
        samples = (
            ({'status': 'missing', 'value': None, 'reason': 'Не получен остаток капитала'}, 'missing', 'Не получен остаток капитала'),
            ({'status': 'conflicting', 'value': None, 'reason': 'Баланс и справка расходятся'}, 'conflicting', 'Баланс и справка расходятся'),
            ({'as_of': '2026-11-15'}, 'conflicting', 'нужен остаток на 2026-11-16'),
            ({'value': '0.00'}, 'not_applicable', 'Собственный капитал равен нулю или отрицателен'),
            ({'value': '-1.00'}, 'not_applicable', 'Собственный капитал равен нулю или отрицателен'),
        )
        for update, status, reason in samples:
            with self.subTest(update=update):
                facts = deepcopy(template)
                facts['facts']['equity'].update(update)
                self.write('debt-equity.json', facts)
                self.assertEqual(self.call()['status'], 'success')
                ratio = self.payload()['sections']['financial']['ratios']['debt_equity']['before']
                self.assertEqual(ratio['status'], status)
                self.assertIsNone(ratio['value'])
                text = ' '.join(self.text().split())
                self.assertNotIn(reason, text)
                self.assertIn('1,27 раз', text)

    def test_debt_equity_checks_rounding_and_rejects_report_and_snapshot_tampering(self):
        facts = self.debt_equity_fixture()
        facts['facts']['interest_bearing_debt']['value'] = '9000000.00'
        facts['facts']['equity']['value'] = '8000000.00'
        self.write('debt-equity.json', facts)
        self.assertEqual(self.call()['status'], 'success')
        bundle = self.work / 'current'
        original = (bundle / 'report.pdf').read_bytes()
        self.assertIn('1,12 раз', self.text())  # 9 / 8 = 1.125, tie to even.
        raw = self.payload()
        rule = 'financial.debt_equity.before'
        for shape in ('confirmed', 'value', 'derivation', 'result', 'inputs', 'version', 'without_receipt'):
            with self.subTest(shape=shape):
                edited = deepcopy(raw)
                section = edited['sections']['financial']
                ratio = section['ratios']['debt_equity']['before']
                receipt = section['verified_calculations'][rule]
                if shape == 'confirmed':
                    ratio['status'] = 'confirmed'
                elif shape == 'value':
                    ratio['value'] = 999
                elif shape == 'derivation':
                    ratio['derivation'] = 'Выдуманная формула'
                elif shape == 'result':
                    receipt['result']['rounded'] = '999.00'
                elif shape == 'inputs':
                    receipt['snapshot']['inputs']['facts']['equity']['value'] = '1'
                elif shape == 'version':
                    receipt['snapshot']['versions']['method'] = 'неизвестное правило'
                else:
                    del section['verified_calculations']
                with self.assertRaises(ReportError):
                    render(edited, bundle / 'report.pdf', base_dir=bundle)
                self.assertEqual((bundle / 'report.pdf').read_bytes(), original)
        for mode in ('financial', 'full'):
            with self.subTest(mode=mode):
                edited = {**deepcopy(raw), 'mode': mode}
                section = edited['sections']['financial']
                del section['review'], section['verified_calculations']
                section['ratios']['debt_equity']['before'] = {'status': 'confirmed', 'value': 999,
                                                             'unit': 'раз', 'sources': ['PRIMARY']}
                with self.assertRaisesRegex(ReportError, 'требует сохранённого расчёта'):
                    render(edited, bundle / 'report.pdf', base_dir=self.base)
                self.assertEqual((bundle / 'report.pdf').read_bytes(), original)
        # A prefilled number is rejected at the public runner, even with the
        # calculated status and a valid-looking description and source.
        self.raw['sections']['financial']['ratios'] = {'debt_equity': {'before': {
            'status': 'calculated', 'value': 999, 'sources': ['PRIMARY'], 'derivation': 'Долг делится на капитал',
        }}}
        self.write('report.json', self.raw)
        self.assertEqual(self.call()['status'], 'failed')
        self.assertEqual((bundle / 'report.pdf').read_bytes(), original)
        self.raw['sections']['financial'].pop('ratios')
        self.write('report.json', self.raw)
        changed = self.base / 'EQUITY24.txt'
        changed.write_text('Уточнённый собственный капитал: 8 500 000 ₽', encoding='utf-8')
        next(source for source in self.sources if source['id'] == 'EQUITY24')['sha256'] = hashlib.sha256(changed.read_bytes()).hexdigest()
        self.case['steps']['coverage']['review_id'] = 'v2'
        failed = self.call()
        self.assertEqual(failed['status'], 'failed')
        self.assertIn('Источники исходных фактов изменились', failed['message'])
        self.assertEqual((bundle / 'report.pdf').read_bytes(), original)
        reference = raw['sections']['financial']['verified_calculations'][rule]['snapshot']['input_file']
        (bundle / reference['path']).write_text('{}', encoding='utf-8')
        with self.assertRaisesRegex(ReportError, 'контрольная сумма'):
            render(raw, bundle / 'report.pdf', base_dir=bundle)
        self.assertEqual((bundle / 'report.pdf').read_bytes(), original)

    def test_full_financial_review_preserves_the_offered_amount_on_both_pages(self):
        self.page_fixture(full=True, complete=True)
        for amount, expected in [('40000.00', '40 000 ₽'), ('1234567.89', '1 234 567,89 ₽')]:
            with self.subTest(amount=amount):
                self.work = self.base / ('work-' + amount)
                self.case['steps']['coverage']['proposed_loan']['amount'] = amount
                result = self.call()
                self.assertEqual(result['status'], 'success', result)
                pages = [' '.join(page.extract_text().split())
                         for page in PdfReader(self.work / 'current/report.pdf').pages]
                self.assertIn(expected, pages[0])
                financial = next(text for text in pages if 'Прежние обязательства на шесть месяцев' in text)
                self.assertIn('Сумма займа ' + expected, financial)

    def test_same_form_in_full_mode_and_details_survive(self):
        self.page_fixture();self.assertEqual(self.call()['status'],'success')
        before=self.payload()['sections']['financial']['review']
        self.raw['mode']='full';self.write('report.json',self.raw)
        self.assertEqual(self.call()['status'],'success');after=self.payload()['sections']['financial']['review']
        self.assertEqual(before,after)
        reader=PdfReader(self.work/'current/report.pdf')
        financial=[p.extract_text() for p in reader.pages if 'Покрытие обязательств' in p.extract_text()]
        self.assertEqual(len(financial),1);self.assertIn('1,27 раз',financial[0]);self.assertIn('0,30 млн ₽',financial[0])
        for name in ('historical_cashflow','debt_register','obligation_calendar','coverage'):
            self.assertTrue((self.work/'current/stages'/f'{name}.json').is_file())
        historical=json.loads((self.work/'current/stages/historical_cashflow.json').read_text())
        self.assertIn('historical_coverage',historical['windows']['12m']);self.assertIn('borrowed_share',historical['windows']['6m'])

    def test_context_mismatch_preserves_previous_pdf_and_does_not_attach_to_another_borrower(self):
        self.page_fixture();self.assertEqual(self.call()['status'],'success');saved=(self.work/'current/report.pdf').read_bytes()
        for field,value in [('subject','Другой заёмщик'),('as_of','2026-11-16'),('demo',False)]:
            raw=deepcopy(self.raw);raw[field]=value;self.write('report.json',raw)
            result=self.call();self.assertEqual(result['status'],'failed');self.assertEqual((self.work/'current/report.pdf').read_bytes(),saved)
        self.raw['persons'][0]['identifier']['value']='9999999999';self.write('report.json',self.raw)
        self.assertEqual(self.call()['status'],'failed');self.assertEqual((self.work/'current/report.pdf').read_bytes(),saved)

    def test_incomplete_credit_pack_preserves_documented_loan_terms_and_payments(self):
        self.page_fixture(complete=True)
        self.case['informational_pdf'] = True
        self.case['financial_documents']['credit_reports'] = []
        self.case['steps']['coverage']['proposed_loan'] = {'amount': None, 'sources': []}
        fields = self.raw['sections']['financial']['fields']
        sources = self.raw['sources']
        for name, title in [('CARD', 'Карточка займа'), ('APPLICATION', 'Анкета заёмщика')]:
            sources.append({'id': name, 'title': title, 'locator': 'Учебные условия'})

        def working(value, source, **metadata):
            return {'status': 'unverified', 'value': value, 'sources': [source],
                    'reason': 'Рабочее условие требует подтверждения', **metadata}

        fields.update(amount=working(3100500, 'CARD'), term=working('17 месяцев', 'APPLICATION'),
                      rate=working(23.75, 'APPLICATION'),
                      commission=working(3.25, 'APPLICATION', unit='% от суммы займа'))
        self.write('report.json', self.raw)

        self.debt['records'][0]['sources'] = ['REVIEW']
        self.debt['records'].append(self.contract('UNSCHEDULED', sources=['REVIEW'], amounts={
            'principal': '710000.00', 'interest': '0.00', 'fees': '0.00',
            'total': '710000.00', 'overdue': '0.00',
        }))
        self.write_inputs()
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        self.assertEqual(self.stage('financial_intake')['blockers'][0]['code'], 'credit_report_missing')
        data = self.payload()['sections']['financial']
        extracted = ' '.join(self.text().split())
        for field in ('amount', 'term', 'rate', 'commission'):
            with self.subTest(field=field):
                self.assertEqual(data['fields'][field]['value'], fields[field]['value'])
                self.assertEqual(data['fields'][field]['status'], 'unverified')
                self.assertEqual(data['fields'][field]['sources'], fields[field]['sources'])
        for phrase in ('Получите актуальный отчёт ОКБ по заёмщику', '3 100 500 ₽', 'Карточка займа',
                       '17 месяцев', 'Анкета заёмщика', '23,75 % годовых', 'Комиссия',
                       '3,25 % от суммы займа', 'Требует подтверждения', '0,50 млн ₽',
                       'договоров: 1', 'Подтверждённые платежи', 'Остаток', 'Сценарные платежи',
                       '1,21 млн ₽'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, extracted)
        for key in ('payments', 'coverage_ratio'):
            self.assertIsNone(data['review']['metrics'][key]['value'])
        self.assertFalse(data['review']['complete'])
        self.assertTrue(self.stage('financial_report')['payment_basis']['scenario']['scenario_only'])
        manifest = json.loads((self.work/'current/manifest.json').read_text())
        self.assertTrue(manifest['informational_pdf'])
        self.assertEqual(manifest['data_status'], 'limited')
        render(self.payload(), self.base/'replayed-informational.pdf', base_dir=self.work/'current')

        self.debt['records'].pop()
        self.write_inputs()
        self.work = self.base/'one-known-schedule'
        self.assertEqual(self.call()['status'], 'success')
        review = self.payload()['sections']['financial']['review']
        self.assertEqual(review['payment_basis']['documented']['value'], 500000)
        self.assertNotIn('scenario', review['payment_basis'])
        for key in ('payments', 'coverage_ratio'):
            self.assertIsNone(review['metrics'][key]['value'])

        self.debt['active_obligations_review'] = {
            'as_of': self.case['assessment_date'], 'scope_complete': True,
            'no_active_obligations': False, 'sources': ['REVIEW'],
            'reason': 'Синтетическая сверка всех действующих обязательств по выпискам и договорам.',
        }
        self.case['steps']['coverage']['proposed_loan'] = {'amount': '3000000.00', 'sources': ['REVIEW']}
        self.write_inputs()
        self.work = self.base/'independent-full-schedule'
        self.assertEqual(self.call()['status'], 'success')
        review = self.payload()['sections']['financial']['review']
        self.assertNotIn('payment_basis', review)
        self.assertEqual(review['metrics']['payments']['value'], 500000)
        for key in ('coverage_ratio', 'max_dated_deficit', 'relative_deficit'):
            self.assertIsNotNone(review['metrics'][key]['value'])
            self.assertTrue(review['metrics'][key]['sources'])
            self.assertFalse(review['metrics'][key].get('scenario_only', False))
        self.assertFalse(review['complete'])

        self.case.pop('informational_pdf')
        self.work = self.base/'strict'
        blocked = self.call()
        self.assertEqual(blocked['status'], 'stopped')
        self.assertFalse((self.work/blocked['attempt_dir']/'report.pdf').exists())

        self.page_fixture(complete=True)
        self.work = self.base/'okb'
        self.case['financial_documents']['credit_reports'][0]['status'] = 'no_history'
        self.assertNotIn('ccki', self.case['financial_documents'])
        self.assertEqual(self.call()['status'], 'success')
        self.assertTrue(self.stage('financial_intake')['credit']['documented_no_history'])

    def test_unknown_values_stay_missing_and_bki_gate_cannot_be_bypassed(self):
        self.page_fixture();self.case['steps']['coverage']['proposed_loan']={'amount':None,'sources':[]}
        self.assertEqual(self.call()['status'],'success');payload=self.payload()
        self.assertIsNone(payload['sections']['financial']['review']['metrics']['relative_deficit']['value'])
        self.assertIsNone(payload['sections']['cover']['fields']['amount']['value'])
        saved=(self.work/'current/report.pdf').read_bytes();self.case['financial_documents']['credit_reports']=[]
        result=self.call();self.assertEqual(result['status'],'stopped');self.assertEqual((self.work/'current/report.pdf').read_bytes(),saved)
        self.assertFalse((self.work/result['attempt_dir']/'report.pdf').exists())
    def test_informational_summary_shows_missing_reason_and_preserves_brief_legacy_value(self):
        raw = {'schema_version':1,'mode':'financial','report_id':'INFO','title':'Информационная форма',
               'subject':'Учебная компания','as_of':'2026-11-17',
               'sources':[{'id':'YEAR','title':'Учебная отчётность','locator':'Страница 1'}]}
        missing_reason = 'Финансовый анализ остановлен. Предоставьте обязательный отчёт БКИ.'
        fields = {'summary':{'status':'missing','value':None,'sources':[],'reason':missing_reason}}
        raw['sections'] = {'financial':{'fields':fields}}
        self.assertNotIn('commission', normalize(raw)['sections']['financial']['fields'])
        output = self.base/'information.pdf'
        render(raw,output,base_dir=self.base)
        pages = PdfReader(output).pages
        self.assertEqual(len(pages),1)
        self.assertNotIn(missing_reason, ' '.join(pages[0].extract_text().split()))

        summary = 'Годовая отчётность получена.'
        reason = 'Охват ограничен периодом, указанным в комплекте.'
        fields['summary'] = {'status':'confirmed','value':summary,'sources':['YEAR'],'reason':(reason+' ')*10}
        render(raw,output,base_dir=self.base)
        pages = PdfReader(output).pages
        self.assertEqual(len(pages),1)
        self.assertIn(summary,pages[0].extract_text())
        self.assertNotIn(reason,pages[0].extract_text())

    def test_legacy_ip_input_does_not_bypass_new_page(self):
        self.page_fixture('ip');self.raw['sections']['financial']['ip_input']={'would':'fail legacy renderer'}
        self.write('report.json',self.raw);self.assertEqual(self.call()['status'],'success')
        self.assertNotIn('ip_input',self.payload()['sections']['financial'])
        self.assertIn('Покрытие обязательств',self.text())

    def test_calculation_mark_cannot_be_relabelled_as_primary_and_overflow_keeps_previous(self):
        self.page_fixture();self.assertEqual(self.call()['status'],'success');raw=self.payload();out=self.base/'saved.pdf'
        render(raw,out,base_dir=self.work/'current');saved=out.read_bytes()
        raw['sections']['financial']['review']['metrics']['payments']['status']='confirmed'
        with self.assertRaises(ReportError):render(raw,out,base_dir=self.work/'current')
        self.assertEqual(out.read_bytes(),saved)
        raw=self.payload();raw['sections']['financial']['fields']['term']['value']='Очень длинное условие '*200
        with self.assertRaises(ReportError):render(raw,out,base_dir=self.work/'current')
        self.assertEqual(out.read_bytes(),saved)

    def debt_schedule_fixture(self, mode='corporate', full=False):
        self.page_fixture(mode, full=full, complete=mode == 'corporate')
        terms = {
            'schema_version': 'local-loan-schedule-1.0', 'currency': 'RUB', 'issue_date': '2026-11-17',
            'amount': '3000000.00', 'term_months': '3',
            'rate': {'fixed': True, 'meaning': 'borrower_nominal_annual_percent', 'value': '36.5'},
            'accrual': {'interest_type': 'simple', 'day_count': 'actual_365_fixed',
                        'issue_day': 'exclude', 'repayment_day': 'include'},
            'repayments': [{'date': '2026-12-17', 'amount': '1000000.00'},
                           {'date': '2027-02-17', 'amount': '2000000.00'}],
            'interest_payment_dates': ['2026-12-17', '2027-02-17'],
            'fees': [{'id': 'fixed', 'date': '2026-11-17', 'calculation': 'fixed', 'amount': '20000.00'},
                     {'id': 'percent', 'date': '2026-12-17', 'calculation': 'percent', 'rate_pct': '0.5',
                      'base': 'outstanding_after_repayment'}],
            'rounding': {'mode': 'half_up', 'interest_stage': 'payment'},
            'first_12_months': {'end': '2027-11-17', 'include_issue_day': False, 'include_end_day': True,
                                'cash_include_issue_day': True, 'cash_include_end_day': False},
            'sources': [{'id': 'TERMS', 'file': 'REVIEW.txt', 'locator': 'Учебные условия и график'}],
            'terms_sources': ['TERMS'],
        }
        self.write('loan.json', terms)
        self.case['steps']['loan_schedule'] = 'loan.json'
        return terms

    def test_debt_and_loan_replay_bind_payments_ratios_and_dates_to_saved_inputs(self):
        terms = self.debt_schedule_fixture()
        self.debt['records'][0]['amounts']['total'] = '500000.00'
        self.write('other-loan.json', {**terms, 'fees': []})
        self.case['source_files'] = ['other-loan.json']
        self.write_inputs()
        first = self.call()
        self.assertEqual(first['status'], 'success', first)
        current = self.work/'current'
        original_report = self.payload()
        original_review = original_report['sections']['financial']['review']
        self.assertEqual(original_review['debt_balance']['total']['value'], 500000)
        metrics = original_review['metrics']
        self.assertEqual((metrics['resources']['value'], metrics['payments']['value'], metrics['coverage_ratio']['value']),
                         (4200000, 500000, 8.4))
        schedule = self.stage('loan_schedule')
        # 30 days on 3m at 0.1% daily, then 62 days on 2m at the same rate.
        self.assertEqual([row['interest'] for row in schedule['schedule']], ['0.00', '90000.00', '124000.00'])
        self.assertEqual(schedule['first_12_months']['fees'], '30000.00')
        self.assertEqual(schedule['totals']['payment'], '3244000.00')
        review = original_review['loan_schedule']
        self.assertEqual((review['interest_accrued']['value'], review['fees']['value'], review['last_principal_date']),
                         (214000, 30000, '2027-02-17'))
        text = ' '.join(self.text().split())
        for expected in ('0,21 млн ₽', '30 000,00 ₽', '2027-02-17', '8,40 раз', '0,50 млн ₽'):
            self.assertIn(expected, text)
        replay = self.base/'debt-replay.pdf'
        render(original_report, replay, base_dir=current)
        saved = replay.read_bytes()
        repeated = self.call()
        self.assertEqual(repeated['status'], 'success', repeated)
        self.assertEqual(repeated['run_id'], first['run_id'])
        self.assertEqual(self.payload()['sections']['financial']['review'], original_review)

        stage_path = current/'stages/loan_schedule.json'
        stage_bytes = stage_path.read_bytes()
        manifest_path = current/'manifest.json'
        manifest_bytes = manifest_path.read_bytes()
        forged = json.loads(stage_bytes)
        forged['first_12_months']['fees'] = '80000.00'
        stage_path.write_text(json.dumps(forged))
        manifest = json.loads(manifest_bytes)
        manifest['artifacts']['stages/loan_schedule.json'] = hashlib.sha256(stage_path.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ReportError, 'Сохранённая стадия расходится.*loan_schedule'):
            render(self.payload(), replay, base_dir=current)
        self.assertEqual(replay.read_bytes(), saved)
        stage_path.write_bytes(stage_bytes)
        manifest_path.write_bytes(manifest_bytes)

        receipt_path = current/'stages/financial_receipt.json'
        receipt_bytes = receipt_path.read_bytes()
        manifest = json.loads(manifest_bytes)
        other = next(row for row in manifest['inputs'] if row['path'].endswith('other-loan.json'))
        forged = json.loads(receipt_bytes)
        forged['files']['loan_schedule'].update(origin=other['path'], path=other['snapshot'], sha256=other['sha256'])
        receipt_path.write_text(json.dumps(forged))
        digest = hashlib.sha256(receipt_path.read_bytes()).hexdigest()
        manifest['artifacts']['stages/financial_receipt.json'] = digest
        manifest['financial_input_roles'] = forged['files']
        manifest_path.write_text(json.dumps(manifest))
        payload = self.payload()
        payload['financial_receipt']['sha256'] = digest
        with self.assertRaisesRegex(ReportError, 'Изменилось происхождение входа loan_schedule'):
            render(payload, replay, base_dir=current)
        self.assertEqual(replay.read_bytes(), saved)
        receipt_path.write_bytes(receipt_bytes)
        manifest_path.write_bytes(manifest_bytes)
        manifest = json.loads(manifest_bytes)

        loan = current/manifest['financial_input_roles']['loan_schedule']['path']
        previous = loan.read_bytes()
        loan.write_text(json.dumps({**terms, 'fees': []}))
        with self.assertRaisesRegex(ReportError, 'Изменился сохранённый файл'):
            render(self.payload(), replay, base_dir=current)
        self.assertEqual(replay.read_bytes(), saved)
        loan.write_bytes(previous)

        self.debt['records'][0]['payment_schedule']['payments'][0]['amount'] = '750000.00'
        self.write_inputs()
        stale = self.call()
        self.assertEqual((stale['status'], stale['stage']), ('failed', 'coverage'))
        self.assertEqual((current/'manifest.json').read_bytes(), manifest_bytes)
        self.case['steps']['coverage']['review_id'] = 'review-new-payment'
        changed = self.call()
        self.assertEqual(changed['status'], 'success', changed)
        self.assertNotEqual(changed['run_id'], first['run_id'])
        metrics = self.payload()['sections']['financial']['review']['metrics']
        self.assertEqual((metrics['payments']['value'], metrics['coverage_ratio']['value']), (750000, 5.6))
        retained = self.work/changed['backup']
        self.assertEqual(json.loads((retained/'unified-input.json').read_text())['sections']['financial']['review'], original_review)
        self.assertEqual(len(PdfReader(retained/'report.pdf').pages), len(PdfReader(current/'report.pdf').pages))

    def test_ip_payment_guide_stays_separate_and_unknown_base_keeps_known_part(self):
        terms = self.debt_schedule_fixture('ip', full=True)
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        current = self.work/'current'
        data = self.payload()['sections']['financial']['review']
        scenario = self.stage('ip_credit_load')
        self.assertEqual(scenario['period'], {'start_month': '2026-11', 'end_month': '2027-01'})
        self.assertEqual([row['included_rub'] for row in scenario['months']], ['300000.00', '1800000.00', '300000.00'])
        self.assertEqual(data['ip_load']['payments']['value'], 2400000)
        self.assertTrue(data['ip_load']['payments']['scenario_only'])
        self.assertIsNone(data['metrics']['payments']['value'])
        self.assertEqual(data['payment_basis']['scenario']['value'], 3300000)
        self.assertTrue(data['payment_basis']['scenario']['scenario_only'])
        self.assertIsNone(data['debt_balance']['total']['value'])
        self.assertIn('Нагрузка ИП · сценарий 2 400 000 ₽ 2026-11 – 2027-01', ' '.join(self.text().split()))
        render(self.payload(), self.base/'ip-replay.pdf', base_dir=current)

        self.debt['records'][0]['monthly_payment']['amount'] = None
        contract = self.debt['records'][0]
        contract['payments'] = [
            {'id': 'adds', 'date': '2026-12-19', 'amount': '150000.00', 'treatment': 'additional', 'sources': ['REVIEW']},
        ]
        self.write_inputs()
        self.case['steps']['coverage']['review_id'] = 'ip-known-part-without-monthly-base'
        changed = self.call()
        self.assertEqual(changed['status'], 'success', changed)
        load = self.payload()['sections']['financial']['review']['ip_load']
        self.assertEqual(load['status'], 'partial')
        self.assertEqual(load['payments']['value'], 150000)
        self.assertEqual(self.stage('ip_credit_load')['months'][1]['unknown_contracts'], ['D'])
        self.assertIn('известная часть', load['payments']['reason'].lower())

        terms['basis'] = {'kind': 'scenario', 'assumptions': ['Две даты погашения для проверки нагрузки']}
        self.write('loan.json', terms)
        separate = self.call()
        self.assertEqual(separate['status'], 'success', separate)
        report = self.payload()
        review = report['sections']['financial']['review']
        self.assertEqual(review['loan_schedule']['scenario_assumptions'], terms['basis']['assumptions'])
        self.assertEqual(report['sections']['financial']['fields']['rate']['value'], 24)
        self.assertIn('Отдельный сценарий нового займа', self.text())

        self.case['steps'].pop('loan_schedule')
        self.raw['sections']['financial']['fields']['rate'].update(
            status='calculated', derivation='Произвольные исходные условия')
        self.write('report.json', self.raw)
        retained = (current/'manifest.json').read_bytes()
        rejected = self.call()
        self.assertEqual(rejected['status'], 'failed')
        self.assertIn('сохранённый график', rejected['message'])
        self.assertEqual((current/'manifest.json').read_bytes(), retained)

    def test_selected_terms_keep_six_month_horizon_and_record_renderer_versions(self):
        self.page_fixture(full=True)
        fields = self.raw['sections']['financial']['fields']
        self.raw['sections']['cover'] = {'fields': {
            'rate': dict(fields['rate'], value=19), 'term': dict(fields['term'], value='6 месяцев')}}
        self.write('report.json', self.raw)
        terms={'schema_version':'local-loan-schedule-1.0','currency':'RUB','issue_date':'2026-11-17',
            'amount':'3000000.00','term_months':'3',
            'rate':{'fixed':True,'meaning':'borrower_nominal_annual_percent','value':'0'},
            'accrual':{'interest_type':'simple','day_count':'actual_365_fixed','issue_day':'exclude','repayment_day':'include'},
            'repayments':[{'date':'2027-02-17','amount':'3000000.00'}],'interest_payment_dates':[],'fees':[],
            'rounding':{'mode':'half_up','interest_stage':'payment'},
            'first_12_months':{'end':'2027-11-17','include_issue_day':False,'include_end_day':True,'cash_include_issue_day':True,'cash_include_end_day':False},
            'sources':[{'id':'TERMS','file':'REVIEW.txt','locator':'page 1'}],'terms_sources':['TERMS']}
        self.write('loan.json',terms);self.case['steps']['loan_schedule']='loan.json'
        self.assertEqual(self.call()['status'],'success');first=self.payload()
        self.assertEqual(self.text().count('3 месяцев'), 3)
        terms['term_months']='18';terms['repayments'][0]['date']='2028-05-17';self.write('loan.json',terms)
        self.assertEqual(self.call()['status'],'success');second=self.payload()
        self.assertEqual(self.text().count('18 месяцев'), 3)
        for payload in (first, second):
            for key in ('rate', 'term'):
                self.assertEqual(payload['sections']['cover']['fields'][key],payload['sections']['financial']['fields'][key])
                self.assertEqual(payload['sections']['cover']['fields'][key]['sources'],['FIN-TERMS'])
        self.assertEqual(first['sections']['financial']['review']['horizon'],second['sections']['financial']['review']['horizon'])
        self.assertEqual(first['sections']['financial']['review']['metrics'],second['sections']['financial']['review']['metrics'])
        manifest=json.loads((self.work/'current/manifest.json').read_text())
        versions=manifest['tools']['unified_renderer']
        for filename in ('financial_page.py','render_report.py','report_schema.py'):
            self.assertEqual(versions['scripts/'+filename],hashlib.sha256((SCRIPTS/filename).read_bytes()).hexdigest())
        self.assertTrue(any('/fonts/' in name for name in versions))
        self.assertTrue(any('REVIEW.txt' in record['path'] for record in manifest['inputs']))

    def test_zero_deficit_does_not_invent_date_and_optional_images_are_snapshotted(self):
        from PIL import Image
        self.page_fixture(full=True,complete=True)
        Image.new('RGB',(300,200),'#eeeeee').save(self.base/'cover.png')
        self.raw['sections']['cover']={'image':{'path':'cover.png','caption':'Учебное изображение','kind':'render','sources':['PRIMARY']}}
        self.write('report.json',self.raw)
        result=self.call();self.assertEqual(result['status'],'success',result)
        review=self.payload()['sections']['financial']['review']
        self.assertEqual(review['metrics']['max_dated_deficit']['value'],0)
        self.assertIsNone(review['maximum_date']);self.assertIn('Не возникает',self.text())
        image=self.payload()['sections']['cover']['image']
        self.assertTrue((self.work/'current'/image['path']).is_file())
        manifest=json.loads((self.work/'current/manifest.json').read_text())
        self.assertTrue(any(r['path'].endswith('cover.png') for r in manifest['inputs']))
        old=(self.work/'current/report.pdf').read_bytes();(self.base/'cover.png').write_bytes(b'not an image')
        self.assertEqual(self.call()['status'],'failed');self.assertEqual((self.work/'current/report.pdf').read_bytes(),old)

    def test_full_report_photo_does_not_invalidate_financial_review(self):
        from PIL import Image

        self.page_fixture(full=True, complete=True)
        self.flow['operations'] = []
        self.write_inputs()
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        original = self.stage('coverage')
        fingerprint = original['review_context_sha256']
        self.assertTrue(original['scenario_complete'])
        self.assertEqual(self.call()['status'], 'success')
        self.assertEqual(self.stage('coverage')['review_context_sha256'], fingerprint)

        photo = self.base/'property-scheme.png'
        Image.new('RGB', (400, 250), '#dddddd').save(photo)
        self.sources.append({'id': 'PROPERTY_SCHEME', 'file': photo.name, 'locator': 'property image'})
        self.raw['sections']['cover'] = {'image': {'path': photo.name, 'caption': 'Учебная схема залога',
                                                  'kind': 'render', 'sources': ['PRIMARY']}}
        self.write('report.json', self.raw)
        self.sources.reverse()
        self.debt['sources'].reverse()
        self.flow['sources'].reverse()
        self.write_inputs()
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        less = self.stage('coverage')
        self.assertEqual(less['review_context_sha256'], fingerprint)
        self.assertIn('PROPERTY_SCHEME', less['source_versions'])
        self.assertNotIn('PROPERTY_SCHEME', less['review_source_versions'])
        self.assertFalse(less['changes']['inputs_changed'])
        self.assertEqual(less['max_dated_deficit']['value'], original['max_dated_deficit']['value'])
        self.assertIn('Учебная схема залога', self.text())
        self.assertEqual(self.payload()['mode'], 'full')

    def test_documented_absence_is_independent_of_credit_history_and_reaches_pdf(self):
        self.page_fixture(complete=True)
        self.debt['records'] = []
        credit_report = self.case['financial_documents']['credit_reports'][0]
        credit_report['status'] = 'no_history'
        self.write_inputs()
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        self.assertTrue(self.stage('financial_intake')['credit']['documented_no_history'])
        self.assertIsNone(self.stage('obligation_calendar')['totals']['value'])
        metrics = self.payload()['sections']['financial']['review']['metrics']
        self.assertEqual(metrics['payments']['status'], 'missing')

        # Independent evidence is declared only in the debt register and retained by the runner.
        evidence = self.base/'debt-scope.txt'
        evidence.write_text('Учебная сверка на дату анализа. Остатки по счетам 66 и 67 нулевые. '
                            'Отдельно сверены лизинг, расчёты с поставщиками и остальные обязательства.',
                            encoding='utf-8')
        digest = hashlib.sha256(evidence.read_bytes()).hexdigest()
        self.debt['sources'].append({'id': 'DEBT_SCOPE', 'file': evidence.name, 'locator': 'стр. 1', 'sha256': digest})
        self.debt['active_obligations_review'] = {
            'as_of': '2026-11-17', 'scope_complete': True, 'no_active_obligations': True,
            'sources': ['DEBT_SCOPE'], 'reason': 'Сверены оборотно-сальдовая ведомость и прочие обязательства.',
        }
        credit_report['status'] = 'history'
        self.case['steps']['coverage']['review_id'] = 'verified-debt-scope'
        self.write_inputs()
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        self.assertFalse(self.stage('financial_intake')['credit']['documented_no_history'])
        self.assertEqual(self.stage('debt_register')['source_versions']['DEBT_SCOPE'], digest)
        self.assertEqual(self.stage('debt_register')['totals']['total']['value'], '0.00')
        self.assertEqual(self.stage('obligation_calendar')['totals']['value'], '0.00')
        metrics = self.payload()['sections']['financial']['review']['metrics']
        self.assertEqual(metrics['payments']['value'], 0)
        self.assertEqual(metrics['payments']['sources'], ['FIN-DEBT_SCOPE'])
        self.assertEqual(metrics['coverage_ratio']['status'], 'not_applicable')
        self.assertEqual(metrics['coverage_ratio']['reason'], 'zero_denominator')
        text = ' '.join(self.text().split())
        self.assertRegex(text, r'0,00 ₽ .{0,28}Платежи за полгода|Платежи за полгода .{0,28}0,00 ₽')

        before = (self.work/'current/report.pdf').read_bytes()
        evidence.write_text('Учебная изменённая сверка', encoding='utf-8')
        rejected = self.call()
        self.assertEqual(rejected['status'], 'failed', rejected)
        self.assertEqual(rejected['stage'], 'debt_register')
        self.assertIn('SHA256', rejected['message'])
        self.assertEqual((self.work/'current/report.pdf').read_bytes(), before)

    def test_coverage_ratio_is_not_applicable_with_zero_payments_and_unknown_resources(self):
        self.page_fixture(complete=True)
        self.debt['records'] = []
        self.debt['active_obligations_review'] = {
            'as_of': '2026-11-17', 'scope_complete': True, 'no_active_obligations': True,
            'sources': ['REVIEW'], 'reason': 'Проверено отсутствие прежней нагрузки.',
        }
        self.flow['coverage'] = {'complete': False, 'missing_months': ['2026-07']}
        self.write_inputs()
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        metrics = self.payload()['sections']['financial']['review']['metrics']
        self.assertIsNone(metrics['resources']['value'])
        self.assertEqual(metrics['payments']['value'], 0)
        self.assertIsNone(metrics['coverage_ratio']['value'])
        self.assertEqual(metrics['coverage_ratio']['status'], 'not_applicable')
        self.assertEqual(metrics['coverage_ratio']['reason'], 'zero_denominator')

    def test_known_zero_denominators_and_unused_legacy_fields_do_not_create_document_gaps(self):
        from render_report import example
        self.page_fixture(complete=True)
        self.fixture(flow='0.00')
        self.case['steps']['financial_report']={'input':'report.json'}
        self.debt['records'][0]['payment_schedule']={'complete':True,'as_of':'2026-11-17','sources':['REVIEW'],'payments':[]}
        self.write_inputs()
        result=self.call();self.assertEqual(result['status'],'success',result)
        payload=self.payload();review=payload['sections']['financial']['review']
        self.assertTrue(review['complete'])
        self.assertEqual(review['metrics']['coverage_ratio']['status'],'not_applicable')
        self.assertEqual(review['history']['6m']['fields']['borrowed_share']['reason'],'zero_denominator')
        self.assertNotIn('Не рассчитан: знаменатель 0',self.text())
        self.assertEqual(normalize(payload)['data_status'],'documented')
        # Isolate financial completeness inside a synthetic full form whose other
        # absent fields are explicitly inapplicable for this acceptance case.
        full=example();full['subject']=payload['subject'];full['persons']=payload['persons']
        full['sources']+=payload['sources'];full['sections']['financial']=payload['sections']['financial']
        full['sections']['cover']['fields'].update(payload['sections']['cover']['fields'])
        full=normalize(full);full.pop('data_status')
        def inapplicable(x):
            if isinstance(x,dict):
                if x.get('status')=='missing':x.update(status='not_applicable',reason='Не применяется в учебном примере')
                for v in x.values():inapplicable(v)
            elif isinstance(x,list):
                for v in x:inapplicable(v)
        for key,value in full.items():
            if key!='sections':inapplicable(value)
        for key,value in full['sections'].items():
            if key!='financial':inapplicable(value)
        self.assertEqual(normalize(full)['data_status'],'documented')
        full['sections']['financial']['statements']['revenue'][0]=None
        self.assertEqual(normalize(full)['data_status'],'insufficient')
        payload['sections']['financial']['review']['complete']=False
        self.assertEqual(normalize(payload)['data_status'],'insufficient')

    def test_unverified_primary_history_retains_value_and_keeps_status_internal(self):
        self.page_fixture(complete=True)
        self.raw['sections']['financial']['statements']['revenue'][0].update(status='unverified',reason='Первичное значение требует сверки')
        self.write('report.json',self.raw)
        result=self.call();self.assertEqual(result['status'],'success',result)
        self.assertNotIn('Не подтверждено:',self.text())
        self.assertRegex(self.text(), r'Выручка\s+10\s+12')
        self.assertEqual(normalize(self.payload())['data_status'],'insufficient')

    def test_accounting_ip_keeps_ip_identity_with_annual_history(self):
        self.page_fixture()
        self.case['borrower']={'name':'Учебный ИП с бухучётом','inn':'123456789012'}
        self.case['financial_documents']['credit_reports'][0]['subject_inn']='123456789012'
        self.fixture();self.case['steps']['financial_report']={'input':'report.json'}
        self.raw['subject']=self.case['borrower']['name']
        self.raw['persons'][0].update(name=self.case['borrower']['name'])
        self.raw['persons'][0]['identifier']['value']=self.case['borrower']['inn']
        self.write('report.json',self.raw)
        result=self.call();self.assertEqual(result['status'],'success',result)
        payload=self.payload()
        self.assertEqual(payload['persons'][0]['kind'],'ip')
        self.assertEqual(payload['sections']['financial']['kind'],'company')
        self.assertIn('Краткая финансовая история',self.text())
        self.assertNotIn('Денежные потоки ИП',self.text())
