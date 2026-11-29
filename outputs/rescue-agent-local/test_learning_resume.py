import os,subprocess,sys,tempfile,unittest
from pathlib import Path
import learning_hub as hub
from test_learning_hub import rows
class ResumeTests(unittest.TestCase):
 def test_resume_preserves_rows_and_lock(self):
  with tempfile.TemporaryDirectory() as root:
   s=hub.LearningSession(root)
   try:
    self.assertTrue(hasattr(hub.LearningSession,'resume'),'resume feature missing')
    with self.assertRaisesRegex(ValueError,'占用'):hub.LearningSession.resume(root,s.folder.name)
    before={e['id']:rows(e['database']) for e in s.entries};ident=s.folder.name
   finally:s.close()
   s=hub.LearningSession.resume(root,ident)
   try:
    self.assertEqual(before,{e['id']:rows(e['database']) for e in s.entries})
    s.start();self.assertTrue(all(e['available'] for e in s.snapshot()['services']))
    hub.rescue_server.save_event(s.live_rescue.database,{'description':'恢复后合成报告'},'RESUME_TEST','RESUME_TEST')
   finally:s.close()
   with self.assertRaises(ValueError):hub.LearningSession.resume(root,'../'+ident)
 def test_invalid_manifest_does_not_modify_databases(self):
  import json
  with tempfile.TemporaryDirectory() as root:
   s=hub.LearningSession(root);ident=s.folder.name;paths=[e['database'] for e in s.entries];s.close()
   self.assertTrue(hasattr(hub.LearningSession,'resume'),'resume feature missing')
   before=[rows(p) for p in paths];p=Path(root)/ident/'session.json';original=p.read_bytes()
   for value in ['../outside.sqlite3','missing.sqlite3']:
    data=json.loads(original);data['services'][0]['database']=value;p.write_text(json.dumps(data),encoding='utf-8')
    with self.assertRaises(ValueError):hub.LearningSession.resume(root,ident)
    self.assertEqual(before,[rows(p) for p in paths])
   p.write_bytes(original);s=hub.LearningSession.resume(root,ident);s.close()

class ResumeValidationTests(unittest.TestCase):
 def test_choose_prompt_says_menu_number_not_event_number(self):
  result=subprocess.run(
   [sys.executable,'learning_hub.py','--choose'],input='E000002\n',text=True,
   capture_output=True,cwd=Path(__file__).parent,timeout=30,
   env={**os.environ,'PYTHONIOENCODING':'utf-8'},encoding='utf-8')
  output=result.stdout+result.stderr
  self.assertEqual(result.returncode,2,output)
  self.assertIn('菜单序号',output)
  self.assertIn('不是事件编号',output)

 def test_broken_schema_and_old_manifest_and_failed_services_preserve_rows(self):
  import json
  from unittest.mock import patch
  with tempfile.TemporaryDirectory() as root:
   s=hub.LearningSession(root);ident=s.folder.name;paths=[e['database'] for e in s.entries];s.close()
   p=Path(root)/ident/'session.json';original=p.read_bytes();before=[rows(p) for p in paths]
   data=json.loads(original);data['services'][0]['schema_sha256']='0'*64;p.write_text(json.dumps(data),encoding='utf-8')
   with self.assertRaises(ValueError):hub.LearningSession.resume(root,ident)
   data=json.loads(original);data.pop('format');p.write_text(json.dumps(data),encoding='utf-8')
   with self.assertRaises(ValueError):hub.LearningSession.resume(root,ident)
   p.write_bytes(original)
   for invalid in [b'[]',b'null',b'\xff']:
    p.write_bytes(invalid)
    with self.assertRaises(ValueError):hub.LearningSession.resume(root,ident)
   p.write_bytes(original)
   made=[];real=hub.ThreadingHTTPServer
   def remember(*a,**kw):
    service=real(*a,**kw);made.append(service);return service
   with patch.object(hub,'ThreadingHTTPServer',side_effect=remember),patch.object(hub.rescue_dialog_server,'make_server',side_effect=OSError('restore fault')):
    with self.assertRaises(OSError):hub.LearningSession.resume(root,ident)
   self.assertTrue(all(service.socket.fileno()==-1 for service in made))
   self.assertEqual(before,[rows(p) for p in paths]);s=hub.LearningSession.resume(root,ident);s.close()
