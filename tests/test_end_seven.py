"""Synthetic amounts for the accepted finance and obligations sheets."""
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/scripts'))
from report_schema import ReportError, STATEMENTS, normalize
from investor_end_data import estimates, validate_end
try:
    from pypdf import PdfReader
    from reportlab.pdfgen.canvas import Canvas
except ImportError:
    HAS_PDF = False
else:
    from investor_end import draw_conclusion, draw_finance, validate_layout_end
    from investor_pdf import InvestorPages
    from render_report import load_assets
    HAS_PDF = True


def inputs():
    return {
        'finance': {
            'start': '2026-01-03', 'end': '2026-02-26', 'accounts': 'Два счёта',
            'bki_date': '2026-03-01', 'bki_debt': 2000, 'bki_overdue': 0,
            'rate': '12% годовых', 'term': 'До 01.05.2026', 'purpose': 'Исполнение учебного проекта.',
            'pledge': 'Учебное имущество', 'gross_receipts': '21000.19', 'net_credit_turnover': '13700.13',
            'monthly': [
                {'month': '2026-01', 'gross': '10000.09', 'loans': 3000, 'own': 100, 'cash': 400,
                 'repayment': 200, 'refund': '100.06', 'bonus': 0, 'other': 0, 'net': '6200.03'},
                {'month': '2026-02', 'gross': '11000.10', 'loans': 3000, 'own': 100, 'cash': 200,
                 'repayment': 100, 'refund': 100, 'bonus': 0, 'other': 0, 'net': '7500.10'},
            ], 'outgoing': {'total': 11000, 'debt_payments': 1000, 'own_transfers': None, 'taxes': 200},
            'flows_note': 'Поступления сверены.', 'bank_debt': 2000, 'other_debt': 0, 'debt_basis': 'ОКБ на 01.03.2026',
            'debt_note': 'Платежи сверены.', 'new_loan': {'principal': 5000, 'interest': 500, 'total': 5500,
                'plan': [{'date': '2026-04-01', 'amount': 1000}, {'date': '2026-05-01', 'amount': 4500}]},
            'summary': 'Учебный финансовый итог.',
        },
        'conclusion': {
            'intro': 'Возврат ожидается за счёт исполнения договора.', 'basis': 'Учебный договор',
            'planned_receipts': '6300.25', 'scheduled_payments': 5500,
            'factors': ['Оплата договора.', 'Две даты платежа.', 'Есть действующий кредит.', 'Учебный залог.'],
            'asof': 'ОКБ на 01.03.2026', 'debts': [{'contract': 'Кредит № 2', 'balance': 2000, 'overdue': False,
                'maturity': '2026-05-10'}], 'total': 2000, 'overdue_asof': '2026-03-01',
            'event': 'Подтверждена проверка.',
        },
    }


def scenario():
    data = inputs()
    data['finance'].update(other_debt=None, estimated_nonbank=[dict(
        contract='Заём А', issued=3000, repaid=500, issued_on='2026-01-21',
        maturity='2027-01-21', contract_source='A', payment_source='B',
        same_borrower=True, outside_bki=True)])
    return data


