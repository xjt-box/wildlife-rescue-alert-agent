"""Start independent local learning services; never load the daily databases."""
import argparse
import http.client
import json
import tempfile
from learning_sessions import SessionLock, schema, read as read_session
import threading
from html import escape
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import conflict_demo
import conflict_dialog_server
import conflict_server
import conflict_tools
import rescue_dialog_server
import rescue_tools
import server as rescue_server
from live_rescue import LiveRescueSession
from live_rescue_server import LiveRescueHandler, Receipts
from live_conflict import LiveConflictSession
from live_conflict_server import LiveConflictHandler
from storage import ApiError, now

ROOT = Path(__file__).resolve().parent
LEARNING_ROOT = ROOT / 'data/learning-sessions'
DOCS = {
    'guide': ('当前使用说明.md', '当前使用说明'),
    'route': ('第145D15步_救护与预警本机演示路线.md', '本机演示路线'),
    'status': ('当前交付状态.md', '当前交付状态'),
    'index': ('项目文档索引.md', '项目文档索引'),
    'prd': ('项目设计.md', '项目设计'),
}


def scoped_return(source, url):
    class LinkLocator(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag == 'a' and 'conflict-back' in dict(attrs).get('class', '').split():
                line, column = self.getpos()
                offset = sum(len(s) for s in source.splitlines(keepends=True)[:line - 1]) + column
                values = [(key, url if key == 'href' else value) for key, value in attrs]
                replacement = '<a' + ''.join(' ' + k + ('="' + escape(v, quote=True) + '"' if v is not None else '')
                                             for k, v in values) + '>'
                self.match = (offset, len(self.get_starttag_text()), replacement)

    parser = LinkLocator(convert_charrefs=False)
    parser.match = None
    parser.feed(source)
    if parser.match is None:
        raise ValueError('Missing learning return link')
    start, length, replacement = parser.match
    return source[:start] + replacement + source[start + length:]


class LearningConflictHandler(LiveConflictHandler):
    def page_content(self):
        return scoped_return(super().page_content(), self.server.learning_return_url)


class LearningSession:
    def __init__(self, root=LEARNING_ROOT):
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.folder = Path(tempfile.mkdtemp(prefix='session-', dir=root))
        self.resumed = False
        self._lock = SessionLock(self.folder)
        self.created_at = now()
        self.entries = []
        self.live_rescue = None
        self.live_conflict = None
        try:
            self.live_rescue = LiveRescueSession.create(self.folder)
            workflow = self.live_rescue.database
            service = rescue_server.make_server(workflow, 0)
            from intake_server import IntakeRegistry
            from reference_server import ReferenceHandler, ReferenceRegistry
            service.RequestHandlerClass = ReferenceHandler
            service.intake_registry = IntakeRegistry(self.live_rescue)
            service.reference_registry = ReferenceRegistry(self.live_rescue)
            service.live_session = self.live_rescue
            service.live_receipts = Receipts()
            self.add('rescue-workflow', '救护业务', '六阶段人工操作 · 同事件已保存资料问答（脚本模拟）', False,
                     service, '/api/v1/health')
            rescue_server.save_event(workflow, {'description': '合成练习：东门发现疑似受伤鸟类',
                                     'location_label': '合成东门巡护点'}, 'learning-initial-report', 'LEARNING_INITIAL')
            self.live_conflict = LiveConflictSession.create_demo(self.folder / 'conflict-workflow')
            self.add('conflict-workflow', '预警业务', '八阶段人工操作 · 同观测已保存资料问答（脚本模拟）', False,
                     conflict_server.make_server(self.live_conflict.database, 0), '/api/conflict/health')
            self.entries[-1]['server'].RequestHandlerClass = LearningConflictHandler
            self.entries[-1]['server'].learning_return_url = self.entries[0]['url']
            self.entries[-1]['server'].live_session = self.live_conflict
            self.entries[-1]['server'].live_receipts = Receipts()
            for key, name, profile in [('rescue-dialog', '救护问答', 'standard'), ('closure-dialog', '结案问答', 'closures')]:
                fixture_root = self.folder / key
                pack = rescue_tools.create_fixture(fixture_root, scenario_pack=profile)
                self.add(key, name, '八场景 · 资料与原始记录', True,
                         rescue_dialog_server.make_server(pack, 0, fixture_root), '/api/readonly-dialog/health')
            fixture_root = self.folder / 'conflict-dialog'
            pack = conflict_tools.create_fixture(fixture_root)
            self.add('conflict-dialog', '预警问答', '四场景 · 进度、结束条件与依据', True,
                     conflict_dialog_server.make_server(pack, 0, fixture_root), '/api/readonly-dialog/health')
            manifest = {'format': 'learning-session-v1', 'session_id': self.folder.name, 'created_at': self.created_at, 'model_connected': False,
                        'services': [{k: e[k] for k in ('id', 'name', 'read_only')} | {'database': str(Path(e['database']).relative_to(self.folder)), 'schema_sha256': schema(e['database']), 'scenarios': getattr(e['server'], 'scenes', [])} for e in self.entries]}
            (self.folder / 'session.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        except BaseException:
            self.close()
            raise

    @classmethod
    def resume(cls, root, ident):
        # Acquire the lock before validation; never initialize or migrate an existing DB.
        folder = Path(root).resolve() / ident if type(ident) is str and Path(ident).name == ident else None
        if folder is None or not folder.is_dir() or folder.resolve() != folder:
            raise ValueError('会话目录无效。')
        lock = SessionLock(folder)
        self = cls.__new__(cls)
        self._lock = lock; self.entries = []; self.live_rescue = None; self.live_conflict = None
        try:
            self.folder, data = read_session(root, ident)
            self.created_at = data['created_at']; self.resumed = True
            from live_rescue import _HOST as rescue_host
            from live_conflict import _HOST as conflict_host
            from intake_server import IntakeRegistry
            from reference_server import ReferenceHandler, ReferenceRegistry
            for e in data['services']:
                db = self.folder / e['database']; key = e['id']
                if key == 'rescue-workflow':
                    self.live_rescue = LiveRescueSession(db.parent, rescue_host)
                    service = ThreadingHTTPServer(('127.0.0.1', 0), ReferenceHandler)
                    service.db_path = db; service.synthetic_readonly = False
                    service.intake_registry = IntakeRegistry(self.live_rescue)
                    service.reference_registry = ReferenceRegistry(self.live_rescue)
                    service.live_session = self.live_rescue; service.live_receipts = Receipts()
                    health = '/api/v1/health'
                elif key == 'conflict-workflow':
                    self.live_conflict = LiveConflictSession(db.parent, conflict_host)
                    service = ThreadingHTTPServer(('127.0.0.1', 0), LearningConflictHandler)
                    service.db_path = db; service.live_session = self.live_conflict
                    service.live_receipts = Receipts(); service.learning_return_url = self.entries[0]['url']
                    health = '/api/conflict/health'
                else:
                    pack = {'database': str(db), 'scenarios': e['scenarios']}
                    if key == 'conflict-dialog':
                        service = conflict_dialog_server.make_server(pack, 0, self.folder / key)
                    else:
                        service = rescue_dialog_server.make_server(pack, 0, self.folder / key)
                    health = '/api/readonly-dialog/health'
                self.add(key, e['name'], '已恢复合成练习 · 已保存记录继续使用', e['read_only'], service, health)
            return self
        except BaseException:
            self.close()
            raise

    def add(self, key, name, scope, read_only, service, health):
        self.entries.append({'id': key, 'name': name, 'scope': scope, 'read_only': read_only,
                             'url': f'http://127.0.0.1:{service.server_port}/', 'database': str(service.db_path),
                             'server': service, 'thread': None, 'health': health})

    def start(self):
        try:
            for entry in self.entries:
                thread = threading.Thread(target=entry['server'].serve_forever, daemon=True)
                entry['thread'] = thread
                thread.start()
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.live_rescue is not None:
            self.live_rescue.close()
        if self.live_conflict is not None:
            self.live_conflict.close()
        for entry in self.entries:
            thread = entry['thread']
            if thread and thread.is_alive():
                entry['server'].shutdown()
                thread.join(timeout=5)
            entry['server'].server_close()

        if getattr(self, '_lock', None):
            self._lock.close()

    def snapshot(self):
        entries = []
        for entry in self.entries:
            healthy = False
            connection = None
            try:
                connection = http.client.HTTPConnection('127.0.0.1', entry['server'].server_port, timeout=0.7)
                connection.request('GET', entry['health'])
                response = connection.getresponse()
                body = json.loads(response.read(32768))
                healthy = response.status == 200 and body.get('model_connected') is False
            except (OSError, ValueError, http.client.HTTPException):
                pass
            finally:
                if connection:
                    connection.close()
            entries.append({k: entry[k] for k in ('id', 'name', 'scope', 'read_only', 'url')} | {'available': healthy})
        return {'session_id': self.folder.name, 'created_at': self.created_at, 'resumed': self.resumed, 'checked_at': now(),
                'model_connected': False, 'daily_database_used': False, 'services': entries,
                'documents': [{'id': key, 'title': title, 'url': '/documents/' + key} for key, (_, title) in DOCS.items()]}


class HubHandler(rescue_server.Handler):
    def route(self, write):
        parsed = urlsplit(self.path)
        if parsed.query:
            raise ApiError(422, 'INVALID_QUERY', '入口不接受额外查询参数。')
        if write:
            raise ApiError(403, 'READ_ONLY', '练习台不提供业务写入，请进入对应人工练习。')
        if parsed.path == '/api/learning/session':
            self.reply(200, {'request_id': self.request_id, 'data': self.server.session.snapshot()})
            return
        if parsed.path.startswith('/documents/'):
            doc = DOCS.get(parsed.path.removeprefix('/documents/'))
            if doc is None:
                raise ApiError(404, 'NOT_FOUND', '资料不存在。')
            file = ROOT.parent / doc[0]
            if not file.is_file():
                raise ApiError(404, 'DOCUMENT_MISSING', '本地资料未随代码交付，请检查项目目录。')
            self.send_bytes(200, file.read_bytes(), 'text/plain; charset=utf-8')
            return
        files = {'/': ('learning.html', 'text/html; charset=utf-8'),
                 '/learning.js': ('learning.js', 'text/javascript; charset=utf-8'),
                 '/learning.css': ('learning.css', 'text/css; charset=utf-8')}
        if parsed.path not in files:
            raise ApiError(404, 'NOT_FOUND', '页面不存在。')
        filename, mime = files[parsed.path]
        self.send_bytes(200, (rescue_server.STATIC / filename).read_bytes(), mime)


def make_hub(port=8810, root=LEARNING_ROOT, resume=None):
    hub = ThreadingHTTPServer(('127.0.0.1', port), HubHandler)
    try:
        hub.session = LearningSession(root) if resume is None else LearningSession.resume(root, resume)
        hub.session.start()
        return hub
    except BaseException:
        hub.server_close()
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Start a local isolated learning session')
    parser.add_argument('--port', type=int, default=8810)
    parser.add_argument('--resume', help='继续指定session编号')
    parser.add_argument('--list-sessions', action='store_true')
    parser.add_argument('--choose', action='store_true', help='启动前选择新建或继续')
    args = parser.parse_args()
    available = []
    unavailable = 0
    for folder in sorted(LEARNING_ROOT.glob('session-*'), key=lambda p: p.stat().st_mtime, reverse=True) if LEARNING_ROOT.exists() else []:
        try:
            _, data = read_session(LEARNING_ROOT, folder.name)
            available.append((folder.name, data['created_at']))
        except (ValueError, OSError):
            unavailable += 1
    if args.list_sessions:
        print(json.dumps(available, ensure_ascii=False)); parser.exit()
    if args.choose:
        if unavailable:
            print(f'{unavailable}个旧版或不完整会话不能恢复，原文件已保留。')
        print('0: 新建练习（未登记草稿请先保存JSON副本）')
        for number, (ident, created) in enumerate(available, 1):
            print(f'{number}: 继续 {ident}  创建于 {created}')
        try:
            choice = int(input('请输入菜单序号，例如1（不是事件编号；直接回车新建）：').strip() or '0')
            if not 0 <= choice <= len(available): raise ValueError()
            args.resume = available[choice-1][0] if choice else None
        except (ValueError, EOFError):
            parser.exit(2, '选择无效，未启动或修改会话。\n')
    try:
        hub = make_hub(args.port, resume=args.resume)
    except (OSError, ValueError) as exc:
        parser.exit(2, f'启动失败，请检查目录或换用其他 --port：{exc}\n')
    print(json.dumps({'url': f'http://127.0.0.1:{hub.server_port}/', 'session_folder': str(hub.session.folder),
                      'mode': 'isolated_learning', 'model_connected': False}, ensure_ascii=False), flush=True)
    try:
        hub.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        hub.server_close()
        hub.session.close()
