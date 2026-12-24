"""Источник заменён на границе транспорта; файлы подтверждений настоящие."""
import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from borrower_scoring import sources


class SourcesTests(unittest.TestCase):
    def test_complete_registry_search_preserves_negative_evidence(self):
        with tempfile.TemporaryDirectory() as root:
            result = sources.collect(
                {"id": "p", "kind": "person", "name": "Тестов Тест Тестович"},
                {"key": "disqualified", "source_url": "https://service.nalog.ru/disqualified.do"},
                evidence_dir=Path(root), config={"transport": lambda request: {"pages": [{
                    "url": "https://service.nalog.ru/disqualified-proc.json", "status": 200,
                    "data": {"page": 1, "pageCount": 1, "pageSize": 25, "rowCount": 0, "data": []}}]}})
            self.assertEqual(result["status"], "no_data")
            self.assertTrue(result["coverage"]["complete"])
            self.assertEqual(result["coverage"]["query"], {"query": "Тестов Тест Тестович"})
            artifact = result["evidence"][0]
            self.assertEqual(artifact["sha256"], hashlib.sha256(Path(artifact["path"]).read_bytes()).hexdigest())


    def test_incomplete_and_changed_answers_never_become_negative_search(self):
        for report, expected in [
            ({"pages": [{"url": "https://service.nalog.ru/disqualified-proc.json", "status": 200,
                         "data": {"page": 1, "pageCount": 2, "rowCount": 30, "pageSize": 25, "data": []}}]}, "partial"),
            ({"pages": [{"url": "https://service.nalog.ru/disqualified-proc.json", "status": 200,
                         "data": {"unknown": []}}]}, "error"),
            ({"pages": [], "error": {"code": "CAPTCHA"}}, "blocked"),
            ({"pages": [], "error": {"code": "TIMEOUT"}}, "error"),
        ]:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as root:
                result = sources.collect({"id": "p", "kind": "person", "name": "Тестов Тест Тестович"},
                    {"key": "disqualified"}, evidence_dir=Path(root),
                    config={"transport": lambda request: report})
                self.assertEqual(result["status"], expected)
                self.assertFalse(result["coverage"]["complete"])

    def test_registry_extract_without_pdf_stays_partial_and_identity_is_not_inferred_from_name(self):
        report = {"pages": [{"url": "https://egrul.nalog.ru/search-result/[request]", "status": 200,
            "data": {"rows": [{"k": "ul", "n": "Тестовая организация", "i": "0000000000",
                                "o": "0000000000000", "cnt": "1", "tot": "1", "pg": "1"}]}}]}
        with tempfile.TemporaryDirectory() as root:
            result = sources.collect({"id": "p", "kind": "legal", "name": "Тестовая организация", "inn": "7707329152"},
                {"key": "egrul"}, evidence_dir=Path(root), config={"transport": lambda request: report})
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["identity"], "candidate")
            self.assertIn("PDF", " ".join(result["issues"]))
            self.assertEqual(result["records"][0]["inn"], "0000000000")

    def test_known_website_saves_text_requisites_and_declares_limited_scope(self):
        with tempfile.TemporaryDirectory() as root:
            result = sources.collect({"id": "p", "kind": "legal", "name": "Тестовая организация",
                "inn": "7707329152", "urls": ["https://www.nalog.gov.ru/"]}, {"key": "website"},
                evidence_dir=Path(root), config={"transport": lambda request: {"pages": [{
                    "url": "https://www.nalog.gov.ru/", "status": 200, "data": {
                    "text": "ФНС России ИНН 7707329152 Контакт-центр 8 800 222-22-22",
                    "title": "ФНС", "links": ["https://www.nalog.gov.ru/contacts/"]}}]}})
            self.assertEqual(result["status"], "partial")
            self.assertFalse(result["coverage"]["complete"])
            self.assertIn("7707329152", result["summary"])
            self.assertEqual(result["records"][0]["inns"], ["7707329152"])
            self.assertEqual(result["coverage"]["scope"]["followed_links"], False)

    def test_search_page_and_known_map_card_are_candidates_with_explicit_scope(self):
        for key, participant in [("maps", {"urls": ["https://yandex.ru/maps/org/123/"]}),
                                 ("web", {"phones": ["+7 800 000-00-00"], "previous_names": ["Прежнее имя"]})]:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as root:
                result = sources.collect({"id": "p", "kind": "legal", "name": "Тест", **participant},
                    {"key": key}, evidence_dir=Path(root), config={"transport": lambda request: {"pages": [{
                    "url": "https://yandex.ru/" + ("maps/org/123/" if key == "maps" else "search/"),
                    "status": 200, "data": {"text": "Найденные сведения требуют проверки", "title": "Выдача",
                    "links": ["https://example.org/publication"], "query": "Тест"}}]}})
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["identity"], "candidate")
                self.assertFalse(result["coverage"]["complete"])
                self.assertTrue(result["evidence"])
                if key == "web":
                    self.assertEqual(result["coverage"]["scope"]["search_pages_per_query"], 1)
                    self.assertIn("Прежнее имя", result["coverage"]["query"]["queries"])

    def test_all_registry_pages_are_collected_and_namesakes_remain_candidates(self):
        pages = [{"url": "https://service.nalog.ru/disqualified-proc.json", "status": 200,
            "data": {"page": number, "pageCount": 2, "pageSize": 1, "rowCount": 2,
            "data": [{"НомЗап": str(number), "ФИО": "Тестов Тест Тестович", "ДатаРожд": birth,
                      "ДатаНачДискв": "01.01.2026", "ДатаКонДискв": "01.01.2027"}]}}
            for number, birth in [(1, "01.01.1980"), (2, "02.02.1990")]]
        with tempfile.TemporaryDirectory() as root:
            result = sources.collect({"id": "p", "kind": "person", "name": "Тестов Тест Тестович", "birth_date": "1980-01-01"},
                {"key": "disqualified"}, evidence_dir=Path(root), config={"transport": lambda request: {"pages": pages}})
            self.assertEqual(result["status"], "ok")
            self.assertTrue(result["coverage"]["complete"])
            self.assertEqual([r["identity"] for r in result["records"]], ["confirmed", "candidate"])
            self.assertEqual(result["identity"], "candidate")
            self.assertTrue(result["issues"])

    def test_repeated_registry_record_does_not_complete_search(self):
        page = {"url": "https://service.nalog.ru/disqualified-proc.json", "status": 200,
                "data": {"page": 1, "pageCount": 1, "pageSize": 25, "rowCount": 2,
                "data": [{"НомЗап": "1", "ФИО": "Тестов Тест Тестович"}] * 2}}
        with tempfile.TemporaryDirectory() as root:
            result = sources.collect({"id": "p", "kind": "person", "name": "Тестов Тест Тестович"},
                {"key": "disqualified"}, evidence_dir=Path(root), config={"transport": lambda request: {"pages": [page]}})
            self.assertEqual(result["status"], "partial")
            self.assertFalse(result["coverage"]["complete"])

    def test_manual_routes_and_missing_identifiers_never_contact_transport(self):
        def forbidden(request):
            self.fail("Ручной шаг не должен обращаться к сети")
        for key in ["focus", "suspensions", "identity", "criminal_record", "extra_report", "courts", "egrul", "egrip", "maps"]:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as root:
                result = sources.collect({"id": "p", "kind": "person", "name": "Тест"}, {"key": key},
                    evidence_dir=Path(root), config={"transport": forbidden})
                self.assertEqual(result["status"], "manual_required")
                self.assertFalse(result["coverage"]["complete"])

    def test_evidence_excludes_tokens_and_previous_results_survive_interruption(self):
        with tempfile.TemporaryDirectory() as root:
            result = sources.collect({"id": "p", "kind": "legal", "name": "Тест", "inn": "0000000000"},
                {"key": "egrul"}, evidence_dir=Path(root), config={"transport": lambda request: {
                    "pages": [{"url": "https://egrul.nalog.ru/search-result/[request]", "status": 200,
                        "data": {"rows": [{"k": "ul", "n": "Тест", "i": "0000000000", "cnt": "1", "tot": "1", "pg": "1", "t": "SECRET_TOKEN"}]}}],
                    "error": {"code": "TIMEOUT"}}})
            self.assertEqual(result["status"], "error")
            self.assertFalse(result["coverage"]["complete"])
            self.assertEqual(result["records"][0]["inn"], "0000000000")
            for evidence in result["evidence"]:
                self.assertNotIn("SECRET_TOKEN", Path(evidence["path"]).read_text())

    def test_registry_preserves_received_pdf_and_records_when_later_schema_changes(self):
        pdf = b'%PDF-1.4\n' + b'x' * 60 + b'\n%%EOF'
        valid = {'k': 'fl', 'n': 'Тестов Тест', 'i': '000000000000',
                 'o': '000000000000000', 'cnt': '2', 'tot': '2', 'pg': '1'}
        changed_pages = [
            {'url': 'https://egrul.nalog.ru/result/2', 'status': 200, 'data': {'changed': []}},
            {'url': 'https://egrul.nalog.ru/result/2', 'status': 200,
             'data': {'rows': [dict(valid, pg='2', n='')]}}]
        for changed in changed_pages:
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as root:
                report = {'pages': [
                    {'url': 'https://egrul.nalog.ru/result/1', 'status': 200, 'data': {'rows': [valid]}},
                    changed], 'files': [{'url': 'https://egrul.nalog.ru/vyp-download/DYNAMIC_TOKEN?session=PDF_SESSION',
                                        'base64': base64.b64encode(pdf).decode()}]}
                result = sources.collect({'id': 'p', 'kind': 'ip', 'name': 'Тестов Тест', 'inn': '000000000000'},
                    {'key': 'egrip'}, evidence_dir=Path(root), config={'transport': lambda request: report})
                self.assertIn(result['status'], {'partial', 'error'})
                self.assertFalse(result['coverage']['complete'])
                self.assertEqual(result['records'][0]['inn'], '000000000000')
                self.assertEqual(result['reason_code'], 'RESPONSE_SCHEMA')
                saved = [item for item in result['evidence'] if item['path'].endswith('.pdf')]
                self.assertEqual(len(saved), 1)
                self.assertEqual(Path(saved[0]['path']).read_bytes(), pdf)
                self.assertEqual(saved[0]['url'], 'https://egrul.nalog.ru/vyp-download/[request]')
                self.assertEqual(len(result['evidence']), 3)

    def test_public_collection_removes_url_credentials_from_metadata_records_and_evidence(self):
        secret_url = ('https://viewer:USERINFO_PASSWORD@example.test/result?q=inn&page=2'
                      '&token=QUERY_TOKEN&session_id=SESSION_ID&api_key=API_KEY#access_token=FRAGMENT_TOKEN')
        safe_url = 'https://example.test/result?q=inn&page=2'
        for key in ['website', 'web']:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as root:
                report = {'pages': [{'url': secret_url, 'status': 200, 'data': {
                    'title': 'Ссылка ' + secret_url, 'text': 'Источник: ' + secret_url,
                    'links': [secret_url, {'href': secret_url, 'nested': [{'text': 'см. ' + secret_url}]}],
                    'candidates': [{'url': secret_url, 'text': 'Публикация ' + secret_url}],
                    'session': 'DIRECT_SECRET'}}], 'files': [{'kind': 'screenshot', 'url': secret_url,
                    'base64': base64.b64encode(b'\x89PNG\r\n\x1a\n' + b'image').decode()}]}
                result = sources.collect({'id': 'p', 'kind': 'legal', 'name': 'Тест',
                    'urls': ['https://example.test/']}, {'key': key}, evidence_dir=Path(root),
                    config={'transport': lambda request: report})
                self.assertEqual(result['status'], 'partial')
                self.assertFalse(result['coverage']['complete'])
                self.assertEqual(result['records'][0]['links'][0], safe_url)
                self.assertEqual(result['records'][0]['links'][1]['nested'][0]['text'], 'см. ' + safe_url)
                self.assertEqual(result['evidence'][0]['url'], safe_url)
                self.assertTrue(any(item['path'].endswith('.png') for item in result['evidence']))
                persisted = json.dumps(result) + ''.join(Path(item['path']).read_text()
                    for item in result['evidence'] if item['path'].endswith('.json'))
                for secret in ['USERINFO_PASSWORD', 'QUERY_TOKEN', 'SESSION_ID', 'API_KEY', 'FRAGMENT_TOKEN', 'DIRECT_SECRET']:
                    self.assertNotIn(secret, persisted)
                self.assertIn('QUERY_TOKEN', report['pages'][0]['url'], 'Transport input remains available in memory')

    def test_disqualification_records_survive_later_malformed_page_or_record(self):
        first = {'url': 'https://service.nalog.ru/disqualified-proc.json', 'status': 200,
            'data': {'page': 1, 'pageCount': 2, 'pageSize': 1, 'rowCount': 2,
                     'data': [{'НомЗап': '1', 'ФИО': 'Тестов Тест Тестович', 'ДатаРожд': '01.01.1980'}]}}
        for changed in [{'changed': []}, {'page': 2, 'pageCount': 2, 'pageSize': 1, 'rowCount': 2,
                                         'data': [{'ФИО': 'Неопознанная запись'}]},
                        {'page': 2, 'pageCount': 2, 'pageSize': 1, 'rowCount': 2,
                         'data': [{'НомЗап': '2', 'ФИО': None}]},
                        {'page': 2, 'pageCount': 2, 'pageSize': 1, 'rowCount': 2,
                         'data': [{'НомЗап': ['2'], 'ФИО': 'Неверный номер записи'}]}]:
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as root:
                pages = [first, {'url': first['url'], 'status': 200, 'data': changed}]
                result = sources.collect({'id': 'p', 'kind': 'person', 'name': 'Тестов Тест Тестович',
                    'birth_date': '1980-01-01'}, {'key': 'disqualified'}, evidence_dir=Path(root),
                    config={'transport': lambda request: {'pages': pages}})
                self.assertEqual(result['status'], 'partial')
                self.assertFalse(result['coverage']['complete'])
                self.assertEqual(result['identity'], 'confirmed')
                self.assertEqual(result['records'][0]['record_id'], '1')
                self.assertEqual(len(result['evidence']), 2)
                self.assertTrue(all(Path(item['path']).is_file() for item in result['evidence']))

    def test_session_path_parameters_are_removed_without_losing_safe_search_scope(self):
        for path in ['/app;jsessionid=PRIVATE_SESSION', '/app;JSESSIONID=PRIVATE_SESSION',
                     '/app%3Bjsessionid%3DPRIVATE_SESSION', '/app;%73ession=PRIVATE_SESSION',
                     '/app;safe=value;session=PRIVATE_SESSION/next']:
            with self.subTest(path=path), tempfile.TemporaryDirectory() as root:
                url = 'https://example.test' + path + '?region=77'
                report = {'pages': [{'url': url, 'status': 200, 'data': {'text': 'Ссылка ' + url, 'links': [url]}}]}
                result = sources.collect({'id': 'p', 'kind': 'legal', 'name': 'Тест',
                    'urls': ['https://example.test/']}, {'key': 'website'}, evidence_dir=Path(root),
                    config={'transport': lambda request: report})
                expected = 'https://example.test/app' + (';safe=value/next' if 'safe=' in path else '') + '?region=77'
                self.assertEqual(result['records'][0]['url'], expected)
                persisted = json.dumps(result) + ''.join(Path(item['path']).read_text() for item in result['evidence'])
                self.assertNotIn('PRIVATE_SESSION', persisted)
                self.assertIn('region=77', persisted)

    def test_capabilities_cover_every_catalog_source_without_network(self):
        capabilities = sources.capabilities()
        self.assertEqual({c["key"] for c in capabilities}, {
            "focus", "egrul", "egrip", "disqualified", "rfm", "fedresurs", "kad", "courts", "fssp",
            "suspensions", "website", "maps", "web", "identity", "criminal_record", "extra_report"})
        self.assertEqual(next(c for c in capabilities if c["key"] == "disqualified")["verification"], "not_verified")
        self.assertEqual(next(c for c in capabilities if c["key"] == "kad")["implementation"], "unimplemented")

    def test_missing_response_and_conflicting_page_counters_are_not_complete(self):
        reports = [{"pages": []}, {"pages": [{"url": "https://service.nalog.ru/disqualified-proc.json", "status": 200,
            "data": {"page": number, "pageCount": count, "pageSize": 1, "rowCount": 2,
                     "data": [{"НомЗап": str(number), "ФИО": "Тест"}]}}
            for number, count in [(1, 3), (2, 2)]]}]
        for report in reports:
            with self.subTest(report=report), tempfile.TemporaryDirectory() as root:
                result = sources.collect({"id": "p", "kind": "person", "name": "Тест"}, {"key": "disqualified"},
                    evidence_dir=Path(root), config={"transport": lambda request: report})
                self.assertNotIn(result["status"], {"ok", "no_data"})
                self.assertFalse(result["coverage"]["complete"])

if __name__ == "__main__":
    unittest.main()
