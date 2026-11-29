"""Host-scoped intake endpoints and guarded use of the original event save."""
import json
import re
import threading
from datetime import datetime, timezone
from urllib.parse import urlsplit

import server
from intake_draft import DraftSession, strict_json
from live_rescue import readonly
from live_rescue_server import LiveRescueHandler
from storage import ApiError, FACT_FIELDS

LABELS = {'地点': 'location_label', '时间': 'observed_at', '动物': 'animal_description',
          '数量': 'quantity', '人员安全': 'personnel_risk'}
RISK = {'未知': 'unknown', '暂无人员受伤报告': 'no_injury_reported', '存在人员危险': 'possible_danger'}


def offline_candidates(messages):
    candidates = {}
    for index, message in enumerate(messages, 1):
        offset = 0
        for line in message.splitlines(keepends=True):
            match = re.fullmatch(r'(地点|时间|动物|数量|人员安全)[：:]([^\r\n]+)[\r\n]*', line)
            if match:
                field = LABELS[match[1]]
                text = match[2].strip()
                start = offset + match.start(2)
                quote = match[2]
                ref = {'turn_id': f'T{index}', 'quote': quote, 'start': start, 'end': start + len(quote)}
                value, state = text, 'reported'
                if text in {'未知', '暂不清楚'}:
                    value, state = None, 'ambiguous'
                elif field == 'quantity':
                    value = int(text) if re.fullmatch(r'[0-9]{1,3}', text) and 1 <= int(text) <= 999 else None
                    state = 'reported' if value is not None else 'ambiguous'
                elif field == 'personnel_risk':
                    value = RISK.get(text, 'unknown')
                    state = 'reported' if text in RISK and text != '未知' else 'ambiguous'
                elif field == 'observed_at':
                    try:
                        server.validate({'description': '字段式时间', field: text})
                    except ApiError:
                        value, state = None, 'ambiguous'
                previous = candidates.get(field)
                if previous:
                    refs = previous['evidence'] + [ref]
                    if previous['value'] != value or previous['state'] == 'conflict':
                        value, state = None, 'conflict'
                else:
                    refs = [ref]
                candidates[field] = {'state': state, 'value': value, 'evidence': refs}
            offset += len(line)
    return json.dumps({'candidates': candidates}, ensure_ascii=False)


