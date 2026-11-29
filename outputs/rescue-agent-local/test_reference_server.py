import copy
import http.client
import json
import shutil
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import patch

import server
from intake_server import IntakeRegistry
from live_rescue import LiveRescueSession
from live_rescue_server import Receipts
from public_reference import CATALOG, SNAPSHOT, PublicReferenceSearch
from reference_server import ReferenceHandler, ReferenceRegistry
from test_learning_hub import rows


class ReferenceServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        project = Path(__file__).resolve().parents[2]
        for rel in (CATALOG, SNAPSHOT):
            path = self.root/rel
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(project/rel, path)
        self.tick = 0
        self.live = LiveRescueSession.create(self.root/'session')
        self.service = server.make_server(self.live.database, 0)
        self.service.RequestHandlerClass = ReferenceHandler
        self.service.live_session = self.live
        self.service.intake_registry = IntakeRegistry(self.live)
        self.service.live_receipts = Receipts()
        self.registry = self.service.reference_registry = ReferenceRegistry(
            self.live, self.root, monotonic=lambda: self.tick,
            engine_factory=lambda: PublicReferenceSearch(self.root, today=lambda: date(2026, 11, 6),
                                                         monotonic=lambda: self.tick))
        self.thread = threading.Thread(target=self.service.serve_forever, daemon=True)
        self.thread.start()
        self.cap = self.request('open', {})[1]['data']['capability']

    def tearDown(self):
        self.service.shutdown()
        self.service.server_close()
        self.thread.join()
        self.live.close()
        self.temp.cleanup()

    def request(self, action, payload=None, *, cap=None, headers=None, raw=None, path=None):
        client = http.client.HTTPConnection('127.0.0.1', self.service.server_port, timeout=5)
        full = {'Content-Type': 'application/json',
                'X-Reference-Capability': cap if cap is not None else getattr(self, 'cap', '')}
        full.update(headers or {})
        body = raw if raw is not None else (json.dumps(payload) if payload is not None else None)
        if type(body) is str:
            body = body.encode('utf-8')
        client.request('POST' if body is not None else 'GET', path or '/api/references/'+action, body, full)
        response = client.getresponse()
        content = response.read()
        result = json.loads(content) if 'application/json' in response.getheader('Content-Type', '') else content.decode('utf-8')
        status = response.status
        client.close()
        return status, result

    def query(self, message='救护档案记录什么？'):
        status, body = self.request('query', {'message': message})
        self.assertEqual(status, 200, body)
        return body['data']

    def source(self, result, **extra):
        return self.request('source', {'request_id': result['request_id'],
                                     'citation_id': result['hits'][0]['citation_id']}, **extra)

    def test_pages_assets_and_business_navigation(self):
        for path in ('/', '/references', '/references.js', '/references.css'):
            status, page = self.request('', path=path)
            self.assertEqual(status, 200)
            self.assertTrue(page)
        root = self.request('', path='/')[1]
        self.assertIn('href="/references" target="_blank"', root)
        self.assertIn('/intake.js', root)

    def test_frozen_twelve_queries_actual_HTTP_and_readonly_rows(self):
        before = rows(self.live.database)
        pack = json.loads((self.root/CATALOG).read_text(encoding='utf-8'))
        for case in pack['future_query_cases']:
            with self.subTest(case=case['id']):
                result = self.query(case['query'])
                self.assertEqual([c['article_id'] for c in result['hits']], case['expected_article_ids'])
                for citation in result['hits']+result['context']:
                    status, body = self.request('source', {'request_id': result['request_id'],
                                                         'citation_id': citation['citation_id']})
                    self.assertEqual(status, 200)
                    self.assertEqual(body['data'], citation)
        self.assertEqual(rows(self.live.database), before)

    def test_cross_page_and_cross_request_reference_rejected(self):
        first = self.query()
        other_cap = self.request('open', {})[1]['data']['capability']
        self.assertEqual(self.source(first, cap=other_cap)[0], 410)
        second = self.query('原则是什么？')
        self.assertEqual(self.request('source', {'request_id': second['request_id'],
                          'citation_id': first['hits'][0]['citation_id']})[0], 410)
        self.assertEqual(self.source(first)[0], 200)

    def test_invalid_bodies_and_lengths(self):
        for payload in ({}, {'message': None}, {'message': ' '}, {'message': '字'*301},
                        {'message': '原则', 'root': 'elsewhere'}, [], {'message': True}):
            with self.subTest(payload=payload):
                self.assertEqual(self.request('query', payload)[0], 422)
        self.assertEqual(self.request('query', raw='{"message":"原则","message":"档案"}')[0], 422)
        self.assertEqual(self.request('query', raw='{')[0], 422)
        self.assertEqual(self.request('query', {'message': '原则'},
                                      headers={'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.request('source', {'request_id': [], 'citation_id': 'x'})[0], 422)

    def test_host_and_origin_rejected(self):
        self.assertEqual(self.request('query', {'message': '原则'}, headers={'Origin': 'https://example.org'})[0], 403)
        self.assertEqual(self.request('query', {'message': '原则'}, headers={'Host': 'example.org'})[0], 403)

    def test_namespace_and_query_parameters(self):
        self.assertEqual(self.request('query')[0], 404)
        self.assertEqual(self.request('unknown', {})[0], 404)
        self.assertEqual(self.request('query?root=elsewhere', {'message': '原则'})[0], 422)
        self.assertEqual(self.request('', path='/references?x=1')[0], 422)
        self.assertEqual(self.request('', path='/references/../server.py')[0], 404)
        self.assertEqual(self.request('open', {'root': 'elsewhere'})[0], 422)

    def test_page_expiry_and_reconnect(self):
        first = self.query()
        self.tick = 1800
        self.assertEqual(self.source(first)[0], 410)
        self.assertEqual(self.request('query', {'message': '原则'})[1]['error']['code'], 'REFERENCE_PAGE_EXPIRED')
        self.cap = self.request('open', {})[1]['data']['capability']
        self.assertEqual(self.query()['status'], 'dated_excerpt')

    def test_page_release_and_limit(self):
        for _ in range(15):
            self.assertEqual(self.request('open', {})[0], 200)
        self.assertEqual(self.request('open', {})[0], 429)
        self.assertEqual(self.request('release', {})[0], 200)
        self.assertEqual(self.request('query', {'message': '原则'})[0], 410)
        self.assertEqual(self.request('open', {})[0], 200)

    def test_closed_business_session_cannot_query_or_open(self):
        self.live.close()
        self.assertEqual(self.request('query', {'message': '原则'})[0], 403)
        self.assertEqual(self.request('open', {})[0], 403)
        self.assertEqual(self.request('', path='/references')[0], 403)

    def test_source_metadata_change_rejects_old_and_new(self):
        first = self.query()
        path = self.root/CATALOG
        pack = json.loads(path.read_text(encoding='utf-8'))
        pack['publications'][2]['withdrawn_at'] = '2026-11-06'
        path.write_text(json.dumps(pack, ensure_ascii=False), encoding='utf-8')
        self.assertEqual(self.source(first)[0], 409)
        self.assertEqual(self.query()['reason'], 'source_filtered')

    def test_reference_expiry_on_actual_HTTP(self):
        first = self.query()
        self.tick = 600
        self.assertEqual(self.source(first)[0], 410)
        self.assertEqual(self.query()['status'], 'dated_excerpt')

    def test_concurrent_queries_serialized_and_scoped(self):
        with ThreadPoolExecutor(max_workers=4) as executor:
            responses = list(executor.map(lambda _: self.request('query', {'message': '原则'}), range(8)))
        self.assertTrue(all(status == 200 and body['data']['status'] == 'dated_excerpt'
                            for status, body in responses))
        self.assertEqual(len({body['data']['request_id'] for _, body in responses}), 8)

    def test_queries_and_sources_do_not_connect_business_database(self):
        before = rows(self.live.database)
        with patch('sqlite3.connect', side_effect=AssertionError('reference read business database')):
            first = self.query()
            self.assertEqual(self.source(first)[0], 200)
        self.assertEqual(rows(self.live.database), before)

    def test_corrupt_source_returns_no_quote(self):
        (self.root/SNAPSHOT).write_bytes(b'corrupt')
        result = self.query('原则')
        self.assertEqual(result['reason'], 'CORPUS_INVALID')
        self.assertEqual(result['hits'], [])

    def test_aborted_peer_does_not_trigger_storage_error_reply(self):
        handler = ReferenceHandler.__new__(ReferenceHandler)
        with patch.object(server.Handler, 'send_bytes', side_effect=ConnectionAbortedError('WinError 10053')):
            handler.send_bytes(200, b'{}', 'application/json')


if __name__ == '__main__':
    unittest.main()
