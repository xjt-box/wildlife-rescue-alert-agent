"""Local synthetic session manifests and process-lifetime exclusive locks."""
import hashlib,json,re,sqlite3,os
from contextlib import closing
from pathlib import Path
IDS=['rescue-workflow','conflict-workflow','rescue-dialog','closure-dialog','conflict-dialog']
class SessionLock:
 def __init__(self,folder):
  path=Path(folder)/'.session.lock'
  if path.is_symlink():raise ValueError('会话锁路径无效。')
  self.file=None
  try:
   try:self.file=path.open('x+b');self.file.write(b'0');self.file.flush()
   except FileExistsError:self.file=path.open('r+b')
   self.file.seek(0)
   if os.name=='nt':
    import msvcrt;msvcrt.locking(self.file.fileno(),msvcrt.LK_NBLCK,1)
   else:
    import fcntl;fcntl.flock(self.file,fcntl.LOCK_EX|fcntl.LOCK_NB)
  except OSError as exc:
   if self.file:self.file.close()
   raise ValueError('该练习会话正在占用或无法访问，请先关闭原启动窗口。') from exc
 def close(self):
  if self.file.closed:return
  self.file.close()
def schema(db):
 with closing(sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro',uri=True)) as c:
  if c.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:raise ValueError('数据库完整性检查失败。')
  return hashlib.sha256(json.dumps(c.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name').fetchall()).encode()).hexdigest()
def read(root,ident):
 root=Path(root).resolve()
 if type(ident)!=str or not re.fullmatch(r'session-[A-Za-z0-9_-]+',ident):raise ValueError('会话编号无效。')
 folder=root/ident
 if not folder.is_dir() or folder.resolve()!=folder:raise ValueError('会话目录无效。')
 try:
  p=folder/'session.json'
  if p.stat().st_size>65536:raise ValueError('清单过大')
  if p.is_symlink():raise ValueError('清单路径无效')
  data=json.loads(p.read_text(encoding='utf-8'))
  if type(data)!=dict:raise ValueError('清单必须是对象')
  if data.get('format')!='learning-session-v1' or data.get('session_id')!=ident or data.get('model_connected') is not False:raise ValueError('旧版或无效清单')
  services=data['services']
  if [e['id'] for e in services]!=IDS:raise ValueError('服务清单不完整')
  if type(data.get('created_at'))!=str:raise ValueError('创建时间无效')
  paths=[]
  for e in services:
   rel=Path(e['database']);db=folder/rel
   key=e['id']
   if e['read_only']!=(key not in IDS[:2]) or type(e.get('name'))!=str or type(e.get('scenarios'))!=list:raise ValueError('服务描述无效')
   expected='conflict.sqlite3' if key in ('conflict-workflow','conflict-dialog') else 'rescue.sqlite3'
   if db.name!=expected:raise ValueError('数据库名称无效')
   if key=='rescue-workflow':
    if len(rel.parts)!=2 or not rel.parts[0].startswith('live-rescue-'):raise ValueError('救护库路径无效')
   elif not rel.parts or rel.parts[0]!=key:raise ValueError('服务库路径不匹配')
   if rel.is_absolute() or '..' in rel.parts or not db.is_file() or not db.resolve().is_relative_to(folder):raise ValueError('数据库路径无效')
   if schema(db)!=e['schema_sha256']:raise ValueError('数据库结构不匹配')
   paths.append(db.resolve())
  if len(set(paths))!=5:raise ValueError('数据库重复')
  return folder,data
 except (OSError,KeyError,TypeError,sqlite3.Error,json.JSONDecodeError,UnicodeDecodeError) as exc:raise ValueError('练习清单或数据库不完整，原文件保持。') from exc
