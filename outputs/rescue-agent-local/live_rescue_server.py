"""Same-origin adapter, available only on a host-created synthetic workflow service."""
import re
import threading
import time
from collections import OrderedDict
from urllib.parse import parse_qs, urlsplit

import rescue_dialog
import rescue_tools
from server import Handler, STATIC
from storage import ApiError


class Receipts:
    """Bounded transient scopes; never persisted as business records or accepted from clients."""
    def __init__(self, limit=64, ttl=600):
        self.limit, self.ttl = limit, ttl
        self.items = OrderedDict()
        self.lock = threading.Lock()

    def put(self, scope, record_ids):
        with self.lock:
            self.items[scope.request_id] = (time.monotonic(), scope, frozenset(record_ids))
            while len(self.items) > self.limit:
                self.items.popitem(last=False)

    def get(self, request_id, event_id, record_id):
        with self.lock:
            entry = self.items.get(request_id)
            if entry is None:
                raise ApiError(404, 'RECEIPT_EXPIRED', '本次回答依据已释放，请重新提问。')
            stamp, scope, records = entry
            if time.monotonic() - stamp >= self.ttl:
                del self.items[request_id]
                raise ApiError(410, 'RECEIPT_EXPIRED', '本次回答依据已过期，请重新提问。')
            if scope.object_id != event_id or record_id not in records:
                raise ApiError(403, 'SOURCE_SCOPE_MISMATCH', '来源不属于本次回答与事件。')
            return scope


class LiveRescueHandler(Handler):
    def route(self, write):
        parsed = urlsplit(self.path)
        path = parsed.path
        session = self.server.live_session
        if path.startswith('/api/live-rescue/'):
            session._path()
            query = parse_qs(parsed.query, keep_blank_values=True)
            if write and path == '/api/live-rescue/messages':
                if parsed.query:
                    raise ApiError(422, 'INVALID_QUERY', '提问不接受额外查询参数。')
                if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                    raise ApiError(415, 'JSON_REQUIRED', '请使用JSON提交问题。')
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 8192:
                        raise ValueError()
                    payload = rescue_tools.strict_json(self.rfile.read(size))
                except (ValueError, UnicodeDecodeError):
                    raise ApiError(422, 'INVALID_BODY', '问题格式无效。')
                if (type(payload) is not dict or set(payload) != {'event_id', 'message'}
                        or type(payload['event_id']) is not str or not re.fullmatch(r'E\d{6,}', payload['event_id'])
                        or type(payload['message']) is not str or not 1 <= len(payload['message'].strip()) <= 1000):
                    raise ApiError(422, 'INVALID_BODY', '请选择事件并输入一至一千字的问题。')
                scope = session.bind_scope(payload['event_id'], self.request_id)
                value = rescue_dialog.run(scope, payload['message'], tool_provider=session)
                value |= {'session_id': session.session_id, 'environment': 'editable_synthetic_session'}
                refs = {ref['record_id'] for tool in value['tool_results'] for ref in tool['citations']}
                self.server.live_receipts.put(scope, refs)
                self.reply(200, {'request_id': self.request_id, 'data': value})
                return
            if not write and path == '/api/live-rescue/source':
                if (set(query) != {'request_id', 'event_id', 'record_id'}
                        or any(len(v) != 1 for v in query.values())
                        or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', query['request_id'][0])
                        or not re.fullmatch(r'E\d{6,}', query['event_id'][0])
                        or not re.fullmatch(r'[a-z_]+:[1-9]\d*', query['record_id'][0])):
                    raise ApiError(422, 'INVALID_QUERY', '来源查询参数无效。')
                scope = self.server.live_receipts.get(query['request_id'][0], query['event_id'][0], query['record_id'][0])
                self.reply(200, {'request_id': self.request_id, 'data': session.source_record(scope, query['record_id'][0])})
                return
            raise ApiError(404, 'NOT_FOUND', '练习问答接口不存在。')
        if not write and not parsed.query:
            if path == '/':
                content = (STATIC / 'index.html').read_text(encoding='utf-8')
                content = content.replace('</head>', '<link rel="stylesheet" href="/live-rescue.css">'
                    '<script src="/live-rescue.js" defer></script></head>')
                self.send_bytes(200, content.encode('utf-8'), 'text/html; charset=utf-8')
                return
            if path in ('/live-rescue.js', '/live-rescue.css'):
                mime = 'text/javascript' if path.endswith('.js') else 'text/css'
                self.send_bytes(200, (STATIC / path[1:]).read_bytes(), mime + '; charset=utf-8')
                return
        super().route(write)
