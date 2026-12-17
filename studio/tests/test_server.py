import sys, tempfile, unittest, datetime as dt, json, threading, urllib.request, urllib.error
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import server as s

class StudioTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.old=s.STATE;s.STATE=Path(self.tmp.name);s.init()
 def tearDown(self):s.STATE=self.old;self.tmp.cleanup()
 def test_workspace_isolation_and_conflict(self):
  self.assertEqual(s.save_workspace('alice',{'brief':{'goal':'Créer'}},0)['version'],1)
  self.assertEqual(s.load_workspace('bob')['version'],0)
  self.assertEqual(s.load_workspace('alice')['workspace']['brief']['goal'],'Créer')
  with self.assertRaises(s.Problem):s.save_workspace('alice',{},0)
  self.assertEqual(s.load_workspace('alice')['workspace']['brief']['goal'],'Créer')
 def test_context_excludes_secrets_and_preview(self):
  out=s.context({'messages':[{'role':'system','text':'bad'},{'role':'user','text':'hello'}],'api_key':'secret','preview':'hidden'})
  self.assertNotIn('secret',out);self.assertNotIn('hidden',out);self.assertNotIn('bad',out)
 def test_reserved_window(self):
  for at in ['2026-12-14T22:25:00+00:00','2026-12-15T00:19:00+00:00']:
   with self.assertRaises(s.Problem):s.outside_reserved(dt.datetime.fromisoformat(at))
  self.assertGreater(s.outside_reserved(dt.datetime.fromisoformat('2026-12-15T00:20:00+00:00')),0)
 def test_daily_bound(self):
  for _ in range(12):s.consume('alice','voice')
  with self.assertRaises(s.Problem):s.consume('alice','voice')
  s.consume('bob','voice')
 @patch.object(s,'project_context',return_value='Test isolé')
 def test_voice_constraints(self,*args):
  setup=s.voice_setup({'voice':'injected','workspace':{}})
  self.assertEqual([f['name'] for t in setup['tools'] for f in t['functionDeclarations']],['prepare_request'])
  self.assertEqual(setup['generationConfig']['speechConfig']['voiceConfig']['prebuiltVoiceConfig']['voiceName'],'Charon')
  self.assertIn('Tu ne peux lancer aucune modification depuis la voix',setup['systemInstruction']['parts'][0]['text'])
 @patch.object(s,'outside_reserved',return_value=1000)
 @patch.object(s,'brain_get',return_value={'spaces':[{'id':'protected','kind':'protected'},{'id':'brain','kind':'project','self_project':True}]})
 def test_mission_protected_and_self_blocked(self,*args):
  for pid in ['protected','brain']:
   with self.assertRaises(s.Problem):s.mission('alice',{'confirmed':True,'request_id':'a'*20,'project':pid})
 @patch.object(s,'outside_reserved',return_value=1000)
 @patch.object(s,'brain_get',return_value={'spaces':[{'id':'demo','kind':'project'}]})
 def test_mission_idempotence(self,*args):
  import io
  b={'confirmed':True,'request_id':'a'*20,'project':'demo','brief':{'title':'Test','goal':'Exemple','checks':'Test réussi'}}
  with patch.object(s.urllib.request,'urlopen',return_value=io.BytesIO(b'{"ok":true,"task_id":"test"}')) as call:
   a=s.mission('alice',b);self.assertEqual(s.mission('alice',b),a);self.assertEqual(call.call_count,1)
   b['brief']['goal']='Autre'
   with self.assertRaises(s.Problem):s.mission('alice',b)
 def test_http_boundaries(self):
  server=s.ThreadingHTTPServer(('127.0.0.1',0),s.Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();base='http://127.0.0.1:'+str(server.server_port)+s.PREFIX
  try:
   with self.assertRaises(urllib.error.HTTPError) as e:urllib.request.urlopen(base+'/api/health')
   self.assertEqual(e.exception.code,401)
   h={'X-Brain-Studio-User':'test','Content-Type':'application/json'}
   req=urllib.request.Request(base+'/api/workspace',data=b'{}',headers=h)
   with self.assertRaises(urllib.error.HTTPError) as e:urllib.request.urlopen(req)
   self.assertEqual(e.exception.code,403)
   h.update({'Origin':s.ORIGIN,'X-Brain-Studio':'1'})
   req=urllib.request.Request(base+'/api/workspace',data=json.dumps({'workspace':{},'version':0}).encode(),headers=h)
   self.assertEqual(json.load(urllib.request.urlopen(req))['version'],1)
   req=urllib.request.Request(base+'/api/health',headers={'X-Brain-Studio-User':'test'})
   with urllib.request.urlopen(req) as r:self.assertIn("frame-ancestors 'self'",r.headers['Content-Security-Policy'])
  finally:server.shutdown();server.server_close();thread.join()
 def test_horizon_status_is_read_only_and_requires_identity(self):
  server=s.ThreadingHTTPServer(('127.0.0.1',0),s.Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();base='http://127.0.0.1:'+str(server.server_port)+s.PREFIX
  try:
   with self.assertRaises(urllib.error.HTTPError) as error:urllib.request.urlopen(base+'/api/horizon/status')
   self.assertEqual(error.exception.code,401)
   sample={'ok':True,'state':'late','label':'Mise à jour attendue'}
   with patch.object(s.horizon_status,'summarize',return_value=sample) as read:
    req=urllib.request.Request(base+'/api/horizon/status',headers={'X-Brain-Studio-User':'test'})
    with urllib.request.urlopen(req) as response:
     self.assertEqual(json.load(response),sample)
     self.assertEqual(response.headers['Cache-Control'],'no-store')
    read.assert_called_once_with()
  finally:server.shutdown();server.server_close();thread.join()

if __name__=='__main__':unittest.main(verbosity=2)
