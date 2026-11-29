"""Local single-role event storage, fact review and synthetic resource queries."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / 'static'
from storage import ApiError, CN, FACT_FIELDS, connect, current_facts, now, ensure_event_open
from operations import initialize_tasks, query_resources, create_task, apply_action, list_tasks, event_row
from handovers import initialize_handovers, institutions, create_handover, apply_handover_action, list_handovers, summary as handover_summary
from closures import initialize_closures, submit_closure, apply_closure_action, coordination, check as closure_check
from assistant import briefing
MAX_BODY = 32768
FIELDS = {'description', 'location_label', 'observed_at', 'reported_by', 'animal_description', 'quantity', 'personnel_risk'}


def initialize(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        with connect(path) as con:
            upgraded = con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='fact_reviews'").fetchone()
            tasks_exist = con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='tasks'").fetchone()
            handovers_exist = con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='handovers'").fetchone()
            closures_exist = con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='closures'").fetchone()
            adoptions_exist = con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='intake_adoptions'").fetchone()
            if not upgraded or not tasks_exist or not handovers_exist or not closures_exist or not adoptions_exist:
                step = 'step09' if not upgraded else 'step10' if not tasks_exist else 'step11' if not handovers_exist else 'step12' if not closures_exist else 'step118'
                backup = path.with_name(path.stem + '.before-' + step + '-' + uuid.uuid4().hex[:8] + '.sqlite3')
                with connect(backup) as dest:
                    con.backup(dest)
    with connect(path) as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          public_id TEXT UNIQUE,
          description TEXT NOT NULL,
          location_label TEXT,
          observed_at TEXT,
          reported_by TEXT,
          animal_description TEXT,
          quantity INTEGER CHECK(quantity IS NULL OR quantity BETWEEN 1 AND 999),
          personnel_risk TEXT NOT NULL,
          status TEXT NOT NULL CHECK(status = 'pending_verification'),
          created_at TEXT NOT NULL,
          submission_key TEXT NOT NULL UNIQUE,
          payload_hash TEXT NOT NULL,
          record_version INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS intake_adoptions (
          event_id INTEGER PRIMARY KEY REFERENCES events(id),
          draft_id TEXT NOT NULL UNIQUE,
          revision INTEGER NOT NULL,
          evidence_json TEXT NOT NULL,
          actor TEXT NOT NULL,
          created_at TEXT NOT NULL,
          request_id TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS reports (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          event_id INTEGER NOT NULL REFERENCES events(id),
          raw_text TEXT NOT NULL,
          source_type TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit_entries (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          event_id INTEGER NOT NULL REFERENCES events(id),
          actor TEXT NOT NULL,
          action TEXT NOT NULL,
          created_at TEXT NOT NULL,
          request_id TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS fact_reviews (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          event_id INTEGER NOT NULL REFERENCES events(id),
          record_version INTEGER NOT NULL,
          before_json TEXT NOT NULL,
          facts_json TEXT NOT NULL,
          verified_json TEXT NOT NULL,
          source TEXT NOT NULL,
          reason TEXT NOT NULL,
          actor TEXT NOT NULL,
          created_at TEXT NOT NULL,
          request_id TEXT NOT NULL,
          submission_key TEXT NOT NULL UNIQUE,
          payload_hash TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS demo_resources (
          resource_id TEXT PRIMARY KEY,
          name TEXT NOT NULL,
          kind TEXT NOT NULL,
          category TEXT NOT NULL,
          availability TEXT NOT NULL,
          source TEXT NOT NULL,
          observed_at TEXT NOT NULL
        );
        ''')
        initialize_tasks(con)
        initialize_handovers(con)
        initialize_closures(con)
        stamp = now()
        for rid, name, kind, category, availability, observed in [
            ('DEMO-T01', '演示鸟类救护队甲', 'team', 'birds', 'available', stamp),
            ('DEMO-T02', '演示鸟类救护队乙', 'team', 'birds', 'busy', stamp),
            ('DEMO-T03', '演示哺乳类救护队', 'team', 'mammals', 'available', stamp),
            ('DEMO-T04', '演示鸟类旧资料队', 'team', 'birds', 'available', '2020-01-01T00:00:00+08:00'),
            ('DEMO-T05', '演示鸟类救护队丙', 'team', 'birds', 'available', stamp),
            ('DEMO-T06', '演示鸟类救护队丁', 'team', 'birds', 'available', stamp),
            ('DEMO-I01', '演示鸟类接收站', 'institution', 'birds', 'unknown', stamp),
            ('DEMO-I02', '演示哺乳类接收站', 'institution', 'mammals', 'unknown', stamp),
        ]:
            con.execute('INSERT OR IGNORE INTO demo_resources VALUES(?,?,?,?,?,?,?)',
                        (rid, name, kind, category, availability, '合成资源种子；非真实机构或实时回执', observed))


def validate(payload):
    if not isinstance(payload, dict):
        raise ApiError(422, 'VALIDATION_FAILED', '请提交有效的报告对象。')
    if set(payload) - FIELDS:
        raise ApiError(422, 'VALIDATION_FAILED', '包含本单元不支持的字段。')
    errors, result = {}, {}
    limits = {'description': 2000, 'location_label': 200, 'reported_by': 50, 'animal_description': 200}
    for field, limit in limits.items():
        value = payload.get(field)
        if value is None:
            value = ''
        if not isinstance(value, str):
            errors[field] = '请填写文本。'
            continue
        if len(value) > limit:
            errors[field] = f'最多填写{limit}字。'
        value = value.strip()
        if field == 'description' and not value:
            errors[field] = '请填写事件描述。'
        result[field] = value or None
    quantity = payload.get('quantity')
    if quantity is not None and (type(quantity) is not int or not 1 <= quantity <= 999):
        errors['quantity'] = '数量须为1至999的整数，未知可留空。'
    result['quantity'] = quantity
    risk = payload.get('personnel_risk', 'unknown')
    if risk not in ('unknown', 'no_injury_reported', 'possible_danger'):
        errors['personnel_risk'] = '请选择有效的人员安全情况。'
    result['personnel_risk'] = risk
    observed = payload.get('observed_at')
    if observed:
        try:
            if not isinstance(observed, str) or len(observed) > 40:
                raise ValueError()
            stamp = datetime.fromisoformat(observed)
            if stamp.tzinfo is None or stamp > datetime.now(timezone.utc):
                raise ValueError()
            result['observed_at'] = stamp.astimezone(CN).isoformat(timespec='seconds')
        except (ValueError, TypeError):
            errors['observed_at'] = '请填写不晚于当前的有效观察时间，须包含时区；未知可留空。'
    else:
        result['observed_at'] = None
    if errors:
        raise ApiError(422, 'VALIDATION_FAILED', '请检查标记字段，内容尚未保存。', errors)
    return result


def public_record(row):
    return {k: row[k] for k in (
        'public_id', 'description', 'location_label', 'observed_at', 'reported_by',
        'animal_description', 'quantity', 'personnel_risk', 'status', 'created_at', 'record_version'
    )}


def review_record(row):
    return {**{k: row[k] for k in ('id', 'record_version', 'source', 'reason', 'actor', 'created_at', 'request_id')},
            'before': json.loads(row['before_json']), 'facts': json.loads(row['facts_json']),
            'verified_fields': json.loads(row['verified_json'])}


def save_review(db, public_id, payload, key, request_id):
    if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,100}', key):
        raise ApiError(422, 'INVALID_REQUEST_KEY', '缺少有效的核实提交标识。')
    if not isinstance(payload, dict) or set(payload) != {'expected_version', 'facts', 'verified_fields', 'source', 'reason'}:
        raise ApiError(422, 'VALIDATION_FAILED', '核实字段不完整或包含不支持的字段。')
    facts = payload['facts']
    if not isinstance(facts, dict) or set(facts) != set(FACT_FIELDS):
        raise ApiError(422, 'VALIDATION_FAILED', '请提交完整的五项事实，未知留空。')
    clean = validate({'description': '核实快照', **facts})
    facts = {k: clean[k] for k in FACT_FIELDS}
    verified = payload['verified_fields']
    if not isinstance(verified, list) or not verified or any(not isinstance(k, str) or k not in FACT_FIELDS for k in verified) or len(set(verified)) != len(verified):
        raise ApiError(422, 'VALIDATION_FAILED', '请勾选本次实际核实的字段。')
    if any(facts[k] is None or (k == 'personnel_risk' and facts[k] == 'unknown') for k in verified):
        raise ApiError(422, 'VALIDATION_FAILED', '未知或空值不能标为已核实。')
    for k, limit in [('source', 200), ('reason', 500)]:
        if not isinstance(payload[k], str) or not payload[k].strip() or len(payload[k]) > limit:
            raise ApiError(422, 'VALIDATION_FAILED', f'请填写有效的核实来源及说明（分别最多200、500字）。')
    if type(payload['expected_version']) is not int or payload['expected_version'] < 1:
        raise ApiError(422, 'VALIDATION_FAILED', '事件版本无效。')
    digest = hashlib.sha256(json.dumps({'event': public_id, 'payload': payload}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    with connect(db) as con:
        con.execute('BEGIN IMMEDIATE')
        old = con.execute('SELECT * FROM fact_reviews WHERE submission_key=?', (key,)).fetchone()
        if old:
            if old['payload_hash'] != digest:
                raise ApiError(409, 'IDEMPOTENCY_CONFLICT', '该核实标识已用于不同内容，请使用原内容重试。')
            return review_record(old), True
        row = con.execute('SELECT * FROM events WHERE public_id=?', (public_id,)).fetchone()
        if not row:
            raise ApiError(404, 'NOT_FOUND', '事件不存在。')
        if row['record_version'] != payload['expected_version']:
            raise ApiError(409, 'VERSION_CONFLICT', '事件已被更新。输入已保留，请先重新加载详情，再核对后保存。')
        ensure_event_open(con, row['id'])
        stamp, version = now(), row['record_version'] + 1
        cursor = con.execute('''INSERT INTO fact_reviews(event_id,record_version,before_json,facts_json,verified_json,source,reason,actor,created_at,request_id,submission_key,payload_hash)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''', (row['id'], version, json.dumps(current_facts(con, row), ensure_ascii=False), json.dumps(facts, ensure_ascii=False), json.dumps(verified), payload['source'].strip(), payload['reason'].strip(), 'local-demo-duty', stamp, request_id, key, digest))
        con.execute('UPDATE events SET record_version=? WHERE id=?', (version, row['id']))
        con.execute('INSERT INTO audit_entries(event_id,actor,action,created_at,request_id) VALUES(?,?,?,?,?)', (row['id'], 'local-demo-duty', 'facts_reviewed', stamp, request_id))
        return review_record(con.execute('SELECT * FROM fact_reviews WHERE id=?', (cursor.lastrowid,)).fetchone()), False


def save_event(db, payload, key, request_id, *, intake_evidence=None):
    if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,100}', key):
        raise ApiError(422, 'INVALID_REQUEST_KEY', '缺少有效的提交标识，请重新打开登记页面。')
    values = validate(payload)
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    with connect(db) as con:
        con.execute('BEGIN IMMEDIATE')
        old = con.execute('SELECT * FROM events WHERE submission_key = ?', (key,)).fetchone()
        if old:
            if old['payload_hash'] != digest:
                raise ApiError(409, 'IDEMPOTENCY_CONFLICT', '本次提交标识已用于不同内容，请核对原保存结果。')
            return public_record(old), True
        created = now()
        cursor = con.execute('''INSERT INTO events
          (description, location_label, observed_at, reported_by, animal_description, quantity,
           personnel_risk, status, created_at, submission_key, payload_hash)
          VALUES (?, ?, ?, ?, ?, ?, ?, 'pending_verification', ?, ?, ?)''',
          tuple(values[k] for k in ['description', 'location_label', 'observed_at', 'reported_by', 'animal_description', 'quantity', 'personnel_risk']) + (created, key, digest))
        internal_id = cursor.lastrowid
        public_id = f'E{internal_id:06d}'
        con.execute('UPDATE events SET public_id = ? WHERE id = ?', (public_id, internal_id))
        con.execute('INSERT INTO reports(event_id, raw_text, source_type, created_at) VALUES(?,?,?,?)',
                    (internal_id, payload['description'], 'manual_demo', created))
        con.execute('INSERT INTO audit_entries(event_id, actor, action, created_at, request_id) VALUES(?,?,?,?,?)',
                    (internal_id, 'local-demo-duty', 'manual_event_registered', created, request_id))
        if intake_evidence is not None:
            con.execute('INSERT INTO intake_adoptions(event_id,draft_id,revision,evidence_json,actor,created_at,request_id) VALUES(?,?,?,?,?,?,?)',
                        (internal_id, intake_evidence['draft_id'], intake_evidence['revision'],
                         json.dumps(intake_evidence, ensure_ascii=False), 'local-demo-duty', created, request_id))
        row = con.execute('SELECT * FROM events WHERE id = ?', (internal_id,)).fetchone()
        return public_record(row), False


class Handler(BaseHTTPRequestHandler):
    server_version = 'RescueLocal/0.4'

    def log_message(self, fmt, *args):
        # Request text can contain personal data. Log only method, status and request id.
        pass

    def send_bytes(self, status, data, mime):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(data)

    def reply(self, status, data):
        self.send_bytes(status, json.dumps(data, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')

    def dispatch(self, write=False):
        # Also cover disconnects while emitting an error response.
        try:
            self.dispatch_request(write)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def dispatch_request(self, write=False):
        self.request_id = 'REQ_' + uuid.uuid4().hex[:16]
        try:
            host = self.headers.get('Host', '')
            if host != f'127.0.0.1:{self.server.server_port}':
                raise ApiError(403, 'LOCAL_ONLY', '请使用127.0.0.1本地地址访问。')
            if write:
                origin = self.headers.get('Origin')
                if origin and origin != f'http://127.0.0.1:{self.server.server_port}':
                    raise ApiError(403, 'ORIGIN_REJECTED', '不接受其他来源的写入。')
            self.route(write)
        except ApiError as exc:
            self.reply(exc.status, {'request_id': self.request_id, 'error': {'code': exc.code, 'message': exc.message, 'fields': exc.fields}})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            raise
        except (sqlite3.Error, OSError):
            self.reply(503, {'request_id': self.request_id, 'error': {'code': 'STORAGE_UNAVAILABLE', 'message': '存储暂不可用，请保留内容后重试。'}})

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch(True)

    def route(self, write):
        parsed = urlsplit(self.path)
        path = parsed.path
        if write:
            if self.server.synthetic_readonly:
                raise ApiError(403, 'SYNTHETIC_READ_ONLY', '合成验证环境只读，请在日常环境进行业务操作。')
            review_match = re.fullmatch(r'/api/v1/events/(E\d{6,})/reviews', path)
            task_create = re.fullmatch(r'/api/v1/events/(E\d{6,})/tasks', path)
            task_action = re.fullmatch(r'/api/v1/tasks/(T\d{6,})/actions', path)
            handover_create = re.fullmatch(r'/api/v1/tasks/(T\d{6,})/handovers', path)
            handover_action = re.fullmatch(r'/api/v1/handovers/(H\d{6,})/actions', path)
            closure_submit = re.fullmatch(r'/api/v1/events/(E\d{6,})/closures', path)
            closure_action = re.fullmatch(r'/api/v1/closures/(C\d{6,})/actions', path)
            if path != '/api/v1/events' and not any((review_match,task_create,task_action,handover_create,handover_action,closure_submit,closure_action)):
                raise ApiError(404, 'NOT_IMPLEMENTED', '本单元尚未实现该操作。')
            if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                raise ApiError(415, 'JSON_REQUIRED', '请使用JSON提交报告。')
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= MAX_BODY:
                    raise ValueError()
            except ValueError:
                raise ApiError(413, 'BODY_LIMIT', '提交内容为空或超过大小限制。')
            try:
                payload = json.loads(self.rfile.read(length))
            except (ValueError, UnicodeDecodeError):
                raise ApiError(422, 'INVALID_JSON', '提交内容格式有误。')
            if closure_submit:
                row, replayed = submit_closure(self.server.db_path, closure_submit[1], payload, self.headers.get('Idempotency-Key'), self.request_id)
            elif closure_action:
                row, replayed = apply_closure_action(self.server.db_path, closure_action[1], payload, self.headers.get('Idempotency-Key'), self.request_id)
            elif handover_create:
                row, replayed = create_handover(self.server.db_path, handover_create[1], payload, self.headers.get('Idempotency-Key'), self.request_id)
            elif handover_action:
                row, replayed = apply_handover_action(self.server.db_path, handover_action[1], payload, self.headers.get('Idempotency-Key'), self.request_id)
            elif task_create:
                row, replayed = create_task(self.server.db_path, task_create[1], payload, self.headers.get('Idempotency-Key'), self.request_id)
            elif task_action:
                row, replayed = apply_action(self.server.db_path, task_action[1], payload, self.headers.get('Idempotency-Key'), self.request_id)
            elif review_match:
                row, replayed = save_review(self.server.db_path, review_match[1], payload, self.headers.get('Idempotency-Key'), self.request_id)
            else:
                row, replayed = save_event(self.server.db_path, payload, self.headers.get('Idempotency-Key'), self.request_id)
            self.reply(200 if replayed else 201, {'request_id': self.request_id, 'data': row, 'replayed': replayed})
            return
        if path == '/api/v1/health':
            from model_adapter import configuration_status
            model = configuration_status()
            self.reply(200, {'mode': 'synthetic_readonly' if self.server.synthetic_readonly else 'local_manual_demo',
                             'synthetic_readonly': self.server.synthetic_readonly,
                             'model_connected': False,
                             'remote_transport_available': model['remote_transport_available'],
                             'model_mode': ('remote_chat_completions' if model['remote_transport_available']
                                            else 'mock_chat_completions'),
                             'model_usage_billed': model['remote_transport_available'],
                             'model_pricing_known': False,
                             'dispatch_enabled': False,
                             'internal_demo_tasks_enabled': not self.server.synthetic_readonly,
                             'manual_handover_enabled': not self.server.synthetic_readonly,
                             'manual_closure_enabled': not self.server.synthetic_readonly})
        elif re.fullmatch(r'/api/v1/events/E\d{6,}/assistant-query', path):
            if not self.server.synthetic_readonly:
                raise ApiError(403, 'SYNTHETIC_SCOPE_REQUIRED', '本地模拟问答仅在合成练习环境开放。')
            from model_adapter import QUESTIONS, configured_transport, run_synthetic_adapter
            query = parse_qs(parsed.query, keep_blank_values=True)
            if set(query) != {'question'} or len(query['question']) != 1 or query['question'][0] not in QUESTIONS:
                raise ApiError(422, 'QUESTION_NOT_ALLOWED', '请选择固定的合成练习问题。')
            question = query['question'][0]
            event_id = path.split('/')[4]
            send, model, connected, mode = configured_transport()
            result = run_synthetic_adapter(self.server.db_path, event_id, question, send, self.request_id,
                                           model=model, model_connected=connected, mode=mode)
            self.reply(200, {'request_id': self.request_id, 'event_id': event_id, 'question': question, 'data': result})
        elif re.fullmatch(r'/api/v1/events/E\d{6,}/assistant-briefing', path):
            self.reply(200, {'request_id': self.request_id, 'data': briefing(self.server.db_path, path.split('/')[4])})
        elif re.fullmatch(r'/api/v1/events/E\d{6,}/closure-check', path):
            query = parse_qs(parsed.query)
            with connect(self.server.db_path) as con:
                con.execute('BEGIN')
                data = closure_check(con, event_row(con, path.split('/')[4]), query.get('branch',[''])[0], query.get('task_id',[''])[0])
            self.reply(200, {'request_id':self.request_id,'data':data})
        elif path == '/api/v1/institutions':
            with connect(self.server.db_path) as con:
                data = institutions(con)
            self.reply(200, {'request_id':self.request_id,'data':data})
        elif re.fullmatch(r'/api/v1/events/E\d{6,}/handovers', path):
            with connect(self.server.db_path) as con:
                con.execute('BEGIN')
                data = list_handovers(con, event_row(con,path.split('/')[4]))
            self.reply(200, {'request_id':self.request_id,'data':data})
        elif path == '/api/v1/events':
            query = parse_qs(parsed.query)
            try:
                page = int(query.get('page', ['1'])[0])
                size = int(query.get('page_size', ['20'])[0])
                if page < 1 or size not in (20, 50):
                    raise ValueError()
            except ValueError:
                raise ApiError(422, 'INVALID_PAGE', '分页参数有误。')
            with connect(self.server.db_path) as con:
                total = con.execute('SELECT count(*) FROM events').fetchone()[0]
                rows = con.execute('SELECT * FROM events ORDER BY id DESC LIMIT ? OFFSET ?', (size, (page - 1) * size)).fetchall()
                items = [{**public_record(r), 'coordination_status': coordination(con,r)['status']} for r in rows]
            self.reply(200, {'request_id': self.request_id, 'data': {'items': items, 'total': total, 'page': page, 'page_size': size}})
        elif re.fullmatch(r'/api/v1/events/E\d{6,}/tasks', path):
            with connect(self.server.db_path) as con:
                con.execute('BEGIN')
                data = list_tasks(con, event_row(con, path.split('/')[4]))
            self.reply(200, {'request_id': self.request_id, 'data': data})
        elif re.fullmatch(r'/api/v1/events/E\d{6,}/resources', path):
            data = query_resources(self.server.db_path, path.split('/')[4], parse_qs(parsed.query).get('category', [''])[0])
            self.reply(200, {'request_id': self.request_id, 'data': data})
        elif re.fullmatch(r'/api/v1/events/E\d{6,}', path):
            public_id = path.rsplit('/', 1)[1]
            with connect(self.server.db_path) as con:
                con.execute('BEGIN')
                row = con.execute('SELECT * FROM events WHERE public_id = ?', (public_id,)).fetchone()
                if not row:
                    raise ApiError(404, 'NOT_FOUND', '事件不存在。')
                data = public_record(row)
                adopted = con.execute('SELECT * FROM intake_adoptions WHERE event_id=?', (row['id'],)).fetchone()
                data['intake_adoption'] = None
                if adopted:
                    evidence = json.loads(adopted['evidence_json'])
                    data['intake_adoption'] = {k: evidence[k] for k in
                        ('draft_id', 'revision', 'messages', 'candidates', 'explicit_unknown', 'content_verified')}
                    data['intake_adoption'].update({k: adopted[k] for k in ('actor', 'created_at', 'request_id')})
                    history = evidence.get('history')
                    source = evidence.get('copy_source')
                    data['intake_adoption']['copy_source'] = None if source is None else {
                        'saved_at': source['saved_at'], 'verified': False}
                    data['intake_adoption']['history'] = None if history is None else [
                        {k: item[k] for k in ('revision', 'action', 'created_at', 'request_id', 'changes', 'turn_id') if k in item}
                        for item in history]
                data['coordination'] = coordination(con, row)
                data['handovers'] = list_handovers(con, row)
                data['handover_summary'] = handover_summary(con,row)
                data['tasks'] = list_tasks(con, row)
                data['current_facts'] = current_facts(con, row)
                data['reviews'] = [review_record(r) for r in con.execute('SELECT * FROM fact_reviews WHERE event_id=? ORDER BY id', (row['id'],))]
                data['reports'] = [dict(r) for r in con.execute('SELECT raw_text, source_type, created_at FROM reports WHERE event_id = ?', (row['id'],))]
                data['timeline'] = [dict(r) for r in con.execute('SELECT actor, action, created_at, request_id FROM audit_entries WHERE event_id = ?', (row['id'],))]
            self.reply(200, {'request_id': self.request_id, 'data': data})
        elif re.fullmatch(r'/api/v1/submissions/[A-Za-z0-9_-]{8,100}', path):
            key = path.rsplit('/', 1)[1]
            with connect(self.server.db_path) as con:
                row = con.execute('SELECT * FROM events WHERE submission_key = ?', (key,)).fetchone()
            if not row:
                raise ApiError(404, 'NOT_FOUND', '尚未查到该次提交，可使用原标识重试。')
            self.reply(200, {'request_id': self.request_id, 'data': public_record(row)})
        else:
            files = {'/': ('index.html', 'text/html; charset=utf-8'), '/app.js': ('app.js', 'text/javascript; charset=utf-8'), '/tasks.js': ('tasks.js', 'text/javascript; charset=utf-8'), '/handovers.js': ('handovers.js', 'text/javascript; charset=utf-8'), '/closures.js': ('closures.js', 'text/javascript; charset=utf-8'), '/stages.js': ('stages.js', 'text/javascript; charset=utf-8'), '/style.css': ('style.css', 'text/css; charset=utf-8')}
            files['/assistant.js'] = ('assistant.js', 'text/javascript; charset=utf-8')
            files['/environment.js'] = ('environment.js', 'text/javascript; charset=utf-8')
            files['/query.js'] = ('query.js', 'text/javascript; charset=utf-8')
            if path not in files:
                raise ApiError(404, 'NOT_FOUND', '页面或接口不存在。')
            filename, mime = files[path]
            self.send_bytes(200, (STATIC / filename).read_bytes(), mime)


def make_server(db_path, port=8790, *, synthetic_readonly=False):
    if synthetic_readonly:
        from sandbox import validate_sandbox
        validate_sandbox(db_path)
    else:
        initialize(db_path)
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.db_path = db_path
    server.synthetic_readonly = synthetic_readonly
    return server


def main():
    parser = argparse.ArgumentParser(description='Local manual event storage demo')
    parser.add_argument('--port', type=int, default=8790)
    parser.add_argument('--db', type=Path, default=ROOT / 'data' / 'rescue.sqlite3')
    args = parser.parse_args()
    server = make_server(args.db.resolve(), args.port)
    print(f'Local demo: http://127.0.0.1:{server.server_port}', flush=True)
    print(f'Database: {args.db.resolve()}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
