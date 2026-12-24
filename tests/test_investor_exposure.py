"""Contract-level schedule and collateral calculations for investor page 3."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
import sys
import unittest

from pypdf import PdfReader

SCRIPTS = Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/scripts'
sys.path.insert(0, str(SCRIPTS))
import investor_exposure as exposure
from investor_pdf import InvestorPages
from render_report import load_assets, ReportError

RUBLE_UNIT = '₽'
MILLION_RUB_UNIT = 'млн ₽'


def monthly_dates(count, from_year=2026, from_month=1):
    return [date(from_year+(from_month-1+i)//12,(from_month-1+i)%12+1, 15).isoformat()
            for i in range(count+1)]


def two_loans():
    anchors = monthly_dates(6)
    return {'exposure': {
        'loans': [
            {'id': 'training-a', 'issue_date': anchors[0], 'principal': 1200000,
             'annual_rate_pct':12, 'overdue_rate_pct':24,
             'payments': [{'date':anchors[2], 'principal':600000,'interest':24000},
                          {'date':anchors[6], 'principal':600000,'interest':24000}]},
            {'id': 'training-b', 'issue_date': anchors[0], 'principal':1800000,
             'annual_rate_pct':10, 'overdue_rate_pct':15,
             'payments': [{'date':anchors[3], 'principal':900000,'interest':45000},
                          {'date':anchors[6], 'principal':900000,'interest':22500}]},
        ], 'pledge_value': 2500000,
        'valuation': {'kind':'market','label':'Рыночная стоимость','chart_label':'Рыночная стоимость','value':4500000},
        'month_dates': anchors}}


def recurring_loan():
    anchors = monthly_dates(24)
    raw = two_loans()
    raw['exposure'].update({
        'loans': [{'id':'monthly','issue_date':anchors[0],'principal':2400000,
                   'annual_rate_pct':12,'overdue_rate_pct':22,
                   'payments':[{'date':stamp,'principal':100000,'interest':(25-i)*1000}
                               for i,stamp in enumerate(anchors[1:],1)]}],
        'month_dates': anchors})
    return raw


def render(review, data=None):
    p = InvestorPages({'title':'Учебный проект','subject':'Условный заёмщик','as_of':'2026-01-15','demo':True,
                       **(data or {})}, load_assets())
    p.report24 = True
    p.gaps = []
    exposure.render(p, review)
    p.end()
    return p, PdfReader(BytesIO(p.pages[0]['data']))


class ExposureTests(unittest.TestCase):
    def setUp(self):
        self.review = two_loans()

    def test_schedule_and_two_independent_default_dates(self):
        self.assertEqual(exposure.validate(self.review), [])
        result = exposure.calculate(self.review)
        first, second, last = result['rows']
        # The second loan has 59 accrued days on the date of the first loan's payment.
        other_interest = Decimal(180000)*59/365
        self.assertAlmostEqual(first['before'], Decimal(3024000)+other_interest)
        self.assertEqual(first['payment'], Decimal(624000))
        self.assertAlmostEqual(first['after'], Decimal(2400000)+other_interest)
        self.assertAlmostEqual(first['coverage'], Decimal(100000)-other_interest)
        self.assertEqual(second['payment'], Decimal(945000))
        first_balance = Decimal(600000)
        self.assertAlmostEqual(second['before'], first_balance+first_balance*Decimal('.12')*31/365+1845000)
        self.assertEqual(last['after'], 0)
        self.assertEqual(last['payment'], Decimal(1546500))
        points = {row['date']:row for row in result['series']}
        for stamp in (date(2026,1,15),date(2026,2,15),date(2026,3,15)):
            self.assertEqual(points[stamp]['flat'], points[stamp]['late'])
        self.assertGreater(points[date(2026,4,15)]['late'],points[date(2026,4,15)]['flat'])
        # At the second due date, only the first loan has accrued at its increased rate.
        expected = Decimal(1200000)*Decimal('.12')*31/365
        self.assertAlmostEqual(points[date(2026,4,15)]['late']-points[date(2026,4,15)]['flat'], expected)
        self.assertEqual(sum(row['principal'] for row in exposure.payments(self.review)),Decimal(3000000))

    def test_calendar_days_cross_leap_year_and_restart_on_remaining_principal(self):
        raw = deepcopy(self.review)
        original, repaid = 365_000, 100_000
        first_coupon, last_coupon = 777, 1234
        raw['exposure'].update(loans=[{'id': 'calendar', 'issue_date': '2027-12-29',
            'principal': original, 'annual_rate_pct': 10, 'overdue_rate_pct': 20,
            'payments': [{'date': '2028-02-29', 'principal': repaid, 'interest': first_coupon},
                         {'date': '2028-04-15', 'principal': original-repaid, 'interest': last_coupon}]}],
            month_dates=['2027-12-29', '2028-01-01', '2028-02-29', '2028-03-01', '2028-04-30'])
        result = exposure.calculate(raw)
        points = {(row['date'], row['after']): row for row in result['series']}
        issue = points[date(2027,12,29), True]
        self.assertEqual(issue['principal'], Decimal(365000))
        self.assertEqual(issue['debt'], issue['principal'])
        january = points[date(2028,1,1), True]
        expected = 365000+Decimal(36500)*(Decimal(2)/365+Decimal(1)/366)
        self.assertAlmostEqual(january['debt'], expected)
        self.assertEqual(january['debt'], january['flat'])
        self.assertEqual(january['debt'], january['late'])
        due = points[date(2028,2,29), False]
        self.assertEqual(due['debt'], Decimal(365777))
        self.assertEqual(due['flat'], due['debt'])
        self.assertEqual(due['late'], due['debt'])
        self.assertEqual(points[date(2028,2,29), True]['debt'], Decimal(265000))
        march = points[date(2028,3,1), True]
        self.assertAlmostEqual(march['debt'], Decimal(265000)+Decimal(26500)/366)
        self.assertAlmostEqual(march['flat'], Decimal(365777)+Decimal(36500)/366)
        self.assertAlmostEqual(march['late'], Decimal(365777)+Decimal(73000)/366)
        self.assertEqual(result['rows'][-1]['before'], Decimal(266234))
        self.assertEqual(result['rows'][-1]['after'], Decimal(0))

    def test_month_anchors_only_change_chart_coordinates(self):
        before = exposure.calculate(self.review)
        raw = deepcopy(self.review)
        raw['exposure']['month_dates'] = ['2026-01-15', '2026-02-23', '2026-03-01', '2026-04-28',
                                          '2026-05-01', '2026-06-30', '2026-07-26']
        after = exposure.calculate(raw)
        self.assertEqual(before['rows'], after['rows'])
        stamp = date(2026,3,15)
        for state in (False, True):
            first = next(point for point in before['series'] if point['date']==stamp and point['after']==state)
            second = next(point for point in after['series'] if point['date']==stamp and point['after']==state)
            self.assertNotEqual(first['month'], second['month'])
            self.assertEqual({key: first[key] for key in ('principal','debt','flat','late')},
                             {key: second[key] for key in ('principal','debt','flat','late')})

    def test_target_label_is_fixed_in_card_and_chart(self):
        expected = 'Плановая выручка от проекта'
        for labels in ({}, {'label': None, 'chart_label': None},
                       {'label': 'План без земли', 'chart_label': 'Старая подпись графика'}):
            with self.subTest(labels=labels):
                raw = deepcopy(self.review)
                raw['exposure']['valuation'] = dict(kind='target', value=4500000, **labels)
                self.assertEqual(exposure.validate(raw), [])
                p, pdf = render(raw)
                self.assertFalse(p.gaps)
                text = pdf.pages[0].extract_text()
                self.assertEqual(text.count(expected), 2)
                self.assertNotIn('План без земли', text)
                self.assertNotIn('Старая подпись графика', text)
                self.assertIn(f'4,50 {MILLION_RUB_UNIT}', text)
                self.assertEqual(len(pdf.pages), 1)

    def test_market_valuation_keeps_its_supplied_labels(self):
        raw = deepcopy(self.review)
        raw['exposure']['valuation'].update(label='Оценка объекта', chart_label='Рыночная оценка')
        _, pdf = render(raw)
        text = pdf.pages[0].extract_text()
        self.assertIn('Оценка объекта', text)
        self.assertIn('Рыночная оценка', text)
        self.assertNotIn('Плановая выручка от проекта', text)
        del raw['exposure']['valuation']['label']
        self.assertIn('Нет сведений: exposure.valuation.label', exposure.validate(raw))

    def test_market_and_project_revenue_keep_both_card_and_chart_labels(self):
        for target in (6000000, 4500000):
            with self.subTest(target=target):
                raw = deepcopy(self.review)
                raw['exposure'].update(target_value=target)
                raw['exposure']['valuation'].update(label='Оценка объекта', chart_label='Рыночная оценка')
                self.assertEqual(exposure.validate(raw), [])
                p, pdf = render(raw)
                self.assertFalse(p.gaps)
                text = ' '.join(pdf.pages[0].extract_text().split())
                self.assertIn('Оценка объекта', text)
                self.assertIn('Рыночная оценка', text)
                self.assertEqual(text.count('Плановая выручка от проекта'), 2)
                self.assertIn(f'4,50 {MILLION_RUB_UNIT}', text)
                self.assertIn(f'{target/1000000:.2f}'.replace('.', ',')+' '+MILLION_RUB_UNIT, text)

    def test_target_value_is_optional_amount_and_can_be_the_only_valuation(self):
        raw = deepcopy(self.review)
        del raw['exposure']['valuation']
        raw['exposure']['target_value'] = 5500000
        self.assertEqual(exposure.validate(raw), [])
        _, pdf = render(raw)
        text = ' '.join(pdf.pages[0].extract_text().split())
        self.assertEqual(text.count('Плановая выручка от проекта'), 2)
        self.assertIn(f'5,50 {MILLION_RUB_UNIT}', text)
        self.assertNotIn('Рыночная стоимость', text)
        for target in ('5500000', 0, -1):
            with self.subTest(target=target):
                raw['exposure']['target_value'] = target
                with self.assertRaisesRegex(ReportError, 'exposure.target_value'):
                    exposure.validate(raw)

    def test_scenario_legend_fits_distinct_and_common_rates(self):
        raw = deepcopy(self.review)
        _, pdf = render(raw)
        text = pdf.pages[0].extract_text()
        for label in ('Без выплат', 'Обычная', 'Повышенная¹'):
            self.assertIn(label, text)
        raw['exposure']['loans'][1].update(annual_rate_pct=12, overdue_rate_pct=24)
        _, pdf = render(raw)
        text = pdf.pages[0].extract_text()
        for label in ('Без выплат', '12%', '24%¹'):
            self.assertIn(label, text)
        self.assertNotIn('Повышенная¹', text)

    def test_missing_rate_pledge_and_installment_are_not_fabricated(self):
        raw = deepcopy(self.review)
        raw['exposure']['loans'][1]['overdue_rate_pct'] = None
        raw['exposure']['pledge_value'] = None
        self.assertNotIn('Нет сведений: exposure.loans[1].overdue_rate_pct', exposure.validate(raw))
        result = exposure.calculate(raw)
        self.assertIsNone(result['series'][-1]['late'])
        self.assertIsNotNone(result['series'][-1]['flat'])
        self.assertIsNone(result['rows'][0]['coverage'])
        _, pdf = render(raw)
        text = pdf.pages[0].extract_text()
        self.assertIn('Долг до и после платежей', text)
        self.assertNotIn('Залог − долг*', text)
        self.assertNotIn('Залоговая стоимость', text)
        raw['exposure']['loans'][0]['payments'][0]['interest'] = None
        self.assertIsNone(exposure.calculate(raw))
        self.assertEqual(exposure.payments(raw), [])
        _, pdf = render(raw)
        text = pdf.pages[0].extract_text()
        self.assertNotIn('624', text)
        self.assertIn('Известные выплаты', text)
        self.assertNotIn('Долг до и после платежей', text)
        self.assertNotIn('Долг и стоимость залога по месяцам', text)

    def test_empty_section_does_not_draw_empty_cards_or_tables(self):
        p, pdf = render({'exposure': exposure.template()})
        text = pdf.pages[0].extract_text()
        self.assertNotIn(MILLION_RUB_UNIT, text)
        self.assertNotIn('Сумма займа', text)
        self.assertNotIn('Залоговая стоимость', text)
        self.assertNotIn('Долг до и после платежей', text)
        self.assertNotIn('Долг и стоимость залога по месяцам', text)
        self.assertNotIn('Известные условия займа', text)
        self.assertNotIn('Известные выплаты', text)
        self.assertIn('Объект залога', text)
        self.assertNotIn('Карта и фототаблица', text)
        self.assertEqual(p.links[0][-1], 'album')

    def test_gallery_link_describes_only_selected_material(self):
        map_ref = {'property_id': 'synthetic', 'photo_index': 0, 'source_id': 'training'}
        photo = {'property_id': 'synthetic', 'photo_index': 1}
        groups = [{'title': 'Учебный объект', 'photos': [photo]}]
        for gallery, expected in (
                ({'map': map_ref, 'groups': groups}, 'Карта и фототаблица объекта залога'),
                ({'map': map_ref, 'groups': []}, 'Карта объекта залога'),
                ({'groups': groups}, 'Фототаблица объекта залога'),
                ({'groups': []}, 'Объект залога')):
            with self.subTest(gallery=gallery):
                review = {'exposure': {}, 'gallery': gallery}
                self.assertEqual(exposure.gallery_link_title(review), expected)
                _, pdf = render(review)
                self.assertIn(expected, pdf.pages[0].extract_text())

    def test_single_known_contract_is_not_treated_as_the_package(self):
        raw = deepcopy(self.review)
        raw['exposure']['loans'][1] = exposure.template()['loans'][0]
        raw['exposure']['month_dates'] = []
        _, pdf = render(raw)
        text = pdf.pages[0].extract_text()
        self.assertNotIn('Сумма займов', text)
        self.assertNotIn('Сумма по указанным договорам', text)
        self.assertIn('Залоговая стоимость', text)
        self.assertIn('Договор 1', text)
        self.assertIn(f'Основной долг 1,20 {MILLION_RUB_UNIT}', text)
        self.assertIn('15.03.2026', text)
        self.assertNotIn('Залог − долг', text)
        self.assertNotIn('Долг и стоимость залога по месяцам', text)

    def test_missing_month_axis_preserves_known_schedule_without_chart(self):
        raw = deepcopy(self.review)
        raw['exposure']['month_dates'] = [raw['exposure']['month_dates'][0]]
        self.assertIsNone(exposure.calculate(raw))
        p, pdf = render(raw)
        text = pdf.pages[0].extract_text()
        self.assertIn('Сумма по указанным договорам', text)
        self.assertIn(f'3,00 {MILLION_RUB_UNIT}', text)
        self.assertIn('15.07.2026', text)
        self.assertIn('Ставка 12% годовых', text)
        self.assertIn('Известные выплаты', text)
        self.assertNotIn('Долг до и после платежей', text)
        self.assertNotIn('Долг и стоимость залога по месяцам', text)
        self.assertEqual(p.links[0][-1], 'album')

    def test_partial_report_keeps_confirmed_amount_and_context(self):
        def fact(value, unit='₽'):
            return {'status': 'confirmed', 'value': value, 'unit': unit}

        data = {'sections': {'cover': {'fields': {'amount': fact(1234567.89)}},
                             'project': {'fields': {'purpose': fact('Покупка учебной мастерской', '')}}},
                'properties': [{'fields': {'pledge_value': fact(2000000)}}]}
        raw = {'exposure': {}, 'cover': {'collateral_summary': 'Залог учебного помещения'}}
        _, pdf = render(raw, data)
        text = pdf.pages[0].extract_text()
        self.assertIn('Сумма по условиям займа', text)
        self.assertIn(f'1,235 {MILLION_RUB_UNIT}', text)
        self.assertIn(f'2,00 {MILLION_RUB_UNIT}', text)
        self.assertIn('Залог учебного помещения', text)
        self.assertIn('Покупка учебной мастерской', text)
        self.assertNotIn('Рыночная стоимость', text)
        self.assertNotIn('Долг до и после платежей', text)
        self.assertNotIn('Залог − долг', text)

    def test_identical_rates_and_trigger_for_two_loans_are_described_once(self):
        raw = deepcopy(self.review)
        loan, other = raw['exposure']['loans']
        other['annual_rate_pct'] = loan['annual_rate_pct']
        other['overdue_rate_pct'] = loan['overdue_rate_pct']
        other['payments'][0]['date'] = loan['payments'][0]['date']
        calculation = exposure.calculate(raw)
        text = ' '.join(text for text, _ in exposure._notes(calculation))
        self.assertEqual(text.count('с 12% до 24%'), 1)
        self.assertEqual(text.count('16.03.2026'), 1)
        self.assertIn(f'по 2 займам на общую сумму 3,00 {MILLION_RUB_UNIT}', text)
        self.assertEqual(exposure._principal_fmt(Decimal('1234567.89')), '1,235')
        self.assertEqual(exposure._principal_fmt(Decimal('1')), '<0,001')

    def test_reject_inconsistent_schedule(self):
        for field, value in [('principal',599999),('interest',-1),('date','2025-01-15')]:
            with self.subTest(field=field):
                raw = deepcopy(self.review)
                raw['exposure']['loans'][0]['payments'][0][field] = value
                with self.assertRaises(ReportError):
                    exposure.validate(raw)

    def test_staggered_issue_is_a_step_not_a_growth_curve(self):
        raw = deepcopy(self.review)
        raw['exposure']['loans'][1]['issue_date'] = raw['exposure']['month_dates'][1]
        result = exposure.calculate(raw)
        issue = date(2026,2,15)
        points = [p for p in result['series'] if p['date']==issue]
        self.assertEqual([p['principal'] for p in points], [Decimal(1200000), Decimal(3000000)])
        self.assertEqual(points[1]['flat']-points[0]['flat'], Decimal(1800000))

    def test_bullet_payment_does_not_duplicate_coincident_scenario_endpoints(self):
        raw = two_loans()
        loan = raw['exposure']['loans'][0]
        loan['payments'] = [{'date':raw['exposure']['month_dates'][-1],
                             'principal':1200000,'interest':108000}]
        raw['exposure']['loans'] = [loan]
        result = exposure.calculate(raw)
        last_point = result['series'][-1]
        self.assertEqual(last_point['flat'],last_point['late'])
        self.assertEqual(last_point['flat'],result['rows'][-1]['before'])
        _, pdf = render(raw)
        text = pdf.pages[0].extract_text().split('Долг и стоимость залога по месяцам')[-1]
        self.assertEqual(text.count('1,31'),1)
        self.assertIn('до',text.lower())
        self.assertIn('Просрочка начинается после срока погашения',text)

    def test_reconciles_verified_project_schedule_dates_values_rates_and_valuations(self):
        from test_project_return import ProjectReturnTests
        from report_schema import normalize

        source = ProjectReturnTests()
        source.setUp()
        source.set_maturity_fixture()
        data = normalize(source.raw)
        anchors = [stamp.replace('-15', '-25') for stamp in monthly_dates(7, 2026, 11)]
        raw = {'exposure': {'loans': [
            {'id':'contract','issue_date':'2026-11-25','principal':4000000,
             'annual_rate_pct':24,'overdue_rate_pct':40,
             'payments':[{'date':'2027-06-25','principal':4000000,'interest':557589.04}]}],
            'pledge_value':1400000,'valuation':{'kind':'market','value':2000000,
                'label':'Рыночная стоимость','chart_label':'Рыночная стоимость'},'month_dates':anchors}}
        self.assertEqual(exposure.validate(raw,data), [])
        for field,value in [('interest',1),('date','2027-07-25')]:
            with self.subTest(field=field):
                altered=deepcopy(raw)
                altered['exposure']['loans'][0]['payments'][0][field]=value
                if field=='date':
                    altered['exposure']['month_dates'].append(value)
                with self.assertRaisesRegex(ReportError,'Договорный график'):
                    exposure.validate(altered,data)
        altered=deepcopy(raw)
        altered['exposure']['loans'][0]['issue_date']='2026-11-26'
        altered['exposure']['month_dates'][0]='2026-11-26'
        with self.assertRaisesRegex(ReportError,'Транши проектного расчёта'):
            exposure.validate(altered,data)
        altered=deepcopy(raw)
        altered['exposure']['loans'][0]['annual_rate_pct']=25
        with self.assertRaisesRegex(ReportError,'Обычная ставка'):
            exposure.validate(altered,data)
        altered=deepcopy(raw)
        altered['exposure']['pledge_value']=1
        with self.assertRaisesRegex(ReportError,'Залоговая стоимость'):
            exposure.validate(altered,data)
        altered=deepcopy(raw)
        altered['exposure']['valuation']['value']=1
        with self.assertRaisesRegex(ReportError,'Рыночная стоимость'):
            exposure.validate(altered,data)
        # A target is a different fact even when the package has a market valuation.
        altered['exposure']['valuation']['kind']='target'
        self.assertEqual(exposure.validate(altered,data), [])
        # Executed payments are not the initial contractual schedule.
        data['project_return']['repayments']=[{'date':{'status':'confirmed','value':'2027-01-25'},
            'principal':{'status':'confirmed','value':100000}, 'interest':{'status':'confirmed','value':0}}]
        self.assertEqual(exposure.validate(raw,data), [])

    def test_partial_legacy_schedule_is_a_known_lower_bound(self):
        raw=two_loans()
        fact=lambda value: {'status':'confirmed','value':value}
        data={'sections':{'cover':{'fields':{}}},'properties':[],
              'project_return':{'valuations':{}, 'scheduled_repayments':[
                  {'date':fact('2026-03-15'),'principal':fact(600000),'interest':fact(24000)}]}}
        self.assertEqual(exposure.validate(raw,data),[])
        raw['exposure']['loans'][0]['payments'][0]['interest']=20000
        with self.assertRaisesRegex(ReportError,'Договорный график'):
            exposure.validate(raw,data)

    def test_monthly_24_payments_chart_includes_all_and_table_discloses_selection(self):
        review = recurring_loan()
        result = exposure.calculate(review)
        self.assertEqual(len(result['rows']),24)
        self.assertEqual(len(result['series']),49)
        self.assertEqual(sum(row['payment'] for row in result['rows']),Decimal(2700000))
        self.assertEqual(result['rows'][-1]['after'],0)
        p, pdf = render(review)
        self.assertEqual(len(pdf.pages),1)
        self.assertEqual(p.links[0][-1],'album')
        text = pdf.pages[0].extract_text()
        self.assertIn('Показано 5 из 24 дат выплат',text)
        self.assertIn('15.01.2028',text)


if __name__ == '__main__':
    unittest.main()
