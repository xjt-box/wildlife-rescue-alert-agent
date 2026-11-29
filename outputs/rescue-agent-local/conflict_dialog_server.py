"""Standalone local read-only dialog UI on a newly generated synthetic fixture."""
import argparse
import json
import re
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import conflict as c
import conflict_dialog as dialog
import conflict_tools as tools
from conflict_server import strict_object
from server import Handler, STATIC

STAGES = {'review': '人工核实', 'evaluate': '规则评估', 'reminder': '提醒审阅',
          'notify': '模拟通知', 'feedback': '收到反馈', 'field': '现场复核', 'closure': '结束审阅'}


def source_record(scope, record_id, *, tool_provider=tools):
    d = tool_provider.validate_current(scope)
    records = tools.project(d)['evidence_records']
    record = next((r for r in records if r['record_id'] == record_id), None)
    if record is None:
        c.fail('SOURCE_NOT_FOUND', '当前观测没有此引用记录。', 404)
    kind = record['record_kind']
    rid = record_id.split(':', 1)[1]
    t = d['tracking']
    if kind == 'observation':
        rows = [('原始报告', d['original']['description']), ('来源编号', d['original']['source_record_id'])]
    else:
        pools = {'fact_review': d['reviews'], 'evaluation': d['evaluations'], 'draft': d['reminders'],
                 'notification': d['notifications'], 'feedback': [f for n in d['notifications'] for f in n['received_feedback']],
                 'tracking': [t] if t else [], 'field_review': t['reviews'] if t else [],
                 'closure_action': t['closure']['history'] if t else []}
        row = next(r for r in pools[kind] if str(r['id']) == rid)
        p = row.get('payload', {})
        fields = {'fact_review': [('核实人', 'reviewer'), ('核实来源', 'source'), ('说明', 'reason')],
                  'feedback': [('反馈人', 'reporter'), ('来源', 'source'), ('收到时间', 'received_at'), ('反馈原文', 'content')],
                  'field_review': [('核查人', 'reviewer'), ('来源', 'source'), ('开始时间', 'started_at'), ('结束时间', 'ended_at'),
                                   ('覆盖', 'coverage'), ('结论', 'conclusion'), ('现场记录', 'record')],
                  'closure_action': [('操作人', 'actor'), ('理由', 'reason')]}
        if kind in fields:
            rows = [(label, p.get(key, '未知')) for label, key in fields[kind]]
            if kind == 'closure_action':
                rows.insert(0, ('操作', {'submit': '提交建议', 'confirm': '确认结束', 'withdraw': '撤回建议', 'reopen': '重新打开'}[row['action']]))
                if row['action'] in ('submit', 'confirm'):
                    # A confirmation keeps the proposal that it actually confirmed.
                    # Never substitute the current tracking responsibility or a later proposal.
                    proposal = p if row['action'] == 'submit' else p.get('proposal')
                    proposal = proposal if isinstance(proposal, dict) else {}
                    rows.extend([('原建议后续责任', proposal.get('responsible', '未记录')),
                                 ('原建议最晚确认时点', proposal.get('confirm_by', '未记录'))])
                    plans = proposal.get('unresolved')
                    if not isinstance(plans, list):
                        rows.append(('未完成通知后续计划', '原记录未保存逐通知责任计划'))
                    elif not plans:
                        rows.append(('未完成通知后续计划', '原建议明确记录无未完成通知'))
                    else:
                        rows.append(('未完成通知后续计划', f'原建议记录 {len(plans)} 条'))
                        for index, plan in enumerate(plans, 1):
                            if not isinstance(plan, dict) or type(plan.get('notification_id')) is not int:
                                rows.append((f'第 {index} 条通知计划', '原记录缺少有效通知编号，请人工核对。'))
                                continue
                            label = f"通知 {plan['notification_id']}"
                            rows.extend([(label + ' 后续说明', plan.get('reason', '未记录')),
                                         (label + ' 后续责任', plan.get('responsible', '未记录'))])
        elif kind == 'evaluation':
            rows = [('评估结果', row['result']['label']), ('评估时间', row['result']['evaluated_at'])]
        elif kind == 'draft':
            rows = [('提醒正文', row['snapshot']['content'])]
        elif kind == 'notification':
            rows = [('通道状态', row['label']), ('建立时间', row['snapshot']['confirmed_at'])]
        else:
            rows = [('跟踪责任', row['responsible']), ('下次复核', row['next_review_at'])]
    tool_provider.validate_current(scope)
    return {'object_id': scope.object_id, 'record': record, 'stage_title': STAGES[record['local_stage']],
            'rows': [{'label': label, 'value': str(value)} for label, value in rows],
            'read_only': True, 'model_connected': False}


