import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
import hari

class Problem(Exception):
    def __init__(self,status,message): self.status,self.message=status,message
class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.file=Path(self.tmp.name)/'state.sqlite'
        def db():
            c=sqlite3.connect(self.file);c.row_factory=sqlite3.Row;return c
        self.host=types.SimpleNamespace(db=db,LOCK=threading.RLock(),Problem=Problem,
           text=lambda x,n: x.strip()[:n] if isinstance(x,str) else '',consume=lambda *a:None,outside_reserved=lambda:3600)
        self.s=hari.Service(self.host);self.s.init();self.calls=[];self.user='radiant';self.jid='b'*32
        def call(user,path,body=None,cookie=''):
            self.calls.append((user,path,body,cookie))
            if path=='/api/auth/me':return {'user':{'login':'clement'},'local':False}
            if path=='/api/copilot/jobs':return {'id':self.jid,'status':'running','elapsed_s':0}
            if path.endswith('/cancel'):return {'id':self.jid,'status':'cancelled'}
            return {'id':self.jid,'status':'done','elapsed_s':12.5,'result':{'answer':'Réponse réelle.','history':[]}}
        self.s._call=call
        self.body={'question':'Que retenir du marché ?','request_id':'r'*32,'session_id':'s'*32}
    def tearDown(self):self.tmp.cleanup()
    def test_native_payload_has_no_client_privileges(self):
        self.s.start(self.user,{**self.body,'profile':'super_user','provider':'shell','_owner':'other'})
        sent=next(c[2] for c in self.calls if c[1]=='/api/copilot/jobs')
        self.assertEqual(sent['profile'],'equipe');self.assertEqual(sent['provider'],'claude');self.assertNotIn('_owner',sent)
    def test_no_loopback_privilege_fallback(self):
        h=self.s._headers('unknown')
        self.assertTrue(h['X-Forwarded-For']);self.assertEqual(h['X-Fidia-Basic-User'],'unknown')
    def test_cookie_whitelist_and_no_secrets_elsewhere(self):
        h=self.s._headers('radiant','unrelated=secret; fh_session=signed-token')
        self.assertEqual(h['Cookie'],'fh_session=signed-token');self.assertNotIn('secret',json.dumps(h))
    def test_local_identity_refused(self):
        self.s._call=lambda *a,**k:{'user':{'login':'local'},'local':True}
        with self.assertRaises(Problem) as ex:self.s.start(self.user,self.body)
        self.assertEqual(ex.exception.status,401)
    def test_idempotent_submission(self):
        self.s.start(self.user,self.body);self.s.start(self.user,self.body)
        self.assertEqual(len([c for c in self.calls if c[1]=='/api/copilot/jobs']),1)
    def test_idempotency_payload_conflict(self):
        self.s.start(self.user,self.body)
        with self.assertRaises(Problem) as ex:self.s.start(self.user,{**self.body,'question':'Autre'})
        self.assertEqual(ex.exception.status,409)
    def test_job_other_account_invisible(self):
        self.s.start(self.user,self.body)
        with self.assertRaises(Problem) as ex:self.s.get('another',self.jid)
        self.assertEqual(ex.exception.status,404)
    def test_horizon_identity_change_refused(self):
        self.s.start(self.user,self.body)
        self.s._call=lambda *a,**k:{'user':{'login':'different'}}
        with self.assertRaises(Problem) as ex:self.s.get(self.user,self.jid)
        self.assertEqual(ex.exception.status,403)
    def test_finish_measured_estimate(self):
        self.s.start(self.user,self.body);result=self.s.get(self.user,self.jid)
        self.assertEqual(result['answer'],'Réponse réelle.');self.assertEqual(result['estimate']['basis'],'observed')
        self.assertEqual(result['estimate']['sample_size'],1);self.assertEqual(result['elapsed_s'],12.5)
    def test_unmeasured_estimate_labeled(self):
        self.assertEqual(self.s.estimate(self.user),{'seconds':45,'basis':'initial','sample_size':0})
    def test_cancel_scoped(self):
        self.s.start(self.user,self.body);result=self.s.cancel(self.user,self.jid)
        self.assertEqual(result['status'],'cancelled');self.assertTrue(any(c[1].endswith('/cancel') for c in self.calls))
    def test_protected_window(self):
        self.host.outside_reserved=lambda:30
        with self.assertRaises(Problem) as ex:self.s.start(self.user,self.body)
        self.assertEqual(ex.exception.status,409);self.assertEqual(self.calls,[])
    def test_voice_tools_narrow_and_male(self):
        for mode,expected in [('hari','ask_hari'),('brain','prepare_request')]:
            s=hari.voice_setup({'generationConfig':{}},{'mode':mode})
            self.assertEqual(s['generationConfig']['speechConfig']['voiceConfig']['prebuiltVoiceConfig']['voiceName'],'Charon')
            d=s['tools'][0]['functionDeclarations'];self.assertEqual(len(d),1);self.assertEqual(d[0]['name'],expected)
            self.assertEqual(d[0]['behavior'],'BLOCKING')
    def test_no_arbitrary_endpoint(self):
        real=hari.Service(self.host)
        with self.assertRaises(Problem):real._call('radiant','/api/anything-dangerous',{})

if __name__=='__main__':unittest.main()
