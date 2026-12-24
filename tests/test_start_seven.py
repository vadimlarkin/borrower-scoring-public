"""Approved first two pages and strict supplemental inputs."""
from copy import deepcopy
from io import BytesIO
import unittest

import test_investor_pdf as sample

if sample.HAS_PDF:
    from investor_cover import cover
    from investor_pdf import InvestorPages
    from investor_project import draw_project, validate_start
    from report_schema import ReportError


def start():
    return {
        'cover': {'repayment_type': 'Одним платежом', 'return_source': 'Выручка от продажи.'},
        'project': {
            'title': 'Учебная сделка', 'borrower': 'ООО «Пример Демо»',
            'terms': {'purpose': 'Покупка помещения', 'principal': '12 000 000 ₽',
                      'maturity': '12 месяцев', 'rate': '24% годовых', 'overdue_rate': '30% годовых',
                      'repayment': 'В конце срока', 'interest': 'Ежемесячно',
                      'source': 'Выручка от продажи'},
            'budget': [{'item': 'Покупка помещения', 'amount': '8000000.50', 'funding': 'Заём'}],
            'budget_note': None,
            'plan': [{'date': '01.12.2026', 'event': 'Покупка помещения'}],
            'payments': {'principal': '12000000', 'interest': '2880000.50', 'total': '14880000.50'},
            'evidence': {'principal_components': ['12000000'], 'scheduled_payments': ['14880000.50']}
        }
    }


@unittest.skipUnless(sample.HAS_PDF, 'PDF dependencies are not installed')
class StartSevenTests(unittest.TestCase):
    def pages(self, seven):
        page = InvestorPages(sample.normalize(sample.example()), sample.load_assets())
        page.gaps = []
        page.seven = seven
        return page

    def test_strict_keys_arithmetic_and_no_mutation(self):
        payload = start()
        original = deepcopy(payload)
        self.assertEqual(validate_start(payload), [])
        self.assertEqual(payload, original)
        for path, key, value in [(['cover'], 'commission', '7%'),
                                 (['project', 'payments'], 'total', '1'),
                                 (['project', 'payments'], 'interest', 2880000.50),
                                 (['project', 'evidence'], 'scheduled_payments', ['10'])]:
            broken = deepcopy(payload)
            target = broken
            for component in path:
                target = target[component]
            target[key] = value
            with self.subTest(key=key), self.assertRaises(ReportError):
                validate_start(broken)

    def test_private_budget_comparison(self):
        from investor_project import budget_review
        form = start()
        project = form['project']
        project['payments'].update(principal='10.01', interest='2', total='12.01')
        row = project['budget'][0]
        for cost, diff, phrase in [('10', '0.01', 'Заём больше'), ('11', '-0.99', 'Бюджет больше'),
                                   ('10.01', '0.00', None), (None, None, 'полный бюджет')]:
            row['amount'] = cost
            review = budget_review(form, {})
            self.assertEqual(review['difference_rub'], diff)
            if phrase:
                self.assertIn(phrase, review['message'])
            else:
                self.assertIsNone(review['message'])
        row['amount'] = '0'
        self.assertEqual(budget_review(form, {})['difference_rub'], '10.01')
        project['budget'] = []
        self.assertEqual(budget_review(form, {})['status'], 'incomplete')

    def test_missing_principal_and_partial_budget(self):
        from investor_project import budget_review
        form = start()
        project = form['project']
        project['payments']['principal'] = None
        fact = dict(status='confirmed', unit='₽', value=8000000)
        source = {'sections': {'cover': {'fields': {'amount': fact}}}}
        self.assertEqual(budget_review(form, source)['difference_rub'], '-0.50')
        project['budget'].append(dict(item='Ремонт', amount=None))
        self.assertIsNone(budget_review(form, source)['budget_rub'])
        project['budget'][-1]['amount'] = '40'
        fact.update(status='missing', value=None)
        review = budget_review(form, source)
        self.assertEqual(review['status'], 'incomplete')
        self.assertEqual(review['budget_rub'], '8000040.50')
        self.assertIsNone(review['difference_rub'])

    def test_legacy_comparison_never_printed_in_budget(self):
        form = start()
        for note, visible in [('Сумма по ИПР выше на 2 рубля.', False),
                              ('Разница составляет 2 рубля.', False),
                              ('Смета включает только ремонт.', True)]:
            form['project']['budget_note'] = note
            page = self.pages(form)
            draw_project(page)
            page.end()
            text = sample.PdfReader(BytesIO(page.pages[0]['data'])).pages[0].extract_text()
            self.assertEqual(note in text, visible)

    def test_budget_has_two_columns_with_legacy_or_new_answers(self):
        for extra in ({}, {'funding': None}, {'funding': 'Старый источник'}):
            form = start()
            form['project']['budget'] = [dict(item='Ремонт', amount='100', **extra)]
            self.assertFalse(validate_start(form))
            page = self.pages(form)
            draw_project(page)
            page.end()
            text = sample.PdfReader(BytesIO(page.pages[0]['data'])).pages[0].extract_text()
            self.assertNotIn('Источник финансирования', text)
            self.assertNotIn('Старый источник', text)
            self.assertIn('Ремонт', text)
            self.assertIn('Итого', text)

    def test_missing_data_blocks_final_and_fixed_questions_stay_visible(self):
        self.assertTrue(validate_start({}))
        page = self.pages({})
        draw_project(page)
        page.end()
        self.assertEqual(len(page.pages), 1)
        text = sample.PdfReader(BytesIO(page.pages[0]['data'])).pages[0].extract_text()
        for label in ('Ставка при просрочке', 'Источник возврата займа', 'Бюджет проекта',
                      'План реализации проекта', 'Выплаты по графику', 'Нет данных'):
            self.assertIn(label, text)

    def test_cover_and_project_use_input_with_exact_amounts_and_short_roles(self):
        payload = start()
        page = self.pages(payload)
        page.data['persons'][1]['roles'] = ['поручитель', 'залогодатель']
        cover(page)
        draw_project(page)
        page.end()
        self.assertEqual([entry['key'] for entry in page.pages], ['cover', 'project'])
        texts = [sample.words(sample.PdfReader(BytesIO(entry['data'])).pages[0].extract_text())
                 for entry in page.pages]
        for value in ('Одним платежом', 'Источник возврата займа', 'Выручка от продажи.', 'ОБРАЗЕЦ'):
            self.assertIn(value, texts[0])
        self.assertNotIn('Поручитель, залогодатель', texts[0])
        self.assertNotIn('Комиссия', texts[0])
        self.assertIn('8 000 000,50', texts[1])
        self.assertIn('14 880 000,50 ₽', texts[1])
        self.assertIn('2 880 000,50 ₽', texts[1])
        self.assertEqual([target for _, _, target in page.links], ['album', 'financial', 'conclusion'])
