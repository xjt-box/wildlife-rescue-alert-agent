"""Host-created editable synthetic sessions; same-event read-only dialog provider."""
import json
import re
import sqlite3
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import rescue_dialog
import rescue_tools as sealed
from assistant import fingerprint
from storage import ApiError, now

VERSION = 'live-rescue-tools-v1'
_HOST = object()


def fail(code, message='本次练习资料校验未完成，请重新读取或人工查阅。', status=403):
    raise ApiError(status, code, message)


@contextmanager
def readonly(db):
    # URI read-only prevents accidental creation of a missing database.
    con = sqlite3.connect(Path(db).resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        con.execute('PRAGMA query_only=ON')
        con.execute('BEGIN')
        yield con
    finally:
        con.close()


@dataclass(frozen=True)
class Scope:
    database: Path
    object_id: str
    request_id: str
    basis: str
    session_id: str
    _owner: object = field(repr=False, compare=False)


class LiveRescueSession:
    Scope = Scope
    fingerprint = staticmethod(fingerprint)
    fail = staticmethod(fail)
    readonly = staticmethod(readonly)

    def __init__(self, folder, host_key=None):
        if host_key is not _HOST:
            fail('LIVE_SESSION_REQUIRED')
        self.folder = Path(folder).resolve()
        self.database = self.folder / 'rescue.sqlite3'
        self.session_id = self.folder.name
        self._owner = object()
        self._closed = False
        stat = self.database.stat()
        self._file_id = (stat.st_dev, stat.st_ino)

    @classmethod
    def create(cls, root):
        """Only this host path can register a newly initialized editable database."""
        import server
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix='live-rescue-', dir=root))
        server.initialize(folder / 'rescue.sqlite3')
        return cls(folder, _HOST)

    def close(self):
        self._closed = True

    def _path(self):
        if self._closed:
            fail('LIVE_SESSION_CLOSED')
        try:
            if self.database.resolve() != self.folder / 'rescue.sqlite3':
                raise ValueError('path')
            stat = self.database.stat()
            if (stat.st_dev, stat.st_ino) != self._file_id:
                raise ValueError('identity')
        except (OSError, ValueError):
            fail('LIVE_SESSION_INVALID')

    def snapshot(self, object_id):
        self._path()
        if type(object_id) is not str or not re.fullmatch(r'E\d{6,}', object_id):
            fail('SCOPE_REQUIRED')
        try:
            with readonly(self.database) as con:
                tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if tables != sealed.TABLES - {'synthetic_manifest'}:
                    fail('LIVE_SESSION_INVALID')
                event = con.execute('SELECT * FROM events WHERE public_id=?', (object_id,)).fetchone()
                if event is None:
                    fail('SCOPE_MISMATCH')
                # Hash all source columns in this object, including non-projected edits.
                rows = {}
                for table in ('events', 'reports', 'audit_entries', 'fact_reviews', 'tasks', 'handovers', 'closures'):
                    column = 'id' if table == 'events' else 'event_id'
                    rows[table] = [tuple(r) for r in con.execute(
                        'SELECT * FROM "' + table + '" WHERE ' + column + '=? ORDER BY id', (event['id'],))]
                for table, parent, column in [('task_actions', 'tasks', 'task_id'),
                                               ('handover_actions', 'handovers', 'handover_id'),
                                               ('closure_actions', 'closures', 'closure_id')]:
                    rows[table] = [tuple(r) for r in con.execute(
                        'SELECT a.* FROM "' + table + '" a JOIN "' + parent + '" p ON p.id=a.' + column +
                        ' WHERE p.event_id=? ORDER BY a.id', (event['id'],))]
                # Projection uses vetted scalar fields and controlled institution aliases.
                data, refs = sealed.project(con, event, sealed.ALIASES)
                basis = fingerprint({'version': VERSION, 'session_id': self.session_id,
                                     'object_id': object_id, 'rows': rows, 'projection_version': sealed.PROJECTION_VERSION})
            self._path()
            return data, refs, basis
        except ApiError:
            raise
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, IndexError):
            fail('LIVE_SESSION_INVALID')

    def bind_scope(self, object_id, request_id):
        if type(request_id) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', request_id):
            fail('REQUEST_ID_INVALID')
        _, _, basis = self.snapshot(object_id)
        return Scope(self.database, object_id, request_id, basis, self.session_id, self._owner)

    def validate_current(self, scope):
        if (type(scope) is not Scope or scope._owner is not self._owner
                or scope.database != self.database or scope.session_id != self.session_id):
            fail('SCOPE_MISMATCH')
        data, refs, basis = self.snapshot(scope.object_id)
        if basis != scope.basis:
            fail('CONTEXT_STALE', status=409)
        return data, refs

    def invoke_tool(self, scope, name, arguments, tool_result_id):
        if (type(name) is not str or name not in sealed.TOOLS or type(arguments) is not dict or arguments
                or type(tool_result_id) is not str or not re.fullmatch(r'T[1-9]\d*', tool_result_id)):
            fail('TOOL_REJECTED')
        data, refs = self.validate_current(scope)
        fields = ['event_version', sealed.TOOLS[name]] + (['closures', 'coordination_summary'] if name == 'get_handover_destination' else [])
        selected = [r | {'field_paths': [p for p in r['field_paths'] if p in fields]} for r in refs
                    if any(p in fields for p in r['field_paths'])]
        citations = [r | {'request_id': scope.request_id, 'domain': 'rescue', 'object_id': scope.object_id,
                         'tool_result_id': tool_result_id, 'citation_id': 'R' + str(i)}
                     for i, r in enumerate(selected, 1)]
        value = {'request_id': scope.request_id, 'tool_result_id': tool_result_id, 'domain': 'rescue',
                 'object_id': scope.object_id, 'session_id': self.session_id, 'environment': 'editable_synthetic_session',
                 'basis': scope.basis, 'generated_at': now(), 'tool_version': VERSION,
                 'projection_version': sealed.PROJECTION_VERSION,
                 'data': {k: data[k] for k in fields}, 'citations': citations,
                 'source_versions': [{'kind': r['record_kind'], 'id': r['record_id'], 'version': r['record_version']}
                                     for r in selected],
                 'untrusted_data': True, 'external_allowed': False, 'model_connected': False}
        self.validate_current(scope)
        return value

    def answer(self, object_id, message, request_id=None, *, transport=rescue_dialog.mock_transport):
        scope = self.bind_scope(object_id, 'LIVE_' + uuid.uuid4().hex if request_id is None else request_id)
        value = rescue_dialog.run(scope, message, transport, tool_provider=self)
        return value | {'session_id': self.session_id, 'environment': 'editable_synthetic_session'}

    def source_record(self, scope, record_id):
        from rescue_dialog_server import source_record
        return source_record(scope, record_id, tool_provider=self) | {
            'session_id': self.session_id, 'request_id': scope.request_id, 'domain': 'rescue',
            'environment': 'editable_synthetic_session', 'external_allowed': False}