class EndValidationTests(unittest.TestCase):
    def test_require_evidence_and_exclude_overlap(self):
        data = scenario()
        self.assertIn('finance.other_debt', validate_end(data))
        f, c = data['finance'], data['conclusion']
        links = dict(finance=['A','B'], conclusion=['A'])
        with self.assertRaises(ReportError):
            estimates(f, c, links, '2026-03-01')
        links['conclusion'].append('B')
        with self.assertRaises(ReportError):
            estimates(f, c, links, '2026-01-20')
        self.assertEqual(estimates(f, c, links, '2026-03-01')[0]['balance'], 2500)
        for changes in (dict(outside_bki=False), dict(same_borrower=False), dict(repaid=3001),
                        dict(issued=None), dict(contract='Кредит № 2'), dict(maturity='2025-01-21')):
            bad = scenario()
            bad['finance']['estimated_nonbank'][0].update(changes)
            with self.assertRaises(ReportError):
                validate_end(bad)
        f['estimated_nonbank'] *= 2
        with self.assertRaises(ReportError):
            validate_end(data)
        f['estimated_nonbank'].pop()
        f['other_debt'] = 2500
        with self.assertRaises(ReportError):
            validate_end(data)

    def test_exact_cents_and_documented_zero(self):
        self.assertEqual(validate_end(inputs()), [])

    def test_require_separate_payment_evidence_for_each_contract(self):
        data = scenario()
        f, c = data['finance'], data['conclusion']
        first = f['estimated_nonbank'][0]
        second = dict(first, contract='Заём Б', contract_source='C', payment_source='D')
        f['estimated_nonbank'].append(second)
        links = dict(finance=['A', 'B', 'C', 'D'], conclusion=['A', 'B', 'C', 'D'])
        # Two distinct operations may have the same date and amount.
        self.assertEqual([row['balance'] for row in estimates(f, c, links, '2026-03-01')],
                         [2500, 2500])
        second['payment_source'] = first['payment_source']
        with self.assertRaisesRegex(ReportError, 'зачисление повторяется'):
            validate_end(data)
        with self.assertRaisesRegex(ReportError, 'зачисление повторяется'):
            estimates(f, c, links, '2026-03-01')

    def test_missing_fields_are_gaps_in_draft(self):
        self.assertEqual(validate_end({}), ['finance', 'conclusion'])
        data = inputs()
        del data['finance']['monthly'][0]['cash']
        data['conclusion']['debts'][0]['overdue'] = None
        self.assertIn('finance.monthly[].cash', validate_end(data))
        self.assertIn('conclusion.debts[].overdue', validate_end(data))

    def test_arithmetic_rejects_bad_totals_and_cross_section_payments(self):
        changes = (
            ('finance', 'gross_receipts', '21000.18'),
            ('finance', 'net_credit_turnover', '13700.12'),
            ('conclusion', 'total', 2001),
            ('conclusion', 'scheduled_payments', 5501),
        )
        for section, key, value in changes:
            with self.subTest(key=key):
                data = inputs()
                data[section][key] = value
                with self.assertRaisesRegex(ReportError, 'не сходятся'):
                    validate_end(data)
        for section, key, value in (('monthly', 'net', '6200.04'), ('new_loan', 'interest', 499)):
            data = inputs()
            row = data['finance'][section]
            (row[0] if isinstance(row, list) else row)[key] = value
            with self.assertRaisesRegex(ReportError, 'не сходятся'):
                validate_end(data)
        data = inputs()
        data['finance']['new_loan']['plan'][0]['amount'] = 999
        with self.assertRaisesRegex(ReportError, 'не сходятся'):
            validate_end(data)

    def test_strict_dates_categories_and_payment_status(self):
        data = inputs()
        data['finance']['monthly'][1]['month'] = '2026-03'
        with self.assertRaisesRegex(ReportError, 'не совпадает'):
            validate_end(data)
        data = inputs()
        data['finance']['outgoing']['debt_payments'] = 12000
        with self.assertRaisesRegex(ReportError, 'превышают итог'):
            validate_end(data)
        data = inputs()
        data['conclusion']['debts'][0]['overdue'] = 'Нет'
        with self.assertRaisesRegex(ReportError, 'true, false'):
            validate_end(data)
        data = inputs()
        data['conclusion']['debts'][0]['rate'] = 12
        with self.assertRaisesRegex(ReportError, 'неизвестные поля rate'):
            validate_end(data)


