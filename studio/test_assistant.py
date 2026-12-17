import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from assistant import Service, _iso


class Problem(Exception):
    def __init__(self,status,message):
        self.status,self.message=status,message
        super().__init__(message)


class Host:
    Problem = Problem
    TEXT_MODEL = 'fake-model'
    def __init__(self,path):
        self.path=path
        self.AI_LOCK=threading.BoundedSemaphore(2)
        self.calls=[]
        self.spaces=[{'id':'app','kind':'project','title':'Application test'},
                     {'id':'fidia-horizon','kind':'protected','readonly':True,'title':'Fidia Horizon'},
                     {'id':'fidia-brain','kind':'project','self_project':True,'title':'Fidia Brain'}]
        self.suggestion={'intent':'explore','project':'app','title':'Demande test','summary':'Votre demande.'}
        self.reserved=False
        self.external_status='pending'
        self.metrics=[]
    def db(self):
        c=sqlite3.connect(self.path,timeout=10);c.row_factory=sqlite3.Row;return c
    def outside_reserved(self):
        if self.reserved:raise Problem(409,'Réservé')
        return 3600
    def clean_workspace(self,w):
        return {'messages':w.get('messages',[]),'attachments':w.get('attachments',[]),'brief':{},'project':''}
    def consume(self,user,kind):self.calls.append(('consume',user,kind))
    def provider(self,path,payload):
        self.calls.append(('provider',path,payload))
        return {'candidates':[{'content':{'parts':[{'text':json.dumps(self.suggestion)}]}}]}
    def brain_get(self,path):
        self.calls.append(('get',path))
        if path=='spaces':return {'spaces':self.spaces}
        if path.startswith('diagnostic'):return {'ok':True,'label':'Tout va bien','findings':[],'generated_at':time.time()}
        return {'projects':[{'id':'app','tasks':[{'id':7,'status':self.external_status,'updated_at':time.time()}]}],'metrics':{'last':self.metrics}}
    def generate(self,user,body):self.calls.append(('generate',user,body));return {'text':'Réponse de réflexion.'}
    def mission(self,user,body):self.calls.append(('mission',user,body));return {'task_id':7}


