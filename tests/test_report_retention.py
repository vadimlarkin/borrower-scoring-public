"""Synthetic regressions for comparisons with a previous full report."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/scripts'))
from report_retention import applicable_text, amounts, equivalent, lost_inputs, markers, missing_text, require_previous, stems
sys.path.pop(0)


class RetentionTests(unittest.TestCase):
    def test_rounding_units_shared_currency_and_dates(self):
        old = list(amounts('1,23 млн ₽\n10 234,56 руб.\n3,25%'))
        new = list(amounts('3,25 %\n₽\n1 229 998,22\n10 234,56'))
        self.assertEqual(len(old), 3)
        self.assertTrue(all(equivalent(item, new) for item in old))
        self.assertFalse(equivalent(old[0], list(amounts('1,24 млн ₽'))))
        self.assertFalse(equivalent(old[2], list(amounts('3,25 руб.'))))
        self.assertEqual(set(markers('01.02.2026\n777 из 999')),
                         set(markers('777/999\n2026-02-01')))

    def test_results_belong_to_a_person_and_events_keep_individual_ids(self):
        old = {'persons': [{'id': 'a', 'name': 'Учебный участник', 'checks': {
            'courts': {'result': {'value': 'Иск', 'as_of': '2026-01-03'}}}}],
            'participant_observations': [{'id': key, 'person_id': 'a', 'kind': 'court',
                                          'amount': 10} for key in ('one', 'two')]}
        new = deepcopy(old)
        new['participant_observations'].reverse()
        self.assertEqual(list(lost_inputs(old, new)), [])
        del new['persons'][0]['checks']['courts']['result']
        new['participant_observations'][0]['amount'] = 20
        new['participant_observations'].pop()
        self.assertEqual(set(lost_inputs(old, new)), {
            'persons/a/checks/courts/result', 'participant_observations/one',
            'participant_observations/two'})

    def test_only_the_empty_payment_row_loses_its_explanatory_note(self):
        note = ('** В выплатах учтены основной долг и проценты. '
                'В выписках они могут идти одной суммой.')
        row = 'Выплаты по кредитам и займам**\n'
        self.assertNotIn(note, next(applicable_text(row + '—\n' + note)))
        self.assertIn(note, next(applicable_text(row + '1 ₽\n' + note)))
        self.assertIn(note, next(applicable_text(note)))

    def test_text_reflow_and_empty_rows(self):
        text = 'Арест имущества сохраняется.\nТелефоны, объявления и отзывы — — —'
        self.assertFalse(list(missing_text(text, stems('Сохраняется\nарест имущества.'))))
        self.assertEqual(list(missing_text(text, set())), ['Арест имущества сохраняется'])

    def test_previous_cannot_be_omitted_when_publishing_a_new_edition(self):
        with tempfile.TemporaryDirectory() as folder:
            pdf = Path(folder) / 'old.pdf'
            pdf.write_bytes(b'old')
            pdf.with_suffix('.input.json').write_text('{"report_id":"demo"}')
            pdf.with_suffix('.verification.json').write_text('{}')
            require_previous(pdf, {'report_id': 'demo'}, 'changed')
            with self.assertRaisesRegex(ValueError, '--previous'):
                require_previous(pdf.with_name('new.pdf'), {'report_id': 'demo'}, 'changed')

    def test_calendar_boundaries_and_column_headers_are_not_ratings_or_terms(self):
        text = ('Показатель\n Последние 9 месяцев\n Последние 7 месяцев\n'
                'Периоды: 2030-03-31 / 2031-04-01\nСрок\n9 месяцев\nРейтинг 31/2031')
        self.assertEqual(set(markers(text.split('Срок')[0])),
                         {('date', '2030-03-31'), ('date', '2031-04-01')})
        self.assertIn(('term', '9'), set(markers(text)))
        self.assertIn(('rating', '31/2031'), set(markers(text)))

    def test_empty_coverage_only_exempts_its_own_projection_dates(self):
        page = ('Прежние обязательства / 2031-01-01 — 2031-06-30\n'
                'Прежние обязательства на шесть месяцев\nПокрытие обязательств\n—\n'
                'Платежи за полгода\nПолный объём неизвестен\nМаксимальный дефицит\n—\n'
                'Дефицит / рассматриваемый заём\n—\nДата максимального разрыва: —\n'
                'Доступно для прежних обязательств на начало: —.\n'
                'База покрытия по выпискам 2030-07-01 — 2030-12-31. '
                'Продолжение потока на горизонте покрытия: —.')
        empty = next(applicable_text(page))
        self.assertNotIn('Прежние обязательства', empty)
        self.assertIn('2030-12-31', empty)
        for actual in (page.replace('—\nПлатежи', '0\nПлатежи'),
                       page.replace('неизвестен', 'неизвестен\nПодтверждённые платежи: 1 ₽'),
                       page.replace('покрытия: —', 'покрытия: 7 ₽')):
            self.assertEqual(next(applicable_text(actual)), actual)

    def test_photo_renumbering_keeps_metadata_and_multiplicity(self):
        photo = {'caption': 'Фасад', 'path': '1.jpg', 'sources': ['A']}
        old = {'properties': [{'name': 'Дом', 'id': 'house', 'photos': [photo, dict(photo)]}]}
        new = deepcopy(old)
        photos = new['properties'][0]['photos']
        photos[0]['path'] = '2.jpg'
        self.assertEqual(list(lost_inputs(old, new)), [])
        photos[0]['caption'] = 'Двор'
        self.assertEqual(list(lost_inputs(old, new)), ['properties/house'])
        photos.pop(0)
        self.assertEqual(list(lost_inputs(old, new)), ['properties/house'])

    def test_only_standalone_blank_labels_can_disappear(self):
        label = 'Прогноз поступлений на следующий период: '
        self.assertEqual(list(missing_text(label + '—.', set())), [])
        for text in (label + '0 ₽', label + 'подтверждён', 'Имущество находится под арестом\n' + label + '—'):
            self.assertEqual(list(missing_text(text, set())), [' '.join(text.split())])
