from __future__ import annotations
import argparse, base64, io, json, logging, mimetypes, secrets, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse,parse_qs
from core import Workbench, VERSION, batch_of, person_of, ensure, uid

ROOT=Path(__file__).resolve().parent

def make_server(data,host='127.0.0.1',port=8769,start_worker=True):
    ensure(host in ['127.0.0.1','localhost'],'工作台仅监听本机地址')
    app=Workbench(data);token=secrets.token_urlsafe(32)
    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.1'
        def log_message(self,fmt,*args):logging.info(fmt,*args)
        def send(self,status,body,kind='application/json; charset=utf-8',headers=None):
            if isinstance(body,(dict,list)):body=json.dumps(body,ensure_ascii=False).encode()
            elif isinstance(body,str):body=body.encode('utf-8')
            self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Security-Policy',"default-src 'self'; img-src 'self' data: blob:; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
            for k,v in (headers or {}).items():self.send_header(k,v)
            self.end_headers()
            try:self.wfile.write(body)
            except (BrokenPipeError,ConnectionResetError):pass
        def allowed_host(self):
            actual=self.headers.get('Host','').split(':')[0]
            return actual in ['127.0.0.1','localhost']
        def do_GET(self):
            if not self.allowed_host():return self.send(403,{'error':'只允许本机访问'})
            parsed=urlparse(self.path);path=parsed.path;query=parse_qs(parsed.query)
            try:
                if path=='/api/health':return self.send(200,{'ok':True,'application':'face-workbench','version':VERSION,'data_directory':str(app.store.root)})
                if path=='/api/state':return self.send(200,app.public())
                if path.startswith('/media/'):
                    identifier=path.split('/')[-1];state=app.store.read();ensure(identifier in state['assets'],'素材不存在');item=state['assets'][identifier]
                    file=app.store.path(item['thumb'] if query.get('thumb') else item['file']);return self.send(200,file.read_bytes(),mimetypes.guess_type(file.name)[0] or 'application/octet-stream')
                if path.startswith('/preview/'):
                    parts=path.strip('/').split('/');ensure(len(parts)==3,'预览路径无效');im=app.preview(parts[1],parts[2],query.get('candidate',[None])[0],query.get('focus',['0'])[0]=='1');im.thumbnail((1200,1200));buf=io.BytesIO();im.save(buf,format='JPEG',quality=91);return self.send(200,buf.getvalue(),'image/jpeg')
                if path.startswith('/download/'):
                    job_id=path.split('/')[-1];state=app.store.read();export=next((e for b in state['batches'] for e in b['exports'] if e['id']==job_id),None);ensure(export is not None,'导出文件不存在');file=app.store.path(export['file']);return self.send(200,file.read_bytes(),'application/zip',{'Content-Disposition':'attachment; filename="face-workbench-export.zip"'})
                if path.startswith('/request/'):
                    job_id=path.split('/')[-1];request=app.write_request(job_id);return self.send(200,request,headers={'Content-Disposition':'attachment; filename="'+job_id+'.json"'})
                if path.startswith('/batch-request/'):
                    batch_id=path.split('/')[-1];s=app.store.read();b=batch_of(s,batch_id)
                    jobs=[app.write_request(j['id']) for j in s['jobs'] if j['batch']==batch_id and j['kind']=='generate' and j['status'] in ['queued','waiting_identity','interrupted','failed']]
                    return self.send(200,{'type':'face-workbench-batch','version':1,'batch':b['name'],'data_directory':str(app.store.root),'candidate_slots':4,'jobs':jobs,'instructions':'请使用已授权图像编辑工具处理真实任务，通过worker_cli.py claim/complete逐项回填；没有已通过的A身份基准时先完成人工身份与姿态复核。'},headers={'Content-Disposition':'attachment; filename="face-generation-batch.json"'})
                if path=='/':
                    html=(ROOT/'static/index.html').read_text(encoding='utf-8').replace('__SESSION_TOKEN__',token);return self.send(200,html,'text/html; charset=utf-8')
                if path in ['/app.js','/styles.css','/readability.css']:
                    file=ROOT/'static'/path[1:];return self.send(200,file.read_bytes(),'text/javascript; charset=utf-8' if path.endswith('.js') else 'text/css; charset=utf-8')
                self.send(404,{'error':'页面不存在'})
            except (ValueError,KeyError,StopIteration) as e:self.send(400,{'error':str(e) or '记录不存在'})
            except Exception as e:logging.exception('GET failed');self.send(500,{'error':type(e).__name__+': '+str(e)[:250]})
        def do_POST(self):
            if not self.allowed_host():return self.send(403,{'error':'只允许本机访问'})
            origin=self.headers.get('Origin','');expected={'http://127.0.0.1:'+str(self.server.server_port),'http://localhost:'+str(self.server.server_port)}
            if self.headers.get('X-Workbench-Token')!=token or (origin and origin not in expected):return self.send(403,{'error':'请求来源无效，请刷新工作台'})
            try:
                length=int(self.headers.get('Content-Length',0));ensure(0<length<=100*1024*1024,'请求体大小不正确');data=json.loads(self.rfile.read(length));action=data.get('action');b=data.get('batch');p=data.get('person');result={}
                if action=='create_batch':result={'batch':app.create_batch(data.get('name','新建换脸批次'))}
                elif action=='import_folder':result=app.import_folder(b,data['path'],data['kind'])
                elif action=='add_person':result={'person':app.add_person(b,data['scene'],data.get('crop'))}
                elif action=='group':result=app.save_group(b,data['name'],data['refs'],data.get('group_id'))
                elif action in ['mapping_draft','mapping_confirm']:app.save_mapping(b,data['choices'],action=='mapping_confirm')
                elif action=='scope':app.save_scope(b,p,data)
                elif action=='plan':result=app.plan(b,data.get('person'),data.get('repair'))
                elif action=='review':result=app.review(b,data['candidate'],data)
                elif action=='job':app.job_action(data['job'],data['operation'])
                elif action=='export':result={'job':app.enqueue_export(b,bool(data.get('allow_draft')))}
                elif action=='settings':app.save_settings(data)
                elif action=='effects':
                    effects=data['effects'];ensure([e['id'] for e in effects]==list('ABCD'),'需要A/B/C/D四种效果')
                    ensure(all(e.get('name','').strip() and e.get('prompt','').strip() for e in effects),'每种效果需要名称与描述')
                    def update(s):
                        bb=batch_of(s,b);old={e['id']:e for e in bb['effects']};bb['effects']=effects
                        for pp in bb['people']:
                            for c in pp['candidates']:
                                if old.get(c['effect'])!=next(e for e in effects if e['id']==c['effect']):c['stale']=True;pp['selected']=None
                    app.store.change(update)
                elif action=='import_candidate':
                    job=data['job']
                    if data.get('bytes'):
                        blob=base64.b64decode(data['bytes'],validate=True);ensure(len(blob)<=70*1024*1024,'图片超过70MB');from PIL import Image
                        im=Image.open(io.BytesIO(blob));im.load();file=app.store.path('derived/'+uid('upload_')+'.png');im.save(file)
                    else:file=Path(data['path']).resolve()
                    result={'candidate':app.complete(job,file)}
                elif action=='claim':result=app.claim(data.get('job')) or {}
                elif action=='shutdown':
                    app.stop.set();threading.Thread(target=self.server.shutdown,daemon=True).start();result={'message':'后台已停止'}
                else:raise ValueError('未知操作')
                self.send(200,{'ok':True,**(result or {})})
            except (ValueError,KeyError,StopIteration) as e:self.send(400,{'error':str(e) or '记录不存在'})
            except Exception as e:logging.exception('POST failed');self.send(500,{'error':type(e).__name__+': '+str(e)[:250]})
    server=ThreadingHTTPServer((host,port),Handler);server.daemon_threads=True;server.app=app;server.token=token
    if start_worker:app.start_worker()
    return server

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--data',default=str(ROOT/'data'));parser.add_argument('--port',type=int,default=8769);args=parser.parse_args()
    data=Path(args.data);(data/'logs').mkdir(parents=True,exist_ok=True);logging.basicConfig(filename=data/'logs/server.log',level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    server=make_server(data,port=args.port)
    (data/'server.json').write_text(json.dumps({'url':'http://127.0.0.1:'+str(server.server_port),'pid':__import__('os').getpid(),'version':VERSION}),encoding='utf-8')
    try:server.serve_forever(poll_interval=.3)
    finally:
        server.app.stop.set();server.server_close()

if __name__=='__main__':main()
