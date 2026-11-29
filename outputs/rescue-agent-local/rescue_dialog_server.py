"""Local rescue dialog and same-event original records on new synthetic fixtures."""
import argparse
import json
import re
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import rescue_dialog as dialog
import rescue_tools as tools
from server import Handler, STATIC
from storage import ApiError

STAGES = {'review': '事实核实', 'progress': '救护进度', 'handover': '动物交接', 'closure': '协调结案'}
SOURCE_FIELDS = {
    'event': ('events', [('原始报告', 'description'), ('报告地点', 'location_label'), ('报告时间', 'created_at')]),
    'fact_review': ('fact_reviews', [('核实来源', 'source'), ('核实理由', 'reason'), ('事实原文', 'facts_json'), ('核实字段', 'verified_json')]),
    'task': ('tasks', [('任务编号', 'public_id'), ('任务状态', 'status'), ('任务内容', 'content'), ('最近动作发生时间', 'last_happened_at')]),
    'task_action': ('task_actions', [('动作', 'action'), ('回报来源', 'source'), ('说明', 'note'), ('发生时间', 'happened_at'), ('保存时间', 'recorded_at')]),
    'handover': ('handovers', [('交接编号', 'public_id'), ('交接状态', 'status'), ('记录机构原名', 'institution_name'), ('接收确认时间', 'confirmed_at')]),
    'closure': ('closures', [('结案编号', 'public_id'), ('记录状态', 'status'), ('历史确认时间', 'confirmed_at')]),
}
LABELS = {'draft': '任务草稿', 'pending_acceptance': '待接单', 'accepted': '已接单', 'on_site': '已到场',
          'completed': '现场任务完成', 'rejected': '已拒绝', 'cancelled': '已取消', 'cancellation_pending': '等待停止确认',
          'pending': '待人工确认', 'confirmed': '已人工确认', 'voided': '已作废', 'withdrawn': '已撤回', 'reopened': '已重新处理',
          'create_draft': '保存草稿', 'confirm': '确认安排', 'accept': '登记接单', 'arrive': '登记到场',
          'complete': '登记完成', 'reject': '拒绝接单', 'cancel': '取消任务', 'stop_confirmed': '确认停止'}
FACT_LABELS = dialog.FACT_LABELS


def fail(code, message, status=422):
    raise ApiError(status, code, message)


def source_record(scope, record_id, *, tool_provider=None):
    provider = tools if tool_provider is None else tool_provider
    _, refs = provider.validate_current(scope)
    record = next((ref for ref in refs if ref['record_id'] == record_id), None)
    if record is None:
        fail('SOURCE_NOT_FOUND', '当前事件没有此引用记录。', 404)
    kind = record['record_kind']
    table, fields = SOURCE_FIELDS[kind]
    # The table is a constant allowlist entry; membership is checked before reading any row.
    with provider.readonly(scope.database) as con:
        row = con.execute('SELECT * FROM "' + table + '" WHERE id=?', (int(record_id.split(':')[1]),)).fetchone()
        if row is None:
            fail('SOURCE_NOT_FOUND', '当前事件没有此引用记录。', 404)
        rows = []
        for label, key in fields:
            if key in {'facts_json', 'verified_json'}:
                continue
            value = row[key]
            if kind == 'closure' and key == 'status':
                value = {'pending': '审阅待确认，尚未结案', 'confirmed': '已人工协调结案',
                         'withdrawn': '审阅已撤回', 'reopened': '已重新处理，当前未结案'}[value]
            elif key in {'status', 'action'}:
                value = LABELS.get(value, '未知状态')
            rows.append({'label': label, 'value': str(value) if value is not None else '未知'})
        if kind == 'fact_review':
            facts = json.loads(row['facts_json'])
            for key, label in FACT_LABELS.items():
                rows.append({'label': label, 'value': str(facts[key]) if facts[key] is not None else '未知'})
            rows.append({'label': '勾选核实字段', 'value': '、'.join(FACT_LABELS[k] for k in json.loads(row['verified_json'])) or '尚无'})
        if kind == 'handover':
            fields = json.loads(row['fields_json'])
            for label, key in [('动物描述', 'animal_description'), ('数量', 'quantity'), ('填写的接收时间', 'received_at'),
                               ('交接方', 'sender'), ('接收方', 'receiver'), ('凭证引用原文', 'evidence_ref')]:
                rows.append({'label': label, 'value': str(fields[key]) if fields[key] is not None else '未知'})
        if kind == 'closure':
            fields = json.loads(row['fields_json'])
            branches = {'transferred': '已移交', 'not_found': '现场未找到', 'no_rescue_needed': '专业意见无需救护'}
            rows.append({'label': '结案分支', 'value': branches[fields['branch']]})
            for label, key in [('关联任务', 'task_id'), ('结论原文', 'finding'), ('材料引用原文', 'evidence_ref'),
                               ('后续安排', 'followup'), ('后续责任', 'responsible')]:
                rows.append({'label': label, 'value': fields[key]})
            actions = {'submit': '提交审阅', 'confirm': '人工确认', 'withdraw': '撤回审阅', 'reopen': '重新处理'}
            for entry in con.execute('SELECT * FROM closure_actions WHERE closure_id=? ORDER BY id', (row['id'],)):
                rows.append({'label': '历史动作 · ' + actions[entry['action']],
                             'value': entry['recorded_at'] + '；来源：' + entry['source'] + '；说明：' + entry['note']})
    provider.validate_current(scope)
    return {'object_id': scope.object_id, 'basis': scope.basis, 'record': record,
            'stage_title': STAGES[record['local_stage']], 'rows': rows, 'read_only': True, 'model_connected': False}


