"""Separate local synthetic screening service, sharing the rescue UI style only."""
import argparse
import json
import re
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import conflict
from server import Handler, STATIC, MAX_BODY
from storage import ApiError


def strict_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


class ConflictHandler(Handler):
    def route(self, write):
        parsed = urlsplit(self.path)
        path = parsed.path
        match = re.fullmatch(r'/api/conflict/observations/(O\d{6,})(?:/(reviews|evaluations|drafts|draft-revisions|draft-reviews|simulation-confirmations|simulation-attempts|simulation-receipts|received-feedback|feedback-voids|tracking|field-reviews|tracking-closure-proposals|tracking-closure-confirmations|tracking-closure-withdrawals|tracking-reopens))?', path)
        if parsed.query:
            conflict.fail('INVALID_QUERY', '本接口不接受额外查询参数。')
        explanation = re.fullmatch(r'/api/conflict/observations/(O\d{6,})/explanations/([a-z-]+)', path)
        if write:
            if path != '/api/conflict/observations' and not (match and match[2]):
                conflict.fail('NOT_IMPLEMENTED', '不提供发布或通知操作。', 404)
            if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                conflict.fail('JSON_REQUIRED', '请提交JSON对象。', 415)
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= MAX_BODY:
                    raise ValueError()
                payload = json.loads(self.rfile.read(size), object_pairs_hook=strict_object,
                                     parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite')))
            except (ValueError, UnicodeDecodeError):
                conflict.fail('INVALID_BODY', '提交内容格式或长度有误。')
            action = 'create' if not match else {'reviews': 'review', 'evaluations': 'evaluate', 'drafts': 'draft',
                'draft-revisions': 'revise_draft', 'draft-reviews': 'review_draft',
                'simulation-confirmations': 'confirm_notification', 'simulation-attempts': 'attempt_notification',
                'simulation-receipts': 'resolve_notification', 'received-feedback': 'record_feedback', 'feedback-voids': 'void_feedback',
                'tracking': 'create_tracking', 'field-reviews': 'record_field_review',
                'tracking-closure-proposals': 'submit_tracking_closure', 'tracking-closure-confirmations': 'confirm_tracking_closure',
                'tracking-closure-withdrawals': 'withdraw_tracking_closure', 'tracking-reopens': 'reopen_tracking'}[match[2]]
            result, replayed = conflict.perform(self.server.db_path, action, match[1] if match else None,
                                               payload, self.headers.get('Idempotency-Key'), self.request_id)
            self.reply(200 if replayed else 201, {'request_id': self.request_id, 'data': result, 'replayed': replayed})
        elif path == '/api/conflict/health':
            self.reply(200, {'environment': 'synthetic_screening_only', 'model_connected': False, 'notice_enabled': False,
                'simulated_notice_enabled': True, 'area': conflict.AREA, 'rule': conflict.RULE})
        elif path == '/api/conflict/observations':
            with conflict.connect(self.server.db_path) as con:
                items = [dict(r) for r in con.execute('SELECT public_id,source_type,source_record_id,record_version,recorded_at FROM conflict_observations ORDER BY id DESC')]
            self.reply(200, {'request_id': self.request_id, 'data': items})
        elif re.fullmatch(r'/api/conflict/receipts/[A-Za-z0-9_-]{8,100}', path):
            with conflict.connect(self.server.db_path) as con:
                receipt = con.execute('SELECT response_json FROM conflict_receipts WHERE request_key=?', (path.rsplit('/', 1)[1],)).fetchone()
            if not receipt:
                conflict.fail('NOT_FOUND', '未查到原请求回执，可按原编号重试。', 404)
            self.reply(200, {'request_id': self.request_id, 'data': json.loads(receipt[0])})
        elif explanation:
            from conflict_explanation import explain
            with conflict.connect(self.server.db_path) as con:
                con.execute('BEGIN')
                result = explain(con, explanation[1], explanation[2])
            self.reply(200, {'request_id': self.request_id, 'data': result})
        elif match and not match[2]:
            with conflict.connect(self.server.db_path) as con:
                con.execute('BEGIN')
                result = conflict.detail(con, match[1])
            self.reply(200, {'request_id': self.request_id, 'data': result})
        else:
            files = {'/': ('conflict.html', 'text/html; charset=utf-8'), '/conflict.js': ('conflict.js', 'text/javascript; charset=utf-8'),
                     '/conflict.css': ('conflict.css', 'text/css; charset=utf-8'), '/style.css': ('style.css', 'text/css; charset=utf-8')}
            if path not in files:
                conflict.fail('NOT_FOUND', '页面不存在。', 404)
            filename, mime = files[path]
            self.send_bytes(200, (STATIC / filename).read_bytes(), mime)


def make_server(db, port=8795):
    conflict.initialize(db)
    server = ThreadingHTTPServer(('127.0.0.1', port), ConflictHandler)
    server.db_path = Path(db)
    return server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--db', type=Path, default=Path(__file__).resolve().parent / 'data/conflict.sqlite3')
    parser.add_argument('--port', type=int, default=8795)
    args = parser.parse_args()
    server = make_server(args.db.resolve(), args.port)
    print(f'Synthetic conflict screening: http://127.0.0.1:{server.server_port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