class TestAssistant(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.h=Host(Path(self.tmp.name)/'test.sqlite');self.s=Service(self.h)
    def tearDown(self):
        time.sleep(.02);self.tmp.cleanup()
    def qualify(self,user='alice',intent='explore',project='app'):
        self.h.suggestion.update(intent=intent,project=project)
        return self.s.qualify(user,{'message':'Améliorer cette page','workspace':{'attachments':[]}})
    def submit(self,q,user='alice',intent='explore',project='app'):
        return self.s.submit(user,{'request_id':q['request_id'],'answers':{'intent':intent,'project':project},'confirmed':True})
    def wait(self):
        for _ in range(100):
            v=self.s.tasks('alice')['items']
            if v and v[0]['status']!='running':return v[0]
            time.sleep(.01)
        self.fail('worker did not finish')
    def test_questions_and_llm_has_no_execution_tools(self):
        q=self.qualify();self.assertEqual(len(q['questions']),2)
        payload=next(c[2] for c in self.h.calls if c[0]=='provider')
        self.assertNotIn('tools',payload)
        self.assertEqual(q['choices'],{'intent':'explore','project':'app'})
    def test_model_cannot_invent_scope_or_authority(self):
        q=self.qualify(intent='shell',project='/root')
        self.assertEqual(q['choices'],{'intent':'explore','project':'general'})
        self.assertFalse(any(c[0]=='mission' for c in self.h.calls))
    def test_owner_scope_and_no_replay_with_changed_answers(self):
        q=self.qualify()
        with self.assertRaises(Problem) as e:self.submit(q,user='bob')
        self.assertEqual(e.exception.status,404)
        first=self.submit(q);self.wait()
        again=self.submit(q)
        self.assertEqual(first['task']['id'],again['task']['id'])
        self.assertEqual(sum(c[0]=='generate' for c in self.h.calls),1)
        with self.assertRaises(Problem) as e:self.submit(q,intent='production')
        self.assertEqual(e.exception.status,409)
        self.assertEqual(self.s.tasks('bob')['items'],[])
    def test_confirmation_and_maintenance_guard(self):
        q=self.qualify()
        with self.assertRaises(Problem):self.s.submit('alice',{'request_id':q['request_id'],'answers':q['choices']})
        self.h.reserved=True
        with self.assertRaises(Problem) as e:self.submit(q)
        self.assertEqual(e.exception.status,409)
        self.assertEqual(self.s.tasks('alice')['items'],[])
    def test_project_removed_after_qualification(self):
        q=self.qualify();self.h.spaces=[]
        with self.assertRaises(Problem) as e:self.submit(q)
        self.assertEqual(e.exception.status,400)
    def test_protected_project_never_calls_mission(self):
        q=self.qualify(intent='production',project='fidia-horizon')
        self.submit(q,intent='production',project='fidia-horizon');task=self.wait()
        self.assertEqual(task['status'],'needs_attention')
        self.assertFalse(any(c[0]=='mission' for c in self.h.calls))
    def test_verify_uses_existing_read_only_no_test_endpoint(self):
        q=self.qualify(intent='verify');self.submit(q,intent='verify');task=self.wait()
        self.assertEqual(task['status'],'done')
        self.assertIn(('get','diagnostic?tests=0'),self.h.calls)
        self.assertFalse(any(c[0]=='mission' for c in self.h.calls))
    def test_external_queue_not_misreported_as_done(self):
        q=self.qualify(intent='production');self.submit(q,intent='production');task=self.wait()
        self.assertEqual(task['status'],'queued');self.assertIsNone(task['elapsed_seconds'])
        self.assertEqual(task['result']['publication'],'not_published')
        self.h.external_status='done'
        self.h.metrics=[{'project':'app','task_id':7,'outcome':'done','duration_s':12.5}]
        task=self.s.tasks('alice')['items'][0]
        self.assertEqual(task['status'],'done');self.assertIsNone(task['elapsed_seconds'])
        self.assertIn('reste à confirmer',task['result']['text'])
    def test_estimates_use_user_measured_history_median(self):
        self.assertIn('Première estimation',self.s.estimate('alice','verify')[1])
        for n in (10,100,12):self.s._record('alice','verify',n)
        self.assertEqual(self.s.estimate('alice','verify')[0],12)
        self.assertIn('Première estimation',self.s.estimate('bob','verify')[1])
    def test_restart_never_reexecutes_uncertain_work(self):
        q=self.qualify()
        with patch('assistant.threading.Thread'):
            self.submit(q)
        new=Service(self.h)
        self.assertEqual(new.tasks('alice')['items'][0]['status'],'needs_attention')
        self.assertIsNone(new.tasks('alice')['items'][0]['elapsed_seconds'])
        self.assertFalse(any(c[0]=='mission' for c in self.h.calls))
    def test_trusted_callback_is_only_hook_for_protected_operation(self):
        self.h.assistant_execute=lambda user,request: {'text':'Import contrôlé','status':'done'}
        q=self.qualify(intent='production',project='fidia-horizon')
        self.submit(q,intent='production',project='fidia-horizon');task=self.wait()
        self.assertEqual(task['result']['text'],'Import contrôlé')
        self.assertFalse(any(c[0]=='mission' for c in self.h.calls))
    def test_failed_provider_does_not_save_executable_request(self):
        self.h.provider=lambda *a:{'candidates':[{'content':{'parts':[{'text':'[]'}]}}]}
        with self.assertRaises(Problem) as e:self.qualify()
        self.assertEqual(e.exception.status,502)
        with self.h.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM assistant_requests').fetchone()[0],0)

    def test_create_project_is_explicit_and_never_uses_model_commands(self):
        q=self.qualify(intent='production',project='new_project')
        posts=[]
        def post(path,payload):
            posts.append((path,payload))
            return {'ok':True,'project':{'id':payload['project_id'],'task_ids':[9]}}
        self.s._post=post
        self.submit(q,intent='production',project='new_project');task=self.wait()
        self.assertEqual(task['status'],'queued')
        self.assertTrue(task['project'].startswith('studio-'))
        self.assertEqual(posts[0][0],'autopilot/projects')
        self.assertEqual(set(posts[0][1]),{'project_id','title','goal','tasks'})
        self.assertEqual(len(posts[0][1]['tasks']),1)
        self.assertNotIn('verify_cmd',posts[0][1])
    def test_runner_starts_only_exclusive_selected_work(self):
        calls=[]
        self.s._post=lambda path,payload:calls.append((path,payload)) or {'ok':True}
        self.h.brain_get=lambda path:{'runner':{'state':'arrêté','pid':None,'sacred':{'inside':False}},
            'projects':[{'id':'app','counts':{'pending':1},'tasks':[{'id':7,'status':'pending'}]}]}
        out=self.s._start_if_exclusive('app',7)
        self.assertIn('démarre',out)
        self.assertEqual(calls,[('autopilot/control',{'action':'start','project_id':'app'})])
        calls.clear()
        self.h.brain_get=lambda path:{'runner':{'state':'arrêté'},
            'projects':[{'id':'app','tasks':[{'id':7,'status':'pending'},{'id':6,'status':'pending'}]}]}
        self.s._start_if_exclusive('app',7)
        self.assertEqual(calls,[])
        self.h.brain_get=lambda path:{'runner':{'state':'actif','pid':123},
            'projects':[{'id':'app','counts':{'pending':1},'tasks':[{'id':7,'status':'pending'}]}]}
        self.s._start_if_exclusive('app',7)
        self.assertEqual(calls,[])
        self.h.brain_get=lambda path:{'runner':{'state':'arrêté'},
            'projects':[{'id':'app','counts':{'pending':2},'tasks':[{'id':7,'status':'pending'}]}]}
        self.s._start_if_exclusive('app',7)
        self.assertEqual(calls,[])  # A second pending item may be outside the API's 50 visible rows.
    def test_execution_failure_is_not_false_success(self):
        self.h.assistant_execute=lambda user,request: {'text':'Import non confirmé','status':'attention'}
        q=self.qualify(intent='production',project='fidia-horizon')
        self.submit(q,intent='production',project='fidia-horizon')
        self.assertEqual(self.wait()['status'],'needs_attention')
    def test_retry_after_start_failure_does_not_duplicate_mission(self):
        self.s._start_if_exclusive=lambda *a:'Le travail reste en attente.'
        q=self.qualify(intent='production');first=self.submit(q,intent='production');self.wait()
        second=self.submit(q,intent='production')
        self.assertEqual(first['task']['id'],second['task']['id'])
        self.assertEqual(sum(c[0]=='mission' for c in self.h.calls),1)
    def test_bounded_post_rejects_untrusted_endpoint(self):
        with self.assertRaises(Problem):self.s._post('http://evil.example',{})

    def test_project_id_respects_real_registry_40_char_limit(self):
        q=self.qualify(intent='production',project='new_project')
        with self.h.db() as c:
            row=c.execute('SELECT payload FROM assistant_requests WHERE id=?',(q['request_id'],)).fetchone()
            payload=json.loads(row['payload']);payload['title']='Une très longue application avec un intitulé métier détaillé dépassant quarante lettres'
            c.execute('UPDATE assistant_requests SET payload=? WHERE id=?',(json.dumps(payload),q['request_id']))
        sent=[]
        def post(path,payload):
            sent.append(payload)
            self.assertRegex(payload['project_id'],r'^[a-z][a-z0-9-]{1,39}$')
            return {'ok':True,'project':{'id':payload['project_id'],'task_ids':[9]}}
        self.s._post=post
        self.submit(q,intent='production',project='new_project');task=self.wait()
        self.assertEqual(task['status'],'queued')
        self.assertLessEqual(len(sent[0]['project_id']),40)
    def test_legacy_time_fields_are_robust_without_fabrication(self):
        self.assertIsNone(_iso('not-a-date'))
        self.assertIsNone(_iso(float('nan')))
        self.assertIsNone(_iso('2026-12-16T18:00:00'))
        self.assertEqual(_iso('2026-12-16T19:00:00+01:00'),'2026-12-16T18:00:00+00:00')
        q=self.qualify(intent='production');self.submit(q,intent='production');self.wait()
        self.h.external_status='done'
        self.h.brain_get=lambda path:{'projects':[{'id':'app','tasks':[{'id':7,'status':'done','updated_at':'2026-12-16T19:00:00+01:00'}]}]}
        task=self.s.tasks('alice')['items'][0]
        self.assertEqual(task['finished_at'],'2026-12-16T18:00:00+00:00')
        self.assertIsNone(task['elapsed_seconds'])

    def test_external_duration_includes_checks_only_when_start_observed(self):
        q=self.qualify(intent='production');self.submit(q,intent='production');self.wait()
        base=time.time()-100
        self.h.brain_get=lambda path:{'projects':[{'id':'app','tasks':[{'id':7,'status':'running','updated_at':base}]}]}
        running=self.s.tasks('alice')['items'][0]
        self.assertAlmostEqual(running['elapsed_seconds'],100,delta=2)
        self.h.brain_get=lambda path:{'projects':[{'id':'app','tasks':[{'id':7,'status':'done','updated_at':base+75}]}],
            'metrics':{'last':[{'project':'app','task_id':7,'outcome':'done','duration_s':12}]}}
        done=self.s.tasks('alice')['items'][0]
        self.assertEqual(done['elapsed_seconds'],75)

if __name__=='__main__':unittest.main()
