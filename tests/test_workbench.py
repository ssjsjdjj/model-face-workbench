import base64,io,json,os,re,tempfile,threading,time,unittest,urllib.request,urllib.error,sys
from pathlib import Path
from PIL import Image,ImageChops
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core import Workbench,batch_of,person_of,valid_mapping,CHECKS,digest
from server import make_server
from control import health,belongs_to

class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='face-workbench-test-');self.root=Path(self.temp.name);self.app=Workbench(self.root/'data');self.b=self.app.create_batch('测试批次')
        im=Image.new('RGB',(240,180))
        for y in range(180):
            for x in range(240):im.putpixel((x,y),((x*3)%255,(y*5)%255,(x+y)%255))
        im.save(self.root/'source.png');Image.new('RGB',(100,120),(100,90,80)).save(self.root/'r1.png');Image.new('RGB',(100,120),(80,90,100)).save(self.root/'r2.png')
        self.scene=self.app.store.asset(self.root/'source.png','scene');self.r1=self.app.store.asset(self.root/'r1.png');self.r2=self.app.store.asset(self.root/'r2.png')
        def init(s):b=batch_of(s,self.b);b['scenes']=[self.scene];b['references']=[self.r1,self.r2]
        self.app.store.change(init)
        self.p1=self.app.add_person(self.b,self.scene,[10,10,140,160]);self.p2=self.app.add_person(self.b,self.scene,[90,10,220,160])
        self.app.save_scope(self.b,self.p1,{'polygon':[[82,35],[112,35],[112,110],[82,110]],'feather':0,'confirmed':True})
        self.app.save_scope(self.b,self.p2,{'polygon':[[52,35],[90,35],[90,110],[52,110]],'feather':0,'confirmed':True})
        self.g=self.app.save_group(self.b,'一组',[self.r1])
        self.app.save_mapping(self.b,{self.p1:'group:'+self.g['id'],self.p2:'ref:'+self.r2},True)
    def tearDown(self):self.app.stop.set();self.temp.cleanup()
    def test_four_effects_idempotent_and_persisted(self):
        plan=self.app.plan(self.b);self.assertEqual(len(plan['created']),8);self.assertEqual(len(self.app.plan(self.b)['created']),0)
        reopened=Workbench(self.root/'data');self.assertEqual(len(reopened.store.read()['jobs']),8)
        request=reopened.claim();self.assertTrue(Path(request['original_path']).is_file());self.assertEqual(len(request['reference_paths']),1);self.assertIn('原图姿态',request['prompt'])
    def test_only_affected_binding_invalidates(self):
        self.app.save_group(self.b,'一组',[self.r1,self.r2],self.g['id']);s=self.app.store.read();b=batch_of(s,self.b)
        self.assertFalse(valid_mapping(s,b,person_of(b,self.p1)));self.assertTrue(valid_mapping(s,b,person_of(b,self.p2)))
        self.assertEqual([p['id'] for p in b['people']],[self.p1,self.p2]);self.assertRaises(ValueError,self.app.plan,self.b)
    def test_blank_mapping_is_draft_not_confirmation(self):
        self.app.save_mapping(self.b,{self.p1:''},False);p=person_of(batch_of(self.app.store.read(),self.b),self.p1);self.assertEqual(p['choice'],'');self.assertIsNone(p['confirmed'])
    def test_pending_result_cannot_be_silently_selected(self):
        job=self.app.plan(self.b)['created'][0];path=self.root/'candidate.png';Image.new('RGB',(130,150),(210,30,20)).save(path);candidate=self.app.complete(job,path)
        self.assertRaises(ValueError,self.app.review,self.b,candidate,{'select':True});b=batch_of(self.app.store.read(),self.b);p,c=next((p,c) for p in b['people'] for c in p['candidates'] if c['id']==candidate)
        self.assertTrue(all(v=='pending' for v in c['checks'].values()));self.assertIsNone(p['selected'])
    def test_review_keeps_prior_manual_record(self):
        job=self.app.plan(self.b)['created'][0];path=self.root/'candidate.png';Image.new('RGB',(130,150),(210,30,20)).save(path);candidate=self.app.complete(job,path)
        self.app.review(self.b,candidate,{'checks':{'identity':'fail'},'note':'第一轮'})
        c=self.app.review(self.b,candidate,{'checks':{'identity':'pass'},'note':'第二轮'})
        self.assertEqual(c['review_history'][-1]['checks']['identity'],'fail');self.assertEqual(c['review_history'][-1]['note'],'第一轮');self.assertEqual(c['review_source'],'manual')
    def test_inflight_result_is_stale_after_mask_change(self):
        self.app.plan(self.b);job=self.app.claim();file=self.root/'candidate.png';Image.new('RGB',(130,150),(210,30,20)).save(file)
        self.app.save_scope(self.b,job['person'],{'polygon':[[40,30],[100,30],[100,100],[40,100]],'feather':0,'confirmed':True})
        cid=self.app.complete(job['id'],file);p=person_of(batch_of(self.app.store.read(),self.b),job['person']);c=next(c for c in p['candidates'] if c['id']==cid)
        self.assertTrue(c['stale']);self.assertRaises(ValueError,self.app.review,self.b,cid,{'checks':{k:'pass' for k in CHECKS},'select':True})
    def test_overlapping_workspaces_preserve_both_people_and_original(self):
        jobs=self.app.plan(self.b)['created'];ids={}
        for p,color in [(self.p1,(220,20,30)),(self.p2,(20,40,220))]:
            j=next(j for j in self.app.store.read()['jobs'] if j['person']==p and j['effect']=='A');file=self.root/(p+'.png');Image.new('RGB',(130,150),color).save(file);cid=self.app.complete(j['id'],file);self.app.review(self.b,cid,{'checks':{k:'pass' for k in CHECKS},'select':True});ids[p]=cid
        source_sha=digest(self.root/'source.png');export_id=self.app.enqueue_export(self.b);job=next(j for j in self.app.store.read()['jobs'] if j['id']==export_id);records=self.app.export(job)
        self.assertEqual(records[0]['protected_changed_pixels'],0);self.assertEqual(records[0]['layers'],3);self.assertEqual(records[0]['photoshop_reopen'],'pending')
        png=Image.open(self.app.store.root/'exports'/export_id/'S001_检查.png');self.assertEqual(png.getpixel((105,70)),(220,20,30));self.assertEqual(png.getpixel((155,70)),(20,40,220));self.assertEqual(digest(self.root/'source.png'),source_sha)
        from psd_tools import PSDImage
        psd=PSDImage.open(self.app.store.root/'exports'/export_id/'S001_模特换脸.psd');self.assertTrue(list(psd)[1].has_mask());self.assertTrue(list(psd)[2].has_mask());self.assertEqual(ImageChops.difference(psd.topil(apply_icc=False).convert('RGB'),png.convert('RGB')).getbbox(),None)
    def test_restart_does_not_resubmit_running_generation(self):
        self.app.plan(self.b);j=self.app.claim();self.app.save_settings({'paused':True});reopened=Workbench(self.root/'data');reopened.start_worker();reopened.stop.set();reopened.worker.join(2)
        job=next(x for x in reopened.store.read()['jobs'] if x['id']==j['id']);self.assertEqual(job['status'],'interrupted');self.assertEqual(job['attempts'],1)
    def test_repairs_limited_including_queued_requests(self):
        self.app.plan(self.b,only_person=self.p1,repair={'effect':'A','reason':'角度1'});self.app.plan(self.b,only_person=self.p1,repair={'effect':'A','reason':'角度2'})
        self.assertRaises(ValueError,self.app.plan,self.b,self.p1,{'effect':'A','reason':'角度3'})
    def test_provider_changes_do_not_claim_codex_jobs(self):
        self.app.plan(self.b);self.assertIsNone(self.app.claim(provider='http'));self.assertIsNotNone(self.app.claim(provider='codex'))
    def test_scope_cannot_expand_outside_original_or_have_empty_mask(self):
        self.assertRaises(ValueError,self.app.save_scope,self.b,self.p1,{'crop':[-1,0,60,60]})
        self.assertRaises(ValueError,self.app.make_mask,(100,100),[[1,1],[1,1]],0)

class HttpTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.server=make_server(self.temp.name,port=0,start_worker=False);self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start();self.base='http://127.0.0.1:'+str(self.server.server_port)
    def tearDown(self):self.server.shutdown();self.server.server_close();self.thread.join(2);self.temp.cleanup()
    def test_csrf_and_host_guards(self):
        request=urllib.request.Request(self.base+'/api/action',data=json.dumps({'action':'create_batch'}).encode(),headers={'Content-Type':'application/json'})
        with self.assertRaises(urllib.error.HTTPError) as e:urllib.request.urlopen(request)
        self.assertEqual(e.exception.code,403)
        bad=urllib.request.Request(self.base+'/api/state',headers={'Host':'attacker.invalid'})
        with self.assertRaises(urllib.error.HTTPError) as e:urllib.request.urlopen(bad)
        self.assertEqual(e.exception.code,403)
        good=urllib.request.Request(self.base+'/api/action',data=json.dumps({'action':'create_batch','name':'新批次'}).encode(),headers={'Content-Type':'application/json','X-Workbench-Token':self.server.token})
        self.assertTrue(json.load(urllib.request.urlopen(good))['ok'])
    def test_static_assets_and_no_arbitrary_file_route(self):
        for path in ['/','/app.js','/styles.css','/api/health']:
            with urllib.request.urlopen(self.base+path) as r:self.assertEqual(r.status,200)
        with self.assertRaises(urllib.error.HTTPError):urllib.request.urlopen(self.base+'/media/../../private.txt')
    def test_control_identifies_only_this_workbench(self):
        status=health(self.server.server_port)
        self.assertTrue(belongs_to(status,self.temp.name));self.assertFalse(belongs_to(status,Path(self.temp.name)/'other'))
        self.assertEqual(status['application'],'face-workbench')
    def test_batch_task_file_for_empty_batch(self):
        batch=self.server.app.create_batch('批量任务接口验收')
        with urllib.request.urlopen(self.base+'/batch-request/'+batch) as response:request=json.load(response)
        self.assertEqual(request['type'],'face-workbench-batch');self.assertEqual(request['candidate_slots'],4);self.assertEqual(request['jobs'],[])

if __name__=='__main__':unittest.main(verbosity=2)
