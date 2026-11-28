"""Local Ark protocol fixtures only; these are not live Seedream image tests."""
import base64,io,json,os,sys,threading,time,unittest
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from PIL import Image
sys.path.insert(0,str(Path(__file__).resolve().parent))
import test_workbench as fixtures
from core import batch_of,person_of
from seedream import MODEL,ENDPOINT,build_payload,output_size,generate,validate_endpoint,download_image


class SeedreamTests(unittest.TestCase):
    setUp=fixtures.WorkflowTests.setUp
    tearDown=fixtures.WorkflowTests.tearDown

    def fake_server(self,status=200,body=None):
        captured=[];fixture=io.BytesIO();Image.new('RGB',(130,150),(90,170,130)).save(fixture,format='PNG')
        body=body if body is not None else {'model':MODEL,'data':[{'b64_json':base64.b64encode(fixture.getvalue()).decode()}],'usage':{'generated_images':1}}
        class Fake(BaseHTTPRequestHandler):
            def do_POST(self):
                captured.append({'path':self.path,'body':json.loads(self.rfile.read(int(self.headers['Content-Length']))),'authorization':self.headers.get('Authorization'),'type':self.headers.get('Content-Type')})
                content=json.dumps(body).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('x-tt-logid','local-fixture-request');self.send_header('Content-Length',str(len(content)));self.end_headers();self.wfile.write(content)
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Fake);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(thread.join,2);self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        return 'http://127.0.0.1:'+str(server.server_port)+'/images/generations',captured

    def configure(self,endpoint=None,**extra):
        self.app.save_settings({'provider':'seedream','endpoint':endpoint or ENDPOINT,'model':MODEL,'resolution':'2K',**extra})

    def test_seedream_defaults_and_provider_keys_are_isolated(self):
        self.configure();self.assertEqual(self.app.store.read()['settings']['model'],MODEL)
        with patch.dict(os.environ,{'FACE_WORKBENCH_API_KEY':'other-service-key','OPENAI_API_KEY':'other-key','ARK_API_KEY':'','FACE_WORKBENCH_SEEDREAM_API_KEY':''}):
            self.assertFalse(self.app.get_key('seedream'));self.assertFalse(self.app.public()['settings']['key_set'])
        with patch.dict(os.environ,{'ARK_API_KEY':'fixture-ark-key'}):self.assertEqual(self.app.get_key('seedream'),'fixture-ark-key')

    @unittest.skipUnless(os.name=='nt','Windows encryption')
    def test_seedream_saved_secret_does_not_overwrite_other_service(self):
        self.app.save_settings({'key':'generic-fixture-key'});self.configure();self.app.save_settings({'key':'ark-fixture-key'})
        self.assertEqual(self.app.get_key('seedream'),'ark-fixture-key');self.assertEqual(self.app.get_key('http'),'generic-fixture-key')
        self.assertNotIn(b'ark-fixture-key',(self.app.store.root/'seedream-key.bin').read_bytes());self.assertNotIn('ark-fixture-key',json.dumps(self.app.public()))

    def test_json_images_contract_and_real_result_import(self):
        endpoint,captured=self.fake_server();self.configure(endpoint);self.app.plan(self.b);task=self.app.claim(provider='seedream')
        with patch.dict(os.environ,{'ARK_API_KEY':'local-not-a-real-key'}):self.app.generate_seedream(task)
        sent=captured[0];self.assertEqual(sent['type'],'application/json');self.assertEqual(sent['authorization'],'Bearer local-not-a-real-key')
        self.assertEqual(sent['body']['model'],MODEL);self.assertEqual(len(sent['body']['image']),2);self.assertTrue(all(x.startswith('data:image/png;base64,') for x in sent['body']['image']))
        self.assertNotIn('mask',sent['body']);self.assertNotIn('n',sent['body']);self.assertNotIn('stream',sent['body']);self.assertNotIn('sequential_image_generation',sent['body'])
        self.assertEqual(sent['body']['response_format'],'b64_json');self.assertEqual(sent['body']['background'],'opaque');self.assertTrue(sent['body']['watermark'])
        state=self.app.store.read();job=next(j for j in state['jobs'] if j['id']==task['id']);self.assertEqual(job['status'],'done');self.assertEqual(job['provider_receipt']['request_id'],'local-fixture-request')
        p=person_of(batch_of(state,self.b),task['person']);candidate=p['candidates'][0];self.assertTrue(all(v=='pending' for v in candidate['checks'].values()));self.assertIn('Seedream',candidate['origin']);self.assertIsNone(p['selected'])
        self.assertNotIn('local-not-a-real-key',json.dumps(state))

    def test_background_worker_generates_without_codex_claim_or_import(self):
        endpoint,captured=self.fake_server();self.configure(endpoint);self.app.plan(self.b)
        with patch.dict(os.environ,{'ARK_API_KEY':'worker-fixture-key'}):
            self.app.start_worker()
            deadline=time.monotonic()+6
            while time.monotonic()<deadline:
                jobs=self.app.store.read()['jobs']
                if sum(j['status']=='done' for j in jobs)==2:break
                time.sleep(.1)
            self.app.stop.set();self.app.worker.join(2)
        jobs=self.app.store.read()['jobs'];self.assertEqual(sum(j['status']=='done' for j in jobs),2);self.assertEqual(len(captured),2);self.assertEqual(sum(j['status']=='waiting_identity' for j in jobs),6)

    def test_missing_key_waits_without_network_or_attempts(self):
        self.configure();self.app.plan(self.b)
        with patch.dict(os.environ,{'ARK_API_KEY':'','FACE_WORKBENCH_SEEDREAM_API_KEY':'','OPENAI_API_KEY':'other-service-key'}),patch('seedream.requests.post') as network:
            self.app.start_worker();time.sleep(.9);self.app.stop.set();self.app.worker.join(2);network.assert_not_called()
            self.assertEqual(self.app.public()['settings']['service_state'],'missing_key')
        self.assertTrue(all(j['attempts']==0 for j in self.app.store.read()['jobs']))

    def test_new_plan_replaces_only_unsent_old_provider_tasks(self):
        self.app.plan(self.b);old=self.app.store.read()['jobs'];self.app.claim(old[0]['id']);self.configure();self.app.plan(self.b)
        jobs=self.app.store.read()['jobs'];old_current=[j for j in jobs if j['snapshot']['provider']=='codex']
        self.assertEqual(old_current[0]['status'],'running');self.assertTrue(all(j['status']=='stale' for j in old_current[1:]));self.assertEqual(sum(j['snapshot']['provider']=='seedream' for j in jobs),8)
        self.assertEqual(len(self.app.plan(self.b)['created']),0)

    def test_model_or_resolution_changes_invalidate_saved_seedream_plan(self):
        self.configure();self.app.plan(self.b);self.app.save_settings({'resolution':'1K'})
        self.assertIsNone(self.app.claim(provider='seedream'));self.assertEqual(self.app.store.read()['jobs'][0]['status'],'stale')

    def test_reference_count_and_aspect_ratio_fail_before_request(self):
        self.configure();self.app.plan(self.b);task=self.app.claim(provider='seedream');task['reference_paths']*=10
        with patch('seedream.requests.post') as network:
            self.assertRaisesRegex(ValueError,'10',generate,task,task['snapshot'],'fake-key');network.assert_not_called()
        for ratio in [(130,150),(1230,1240),(16,1),(1,16)]:
            w,h=map(int,output_size(ratio).split('x'));self.assertGreaterEqual(w*h,921600);self.assertAlmostEqual(w/h,ratio[0]/ratio[1],delta=.02)
        self.assertRaises(ValueError,output_size,(32,1024));self.assertRaises(ValueError,validate_endpoint,'https://other-provider.example/images/generations')

    def test_http_errors_show_actionable_message_and_never_echo_key(self):
        endpoint,_=self.fake_server(401,{'error':{'code':'AuthenticationError','message':'Bearer secret-fixture-key'}});self.configure(endpoint);self.app.plan(self.b);task=self.app.claim(provider='seedream')
        with self.assertRaises(ValueError) as error:generate(task,task['snapshot'],'secret-fixture-key')
        self.assertIn('401',str(error.exception));self.assertIn('API Key',str(error.exception));self.assertNotIn('secret-fixture-key',str(error.exception))

    def test_malformed_success_is_not_marked_complete(self):
        endpoint,_=self.fake_server(body={'data':[]});self.configure(endpoint);self.app.plan(self.b);task=self.app.claim(provider='seedream')
        with self.assertRaises(ValueError):generate(task,task['snapshot'],'fake-key')
        self.assertEqual(next(j for j in self.app.store.read()['jobs'] if j['id']==task['id'])['status'],'running')

    def test_url_result_download_never_forwards_api_credential(self):
        output=io.BytesIO();Image.new('RGB',(130,150),(50,100,150)).save(output,format='PNG')
        endpoint,_=self.fake_server(body={'data':[{'url':'https://fixture.example/result.png'}]});self.configure(endpoint);self.app.plan(self.b);task=self.app.claim(provider='seedream')
        class Download:
            is_redirect=False
            def raise_for_status(self):pass
            def iter_content(self,size):yield output.getvalue()
            def close(self):pass
        with patch('seedream.requests.get',return_value=Download()) as get:
            blob,receipt=generate(task,task['snapshot'],'must-not-be-forwarded')
            self.assertEqual(blob,output.getvalue());self.assertNotIn('headers',get.call_args.kwargs);self.assertEqual(receipt['output_size'],[130,150])


if __name__=='__main__':unittest.main(verbosity=2)
