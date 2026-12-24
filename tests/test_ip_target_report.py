"""Acceptance for the standalone IP report through the public financial runner."""
from copy import deepcopy
import csv
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

import test_financial_intake as intake_tests
from unittest import skipUnless, TestCase

if intake_tests.HAS_PDF:
    from pypdf import PdfReader


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT/'examples/validation/ip-target'


@skipUnless(intake_tests.HAS_PDF, 'PDF dependencies unavailable')
class IPTargetReportTests(TestCase):
    setUp = intake_tests.FinancialIntakeTests.setUp
    tearDown = intake_tests.FinancialIntakeTests.tearDown
    call = intake_tests.FinancialIntakeTests.call
    current = intake_tests.FinancialIntakeTests.current

    def case_from_documents(self):
        for path in EXAMPLE.iterdir():
            if path.suffix in ('.txt', '.csv'):
                shutil.copyfile(path, self.base/path.name)
        return json.loads((EXAMPLE/'case.json').read_text())

    def artifact(self):
        return json.loads((self.work/'current/stages/ip_target_report.json').read_text())

    def pdf_path(self):
        return self.work/'current/report.pdf'

    def pdf_text(self):
        reader = PdfReader(self.pdf_path())
        self.assertEqual(len(reader.pages), 1)
        self.assertEqual(reader.metadata.subject, 'ip-target-1.0')
        return reader.pages[0].extract_text()

    def clean_package_runner(self):
        source = ROOT/'skills/borrower-scoring'
        manifest_path = source/'MANIFEST.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        self.assertEqual(manifest['version'], (source/'VERSION').read_text().strip())
        self.assertGreater(len(manifest['files']), 0)
        target = self.base/'clean-install'/'borrower-scoring'
        for relative, expected in manifest['files'].items():
            original = source/relative
            self.assertTrue(original.is_file(), relative)
            payload = original.read_bytes()
            self.assertEqual(sha256(payload).hexdigest(), expected, relative)
            installed = target/relative
            installed.parent.mkdir(parents=True, exist_ok=True)
            installed.write_bytes(payload)
            self.assertEqual(sha256(installed.read_bytes()).hexdigest(), expected, relative)
        target_manifest = target/'MANIFEST.json'
        target_manifest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(manifest_path, target_manifest)
        self.assertEqual(sha256(target_manifest.read_bytes()).hexdigest(),
                         sha256(manifest_path.read_bytes()).hexdigest())
        return target/'modules/financial/scripts/run_local_analysis.py'

    def run_clean_package(self, runner, case, name):
        case_path = self.base/(name+'.json')
        case_path.write_text(json.dumps(case, ensure_ascii=False), encoding='utf-8')
        self.work = self.base/(name+'-work')
        process = subprocess.run([sys.executable, str(runner), str(case_path), str(self.work)],
                                 capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(process.returncode, 0, process.stdout+process.stderr)
        result = json.loads(process.stdout)
        self.assertEqual(result['status'], 'success', result)
        return result

    def test_clean_manifest_package_reproduces_the_ip_report(self):
        case = self.case_from_documents()
        with (self.base/'bank.csv').open(encoding='utf-8-sig') as source:
            rows = list(csv.DictReader(source))
        controls = case['steps']['cashflow']['input']['bank_controls'][0]
        source_credit = sum((Decimal(row['credit_rub']) for row in rows), Decimal(0))
        source_debit = sum((Decimal(row['debit_rub']) for row in rows), Decimal(0))
        self.assertEqual(len(rows), 27)
        self.assertEqual(source_credit, Decimal(controls['credit']))
        self.assertEqual(source_debit, Decimal(controls['debit']))
        self.assertEqual(Decimal(controls['opening']) + source_credit - source_debit,
                         Decimal(controls['closing']))
        runner = self.clean_package_runner()
        self.run_clean_package(runner, case, 'clean-complete')
        staged = self.artifact()
        self.assertEqual(staged['bank_scope']['operations_count'], 27)
        self.assertEqual(staged['loan']['commission']['value'], '180000.00')
        self.assertEqual(staged['loan']['effective_investor_rate_pct']['value'], '29.28')
        self.assertEqual(staged['bki']['total']['value'], '8500000.00')
        self.assertEqual(staged['flows']['revenue']['value'], 20_155_000)
        self.assertEqual(Decimal(staged['calculations']['inflows_total']), Decimal('23190000'))
        self.assertEqual(Decimal(staged['calculations']['outflows_total']), Decimal('16646417'))
        self.assertEqual(self.current()['data_status'], 'limited')
        complete_pdf = self.pdf_path().read_bytes()
        text = self.pdf_text()
        self.assertIn('3,180 млн ₽ / Ставка по займу 28% годовых / 8 месяцев', text)
        self.assertIn('20,155 млн ₽', text)
        self.assertEqual(self.run_clean_package(runner, case, 'clean-complete')['status'], 'success')
        self.assertEqual(self.pdf_path().read_bytes(), complete_pdf)

        incomplete = deepcopy(case)
        settings = incomplete['steps']['ip_target_report']
        for key in ('term_months', 'maturity_date', 'investor_rate_pct', 'commission_basis'):
            settings['loan'].pop(key)
        incomplete['financial_documents']['bank']['all_accounts_confirmed'] = False
        settings['loan']['requested_term_months'] = {
            'status': 'confirmed', 'value': '18', 'sources': ['DEAL-DATES']}
        settings['loan']['borrower_rate_pct'] = {
            'status': 'confirmed', 'value': '27', 'sources': ['DEAL-INVESTOR']}
        self.run_clean_package(runner, incomplete, 'clean-incomplete')
        partial = self.artifact()
        self.assertTrue(partial['bank_scope']['incomplete'])
        self.assertIsNone(partial['loan']['effective_investor_rate_pct']['value'])
        self.assertIsNone(partial['loan']['commission']['value'])
        self.assertEqual(partial['credit_load']['status'], 'partial')
        partial_text = self.pdf_text()
        self.assertIn('3,180 млн ₽ / Ставка по займу 27% годовых / 18 месяцев', partial_text)
        self.assertIn('Всего за период (известная часть)', partial_text)
        self.assertNotIn('Эффективная ставка', partial_text)
        self.assertNotIn('Неполный охват', partial_text)

    def test_defaults_to_okb_when_other_bureau_is_available(self):
        case = self.case_from_documents()
        raw = case['steps']['ip_target_report']['credit_history']
        raw.pop('bureau')
        optional = self.base / 'optional.txt'
        optional.write_text('Учебный отчёт другого бюро.', encoding='utf-8')
        case['sources'].append({'id': 'OTHER-BUREAU', 'file': optional.name, 'locator': 'стр. 1',
                                'sha256': sha256(optional.read_bytes()).hexdigest()})
        okb = case['financial_documents']['credit_reports'][0]
        case['financial_documents']['credit_reports'].append(
            {**okb, 'bureau': 'Другое бюро', 'sources': ['OTHER-BUREAU']}
        )
        self.assertEqual(self.call(case)['status'], 'success')
        self.assertEqual(self.artifact()['bki']['total']['value'], '8500000.00')

    def test_model_extraction_to_reproducible_pdf(self):
        case = self.case_from_documents()
        self.assertEqual(self.call(case)['status'], 'success')
        staged = self.artifact()
        self.assertEqual(staged['bank_scope']['operations_count'], 27)
        self.assertEqual(staged['loan']['commission']['value'], '180000.00')
        self.assertEqual(staged['loan']['commission']['status'], 'calculated')
        self.assertEqual(staged['loan']['effective_investor_rate_pct']['value'], '29.28')
        self.assertEqual(staged['bki']['total']['value'], '8500000.00')
        self.assertEqual(staged['bki']['overdue']['value'], '0.00')
        self.assertEqual(staged['flows']['revenue']['value'], 20_155_000)
        self.assertEqual(Decimal(staged['calculations']['inflows_total']), Decimal('23190000'))
        self.assertEqual(Decimal(staged['calculations']['outflows_total']), Decimal('16646417'))
        self.assertEqual(len(staged['calculations']['monthly_client_average']['months']), 12)
        self.assertEqual(staged['debt_payments']['own_platform']['value'], '1320000.00')
        self.assertEqual(staged['debt_payments']['platform_contracts']['value'], 1)
        calendar = staged['credit_load']
        self.assertEqual(calendar['regular_monthly_rub'], '212323.00')
        self.assertEqual(calendar['months'][0]['included_rub'], '1712323.00')
        self.assertEqual(calendar['total_rub'], '3198584.00')
        self.assertEqual(self.current()['data_status'], 'limited')  # Scenario contains extrapolation.
        text = self.pdf_text()
        for token in ('3,180 млн ₽ / Ставка по займу 28% годовых / 8 месяцев', '212 323 ₽/мес.', '3,199 млн ₽',
                      'Эскроу заказчика / Сбербанк', 'Регулярные платежи продолжены по сценарию.',
                      'штрафы и пени 0,001 млн ₽'):
            self.assertIn(token, text)
        self.assertNotIn('Эффективная ставка', text)
        self.assertNotIn('180 тыс. ₽', text)
        self.assertNotIn('К выдаче', text)
        self.assertNotIn('Включено в', text)
        for heading in ('Выручка от основного вида деятельности по месяцам (млн ₽)',
                        'Календарный план погашения (млн ₽)'):
            self.assertIn(heading, text)
        for removed in ('Вывод', 'По представленным счетам', 'Выручка: денежные оплаты'):
            self.assertNotIn(removed, text)
        self.assertLess(text.index('Всего за 8 месяцев'), text.index('Регулярно по 2 договорам'))
        previous = self.pdf_path().read_bytes()
        outcome = self.call(case)
        self.assertEqual(outcome['status'], 'success', outcome)
        self.assertEqual(self.pdf_path().read_bytes(), previous)

    def test_incomplete_scope_and_unknown_values_survive(self):
        case = self.case_from_documents()
        settings = case['steps']['ip_target_report']
        for key in ('term_months', 'maturity_date', 'investor_rate_pct', 'commission_basis'):
            settings['loan'].pop(key)
        case['financial_documents']['bank']['all_accounts_confirmed'] = False
        settings['loan']['requested_term_months'] = {'status': 'confirmed', 'value': '18', 'sources': ['DEAL-DATES']}
        settings['loan']['borrower_rate_pct'] = {'status': 'confirmed', 'value': '27', 'sources': ['DEAL-INVESTOR']}
        result = self.call(case)
        self.assertEqual(result['status'], 'success', result)
        staged = self.artifact()
        self.assertEqual(staged['flows']['revenue']['value'], 20_155_000)
        self.assertEqual(staged['bki']['overdue']['value'], '0.00')  # Documentary zero.
        self.assertTrue(staged['bank_scope']['incomplete'])
        self.assertIsNotNone(staged['calculations']['monthly_client_average']['value'])
        self.assertEqual(sum(Decimal(item['fact']['value']) for item in staged['monthly_client_receipts']),
                         Decimal('20155000.00'))
        self.assertTrue(all(item['fact']['known_subtotal'] == item['fact']['value']
                            for item in staged['monthly_client_receipts']))
        self.assertIsNone(staged['loan']['effective_investor_rate_pct']['value'])
        self.assertIsNone(staged['loan']['commission']['value'])
        calendar = staged['credit_load']
        self.assertEqual(calendar['total_rub'], '1273938.00')
        self.assertEqual(calendar['status'], 'partial')
        self.assertEqual(calendar['period_months'], 6)
        self.assertEqual(calendar['projection']['horizon'], {
            'start': '2026-12-01', 'end_exclusive': '2027-06-01', 'months': 6,
            'boundary_rule': 'full_calendar_months_end_exclusive',
        })
        self.assertEqual([item['start_month'] for item in calendar['calendar']],
                         ['2026-12', '2027-01', '2027-02', '2027-03', '2027-04', '2027-05'])
        self.assertTrue(all(item['included_rub'] == '212323.00' for item in calendar['calendar']))
        self.assertIn('дек 26', self.pdf_text())
        self.assertIn('май 27', self.pdf_text())
        self.assertIn('3,180 млн ₽ / Ставка по займу 27% годовых / 18 месяцев', self.pdf_text())
        self.assertNotIn('по анкете', self.pdf_text())
        self.assertIn('Всего за период (известная часть)', self.pdf_text())
        self.assertNotIn('Неполный охват', self.pdf_text())

    def test_planned_repayment_from_model_limits_calendar_inclusively(self):
        case = self.case_from_documents()
        loan = case['steps']['ip_target_report']['loan']
        loan['planned_first_disbursement_date'] = {
            'status': 'confirmed', 'value': '2026-11-25', 'sources': ['DEAL-DATES'],
        }
        loan['planned_days_to_repayment'] = {
            'status': 'confirmed', 'value': '100', 'sources': ['DEAL-DATES'],
        }
        debt = case['steps']['debt_register']['records'][1]
        debt['payments'].extend([
            {'id': 'model-last-date', 'date': '2027-03-05', 'amount': '600000', 'treatment': 'additional', 'sources': ['BKI-VBETON']},
            {'id': 'after-model-date', 'date': '2027-03-06', 'amount': '900000', 'treatment': 'additional', 'sources': ['BKI-VBETON']},
        ])
        output = self.call(case)
        self.assertEqual(output['status'], 'success', output)
        report = self.artifact()
        loan = report['loan']
        self.assertEqual(loan['term_months']['value'], '8.00')
        self.assertEqual(loan['planned_repayment_date']['value'], '2027-03-05')
        self.assertEqual(loan['planned_repayment_date']['status'], 'calculated')
        load = report['credit_load']
        self.assertEqual(load['projection']['horizon']['start'], '2026-12-01')
        self.assertEqual(load['projection']['horizon']['end_exclusive'], '2027-03-06')
        self.assertEqual(load['calendar'][-1]['included_rub'], '812323.00')
        self.assertEqual(load['total_rub'], '1449292.00')
        self.assertIn('01.12.2026–05.03.2027, до планового погашения', self.pdf_text())
        self.assertIn('3,180 млн ₽ / Ставка по займу 28% годовых / 100 дней', self.pdf_text())

    def test_regularity_gap_publishes_only_a_subtotal(self):
        case = self.case_from_documents()
        case['steps']['debt_register']['records'][1].pop('monthly_payment')
        result = self.call(case)
        self.assertEqual(result['status'], 'success', result)
        staged = self.artifact()['credit_load']
        self.assertEqual(staged['status'], 'partial')
        self.assertEqual(staged['total_rub'], '2460000.00')
        self.assertIn('Всего за период (известная часть)', self.pdf_text())

    def test_empty_register_without_bank_controls_does_not_tell_the_reader_zero(self):
        case = self.case_from_documents()
        flow = case['steps']['cashflow']['input']
        flow['operations'].clear()
        flow.pop('bank_controls')
        case['steps']['ip_target_report']['platform_payments'] = []
        self.assertEqual(self.call(case)['status'], 'success')
        staged = self.artifact()
        self.assertTrue(staged['bank_scope']['incomplete'])
        self.assertIsNone(staged['flows']['revenue']['value'])
        self.assertIsNone(staged['calculations']['inflows_total'])
        self.assertTrue(all(month['fact']['value'] is None for month in staged['monthly_client_receipts']))
        self.assertNotIn('штрафы и пени', self.pdf_text().lower())
        self.assertNotIn('Неполный охват', self.pdf_text())

    def test_refund_can_make_monthly_revenue_negative(self):
        case = self.case_from_documents()
        flow = case['steps']['cashflow']['input']
        refund = next(row for row in flow['operations'] if row['id'] == 'REF1')
        refund.update(date='2026-11-12', debit='520000.00')
        control = flow['bank_controls'][0]
        control.update(debit='17166417.00', closing='7788583.00')
        self.assertEqual(self.call(case)['status'], 'success')
        staged = self.artifact()
        self.assertEqual(staged['monthly_client_receipts'][-1]['fact']['value'], '-100000.00')
        self.assertEqual(staged['flows']['revenue']['value'], 19900000)
        self.assertIn('-0,1', self.pdf_text())

    def test_grouped_platform_payments_count_each_operation_and_distinct_number_once(self):
        case = self.case_from_documents()
        operations = {row['id']: row for row in case['steps']['cashflow']['input']['operations']}
        first, second = operations['WB1'], operations['WB2']
        first.update(counterparty='ООО «ВБетон»', purpose='Погашение по ИПР-01 и ИПР-02')
        second.update(counterparty='ООО «ВБетон»', purpose='Погашение по ИПР-02')
        payments = [
            {'operation_id': 'WB1', 'contract_ids': ['ИПР-01', 'ИПР-02'], 'sources': [first['source']]},
            {'operation_id': 'WB2', 'contract_ids': ['ИПР-02'], 'sources': [second['source']]},
        ]
        case['steps']['ip_target_report']['platform_payments'] = payments
        self.assertEqual(self.call(case)['status'], 'success')
        totals = self.artifact()['debt_payments']
        self.assertEqual(totals['own_platform']['value'], '1320000.00')
        self.assertEqual(totals['platform_contracts']['value'], 2)
        payments[0]['contract_ids'].append('ИПР-03')
        rejected = self.call(case)
        self.assertIn('номера договоров из банковской строки', rejected['message'])

    def test_balances_schedules_and_monthly_reference_are_separate(self):
        case = self.case_from_documents()
        settings = case['steps']['ip_target_report']
        bank, platform = case['steps']['debt_register']['records']
        bank['amounts']['principal'] = '6100000.00'
        platform['amounts']['principal'] = '0.00'
        platform['as_of'] = '2026-11-15'
        guarantee = deepcopy(platform)
        guarantee.update(id='GUARANTEE-01', contract_id='GUARANTEE-01', creditor_id='Учебный кредитор', role='guarantor')
        guarantee['amounts']['principal'] = '2400000.00'
        guarantee.pop('payments')
        case['steps']['debt_register']['records'].append(guarantee)
        settings['balance_classifications'] = [{'contract_id': 'VB-01', 'group': 'platform', 'sources': ['BKI-VBETON']}]
        settings['monthly_reference'] = {'label': 'Проценты и платёж по карте, в среднем за месяц', 'components': [
            {'label': 'Проценты банка', 'rows': [
                {'id': 'BKI-BANK:1', 'month': '2026-12', 'amount': '10.01', 'sources': ['BKI-BANK']},
                {'id': 'BKI-BANK:2', 'month': '2026-12', 'amount': '11.00', 'sources': ['BKI-BANK']},
                {'id': 'BKI-BANK:3', 'month': '2027-01', 'amount': '22.02', 'sources': ['BKI-BANK']},
            ]},
            {'label': 'Платёж по карте', 'rows': [
                {'id': 'BKI-VBETON:1', 'month': '2026-12', 'amount': '9.99', 'sources': ['BKI-VBETON']},
            ]},
        ]}
        settings['loan']['interest_repayment'] = {'status': 'confirmed', 'value': 'ежемесячно', 'sources': ['DEAL-DATES']}
        self.assertEqual(self.call(case)['status'], 'success')
        report = self.artifact()
        self.assertEqual([(x['group'], x['as_of'], x['value']) for x in report['debt_balances']], [
            ('bank', '2026-11-16', '6100000.00'), ('platform', '2026-11-15', '0.00')])
        self.assertEqual(report['monthly_reference']['value'], '32')
        self.assertIn('Займы ВБетон', self.pdf_text())
        previous = self.pdf_path().read_bytes()
        bank['payment_schedule'] = {'complete': True, 'as_of': '2026-11-16', 'sources': ['BKI-BANK'], 'payments': [
            {'id': 'schedule-a', 'date': '2026-12-03', 'amount': '1500.13', 'sources': ['BKI-BANK']},
            {'id': 'schedule-b', 'date': '2027-01-03', 'amount': '2500.14', 'sources': ['BKI-BANK']},
        ]}
        self.assertEqual(self.call(case)['status'], 'success')
        report = self.artifact()
        self.assertEqual(report['credit_load']['documented_schedules']['total_rub'], '4000.27')
        self.assertEqual(report['credit_load']['regular_monthly_rub'], '92323.00')
        self.assertNotEqual(self.pdf_path().read_bytes(), previous)
        self.assertIn('Всего по графикам за период', self.pdf_text())
        self.assertIn('Ставка по займу', self.pdf_text())
        self.assertIn('Проценты — ежемесячно', self.pdf_text())
        # The saved calculation produces the identical page without another source read.
        retained = self.work/'current/stages/ip_target_report.json'
        rendered = self.base/'reused.pdf'
        script = ROOT/'skills/borrower-scoring/modules/financial/scripts/ip_target_report.py'
        process = subprocess.run([sys.executable, str(script), '--prepared', str(retained), str(rendered)],
                                 capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(rendered.read_bytes(), self.pdf_path().read_bytes())
        report['credit_load']['documented_schedules']['total_rub'] = '1.00'
        tampered = self.base/'tampered.json'
        tampered.write_text(json.dumps(report), encoding='utf-8')
        rejected = subprocess.run([sys.executable, str(script), '--prepared', str(tampered), str(rendered)],
                                  capture_output=True, text=True)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(rendered.read_bytes(), self.pdf_path().read_bytes())

    def test_related_and_unknown_platform_balances_are_displayed_by_evidence(self):
        case = self.case_from_documents()
        settings = case['steps']['ip_target_report']
        bank, related = case['steps']['debt_register']['records']
        bank['amounts']['principal'] = '6100000.00'
        related['amounts']['principal'] = '2400000.00'
        related['as_of'] = '2026-11-15'
        new_bank = deepcopy(bank)
        new_bank.update(id='BANK-02', contract_id='BANK-02', creditor_id='Другой учебный банк', as_of='2026-11-14')
        new_bank['amounts'] = {'principal': '3000.00', 'total': '3000.00', 'overdue': '0.00'}
        case['steps']['debt_register']['records'].append(new_bank)
        settings['credit_history']['register_complete'] = False
        settings['balance_classifications'] = [{'contract_id': 'VB-01', 'group': 'related', 'sources': ['BKI-VBETON']}]
        settings['monthly_reference'] = {'label': 'Проценты, в среднем за месяц', 'components': [
            {'label': 'Проценты', 'rows': [
                {'id': 'BKI-BANK:1', 'month': '2026-12', 'amount': '21.01', 'sources': ['BKI-BANK']},
                {'id': 'BKI-BANK:2', 'month': '2027-01', 'amount': None, 'sources': ['BKI-BANK']},
            ]},
        ]}
        self.assertEqual(self.call(case)['status'], 'success')
        report = self.artifact()
        self.assertIsNone(report['monthly_reference']['value'])
        self.assertEqual([(x['group'], x['as_of'], x['value']) for x in report['debt_balances']], [
            ('bank', '2026-11-14', '3000.00'), ('bank', '2026-11-16', '6100000.00'),
            ('related', '2026-11-15', '2400000.00')])
        self.assertIn('Связанные лица', self.pdf_text())
        self.assertNotIn('Займы ВБетон', self.pdf_text())

    def test_contractual_maturity_and_bureau_rating_survive_without_a_month_term(self):
        case = self.case_from_documents()
        settings = case['steps']['ip_target_report']
        loan = settings['loan']
        loan.pop('term_months')
        loan.pop('issue_date')
        settings['credit_history']['rating'] = {'status': 'confirmed', 'value': '705', 'sources': ['BKI-BANK']}
        settings['credit_history']['rating_max'] = {'status': 'confirmed', 'value': '999', 'sources': ['BKI-BANK']}
        self.assertEqual(self.call(case)['status'], 'success')
        report = self.artifact()
        self.assertIsNone(report['loan']['term_months']['value'])
        self.assertIsNone(report['loan']['planned_repayment_date']['value'])
        self.assertIn('Ставка по займу 28% годовых / до 25.07.2027', self.pdf_text())
        self.assertIn('Рейтинг ОКБ 705 из 999', self.pdf_text())

    def test_same_monthly_payment_under_different_names_is_rejected(self):
        case = self.case_from_documents()
        settings = case['steps']['ip_target_report']
        row = {'id': 'BKI-BANK:строка 5', 'month': '2026-12', 'amount': '120000.00', 'sources': ['BKI-BANK']}
        settings['monthly_reference'] = {'label': 'Платежи, в среднем за месяц', 'components': [
            {'label': 'Банк', 'rows': [row]},
        ]}
        self.assertEqual(self.call(case)['status'], 'success')
        previous = self.pdf_path().read_bytes()
        alias = deepcopy(row)
        alias['id'] = alias['id'].upper()
        settings['monthly_reference']['components'].append({'label': 'Проценты', 'rows': [alias]})
        rejected = self.call(case)
        self.assertEqual(rejected['stage'], 'ip_target_report')
        self.assertIn('повтор исходной строки платежа', rejected['message'])
        self.assertEqual(self.pdf_path().read_bytes(), previous)
        # The same control applies to the saved form, including already calculated averages.
        retained = self.artifact()
        retained['monthly_reference']['components'].append({'label': 'Проценты', 'rows': [alias]})
        tampered = self.base/'tampered.json'
        tampered.write_text(json.dumps(retained), encoding='utf-8')
        script = ROOT/'skills/borrower-scoring/modules/financial/scripts/ip_target_report.py'
        rendered = self.base/'tampered.pdf'
        process = subprocess.run([sys.executable, str(script), '--prepared', str(tampered), str(rendered)],
                                 capture_output=True, text=True)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn('повтор исходной строки платежа', process.stderr)
        self.assertFalse(rendered.exists())

    def test_bad_input_does_not_replace_current_pdf(self):
        case = self.case_from_documents()
        self.assertEqual(self.call(case)['status'], 'success')
        previous = self.pdf_path().read_bytes()
        settings = case['steps']['ip_target_report']
        settings['platform_payments'].append(settings['platform_payments'][0])
        result = self.call(case)
        self.assertEqual(result['stage'], 'ip_target_report', result)
        self.assertIn('уникальное подтверждённое списание', result['message'])
        settings['platform_payments'].pop()
        settings['loan']['effective_investor_rate_pct'] = {'value': '999.99'}
        result = self.call(case)
        self.assertEqual(result['stage'], 'ip_target_report', result)
        self.assertIn('неожиданные поля', result['message'])
        del settings['loan']['effective_investor_rate_pct']
        case['financial_documents']['credit_reports'].clear()
        result = self.call(case)
        self.assertEqual(result['status'], 'stopped')
        self.assertEqual(self.pdf_path().read_bytes(), previous)
