"""Same-origin adapter for host-created editable synthetic warning sessions."""
import json
import re
from urllib.parse import parse_qs, urlsplit

import conflict_dialog
from conflict_server import ConflictHandler, strict_object
from live_rescue_server import Receipts
from server import STATIC
from storage import ApiError


class LiveConflictHandler(ConflictHandler):
    def page_content(self):
        content = (STATIC / 'conflict.html').read_text(encoding='utf-8')
        return content.replace('</head>', '<link rel="stylesheet" href="/live-conflict.css">'
                               '<script src="/live-conflict.js" defer></script></head>')

    def route(self, write):
        parsed = urlsplit(self.path)
        path = parsed.path
        if path.startswith('/api/live-conflict/'):
            session = self.server.live_session
            session._path()
            query = parse_qs(parsed.query, keep_blank_values=True)
            if write and path == '/api/live-conflict/messages':
                if parsed.query:
                    raise ApiError(422, 'INVALID_QUERY', '提问不接受额外查询参数。')
                if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                    raise ApiError(415, 'JSON_REQUIRED', '请使用JSON提交问题。')
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 8192:
                        raise ValueError('size')
                    payload = json.loads(self.rfile.read(size), object_pairs_hook=strict_object,
                                         parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite')))
                except (ValueError, UnicodeDecodeError):
                    raise ApiError(422, 'INVALID_BODY', '问题格式无效。')
                if (type(payload) is not dict or set(payload) != {'observation_id', 'message'}
                        or type(payload['observation_id']) is not str or not re.fullmatch(r'O\d{6,}', payload['observation_id'])
                        or type(payload['message']) is not str or not 1 <= len(payload['message'].strip()) <= 1000):
                    raise ApiError(422, 'INVALID_BODY', '请选择观测并输入一至一千字的问题。')
                scope = session.bind_scope(payload['observation_id'], self.request_id)
                value = conflict_dialog.run(scope, payload['message'], tool_provider=session)
                value |= {'session_id': session.session_id, 'environment': 'editable_synthetic_session',
                          'time_basis': scope.time_basis}
                refs = {ref['record_id'] for tool in value['tool_results'] for ref in tool['citations']}
                self.server.live_receipts.put(scope, refs if value['status'] == 'advisory' else set())
                self.reply(200, {'request_id': self.request_id, 'data': value})
                return
            if not write and path == '/api/live-conflict/source':
                if (set(query) != {'request_id', 'observation_id', 'record_id'} or any(len(v) != 1 for v in query.values())
                        or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', query['request_id'][0])
                        or not re.fullmatch(r'O\d{6,}', query['observation_id'][0])
                        or not re.fullmatch(r'(?:observation:O\d{6,}|[a-z_]+:[1-9]\d*)', query['record_id'][0])):
                    raise ApiError(422, 'INVALID_QUERY', '来源查询参数无效。')
                scope = self.server.live_receipts.get(query['request_id'][0], query['observation_id'][0], query['record_id'][0])
                value = session.source_record(scope, query['record_id'][0])
                self.reply(200, {'request_id': self.request_id, 'data': value})
                return
            raise ApiError(404, 'NOT_FOUND', '练习问答接口不存在。')
        if not write and not parsed.query:
            if path == '/':
                self.send_bytes(200, self.page_content().encode('utf-8'), 'text/html; charset=utf-8')
                return
            if path in ('/live-conflict.js', '/live-conflict.css'):
                mime = 'text/javascript' if path.endswith('.js') else 'text/css'
                self.send_bytes(200, (STATIC / path[1:]).read_bytes(), mime + '; charset=utf-8')
                return
        super().route(write)
