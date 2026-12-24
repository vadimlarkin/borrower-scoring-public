"""One saved conclusion drives the three local materials through the public CLIs."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import unittest

import test_financial_intake
import test_financial_page
import test_follow_up

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'skills/borrower-scoring/modules/financial/scripts'
DAY = '2026-07-14'
BORROWER = 'Учебная компания'
INN = '1234567890'


@unittest.skipUnless(test_financial_intake.HAS_PDF, 'PDF dependencies unavailable')
class DealConclusionTests(unittest.TestCase):
    setUp = test_financial_intake.FinancialIntakeTests.setUp
    tearDown = test_financial_intake.FinancialIntakeTests.tearDown
    call = test_financial_intake.FinancialIntakeTests.call
    row = test_financial_page.FinancialPageTests.row
    contract = test_financial_page.FinancialPageTests.contract
    setup_history = test_financial_page.FinancialPageTests.setup_history
    write_inputs = test_financial_page.FinancialPageTests.write_inputs
    write = test_financial_page.FinancialPageTests.write
    page_fixture = test_financial_page.FinancialPageTests.page_fixture
    fixture = test_financial_page.FinancialPageTests.fixture
    command = test_follow_up.FollowUpTests.command

    def source(self, sid, content, locator='стр. 1'):
        path = self.base / (sid + '.txt')
        path.write_text(content, encoding='utf-8')
        source = {'id': sid, 'file': path.name, 'locator': locator, 'sha256': sha256(path.read_bytes()).hexdigest()}
        self.sources.append(source)
        return source

    def setup_case(self):
        self.run = self.work
        self.project = self.base
        self.page_fixture()
        self.case.update(case_id='SYNTHETIC-CONCLUSION', assessment_date=DAY, render_pdf=False, conclusion_draft=True)
        self.case['steps']['account_51'] = 'account-51.json'
        self.case['steps']['financial_report']['statement_facts'] = 'statements.json'
        self.raw['as_of'] = DAY
        self.raw['sources'][0].update(document_date='2026-07-13', obtained_at='2026-07-13T11:00:00+03:00')
        self.raw['persons'][0].pop('score')
        financial = self.raw['sections']['financial']
        basis = self.source('OFR', 'Компания А. ОФР за полугодие. 2110: 42 000 000 ₽.', 'стр. 1, строка 2110')
        ledger = self.source('OSV', 'ОСВ на 30.06.2026. Кредитовый остаток по счёту 67: 140 000 000 ₽.', 'стр. 2, счёт 67')
        card = self.source('CARD51', 'Карточка 51: 3 100 000 + 100 000 погашения, 700 000 проценты.', 'стр. 1, строки 1–3')
        portfolio = self.source('PORTFOLIO', 'Долг на 30.06.2026: 118 млн + 7 млн Участнику А, 15 млн банку.')
        profile = self.source('PROFILE', 'Участник А контролирует Компанию А и является её кредитором.')
        self.sources[:] = [row for row in self.sources if row['id'] not in {'BANK', 'BKI'}]
        self.before = {row['id']: row for row in self.sources}
        fact = lambda value: {'status': 'confirmed', 'value': value, 'sources': ['PRIMARY']}
        financial['periods'][2] = fact('I полугодие 2026')
        financial['balance_dates'][2] = fact('2026-06-30')
        financial['fields']['term'] = fact('9 месяцев')
        financial['fields'].pop('rate')
        self.write('report.json', self.raw)
        self.write('statements.json', {'schema_version': 'financial-statement-facts-1.0', 'borrower_id': INN,
            'profit_forms': [{'period_start': '2026-01-01', 'period_end': '2026-06-30', 'source': basis['id'],
                              'lines': {'2110': '42000000.00'}}],
            'ledgers': [{'as_of': '2026-06-30', 'source': ledger['id'], 'scope': 'full_ledger',
                         'closing_credit_67': '140000000.00'}]})
        self.accounting = [self.row(uid, day, debit=value, category=kind, source=card['id'])
                           for uid, day, value, kind in [
                               ('paid', '2026-03-21', '3100000.00', 'principal'),
                               ('internal', '2026-06-03', '100000.00', 'principal'),
                               ('percent', '2026-06-10', '700000.00', 'interest')]]
        self.flow.update(period={'start': '2025-07-01', 'end': DAY}, coverage={'complete': False},
                         sources=[self.before['REVIEW']], operations=[])
        self.write('account-51.json', {**self.flow, 'period': {'start': '2026-01-01', 'end': '2026-06-30'},
                                      'coverage': {'complete': True}, 'sources': [card], 'operations': self.accounting})
        self.debt.update(report_date=DAY, sources=[portfolio], records=[
            self.contract(uid, creditor_id=creditor, as_of='2026-06-30', sources=[portfolio['id']],
                          amounts={'principal': amount},
                          payment_schedule={'complete': True, 'as_of': '2026-06-30',
                                            'sources': [portfolio['id']],
                                            'payments': [{'id': uid + '-payment', 'date': '2026-09-15',
                                                          'amount': scheduled, 'sources': [portfolio['id']]}]})
            for uid, creditor, amount, scheduled in [
                ('transfer-debt', 'member-a', '118000000.00', '118000000.00'),
                ('related-loan', 'member-a', '7000000.00', '7000000.00'),
                ('bank-loan', 'other-bank', '15000000.00', '15000000.00')]],
            decisions=[{'action': 'separate', 'contracts': ['transfer-debt', 'related-loan'],
                        'reason': 'Два отдельных обязательства в кредитном портфеле', 'sources': [portfolio['id']]}])
        docs = self.case['financial_documents']
        docs['credit_reports'] = []
        docs['changes_review']['reviewed_on'] = DAY
        docs.pop('bank')
        coverage = self.case['steps']['coverage']
        coverage['proposed_loan']['amount'] = '8000000.00'
        coverage['opening'].update(as_of=DAY, accounts=[], sources=['REVIEW'])
        coverage['opening']['advances_review']['sources'] = ['REVIEW']
        coverage['trend_review']['sources'] = ['REVIEW']
        self.write_inputs()
        code, result = self.command('plan', input={'schema_version': 1, 'mode': 'financial',
            'deal_id': self.case['case_id'], 'project_dir': str(self.project), 'participants': [
                {'id': 'company', 'name': BORROWER, 'kind': 'legal', 'roles': ['borrower'], 'inn': INN}]})
        self.assertEqual(code, 0, result)
        self.risk = {'creditor': {'id': 'member-a', 'name': 'Участник А', 'related': 'confirmed',
                                 'controller': 'confirmed', 'reason': 'Контроль в анкете', 'sources': [profile['id']]},
                     'contracts': ['transfer-debt', 'related-loan'],
                     'competition': {'status': 'confirmed', 'reason': 'Срок выплат попадает на срок нового займа',
                                     'sources': [portfolio['id']]}}
        self.review()

    def review(self, bank=False, okb=None):
        gaps = [
            dict(id='credit', kind='financial_bki', owner='employee', availability='missing', problem='Ответ БКИ передан устно.',
                 location='Рабочая запись / БКИ', action='Подтвердить результат БКИ и охват.', basis=[]),
            dict(id='agreement', kind='document', owner='borrower', availability='missing', problem='Условия исходного перевода долга.',
                 location='Кредитный портфель / 118 млн ₽', action='Предоставьте договор перевода долга.',
                 basis=[self.before['PORTFOLIO']['sha256']]),
        ]
        if okb:
            gaps = [gap for gap in gaps if gap['id'] != 'credit']
        if not bank:
            gaps.append(dict(id='bank', kind='document', owner='borrower', availability='missing',
                             problem='Выписки и перечень счетов за нужный период отсутствуют.',
                             location='Комплект банковских документов',
                             action='Просим представить перечень счетов и выписки по всем расчётным счетам с 01.07.2025 по дату выгрузки с назначениями платежей и остатками. По закрытым счетам — до даты закрытия.',
                             basis=[]))
        receipt = self.before['PROFILE']['sha256']
        kinds = ('deal', 'identity', 'credit_consents', 'credit_reports', 'bank_statements', 'bank_accounts',
                 'tax_documents', 'accounting_statements', 'ledger', 'credit_contracts')
        checks = []
        for kind in kinds:
            gap = ('credit' if not okb else None) if kind == 'credit_reports' else (
                'bank' if not bank and kind in {'bank_statements', 'bank_accounts'} else (
                'agreement' if kind == 'credit_contracts' else None))
            basis = ({'bank_statements': self.bank['sha256'], 'bank_accounts': self.accounts['sha256']}.get(kind, receipt)
                     if bank else receipt)
            checks.append({'requirement': kind, 'subject': BORROWER, 'status': 'missing' if gap else 'received',
                           'reason': 'Сверка учебного комплекта', 'basis': [] if gap else [basis], 'gap_ids': [gap] if gap else []})
            if kind == 'credit_reports' and okb:
                checks[-1].update(basis=[okb['sha256']], okb={
                    'bureau': 'ОКБ', 'subject_inn': INN, 'issued_on': DAY, 'assessed_on': DAY, 'status': 'history'
                })
        code, result = self.command('review-materials', input={'schema_version': 1, 'reviewer': 'Аналитик',
            'reviewed_at': DAY + 'T12:00:00+03:00', 'scope': 'Финансовый анализ юрлица', 'inventory_complete': True,
            'documents': [{'path': s['file'], 'sha256': s['sha256'], 'summary': 'Учебный документ ' + s['id']} for s in self.sources],
            'gaps': gaps, 'independent_actions': [], 'minimum': {'tracker_issue': 'SYNTHETIC-32', 'checks': checks}})
        self.assertEqual(code, 0, result)
        if not bank and not okb:
            code, result = self.command('record-decision', input={'id': 'omit-transfer-agreement', 'at': DAY + 'T12:10:00+03:00',
                'actor': 'Сотрудник', 'gap_ids': ['agreement'], 'action': 'omit_request', 'scope': 'Текущий дозапрос',
                'limits': 'Условия исходного перевода остаются открытыми', 'reason': 'Согласованный учебный объём'})
            self.assertEqual(code, 0, result)

    def conclude(self, name, *args, succeeds=True):
        proc = subprocess.run([sys.executable, str(SCRIPTS / 'deal_conclusion.py'), str(self.work), name, *args],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0 if succeeds else 2, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def save_version(self, number, previous=None, guaranty=False, transfer=False, *, show=True):
        revision = f'v{number}'
        config = {'schema_version': 'deal-conclusion-1.0', 'version': revision, 'previous': previous,
                  'financial_manifest_sha256': sha256((self.work / 'current/manifest.json').read_bytes()).hexdigest(),
                  'risk': self.risk, 'approval': {'id': 'guaranty' if guaranty else 'priority', 'actor': 'Аналитик',
                  'at': DAY + 'T13:00:00+03:00', 'reason': 'Снизить конкуренцию выплат', 'guaranty': guaranty},
                  'reconciled_transfers': [{'account_51_id': 'internal', 'pair_id': 'own-pair',
                                            'reason': 'Сопоставлены счёт, дата и сумма списания'}] if transfer else [],
                  'show_in_pdf': ['bank_coverage', 'bki'] if show else []}
        self.write('conclusion-input.json', config)
        result = self.conclude('save', '--input', str(self.base / 'conclusion-input.json'))
        return {'version': revision, 'sha256': result['sha256']}

    def read_materials(self, version):
        from pypdf import PdfReader

        folder = self.work / 'conclusions' / version
        pdf = PdfReader(folder / 'report.pdf')
        self.assertEqual(len(pdf.pages), 1)
        self.assertAlmostEqual(float(pdf.pages[0].mediabox.width), 595.276, places=2)
        self.assertAlmostEqual(float(pdf.pages[0].mediabox.height), 841.89, places=2)
        text = ' '.join(pdf.pages[0].extract_text().split())
        data = json.loads((folder / 'conclusion.json').read_text())['conclusion']
        self.assertIn(data['report_id'], text)
        request = (folder / 'borrower-request.md').read_text()
        tracker = (folder / 'tracker-resolution.md').read_text()
        header = f'Заключение SYNTHETIC-CONCLUSION, {DAY}, {version}'
        self.assertIn(header, request)
        self.assertIn(header, tracker)
        self.assertEqual(data['delivery_status'], 'draft')
        self.assertEqual(data['data_status'], 'limited')
        self.assertEqual(data['bki']['status'], 'open')
        self.assertIn('Получить актуальный отчёт ОКБ по заёмщику', tracker)
        self.assertNotIn('БКИ', request)
        self.assertNotIn('договор перевода долга', request)
        self.assertTrue(any(item['request_suppressed'] for item in data['follow_up']['items'] if item['id'] == 'agreement'))
        for part in (text, tracker):
            self.assertIn('выручка по ОФР (строка 2110) составила 42,0 млн ₽', part)
            self.assertIn('на проценты — 0,7 млн ₽', part)
            self.assertIn('125,0 млн ₽ основного долга и проценты', part)
            self.assertIn('только после полного расчёта по новому займу', part)
        return folder, text, request, tracker, data

    def receive_bank(self):
        sys.path.insert(0, str(SCRIPTS))
        from check_cashflow import operation_fingerprint

        self.bank = self.source('BANK', 'Списания 3 100 000, 700 000 и перевод 100 000. Зачисление перевода на второй счёт.')
        self.accounts = self.source('ACCOUNTS', 'Перечень двух расчётных счетов Компании А.')
        accounts = ['synthetic-account', 'second']
        self.case['financial_documents']['bank'] = {'all_accounts_confirmed': True, 'sources': ['ACCOUNTS'],
            'accounts': [{'account': item, 'periods': [{'start': '2025-07-01', 'end': DAY, 'sources': ['BANK']}]}
                         for item in accounts]}
        rows = [dict(row, source='BANK') for row in self.accounting if row['id'] != 'internal']
        pair = [
            self.row('own-out', '2026-06-03', debit='100000.00', category='own_out', counterparty_account='second'),
            self.row('own-in', '2026-06-03', credit='100000.00', category='own_in', account='second',
                     counterparty_account='synthetic-account')]
        self.flow.update(coverage={'complete': True}, sources=[self.bank], operations=rows + pair,
                         accounts=[{'account': item, 'owner_id': INN} for item in accounts])
        self.case['steps']['cashflow']['transfers'] = {'decisions': [{'action': 'confirm', 'pair_id': 'own-pair',
            'operation_ids': [row['id'] for row in pair],
            'fingerprints': {row['id']: operation_fingerprint(row) for row in pair},
            'reason': 'Сверены списание и зачисление', 'evidence': {
                'kind': 'statement_pair', 'reference': 'Строки 3 и 4', 'sources': ['BANK']}}]}
        step = self.case['steps']['coverage']
        step['review_id'] = 'v-bank'
        step['opening']['accounts'] = [{'account': item, 'amount': '0.00', 'sources': ['BANK']} for item in accounts]
        self.write_inputs()
        self.review(bank=True)

    def test_okb_closes_internal_credit_action_in_new_conclusion(self):
        self.setup_case()
        okb = self.source('OKB', f'Учебный отчёт ОКБ заёмщика от {DAY}, ИНН {INN}. Кредитная история есть.')
        self.case['financial_documents']['credit_reports'] = [
            {'bureau': 'ОКБ', 'subject_inn': INN, 'issued_on': DAY, 'status': 'history', 'sources': ['OKB']}
        ]
        self.review(okb=okb)
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        saved = self.save_version(1)
        folder = self.work / 'conclusions/v1'
        data = json.loads((folder / 'conclusion.json').read_text())['conclusion']
        self.assertEqual(data['bki']['status'], 'documented')
        self.assertEqual(data['bki']['actions'], [])
        for name in ('borrower-request.md', 'tracker-resolution.md'):
            draft = (folder / name).read_text()
            self.assertNotIn('ОКБ', draft)
            self.assertNotIn('ЦККИ', draft)
        self.assertTrue(self.conclude('reproduce', '--version', 'v1', '--sha256', saved['sha256'])['reproduced'])

    def test_three_revisions_and_integrity(self):
        self.setup_case()
        run = self.call()
        self.assertEqual(run['status'], 'success', run)
        self.assertFalse((self.work / 'current/report.pdf').exists())
        staged_input = self.work / 'current/unified-input.json'
        direct_pdf = self.base / 'direct.pdf'
        renderer = SCRIPTS.parents[2] / 'scripts/render_report.py'
        direct = subprocess.run([sys.executable, str(renderer), str(staged_input), str(direct_pdf)],
                                capture_output=True, text=True)
        self.assertEqual(direct.returncode, 2, direct.stdout + direct.stderr)
        self.assertIn('Внутренняя редакция для заключения требует отдельной проверки', direct.stderr)
        self.assertFalse(direct_pdf.exists())
        initial_calendar = (self.work / 'current/stages/obligation_calendar.json').read_bytes()
        initial_register = json.loads((self.work / 'current/stages/debt_register.json').read_text())
        first = self.save_version(1)
        v1, pdf1, request1, _, _ = self.read_materials('v1')
        self.assertIn('По карточке счёта 51 на погашение основного долга списано 3,2 млн ₽', pdf1)
        self.assertIn('Банковские выписки по всем счетам', pdf1)
        self.assertIn('Проверка актуального отчёта ОКБ не завершена', pdf1)
        self.assertIn('по всем расчётным счетам с 01.07.2025 по дату выгрузки', request1)
        self.assertNotIn('договор личного поручительства', pdf1)
        second = self.save_version(2, first, guaranty=True)
        v2, pdf2, request2, tracker2, saved = self.read_materials('v2')
        self.assertEqual(request1.replace(', v1\n', ', v2\n'), request2)
        for material in (pdf2, tracker2):
            self.assertEqual(material.count('договор личного поручительства'), 1)
        self.assertIn('с условием об очередности платежей', pdf2)
        self.assertIn('заёмщик, Участник А и кредиторы по новому займу', tracker2)
        self.assertEqual(saved['risk']['signing_status'], 'pending')
        self.assertEqual((v2 / 'financial/stages/obligation_calendar.json').read_bytes(), initial_calendar)
        self.assertEqual(initial_register['totals']['principal']['value'], '140000000.00')

        self.receive_bank()
        run = self.call()
        self.assertEqual(run['status'], 'success', run)
        third = self.save_version(3, second, guaranty=True, transfer=True, show=False)
        v3, pdf3, request3, tracker3, adjusted = self.read_materials('v3')
        self.assertIn('По банковским выпискам на погашение основного долга списано 3,1 млн ₽', pdf3)
        self.assertIn('перевод между своими счетами на 0,1 млн ₽', pdf3)
        self.assertIn('Открытых запросов заёмщику нет.', request3)
        self.assertNotIn('Проверка актуального отчёта ОКБ не завершена', pdf3)
        self.assertIn('Проверка актуального отчёта ОКБ не завершена', tracker3)
        self.assertEqual(saved['revenue'], adjusted['revenue'])
        self.assertEqual(saved['risk'], adjusted['risk'])
        self.assertEqual((v3 / 'financial/stages/obligation_calendar.json').read_bytes(), initial_calendar)
        for version in (first, second, third):
            result = self.conclude('reproduce', '--version', version['version'], '--sha256', version['sha256'])
            self.assertTrue(result['reproduced'])

        original = (v1 / 'borrower-request.md').read_bytes()
        (v1 / 'borrower-request.md').write_bytes(original + b'bad')
        self.assertIn('SHA-256', self.conclude('verify', '--version', 'v1', '--sha256', first['sha256'],
                                             succeeds=False)['error'])
        (v1 / 'borrower-request.md').write_bytes(original)
        self.assertIn('SHA-256', self.conclude('verify', '--version', 'v2', '--sha256', first['sha256'],
                                             succeeds=False)['error'])


    def test_stale_finance_or_cross_deal_review_cannot_create_a_version(self):
        self.setup_case()
        self.assertEqual(self.call()['status'], 'success')
        finance = self.work / 'current'
        config = {'schema_version': 'deal-conclusion-1.0', 'version': 'v1', 'previous': None,
                  'financial_manifest_sha256': sha256((finance / 'manifest.json').read_bytes()).hexdigest(),
                  'risk': self.risk, 'approval': None, 'reconciled_transfers': [], 'show_in_pdf': []}
        self.write('conclusion-input.json', config)
        args = ('save', '--input', str(self.base / 'conclusion-input.json'))
        source = finance / 'stages/account_51.json'
        original = source.read_bytes()
        source.write_bytes(original + b' ')
        result = self.conclude(*args, succeeds=False)
        self.assertIn('account_51.json', result['error'])
        source.write_bytes(original)
        state_file = self.work / 'state.json'
        state = json.loads(state_file.read_text())
        state['plan']['participants'][0]['inn'] = '0000000001'
        state_file.write_text(json.dumps(state), encoding='utf-8')
        result = self.conclude(*args, succeeds=False)
        self.assertIn('другой сделке, режиму или заёмщику', result['error'])
        self.assertFalse((self.work / 'conclusions/v1').exists())


if __name__ == '__main__':
    unittest.main()