@unittest.skipUnless(HAS_PDF, 'PDF dependencies unavailable')
class ClosingPagesTests(unittest.TestCase):
    def setUp(self):
        data = normalize({'mode': 'full', 'schema_version': 1, 'publication_version': 1,
                          'composition': 'investor', 'subject': 'Учебный ИП', 'as_of': '2026-03-02',
                          'report_id': 'example', 'title': 'Учебная сделка',
                          'sections': {'financial': {'kind': 'ip'}}, 'sources': []})
        self.p = InvestorPages(data, load_assets())
        self.p.gaps = []
        self.p.seven = inputs()

    def render(self):
        draw_finance(self.p, Path('.'))
        draw_conclusion(self.p)
        self.p.end()
        return [' '.join(PdfReader(BytesIO(entry['data'])).pages[0].extract_text().split())
                for entry in self.p.pages]

    def test_estimate_consistent_on_both_pages(self):
        self.p.seven = scenario()
        finance, conclusion = self.render()
        self.assertEqual(self.p.gaps, [])
        for page in (finance, conclusion):
            self.assertIn('Расчётный итог 4 500', page)
        self.assertIn('Небанковский долг 2 500', finance)
        self.assertIn('Заём А (расчёт) 2 500 Неизвестно 21.01.2027', conclusion)
        self.assertEqual(self.p.seven['conclusion']['total'], 2000)

    def test_finance_and_four_obligation_columns(self):
        before = deepcopy(self.p.seven)
        finance, conclusion = self.render()
        self.assertEqual(self.p.seven, before)
        self.assertEqual(self.p.gaps, [])
        self.assertEqual(finance.count('Чистый кредитовый оборот по месяцам'), 1)
        self.assertIn('Чистый кредитовый оборот 0,014 млн ₽', finance)
        self.assertIn('Просрочка по ОКБ 0 ₽', finance)
        self.assertIn('янв 26', finance)
        self.assertIn('фев 26', finance)
        self.assertNotIn(' 01.26 ', finance)
        self.assertIn('Полученные кредиты и займы 0,006', finance)
        self.assertIn('Итого 0,021', finance)
        self.assertIn('5 500 ₽', finance)
        self.assertNotIn('Выручка', finance)
        self.assertIn('Кредитор или договор Остаток, ₽ Просрочка Погашение', conclusion)
        self.assertIn('Кредит № 2 2 000 Нет 10.05.2026', conclusion)
        self.assertIn('Сведения о просрочке по данным ОКБ на 01.03.2026.', conclusion)
        self.assertNotIn('Ставка', conclusion)
        self.assertNotIn('Чистый кредитовый оборот', conclusion)

    def test_company_without_extra_finance_keeps_accounting_evidence(self):
        self.p.seven = {}
        section = self.p.data['sections']['financial']
        section['kind'] = 'company'
        section['cashflow']['revenue'] = {'status': 'confirmed', 'value': 1234000, 'unit': '₽', 'sources': []}
        draw_finance(self.p, Path('.'))
        self.p.end()
        page, = self.p.pages
        text = ' '.join(PdfReader(BytesIO(page['data'])).pages[0].extract_text().split())
        self.assertIn('Финансовый отчёт', text)
        self.assertIn('Выручка 1 234 000 ₽', text)

    def test_complete_company_finance_requires_two_documented_periods(self):
        data = self.p.data
        section = data['sections']['financial']
        section['kind'] = 'company'
        self.p.seven.pop('finance')
        self.assertIn('finance', validate_layout_end(data, self.p.seven))
        def fact(value):
            return {'status': 'confirmed', 'value': value, 'sources': ['doc']}
        section['periods'][:2] = [fact('2024'), fact('2025')]
        section['balance_dates'][:2] = [fact('2024-12-31'), fact('2025-12-31')]
        for key, _ in STATEMENTS:
            section['statements'][key][:2] = [fact(100), fact(0)]
        self.assertEqual(validate_layout_end(data, self.p.seven), [])
        section['periods'][2] = fact('2026')
        self.assertIn('finance', validate_layout_end(data, self.p.seven))
        section['kind'] = 'ip'
        self.assertIn('finance', validate_layout_end(data, self.p.seven))

    def test_overlong_debts_cannot_add_pages_or_hide_a_partial_table(self):
        self.p.seven['conclusion']['debts'] *= 40
        self.p.seven['conclusion']['total'] *= 40
        self.assertEqual(validate_end(self.p.seven), [])
        _, conclusion = self.render()
        self.assertNotIn('Кредитор или договор', conclusion)
        self.assertTrue(any('Действующие обязательства' in gap for gap in self.p.gaps))
