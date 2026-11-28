import base64,io,json,os,sys,tempfile,threading,unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from unittest.mock import patch
from PIL import Image
sys.path.insert(0,str(Path(__file__).resolve().parent))
import test_workbench as fixtures
from core import Workbench,batch_of,person_of,CHECKS

class ProviderTests(unittest.TestCase):
    """Adds an isolated HTTP contract test. Does not call a real AI provider."""
    setUp=fixtures.WorkflowTests.setUp
    tearDown=fixtures.WorkflowTests.tearDown
    @unittest.skipUnless(os.name=='nt','Windows DPAPI only')
    def test_saved_key_uses_windows_encryption_and_never_returns_plaintext(self):
        marker='not-a-real-key-for-local-test';self.app.save_settings({'key':marker});self.assertEqual(self.app.get_key(),marker)
        self.assertNotIn(marker.encode(),(self.app.store.root/'provider-key.bin').read_bytes());self.assertNotIn(marker,json.dumps(self.app.public()))
    def test_http_contract_keeps_results_pending_review(self):
        response_image=Image.new('RGB',(130,150),(140,180,150));buf=io.BytesIO();response_image.save(buf,format='PNG');payload={'data':[{'b64_json':base64.b64encode(buf.getvalue()).decode()}]};captured={}
        class Fake(BaseHTTPRequestHandler):
            def do_POST(self):
                captured['body']=self.rfile.read(int(self.headers['Content-Length']));captured['authorization']=self.headers.get('Authorization');body=json.dumps(payload).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
            def log_message(self,*a):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Fake);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            self.app.save_settings({'provider':'http','model':'contract-test','endpoint':'http://127.0.0.1:'+str(server.server_port)+'/images/edits'})
            self.app.plan(self.b);job=self.app.claim(provider='http')
            with patch.dict(os.environ,{'FACE_WORKBENCH_API_KEY':'fake-contract-key'}):self.app.generate_http(job)
            state=self.app.store.read();completed=next(j for j in state['jobs'] if j['id']==job['id']);self.assertEqual(completed['status'],'done')
            person=person_of(batch_of(state,self.b),job['person']);self.assertTrue(all(v=='pending' for v in person['candidates'][0]['checks'].values()))
            self.assertIn(b'name="mask"',captured['body']);self.assertGreaterEqual(captured['body'].count(b'name="image[]"'),2);self.assertEqual(captured['authorization'],'Bearer fake-contract-key')
            self.assertNotIn('fake-contract-key',json.dumps(self.app.public()))
        finally:server.shutdown();server.server_close();thread.join(2)
    def test_expression_jobs_wait_for_identity_then_share_basis(self):
        self.app.plan(self.b);jobs=self.app.store.read()['jobs'];self.assertEqual(len([j for j in jobs if j['status']=='waiting_identity']),6)
        a=next(j for j in jobs if j['person']==self.p1 and j['effect']=='A');file=self.root/'identity.png';Image.new('RGB',(130,150),(160,120,100)).save(file);cid=self.app.complete(a['id'],file)
        self.app.review(self.b,cid,{'checks':{k:'pass' for k in CHECKS},'select':True});jobs=[j for j in self.app.store.read()['jobs'] if j['person']==self.p1 and j['effect']!='A'];self.assertTrue(all(j['status']=='queued' for j in jobs));self.assertEqual(len({j['identity_basis_asset'] for j in jobs}),1);self.assertTrue(self.app.write_request(jobs[0]['id'])['identity_basis_path'])
    def test_retry_cannot_bypass_identity_gate(self):
        self.app.plan(self.b);j=next(j for j in self.app.store.read()['jobs'] if j['effect']=='B');self.app.job_action(j['id'],'retry')
        self.assertIsNone(self.app.claim(j['id']));current=next(x for x in self.app.store.read()['jobs'] if x['id']==j['id']);self.assertEqual(current['status'],'waiting_identity')

if __name__=='__main__':unittest.main(verbosity=2)
