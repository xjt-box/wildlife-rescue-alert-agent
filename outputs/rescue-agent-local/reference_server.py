"""Read-only public references scoped to an isolated learning service and browser page."""
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import server
from intake_server import IntakeHandler
from public_reference import PublicReferenceSearch, ReferenceError
from storage import ApiError


class ReferenceRegistry:
    def __init__(self, session, project_root=None, *, monotonic=time.monotonic, engine_factory=None):
        self.session = session
        self.root = project_root or Path(__file__).resolve().parents[2]
        self.clock = monotonic
        self.factory = engine_factory or (lambda: PublicReferenceSearch(self.root, monotonic=self.clock))
        self.items = {}
        self.lock = threading.RLock()

    def _active(self):
        self.session._path()
        for cap, entry in list(self.items.items()):
            if self.clock() >= entry['expires']:
                del self.items[cap]

    def open(self):
        with self.lock:
            self._active()
            if len(self.items) >= 16:
                raise ApiError(429, 'REFERENCE_PAGE_LIMIT', '查询页面连接已满，请关闭旧页面或稍后重试。')
            cap = secrets.token_urlsafe(32)
            self.items[cap] = {'engine': self.factory(), 'expires': self.clock()+1800}
            return {'capability': cap, 'page_ttl_seconds': 1800}

    def act(self, capability, action, payload):
        with self.lock:
            self._active()
            if type(capability) is not str or capability not in self.items:
                raise ApiError(410, 'REFERENCE_PAGE_EXPIRED', '查询页面连接已失效，请重新连接。')
            entry = self.items[capability]
            if action == 'release':
                del self.items[capability]
                return {'released': True}
            engine = entry['engine']
            if action == 'query':
                message = payload['message']
                if type(message) is not str or not 1 <= len(message) <= 300 or not message.strip():
                    raise ApiError(422, 'INVALID_MESSAGE', '请输入一至三百字的问题。')
                result = engine.search(message)
                result['reference_ttl_seconds'] = 600
                return result
            try:
                result = engine.resolve(payload['request_id'], payload['citation_id'])
                return result
            except ReferenceError as exc:
                status = 409 if exc.code == 'REFERENCE_STALE' else 410
                raise ApiError(status, exc.code, '本次引用已失效，请重新查询。') from None


class ReferenceHandler(IntakeHandler):
    def send_bytes(self, status, data, mime):
        try:
            super().send_bytes(status, data, mime)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def page_content(self):
        link = ('<a class="nav-item" href="/references" target="_blank" rel="noopener noreferrer" title="依据查询">'
                '<span class="nav-icon" aria-hidden="true">文</span><span class="nav-text">依据查询</span></a>')
        return super().page_content().replace('</nav>', '</nav><nav aria-label="公开资料">'+link+'</nav>', 1)

    def route(self, write):
        parsed = urlsplit(self.path)
        path = parsed.path
        if path.startswith('/api/references/'):
            if parsed.query:
                raise ApiError(422, 'INVALID_QUERY', '不接受额外查询参数。')
            fields = {'open': set(), 'query': {'message'}, 'source': {'request_id', 'citation_id'},
                      'release': set()}
            action = path.removeprefix('/api/references/')
            if not write or action not in fields:
                raise ApiError(404, 'NOT_FOUND', '依据接口不存在。')
            payload = self.body()
            if type(payload) is not dict or set(payload) != fields[action]:
                raise ApiError(422, 'INVALID_BODY', '依据查询参数无效。')
            registry = self.server.reference_registry
            if action == 'open':
                data = registry.open()
            else:
                if action == 'source' and any(type(v) is not str or not 1 <= len(v) <= 160
                                              for v in payload.values()):
                    raise ApiError(422, 'INVALID_BODY', '引用标识无效。')
                data = registry.act(self.headers.get('X-Reference-Capability', ''), action, payload)
            self.reply(200, {'request_id': self.request_id, 'data': data})
            return
        files = {'/references': ('references.html', 'text/html'),
                 '/references.js': ('references.js', 'text/javascript'),
                 '/references.css': ('references.css', 'text/css')}
        if path in files:
            if write or parsed.query:
                raise ApiError(422, 'INVALID_QUERY', '页面地址无效。')
            self.server.live_session._path()
            name, mime = files[path]
            self.send_bytes(200, (server.STATIC/name).read_bytes(), mime+'; charset=utf-8')
            return
        super().route(write)