class DialogHandler(Handler):
    def route(self, write):
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        if parsed.query:
            c.fail('INVALID_QUERY', '接口不接受额外查询参数。')
        prefix = r'/api/readonly-dialog/conflict/(O\d{6,})'
        message = re.fullmatch(prefix + r'/messages', path)
        source = re.fullmatch(prefix + r'/sources/([a-z_]+:[A-Za-z0-9]+)', path)
        if write:
            if not message:
                c.fail('READ_ONLY', '专用合成环境不提供业务写入。', 403)
            if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                c.fail('JSON_REQUIRED', '请提交JSON对象。', 415)
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 8192:
                    raise ValueError('size')
                p = json.loads(self.rfile.read(length), object_pairs_hook=strict_object)
            except (ValueError, UnicodeDecodeError):
                c.fail('INVALID_BODY', '请求内容无效。')
            if (type(p) is not dict or set(p) != {'message', 'client_request_id'}
                    or not isinstance(p['message'], str) or not 1 <= len(p['message'].strip()) <= 1000
                    or not isinstance(p['client_request_id'], str)
                    or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', p['client_request_id'])):
                c.fail('INVALID_BODY', '问题或请求标识无效。')
            scope = tools.bind_scope(self.server.db_path, message[1], self.request_id, self.server.fixture_root)
            result = dialog.run(scope, p['message'])
            self.reply(200, {'request_id': self.request_id, 'client_request_id': p['client_request_id'], 'data': result})
        elif path == '/api/readonly-dialog/observations':
            scenes = self.server.scenes
            for scene in scenes:
                tools.bind_scope(self.server.db_path, scene['public_id'], self.request_id, self.server.fixture_root)
            self.reply(200, {'request_id': self.request_id, 'data': scenes})
        elif source:
            scope = tools.bind_scope(self.server.db_path, source[1], self.request_id, self.server.fixture_root)
            self.reply(200, {'request_id': self.request_id, 'data': source_record(scope, source[2])})
        elif path == '/api/readonly-dialog/health':
            self.reply(200, {'version': 'dialog-ui-v1', 'mode': 'scripted_mock', 'read_only': True, 'model_connected': False})
        else:
            files = {'/': ('dialog.html', 'text/html; charset=utf-8'),
                     '/dialog.js': ('dialog.js', 'text/javascript; charset=utf-8'),
                     '/dialog.css': ('dialog.css', 'text/css; charset=utf-8')}
            if path not in files:
                c.fail('NOT_FOUND', '页面不存在。', 404)
            name, mime = files[path]
            self.send_bytes(200, (STATIC / name).read_bytes(), mime)


def make_server(pack, port=8800, root=tools.FIXTURE_ROOT):
    for scene in pack['scenarios']:
        tools.bind_scope(pack['database'], scene['public_id'], 'STARTUP_CHECK', root)
    server = ThreadingHTTPServer(('127.0.0.1', port), DialogHandler)
    server.db_path = Path(pack['database'])
    server.fixture_root = Path(root)
    server.scenes = [{'public_id': s['public_id'], 'label': s['label']} for s in pack['scenarios']]
    return server


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8800)
    args = parser.parse_args()
    pack = tools.create_fixture()
    server = make_server(pack, args.port)
    print(json.dumps({'url': f'http://127.0.0.1:{server.server_port}', 'database': pack['database'],
                      'scenarios': pack['scenarios'], 'mode': 'scripted_mock'}, ensure_ascii=False), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