class RescueDialogHandler(Handler):
    def route(self, write):
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        if parsed.query:
            fail('INVALID_QUERY', '接口不接受额外查询参数。')
        prefix = r'/api/readonly-dialog/rescue/(E\d{6,})'
        message = re.fullmatch(prefix + '/messages', path)
        source = re.fullmatch(prefix + r'/sources/([a-z_]+:[1-9]\d*)', path)
        if write:
            if not message:
                fail('READ_ONLY', '专用合成环境不提供业务写入。', 403)
            if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                fail('JSON_REQUIRED', '请提交JSON对象。', 415)
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 8192:
                    raise ValueError('size')
                p = tools.strict_json(self.rfile.read(size))
            except (ValueError, UnicodeDecodeError):
                fail('INVALID_BODY', '请求内容无效。')
            if (type(p) is not dict or set(p) != {'message', 'client_request_id'}
                    or type(p['message']) is not str or not 1 <= len(p['message'].strip()) <= 1000
                    or type(p['client_request_id']) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', p['client_request_id'])):
                fail('INVALID_BODY', '问题或请求标识无效。')
            scope = tools.bind_scope(self.server.db_path, message[1], self.request_id, self.server.fixture_root)
            self.reply(200, {'request_id': self.request_id, 'client_request_id': p['client_request_id'], 'data': dialog.run(scope, p['message'])})
        elif path == '/api/readonly-dialog/events':
            for scene in self.server.scenes:
                tools.bind_scope(self.server.db_path, scene['event_id'], self.request_id, self.server.fixture_root)
            self.reply(200, {'request_id': self.request_id, 'data': self.server.scenes})
        elif source:
            scope = tools.bind_scope(self.server.db_path, source[1], self.request_id, self.server.fixture_root)
            self.reply(200, {'request_id': self.request_id, 'data': source_record(scope, source[2])})
        elif path == '/api/readonly-dialog/health':
            self.reply(200, {'version': 'rescue-dialog-ui-v1', 'mode': 'scripted_mock', 'read_only': True, 'model_connected': False})
        else:
            files = {'/': ('rescue-dialog.html', 'text/html; charset=utf-8'),
                     '/rescue-dialog.js': ('rescue-dialog.js', 'text/javascript; charset=utf-8'),
                     '/dialog.css': ('dialog.css', 'text/css; charset=utf-8')}
            if path not in files:
                fail('NOT_FOUND', '页面不存在。', 404)
            name, mime = files[path]
            self.send_bytes(200, (STATIC / name).read_bytes(), mime)


def make_server(pack, port=8803, root=tools.FIXTURE_ROOT):
    for scene in pack['scenarios']:
        tools.bind_scope(pack['database'], scene['event_id'], 'STARTUP_CHECK', root)
    server = ThreadingHTTPServer(('127.0.0.1', port), RescueDialogHandler)
    server.db_path = Path(pack['database'])
    server.fixture_root = Path(root)
    server.scenes = [{'event_id': s['event_id'], 'label': s['label']} for s in pack['scenarios']]
    return server


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--port', type=int, default=8803)
    p.add_argument('--scenario-pack', choices=['standard', 'closures'], default='standard')
    args = p.parse_args()
    pack = tools.create_fixture(scenario_pack=args.scenario_pack)
    server = make_server(pack, args.port)
    print(json.dumps({'url': f'http://127.0.0.1:{server.server_port}', 'database': pack['database'], 'mode': 'scripted_mock'}, ensure_ascii=False), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
