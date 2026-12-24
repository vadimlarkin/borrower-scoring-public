"""Synthetic saved observations, publication proof, and display filtering."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/scripts'
sys.path.insert(0, str(SCRIPTS))
from investor_facts import has_unresolved_observations, prepare, verify
from report_acceptance import verify_saved
from report_schema import ReportError, normalize
from report_publication import require_current


class InvestorFactTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.base = Path(self.directory.name).resolve()
        self.destination = self.base / 'report.pdf'
        self.date = '2026-01-02'
        self.document = self.base / 'saved-check.txt'
        self.document.write_text('Учебный сохранённый результат', encoding='utf-8')
        self.digest = hashlib.sha256(self.document.read_bytes()).hexdigest()
        self.source = {'id': 'S1', 'title': 'Учебная проверка', 'locator': 'Страница А',
                       'document_date': self.date, 'revision': self.digest,
                       'participant_scope': [{'person_id': 'p1', 'inn': '000000000001'},
                                             {'person_id': 'p2', 'inn': '000000000002'}]}
        people = [{'id': f'p{i}', 'name': 'Учебный Участник', 'kind': 'person', 'roles': ['поручитель'],
                   'identifier': {'status': 'confirmed', 'value': f'ИНН 00000000000{i}', 'sources': ['S1']}}
                  for i in (1, 2)]
        self.raw = {'schema_version': 1, 'mode': 'full', 'composition': 'investor', 'publication_version': 1,
                    'report_id': 'DEMO', 'title': 'Учебный отчёт', 'subject': 'Учебный заёмщик',
                    'as_of': '2026-01-04', 'demo': True, 'sources': [self.source], 'persons': people,
                    'participant_observations': []}

    def tearDown(self):
        self.directory.cleanup()

    def observation(self, oid, *, person=1, **extra):
        return {'id': oid, 'person_id': f'p{person}', 'person_inn': f'00000000000{person}',
                'kind': 'check', 'status': 'confirmed', 'outcome': 'value', 'key': 'bki_overdue',
                'as_of': self.date, 'scope': 'По ИНН', 'sources': ['S1'], **extra}

    def organization(self, oid, roles, company='0000000001', name='ООО Учебное'):
        row = self.observation(oid, kind='organization', outcome='value',
                               organization={'inn': company, 'name': name, 'roles': roles})
        row.pop('key')
        return row

    def agreement(self):
        rows = [{'path': '/' + key, 'value': self.raw[key], 'decision': 'Сверено с учебным комплектом'}
                for key in ('participant_observations', 'persons', 'sources')]
        (self.base / 'agreed-inputs.json').write_text(json.dumps({
            'schema_version': 1, 'checks': rows,
            'calculation_files': [{'path': self.document.name, 'sha256': self.digest}],
        }, ensure_ascii=False), encoding='utf-8')
        return verify_saved(self.raw, self.base)

    def build_view(self):
        return prepare(normalize(self.raw))

    def evidence_checks(self, view, person='p1'):
        return [row for row in view['persons'][person]['checks'] if row['scope'] is not None]

    def test_exact_statuses_organizations_events_and_zero(self):
        no_links = self.observation('no-links', person=2, kind='organization', outcome='no_matches')
        no_links.pop('key')
        self.raw['participant_observations'] = [
            self.organization('director', ['директор']),
            self.organization('member', ['участник']),
            self.organization('general', ['генеральный директор'], '0000000002', 'ООО Второе'),
            no_links,
            self.observation('zero', detail=0),
            self.observation('no-match', key='rfm', outcome='no_matches'),
            self.observation('missing', key='courts', outcome=None, status='missing', reason='Проверка недоступна'),
            self.observation('active-fssp', key='fssp', outcome='active', event_id='учебное производство'),
            self.observation('closed-fssp', key='fssp', outcome='closed', event_id='закрытая запись'),
            self.observation('unknown-fssp', key='fssp', outcome='unknown', event_id='неизвестная запись'),
            self.observation('active-bankruptcy', key='bankruptcy', outcome='active', event_id='учебное дело',
                             organization_inn='0000000001'),
            self.observation('closed-bankruptcy', key='bankruptcy', outcome='closed', event_id='закрытое дело',
                             organization_inn='0000000002'),
            self.observation('application', key='subsidiary', outcome='active', event_id='заявление',
                             organization_inn='0000000002', stage='application'),
            self.observation('judgment', key='subsidiary', outcome='active', event_id='судебный акт',
                             organization_inn='0000000002', stage='judgment'),
            self.observation('collection', key='subsidiary', outcome='closed', event_id='взыскание',
                             organization_inn='0000000002', stage='collection'),
        ]
        agreement = self.agreement()
        before = deepcopy(self.raw)
        normalized = normalize(self.raw)
        verify(normalized, self.raw, agreement, self.base, self.destination)
        data = prepare(normalized)
        self.assertEqual(self.raw, before)
        self.assertEqual(data['participant_observations'], before['participant_observations'])
        self.assertEqual(data['data_status'], normalized['data_status'])
        self.assertEqual(data['data_status'], 'insufficient')
        card = data['investor_view']['persons']['p1']
        self.assertEqual(card['organizations'], [
            {'name': 'ООО Учебное', 'inn': '0000000001', 'role': 'директор, участник', 'date': self.date, 'scope': 'По ИНН'},
            {'name': 'ООО Второе', 'inn': '0000000002', 'role': 'генеральный директор', 'date': self.date, 'scope': 'По ИНН'},
        ])
        checks = self.evidence_checks(data['investor_view'])
        self.assertEqual(next(row['display'] for row in checks if row['key'] == 'bki_overdue'), '0 ₽')
        self.assertEqual(next(row['display'] for row in checks if row['key'] == 'rfm'), 'Не выявлено')
        self.assertTrue(all(row['scope'] == 'По ИНН' and row['date'] == self.date for row in checks))
        self.assertEqual(sum(row['key'] == 'fssp' for row in checks), 1)
        self.assertEqual(sum(row['key'] == 'bankruptcy' for row in checks), 1)
        self.assertEqual(sum(row['key'] == 'subsidiary' for row in checks), 3)
        self.assertEqual(data['investor_view']['persons']['p2']['organizations'], [])
        self.assertEqual(self.evidence_checks(data['investor_view'], 'p2')[0]['display'], 'Не выявлено')
        hidden = {row.get('observation') for row in data['investor_view']['hidden']}
        self.assertTrue({'missing', 'closed-fssp', 'unknown-fssp', 'closed-bankruptcy'} <= hidden)

    def test_later_unknown_and_same_day_conflict_replace_old_active(self):
        self.raw['participant_observations'] = [
            self.observation('prior', key='fssp', outcome='active', event_id='X'),
            self.observation('later', key='fssp', outcome='unknown', event_id='X', as_of='2026-01-03'),
            self.observation('disagreement-a', key='bankruptcy', outcome='active', event_id='Y'),
            self.observation('disagreement-b', key='bankruptcy', outcome='closed', event_id='Y'),
        ]
        view = self.build_view()['investor_view']
        self.assertEqual(self.evidence_checks(view), [])
        self.assertTrue({'prior', 'later', 'disagreement-a', 'disagreement-b'} <=
                        {row.get('observation') for row in view['hidden']})

    def test_organization_roles_use_freshest_records_by_scope(self):
        primary = self.organization('past-role', ['директор'])
        primary['scope'] = 'Реестр А'
        fresh = self.organization('current-role', ['участник'], name='ООО Новое наименование')
        fresh.update(scope='Реестр А', as_of='2026-01-03')
        independent = self.organization('independent-role', ['генеральный директор'])
        independent['scope'] = 'Реестр Б'
        self.raw['participant_observations'] = [primary, fresh, independent]
        view = self.build_view()['investor_view']
        organization, = view['persons']['p1']['organizations']
        self.assertEqual(organization['name'], 'ООО Новое наименование')
        self.assertEqual(organization['role'], 'участник, генеральный директор')
        self.assertEqual(organization['date'], '2026-01-03')
        self.assertEqual(organization['scope'], 'Реестр А\nРеестр Б')
        hidden = {row.get('observation') for row in view['hidden']}
        self.assertIn('past-role', hidden)
        self.assertNotIn('independent-role', hidden)

    def test_organization_negative_only_supersedes_matching_scope(self):
        old = self.organization('old-role', ['директор'])
        old['scope'] = 'Реестр А'
        independent = self.organization('independent-role', ['участник'])
        independent['scope'] = 'Реестр Б'
        negative = self.observation('latest-negative', kind='organization', outcome='no_matches',
                                    scope='Реестр А', as_of='2026-01-03')
        negative.pop('key')
        self.raw['participant_observations'] = [old, independent, negative]
        view = self.build_view()['investor_view']
        organization, = view['persons']['p1']['organizations']
        self.assertEqual(organization['role'], 'участник')
        self.assertEqual(organization['scope'], 'Реестр Б')
        self.assertTrue(any(row['display'] == 'Не выявлено' and row['scope'] == 'Реестр А'
                            for row in view['persons']['p1']['checks']))
        self.assertIn('old-role', {row.get('observation') for row in view['hidden']})

    def test_conflicting_organization_positive_and_negative_hide_both(self):
        positive = self.organization('positive', ['директор'])
        negative = self.observation('negative', kind='organization', outcome='no_matches')
        negative.pop('key')
        for rows in ([positive, negative], [negative, positive]):
            with self.subTest(order=[row['id'] for row in rows]):
                self.raw['participant_observations'] = rows
                data = self.build_view()
                view = data['investor_view']
                self.assertEqual(view['persons']['p1']['organizations'], [])
                self.assertEqual(self.evidence_checks(view), [])
                self.assertTrue({'positive', 'negative'} <= {row.get('observation') for row in view['hidden']})
                self.assertTrue(has_unresolved_observations(data['participant_observations']))
                self.assertEqual(data['data_status'], 'insufficient')

    def test_conflicting_active_and_negative_same_date_do_not_publish_either(self):
        for key in ('bankruptcy', 'fssp', 'subsidiary'):
            employee = {'stage': 'application'} if key == 'subsidiary' else {}
            active = self.observation('active', key=key, outcome='active', event_id='Case', **employee)
            negative = self.observation('negative', key=key, outcome='no_matches')
            independent = self.observation('independent', key=key, outcome='no_matches', scope='Другой охват')
            for rows in ([active, negative, independent], [negative, active, independent]):
                with self.subTest(key=key, order=[row['id'] for row in rows]):
                    self.raw['participant_observations'] = rows
                    data = self.build_view()
                    view = data['investor_view']
                    checks = self.evidence_checks(view)
                    self.assertFalse(any(row['scope'] == 'По ИНН' for row in checks))
                    self.assertEqual([row['display'] for row in checks], ['Не выявлено'])
                    self.assertEqual(checks[0]['scope'], 'Другой охват')
                    self.assertEqual(checks[0]['date'], self.date)
                    self.assertTrue({'active', 'negative'} <= {row.get('observation') for row in view['hidden']})
                    self.assertTrue(has_unresolved_observations(data['participant_observations']))
                    self.assertEqual(data['data_status'], 'insufficient')

    def test_newest_event_or_negative_supersedes_in_both_directions(self):
        for active_day, negative_day in [('2026-01-02', '2026-01-03'), ('2026-01-03', '2026-01-02')]:
            with self.subTest(active=active_day, negative=negative_day):
                active = self.observation('active', key='bankruptcy', outcome='active', event_id='Case', as_of=active_day)
                negative = self.observation('negative', key='bankruptcy', outcome='no_matches', as_of=negative_day)
                self.raw['participant_observations'] = [negative, active]
                data = self.build_view()
                view = data['investor_view']
                check, = self.evidence_checks(view)
                if active_day > negative_day:
                    self.assertIn('Действующая процедура банкротства', check['display'])
                    superseded = 'negative'
                else:
                    self.assertEqual(check['display'], 'Не выявлено')
                    superseded = 'active'
                self.assertIn(superseded, {row.get('observation') for row in view['hidden']})
                self.assertFalse(has_unresolved_observations(data['participant_observations']))

    def test_later_status_of_same_case_across_scope_is_still_current(self):
        earlier = self.observation('old-active', key='bankruptcy', outcome='active', event_id='Case', scope='Реестр А')
        later = self.observation('new-closed', key='bankruptcy', outcome='closed', event_id='Case', scope='Реестр Б', as_of='2026-01-03')
        self.raw['participant_observations'] = [earlier, later]
        view = self.build_view()['investor_view']
        self.assertEqual(self.evidence_checks(view), [])
        self.assertTrue({'old-active', 'new-closed'} <= {row.get('observation') for row in view['hidden']})

    def test_generic_same_scope_negative_and_value_conflict(self):
        self.raw['participant_observations'] = [
            self.observation('positive', key='rfm', detail='Совпадение подтверждено'),
            self.observation('negative', key='rfm', outcome='no_matches'),
        ]
        data = self.build_view()
        view = data['investor_view']
        self.assertEqual(self.evidence_checks(view), [])
        self.assertTrue({'positive', 'negative'} <= {row.get('observation') for row in view['hidden']})
        self.assertTrue(has_unresolved_observations(data['participant_observations']))

    def test_only_available_checks_in_original_route_order(self):
        self.raw['participant_observations'] = [
            self.observation('b', key='bankruptcy', outcome='active', event_id='Case'),
            self.observation('r', key='rfm', outcome='no_matches'),
        ]
        data = self.build_view()
        rows = data['investor_view']['persons']['p1']['checks']
        self.assertEqual([row['key'] for row in rows], ['rfm', 'bankruptcy'])
        self.assertEqual(rows[0]['display'], 'Не выявлено')
        self.assertIn('Действующая процедура банкротства', rows[1]['display'])
        from investor_checks import has_checks
        self.assertFalse(has_checks(data, data['persons'][1]))

    def test_internal_source_does_not_create_any_row(self):
        self.raw['participant_observations'] = [self.observation(
            'extra', key='extra_report', outcome='no_matches', scope='Глаз Бога: проверка по ИНН')]
        view = self.build_view()['investor_view']
        self.assertEqual(view['persons']['p1']['checks'], [])
        self.assertNotIn('Глаз Бога', json.dumps(view, ensure_ascii=False))
        self.assertTrue(any('нейтральное описание' in row['reason'] for row in view['hidden']))

    def test_receipt_migrates_workbook_without_inventing_a_search_scope(self):
        import openpyxl
        from investor_facts import saved_checks
        path = self.base/'book.xlsx'
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.append([None, 'ИНН', '000000000001'])
        sheet.append([None, 'Дата проверки 2 января 2026'])
        sheet.append([None, 'Шаг', 'Предмет', 'Результат'])
        sheet.append([None, 1, 'ФССП', 'Совпадений не найдено'])
        book.save(path)
        book.close()

        def file_ref(name, payload):
            document = self.base/name
            document.write_text(json.dumps(payload))
            return {'path': name, 'sha256': hashlib.sha256(document.read_bytes()).hexdigest()}

        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        agreement = {'calculation_files': [{'path': path.name, 'sha256': digest}]}
        snapshot = file_ref('snapshot.json', {'plan': {'participants': [{'id': 'p1', 'inn': '000000000001'}]}})
        data = normalize(self.raw)
        data['verified_checks'] = file_ref('receipt.json', {'inputs': {'collection': snapshot}})
        data['sources'][0]['locator'] = '/unavailable/check.xlsx / SHA-256 '+digest
        data['persons'][0]['checks']['fssp']['result'] = {
            'status': 'confirmed', 'as_of': self.date, 'sources': ['S1'], 'value': 'В книге нет совпадений.'}
        saved_checks(data, agreement, self.base, set())
        card = prepare(data)['investor_view']['persons']
        row, = card['p1']['checks']
        self.assertEqual(row['scope'], 'Лист участника в чек-листе')
        self.assertEqual(row['date'], self.date)
        self.assertEqual(card['p2']['checks'], [])
        self.assertEqual(data['book_dates'], {})
        later = deepcopy(data)
        later['sources'][0]['document_date'] = '2026-01-03'
        later['persons'][0]['checks']['fssp']['result']['as_of'] = '2026-01-03'
        later['persons'][0]['checks']['courts'] = deepcopy(later['persons'][0]['checks']['fssp'])
        saved_checks(later, agreement, self.base, set())
        self.assertEqual(later['book_dates'], {'p1': [(self.date, '2026-01-03')]})
        self.assertEqual([r['date'] for r in prepare(later)['investor_view']['persons']['p1']['checks']],
                         [self.date, self.date])
        for field, altered in [('status', 'unverified'), ('as_of', '2026-01-03')]:
            modified = deepcopy(data)
            modified['persons'][0]['checks']['fssp']['result'][field] = altered
            saved_checks(modified, agreement, self.base, set())
            self.assertEqual(prepare(modified)['investor_view']['persons']['p1']['checks'], [])
        modified = deepcopy(data)
        modified['persons'][0]['identifier']['value'] = '000000000003'
        with self.assertRaisesRegex(ValueError, 'ИНН'):
            saved_checks(modified, agreement, self.base, set())
        path.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'контрольная сумма'):
            saved_checks(data, agreement, self.base, set())

    def test_book_extracts_do_not_convert_historical_amounts_to_current_claims(self):
        from investor_facts import book_details
        entries = [('1. ФССП', '1) Задолженность по взносам\n100,00 ₽\n№ производства 1/22/333-ИП\n'
                    '2) Задолженность по налогам\n№ производства 2/22/333-ИП\nОбсуждение. 200,00 ₽')]
        self.assertEqual(list(book_details(entries, 'fssp')),
                         ['1/22/333-ИП. По взносам · 100,00 ₽', '2/22/333-ИП. По налогам'])
        entries = [('2. КАД — дела', '№ А99-1/2025\nНачальная сумма\n500,00 ₽')]
        self.assertEqual(list(book_details(entries, 'kad')), ['А99-1/2025. Начальная сумма иска 500,00 ₽.'])

    def test_security_terms_requires_exact_pinned_document_before_pdf(self):
        from render_report import render
        clause = {'status': 'confirmed', 'value': 'Освобождение залога после полного погашения займа',
                  'sources': ['S1'], 'as_of': self.date}
        self.raw['sections'] = {'cover': {'fields': {'security_terms': clause}}}
        self.agreement()
        with self.assertRaisesRegex(ReportError, 'Закрепите существенные условия обеспечения'):
            render(self.raw, self.destination, base_dir=self.base, preflight=True)
        pin = self.base / 'agreed-inputs.json'
        agreement = json.loads(pin.read_text())
        agreement['checks'].append({'path': '/sections/cover/fields/security_terms', 'value': clause,
                                    'decision': 'Сверено с документом'})
        pin.write_text(json.dumps(agreement, ensure_ascii=False))
        render(self.raw, self.destination, base_dir=self.base, preflight=True)
        altered = deepcopy(self.raw)
        del altered['composition']
        altered.pop('participant_observations')
        with self.assertRaisesRegex(ReportError, 'неизвестные поля'):
            normalize(altered)

    def test_source_belongs_to_correct_same_named_participant(self):
        self.raw['participant_observations'] = [self.observation('wrong', person=2, person_inn='000000000001', detail=0)]
        with self.assertRaisesRegex(ReportError, 'принадлежность проверяемому лицу'):
            normalize(self.raw)
        self.raw['participant_observations'] = [self.observation('wrong-source', person=2, detail=0)]
        self.source['participant_scope'].pop()
        with self.assertRaisesRegex(ReportError, 'источник закреплён за другим лицом'):
            normalize(self.raw)

    def test_requires_source_version_and_negative_scope(self):
        self.raw['participant_observations'] = [self.observation('negative', key='rfm', outcome='no_matches')]
        del self.raw['participant_observations'][0]['scope']
        with self.assertRaisesRegex(ReportError, 'требует дату, охват и версию'):
            normalize(self.raw)
        self.raw['participant_observations'][0]['scope'] = 'По ИНН'
        self.source['revision'] = 'старое название'
        with self.assertRaisesRegex(ReportError, 'требует дату, охват и версию'):
            normalize(self.raw)

    def test_pin_rejects_source_changes_and_preflight_preserves_previous_pdf(self):
        from render_report import render
        self.raw['participant_observations'] = [self.observation('zero', detail=0)]
        self.agreement()
        self.destination.write_bytes(b'old PDF')
        original = self.destination.read_bytes()
        self.document.write_text('Changed saved file', encoding='utf-8')
        with self.assertRaises(ReportError):
            render(self.raw, self.destination, base_dir=self.base, preflight=True)
        self.assertEqual(self.destination.read_bytes(), original)
        self.assertFalse(self.destination.with_suffix('.publication.json').exists())

    def test_standard_command_saves_hidden_journal_and_repeat_preserves_source(self):
        from render_report import render, parse_json
        from pypdf import PdfReader
        self.raw['participant_observations'] = [
            self.observation('zero', detail=0),
            self.observation('unknown', key='fssp', outcome='unknown', event_id='UNKNOWN-EVENT'),
        ]
        self.agreement()
        before = deepcopy(self.raw)
        first = render(self.raw, self.destination, base_dir=self.base)
        sheet = self.destination.with_suffix('.publication.json')
        saved = json.loads(sheet.read_text())
        self.assertEqual(saved['investor_hidden'], first['investor_hidden'])
        self.assertEqual(saved['composition'], 'investor')
        pdf_text = '\n'.join(page.extract_text() for page in PdfReader(self.destination).pages)
        self.assertNotIn('UNKNOWN-EVENT', pdf_text)
        self.assertIn('0 ₽', pdf_text)
        self.raw['title'] = 'Учебный отчёт. Новая редакция текста'
        second = render(self.raw, self.destination, base_dir=self.base)
        self.assertEqual(second['investor_hidden'], first['investor_hidden'])
        self.assertEqual(before['participant_observations'], self.raw['participant_observations'])
        self.assertEqual(before['sources'], self.raw['sources'])
        self.assertEqual(self.document.read_text(), 'Учебный сохранённый результат')
        altered = deepcopy(self.raw)
        del altered['composition']
        with self.assertRaises(ValueError):
            require_current(altered, self.base, self.destination, parse_json)


if __name__ == '__main__':
    unittest.main()
