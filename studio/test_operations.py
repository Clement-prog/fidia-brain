import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import operations as o

class Problem(Exception):
    def __init__(self, status, message): self.status=status; super().__init__(message)

class OperationsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.host=SimpleNamespace(STATE=Path(self.tmp.name), Problem=Problem,
            clean_workspace=lambda w: {'attachments': w.get('attachments',[])}, outside_reserved=lambda:3600)
        self.op=o.Operations(self.host)
        self.req={'intent':'production','project':'fidia-horizon','message':'Importer Equity GPS','workspace':{}}
        self.c={'raw':b'validated fixture','sha256':'a'*64,'date':'2026-12-01','name':'fixture.xlsx'}
    def tearDown(self): self.tmp.cleanup()
    def test_exploration_never_imports(self):
        for intent in ('explore','verify'):
            with patch.object(self.op,'candidate') as candidate:
                self.assertIsNone(self.op.execute('alice',{**self.req,'intent':intent}))
                candidate.assert_not_called()
    def test_explicit_target_and_file_required(self):
        self.assertIsNone(self.op.candidate('alice',{**self.req,'project':'oral-trainer'}))
        with self.assertRaises(Problem):self.op.candidate('alice',self.req)
    def test_file_bound_to_authenticated_owner(self):
        from attachments import Store,AttachmentError
        a=Store(self.host.STATE,'alice').upload(io.BytesIO(b'invalid'),7,'Equity_GPS.xlsx')
        with self.assertRaises(AttachmentError):self.op.candidate('bob',{**self.req,'workspace':{'attachments':[a['id']]}})
        with self.assertRaises(Problem):self.op.candidate('alice',{**self.req,'workspace':{'attachments':[a['id']]}})
    def test_reserved_slot_before_mutation(self):
        self.host.outside_reserved=lambda:300
        with patch.object(self.op,'candidate',return_value=self.c), patch.object(o.urllib.request,'urlopen') as network:
            with self.assertRaises(Problem):self.op.execute('alice',self.req)
            network.assert_not_called()
    def test_duplicate_is_read_only(self):
        with patch.object(self.op,'candidate',return_value=self.c),patch.object(self.op,'latest',return_value={'workbook_sha256':'a'*64}),patch.object(o.urllib.request,'urlopen') as network:
            self.assertEqual(self.op.execute('alice',self.req)['status'],'done');network.assert_not_called()
    def test_old_file_does_not_replace_newer(self):
        with patch.object(self.op,'candidate',return_value=self.c),patch.object(self.op,'latest',return_value={'as_of':'2026-12-02'}),patch.object(o.urllib.request,'urlopen') as network:
            with self.assertRaises(Problem):self.op.execute('alice',self.req)
            network.assert_not_called()
    def test_existing_atomic_intake_and_receipt(self):
        with patch.object(self.op,'candidate',return_value=self.c),patch.object(self.op,'latest',side_effect=[{'as_of':'2026-11-27'},{'workbook_sha256':'a'*64}]),patch.object(o.time,'sleep'),patch.object(o.urllib.request,'urlopen',return_value=io.BytesIO((' {"ok":true,"mode":"egps","sha256":"'+'a'*64+'"}').encode())) as network:
            out=self.op.execute('alice',self.req)
            self.assertEqual(out['status'],'done');self.assertEqual(network.call_count,1)
            req=network.call_args.args[0]
            self.assertEqual(req.full_url,'http://127.0.0.1:9144/brain/api/upload')
            self.assertEqual(req.get_header('X-upload-mode'),'chat')
            self.assertEqual(req.data,self.c['raw'])
    def test_uncertain_upload_never_retried_or_claimed_success(self):
        with patch.object(self.op,'candidate',return_value=self.c),patch.object(self.op,'latest',return_value={}),patch.object(o.urllib.request,'urlopen',side_effect=OSError) as network:
            self.assertEqual(self.op.execute('alice',self.req)['status'],'attention')
            self.assertEqual(network.call_count,1)

if __name__=='__main__':unittest.main()