class IntakeRegistry:
    def __init__(self, live_session):
        self.session = live_session
        self.items = {}
        self.lock = threading.RLock()

    def export_copy(self, ident, capability):
        with self.lock:
            entry = self.get(ident, capability)
            view = self.view(ident, capability)
            if entry['frozen'] is not None or view['state'] not in {'collecting', 'prepared'}:
                raise ApiError(409, 'COPY_UNAVAILABLE', '草稿已冻结、登记或失效，请先核对原保存结果。')
            if not view['messages']:
                raise ApiError(422, 'COPY_EMPTY', '请先追加接报原话。')
            return {'format': 'rescue-intake-copy-v1',
                    'saved_at': datetime.now(timezone.utc).isoformat(),
                    'messages': view['messages'],
                    'corrections': {key: {'value': None if key in view['explicit_unknown'] else value['value'],
                                          'unknown': key in view['explicit_unknown']}
                                    for key, value in view['candidates'].items() if value['state'] == 'manual'}}

    def import_copy(self, payload):
        if (type(payload) is not dict or set(payload) not in ({'document', 'confirmed_new'}, {'raw_document', 'confirmed_new'})
                or payload['confirmed_new'] is not True):
            raise ApiError(422, 'COPY_CONFIRM_REQUIRED', '请确认不存在结果待核对的原登记，并按新草稿恢复。')
        document = strict_json(payload['raw_document']) if 'raw_document' in payload else payload['document']
        if (type(document) is not dict or set(document) != {'format', 'saved_at', 'messages', 'corrections'}
                or document['format'] != 'rescue-intake-copy-v1'
                or type(document['saved_at']) is not str or len(document['saved_at']) > 40
                or type(document['messages']) is not list or not 1 <= len(document['messages']) <= 8
                or type(document['corrections']) is not dict
                or set(document['corrections']) - set(FACT_FIELDS)):
            raise ApiError(422, 'INVALID_COPY', '副本格式或版本无效。')
        try:
            stamp = datetime.fromisoformat(document['saved_at'])
            if stamp.tzinfo is None:
                raise ValueError()
        except ValueError:
            raise ApiError(422, 'INVALID_COPY', '副本时间格式无效。')
        # Validate on an unregistered temporary draft: malformed files never replace current state.
        draft = DraftSession()
        cap, ident = draft.capability, draft.draft_id
        revision = 0
        for text in document['messages']:
            revision = draft.append(cap, ident, revision, 'copy-' + str(revision), text)['revision']
        for field, value in document['corrections'].items():
            if type(value) is not dict or set(value) != {'value', 'unknown'}:
                raise ApiError(422, 'INVALID_COPY', '副本人工确认字段无效。')
            revision = draft.correct(cap, ident, revision, 'copy-' + field, field,
                                     value['value'], unknown=value['unknown'])['revision']
        draft.mark_copy_source(document['saved_at'])
        with self.lock:
            self.session._path()
            if len(self.items) >= 64:
                raise ApiError(429, 'DRAFT_LIMIT', '本会话草稿数量已达上限。')
            self.items[ident] = {'draft': draft, 'frozen': None}
            return {'capability': cap, 'snapshot': draft.snapshot(cap, ident)}

    def create(self):
        with self.lock:
            self.session._path()
            if len(self.items) >= 64:
                raise ApiError(429, 'DRAFT_LIMIT', '本会话草稿数量已达上限，请另启练习会话。')
            draft = DraftSession()
            self.items[draft.draft_id] = {'draft': draft, 'frozen': None}
            return {'capability': draft.capability, 'snapshot': draft.snapshot(draft.capability, draft.draft_id)}

    def get(self, ident, capability):
        self.session._path()
        entry = self.items.get(ident)
        if entry is None:
            raise ApiError(410, 'DRAFT_LOST', '草稿已释放；原待核对提交请使用原内容核对。')
        entry['draft'].snapshot(capability, ident)
        return entry

    def registered(self, key):
        with readonly(self.session.database) as con:
            row = con.execute('SELECT * FROM events WHERE submission_key=?', (key,)).fetchone()
            return dict(row) if row else None

    def view(self, ident, capability):
        with self.lock:
            entry = self.get(ident, capability)
            view = entry['draft'].snapshot(capability, ident)
            key = entry['draft']._key
            saved = self.registered(key)
            if saved:
                view['state'], view['registered_event'] = 'registered', saved['public_id']
            elif entry['frozen'] is not None:
                view['state'] = 'pending'
            transcript = '\n'.join(view['messages'])
            view['existing_event_notice'] = bool(re.search(r'E\d{6,}', transcript))
            if re.search(r'受伤|追人|危险', transcript):
                view['safety_notice'] = '请先核对人员安全；存在紧迫危险时联系当地应急或专业人员。'
            return view

    def action(self, ident, capability, payload):
        if type(payload) is not dict or not {'action', 'expected_revision', 'request_id'} <= set(payload):
            raise ApiError(422, 'INVALID_ACTION', '草稿动作格式无效。')
        action = payload['action']
        fields = {'append': {'text'}, 'extract': set(), 'correct': {'field', 'value', 'unknown'},
                  'prepare': {'reviewed', 'reported_by'}, 'discard': set()}
        if type(action) is not str or action not in fields or set(payload) != fields[action] | {'action', 'expected_revision', 'request_id'}:
            raise ApiError(422, 'INVALID_ACTION', '草稿动作包含不支持字段。')
        with self.lock:
            entry = self.get(ident, capability)
            if entry['frozen'] is not None or self.view(ident, capability)['state'] == 'registered':
                raise ApiError(409, 'DRAFT_FROZEN', '登记请求已冻结，请核对原保存结果。')
            draft = entry['draft']
            args = (capability, ident, payload['expected_revision'], payload['request_id'])
            if action == 'append':
                draft.append(*args, payload['text'])
            elif action == 'extract':
                draft.extract(*args, lambda context: offline_candidates(context['messages']))
            elif action == 'correct':
                if type(payload['field']) is not str or payload['field'] not in FACT_FIELDS:
                    raise ApiError(422, 'INVALID_FIELD', '字段无效。')
                draft.correct(*args, payload['field'], payload['value'], unknown=payload['unknown'])
            elif action == 'prepare':
                draft.prepare(*args, reviewed=payload['reviewed'], reported_by=payload['reported_by'])
            else:
                draft.discard(*args)
            return self.view(ident, capability)

    def save(self, ident, capability, payload, key, request_id):
        with self.lock:
            self.session._path()
            # Restarts may replay an already committed request, never create from a lost draft.
            if ident not in self.items:
                old = self.registered(key)
                if old:
                    digest = server.hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                        separators=(',', ':')).encode()).hexdigest()
                    if old['payload_hash'] == digest:
                        return server.public_record(old), True
                raise ApiError(410, 'DRAFT_LOST', '草稿已释放，未写入新事件。请保留原提交核对。')
            entry = self.get(ident, capability)
            draft = entry['draft']
            prepared = draft.snapshot(capability, ident)['prepared']
            if (prepared is None or key != prepared['submission_key']
                    or json.dumps(payload, sort_keys=True, ensure_ascii=True) != json.dumps(prepared['payload'], sort_keys=True, ensure_ascii=True)):
                raise ApiError(409, 'DRAFT_PAYLOAD_MISMATCH', '请重新人工核对并采用当前草稿。')
            server.validate(payload)
            if entry['frozen'] is None and self.registered(key) is None:
                draft._active()
            entry['frozen'] = prepared
            snapshot = draft.snapshot(capability, ident)
            evidence = {k: snapshot[k] for k in ('draft_id', 'revision', 'messages', 'candidates',
                        'explicit_unknown', 'prepared', 'content_verified', 'history', 'copy_source')}
            return server.save_event(self.session.database, payload, key, request_id, intake_evidence=evidence)


class IntakeHandler(LiveRescueHandler):
    def page_content(self):
        text = (server.STATIC / 'index.html').read_text(encoding='utf-8')
        return text.replace('</head>', '<link rel="stylesheet" href="/live-rescue.css">'
            '<script src="/live-rescue.js" defer></script><link rel="stylesheet" href="/intake.css">'
            '<script src="/intake.js" defer></script></head>')

    def body(self):
        if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
            raise ApiError(415, 'JSON_REQUIRED', '请提交JSON。')
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= server.MAX_BODY:
                raise ValueError()
            return strict_json(self.rfile.read(size).decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(422, 'INVALID_BODY', '内容格式无效。')

    def route(self, write):
        parsed = urlsplit(self.path)
        registry = self.server.intake_registry
        ident = self.headers.get('X-Intake-Draft', '')
        capability = self.headers.get('X-Intake-Capability', '')
        if parsed.path.startswith('/api/intake/'):
            if parsed.query:
                raise ApiError(422, 'INVALID_QUERY', '不接受查询参数。')
            if write and parsed.path == '/api/intake/create':
                if self.body() != {}:
                    raise ApiError(422, 'INVALID_BODY', '新建参数无效。')
                data = registry.create()
            elif write and parsed.path == '/api/intake/action':
                data = registry.action(ident, capability, self.body())
            elif write and parsed.path == '/api/intake/export':
                if self.body() != {}:
                    raise ApiError(422, 'INVALID_BODY', '副本导出参数无效。')
                data = registry.export_copy(ident, capability)
            elif write and parsed.path == '/api/intake/import':
                if ident in registry.items:
                    with registry.lock:
                        entry = registry.get(ident, capability)
                        if entry['frozen'] is not None:
                            raise ApiError(409, 'COPY_UNAVAILABLE', '原登记结果待核对，不能转为新草稿。')
                data = registry.import_copy(self.body())
            elif not write and parsed.path == '/api/intake/current':
                data = registry.view(ident, capability)
            else:
                raise ApiError(404, 'NOT_FOUND', '草稿接口不存在。')
            self.reply(200, {'request_id': self.request_id, 'data': data})
            return
        if write and parsed.path == '/api/v1/events':
            key = self.headers.get('Idempotency-Key', '')
            if ident or key.startswith('intake-'):
                if parsed.query or not ident or not capability:
                    raise ApiError(403, 'DRAFT_SCOPE', '缺少草稿关联信息。')
                row, replayed = registry.save(ident, capability, self.body(), key, self.request_id)
                self.reply(200 if replayed else 201, {'request_id': self.request_id, 'data': row, 'replayed': replayed})
                return
        if not write and not parsed.query and parsed.path in {'/intake.js', '/intake.css'}:
            mime = 'text/javascript' if parsed.path.endswith('.js') else 'text/css'
            self.send_bytes(200, (server.STATIC / parsed.path[1:]).read_bytes(), mime + '; charset=utf-8')
            return
        if not write and not parsed.query and parsed.path == '/':
            text = self.page_content()
            self.send_bytes(200, text.encode('utf-8'), 'text/html; charset=utf-8')
            return
        super().route(write)
