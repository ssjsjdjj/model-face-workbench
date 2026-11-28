"""Local, persistent face-edit workflow. No desktop windows or Photoshop automation."""
from __future__ import annotations
import base64, copy, hashlib, io, json, os, secrets, shutil, sqlite3, threading, time, uuid, zipfile, mimetypes
from pathlib import Path
from contextlib import contextmanager
from PIL import Image, ImageOps, ImageDraw, ImageFilter, ImageChops

VERSION = '0.2.0'
EFFECTS = [
    {'id':'A','name':'原表情还原','prompt':'保持原图的表情和露齿程度，优先还原指定模特。'},
    {'id':'B','name':'轻微自然笑','prompt':'克制自然微笑，嘴角轻提，眼颊轻微呼应，少露齿或不露齿。'},
    {'id':'C','name':'自然露齿笑','prompt':'自然明朗的露齿笑，眼颊嘴角协调，保留年龄感和参考可见牙齿特征。'},
    {'id':'D','name':'活力笑','prompt':'有活力的开心笑，保留可见眼睛和自然口腔结构，避免夸张变形。'},
]
CHECKS = {'coverage':'五官覆盖','pose':'原图姿态','identity':'人物还原','expression':'表情与牙齿','skin':'肤色','light':'局部光影','edge':'边缘过渡','texture':'皮肤纹理'}
IMAGE_EXTS = {'.jpg','.jpeg','.png','.webp','.tif','.tiff','.bmp'}

def uid(prefix=''): return prefix + uuid.uuid4().hex[:16]
def now(): return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime())
def digest(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for part in iter(lambda:f.read(1024*1024), b''): h.update(part)
    return h.hexdigest()
def fingerprint(value): return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
def image_rgb(path):
    with Image.open(path) as im: return ImageOps.exif_transpose(im).convert('RGB')
def ensure(condition, message):
    if not condition: raise ValueError(message)

class Store:
    def __init__(self, root):
        self.root=Path(root).resolve(); self.root.mkdir(parents=True,exist_ok=True)
        for name in ['assets','derived','requests','exports','logs']: (self.root/name).mkdir(exist_ok=True)
        self.lock=threading.RLock(); self.db=self.root/'workbench.sqlite3'
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL)')
            db.execute('INSERT OR IGNORE INTO state VALUES(1,?)',(json.dumps({'version':1,'batches':[],'assets':{},'jobs':[],'events':[],'settings':{'provider':'codex','endpoint':'','model':'','send_mask':True,'paused':False,'max_repairs':2}},ensure_ascii=False),))
    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.db,timeout=30);db.execute('PRAGMA busy_timeout=30000')
        try:
            with db:yield db
        finally:db.close()
    def read(self):
        with self.lock, self.connect() as db: return json.loads(db.execute('SELECT body FROM state WHERE id=1').fetchone()[0])
    def change(self, fn):
        with self.lock, self.connect() as db:
            db.execute('BEGIN IMMEDIATE'); state=json.loads(db.execute('SELECT body FROM state WHERE id=1').fetchone()[0])
            result=fn(state)
            db.execute('UPDATE state SET body=? WHERE id=1',(json.dumps(state,ensure_ascii=False),)); return result
    def path(self, relative):
        path=(self.root/relative).resolve()
        ensure(path.is_relative_to(self.root),'文件不属于工作台目录'); return path
    def asset(self, path, kind='reference', label=None, provenance=None):
        path=Path(path).resolve(); ensure(path.is_file(),'素材文件不存在')
        im=image_rgb(path); ensure(im.width*im.height<=120_000_000,'图片尺寸过大，请先分批处理')
        sha=digest(path); identifier='a_'+sha[:24]; relative='assets/'+identifier+path.suffix.lower()
        dest=self.path(relative)
        if not dest.exists(): shutil.copy2(path,dest)
        thumb=im.copy(); thumb.thumbnail((480,560)); thumb.save(self.path('derived/'+identifier+'.jpg'),quality=88)
        item={'id':identifier,'name':label or path.name,'kind':kind,'file':relative,'thumb':'derived/'+identifier+'.jpg','sha':sha,'width':im.width,'height':im.height,'provenance':provenance or {}}
        self.change(lambda s:s['assets'].setdefault(identifier,item)); return identifier
    def derived(self, image, name=None):
        identifier=uid('d_'); path=self.path('derived/'+identifier+'.png'); image.save(path)
        return self.asset(path,'derived',name or path.name)
    def asset_path(self, identifier, state=None):
        state=state or self.read(); ensure(identifier in state['assets'],'素材编号不存在')
        return self.path(state['assets'][identifier]['file'])
    def event(self, state, message, level='info'):
        state['events'].append({'time':now(),'level':level,'message':message});state['events']=state['events'][-1500:]

def batch_of(state, identifier):
    b=next((b for b in state['batches'] if b['id']==identifier),None);ensure(b is not None,'批次不存在');return b
def person_of(batch, identifier):
    p=next((p for p in batch['people'] if p['id']==identifier),None);ensure(p is not None,'人物不存在');return p
def candidate_of(batch, identifier):
    for p in batch['people']:
        for c in p['candidates']:
            if c['id']==identifier:return p,c
    raise ValueError('候选不存在')
def references(batch, person):
    choice=person.get('choice','')
    if choice=='keep':return []
    if choice.startswith('ref:'):
        r=choice[4:];ensure(r in batch['references'],'参考不存在');return [r]
    if choice.startswith('group:'):
        g=next((g for g in batch['groups'] if g['id']==choice[6:]),None);ensure(g is not None,'参考组不存在');return g['refs']
    raise ValueError('请先选择对应参考或保留原脸')
def binding(state,batch,person):
    return fingerprint({'person':person['id'],'scene':state['assets'][person['scene']]['sha'],'crop':person['crop'],'refs':[(r,state['assets'][r].get('provenance',{}).get('source_sha',state['assets'][r]['sha'])) for r in references(batch,person)]})
def valid_mapping(state,batch,person):
    try:return person.get('confirmed')==binding(state,batch,person)
    except ValueError:return False
def current_scope(store,person): return image_rgb(store.asset_path(person['scene'])).crop(person['crop'])
def mask_image(store,person):
    with Image.open(store.asset_path(person['mask'])) as im:return im.convert('L')
def pending_checks():return {k:'pending' for k in CHECKS}
def identity_basis(person):
    valid=[c for c in person['candidates'] if c['effect']=='A' and not c.get('stale') and all(c['checks'][k]=='pass' for k in ['coverage','pose','identity'])]
    return next((c for c in valid if c['id']==person.get('selected')),None) or (valid[-1] if valid else None)

def job_inputs_current(state,batch,person,job):
    try:
        snapshot=job['snapshot']
        return (valid_mapping(state,batch,person) and person['scope_status']=='pass'
            and snapshot['binding']==binding(state,batch,person)
            and snapshot['mask']==state['assets'][person['mask']]['sha']
            and snapshot.get('pose')==person['pose']
            and snapshot['effect']==next(e for e in batch['effects'] if e['id']==job['effect']))
    except (ValueError,KeyError,StopIteration):return False

class Workbench:
    def __init__(self, root):
        self.store=Store(root);self.stop=threading.Event();self.worker=None
    def public(self):
        s=self.store.read();settings=copy.deepcopy(s['settings']);settings['key_set']=bool(self.get_key());settings.setdefault('resolution','2K');settings.setdefault('provider_configs',{})
        if settings['provider']=='codex':status,message='collaboration','当前为 Codex 协作模式；独立生成请选择 Seedream'
        elif not settings.get('endpoint') or not settings.get('model'):status,message='missing_settings','尚未填写生成接口或模型'
        elif not settings['key_set']:status,message='missing_key','请在服务设置中填写火山方舟 API Key' if settings['provider']=='seedream' else '请填写图像服务密钥'
        else:status,message='configured','参数已齐，可创建生成计划；真实调用结果以任务记录为准'
        settings.update(service_state=status,service_message=message,service_ready=status=='configured');s['settings']=settings
        for b in s['batches']:
            for p in b['people']:p['mapping_valid']=valid_mapping(s,b,p)
        s.update(version_name=VERSION,effects=EFFECTS,check_labels=CHECKS);return s
    def create_batch(self, name='新建换脸批次'):
        b={'id':uid('batch_'),'name':name[:100],'created':now(),'scenes':[],'references':[],'groups':[],'people':[],'exports':[],'effects':copy.deepcopy(EFFECTS)}
        self.store.change(lambda s:s['batches'].append(b));return b['id']
    def import_folder(self,batch_id,path,kind):
        folder=Path(path).expanduser().resolve();ensure(folder.is_dir(),'文件夹不存在');ensure(kind in ['scene','reference'],'素材类型不正确')
        files=sorted(p for p in folder.rglob('*') if p.is_file() and p.suffix.lower() in IMAGE_EXTS)
        ensure(len(files)<=300,'单次最多导入300张图片，请分批导入');added=[]
        for path in files: added.append(self.store.asset(path,kind))
        def update(s):
            b=batch_of(s,batch_id);target=b['scenes' if kind=='scene' else 'references']
            b['source_folder' if kind=='scene' else 'reference_folder']=str(folder)
            for identifier in added:
                if identifier not in target:target.append(identifier)
            self.store.event(s,f'导入{len(added)}张'+('场景图' if kind=='scene' else '参考图'))
        self.store.change(update)
        if kind=='scene':
            for identifier in added:self.suggest_people(batch_id,identifier)
        return {'count':len(added)}
    def suggest_people(self,batch_id,scene_id):
        s=self.store.read();b=batch_of(s,batch_id)
        if any(p['scene']==scene_id for p in b['people']):return
        try:
            import cv2,numpy as np
            im=image_rgb(self.store.asset_path(scene_id));scale=min(1,1400/max(im.size));small=im.resize((round(im.width*scale),round(im.height*scale)))
            gray=cv2.cvtColor(np.array(small),cv2.COLOR_RGB2GRAY)
            classifier=cv2.CascadeClassifier(cv2.data.haarcascades+'haarcascade_frontalface_default.xml')
            faces=classifier.detectMultiScale(gray,scaleFactor=1.1,minNeighbors=5,minSize=(35,35))
            for x,y,w,h in sorted(faces,key=lambda f:(f[1]//120,f[0])):
                box=[max(0,int((x-w*.45)/scale)),max(0,int((y-h*.55)/scale)),min(im.width,int((x+w*1.45)/scale)),min(im.height,int((y+h*1.9)/scale))]
                self.add_person(batch_id,scene_id,box,'自动定位建议 · 范围待确认')
        except ImportError:pass
    def add_person(self,batch_id,scene_id,crop=None,label=None):
        s=self.store.read();b=batch_of(s,batch_id);ensure(scene_id in b['scenes'],'场景不存在');im=image_rgb(self.store.asset_path(scene_id))
        crop=crop or [int(im.width*.25),0,int(im.width*.75),min(im.height,int(im.width*.65))]
        self.validate_crop(crop,im.size);scene_index=b['scenes'].index(scene_id)+1
        number=max([int(p['id'].split('-P')[-1]) for p in b['people'] if p['scene']==scene_id]+[0])+1
        identifier=f'S{scene_index:03d}-P{number:02d}';cw,ch=crop[2]-crop[0],crop[3]-crop[1]
        polygon=[[cw*.24,ch*.2],[cw*.76,ch*.2],[cw*.88,ch*.52],[cw*.68,ch*.78],[cw*.32,ch*.78],[cw*.12,ch*.52]]
        mask=self.make_mask((cw,ch),polygon,8);mask_id=self.store.derived(mask,identifier+'蒙版')
        p={'id':identifier,'scene':scene_id,'label':label or f'第{scene_index}张 · 人物{number}','crop':list(map(int,crop)),'polygon':polygon,'feather':8,'mask':mask_id,'scope_status':'pending','choice':'','confirmed':None,'pose':'待记录原图俯仰、转头、侧倾和视线','candidates':[],'selected':None}
        self.store.change(lambda st:batch_of(st,batch_id)['people'].append(p));return identifier
    @staticmethod
    def validate_crop(crop,size):
        ensure(len(crop)==4 and all(isinstance(x,(int,float)) for x in crop),'裁切框格式错误')
        l,t,r,b=crop;ensure(0<=l<r<=size[0] and 0<=t<b<=size[1] and r-l>=32 and b-t>=32,'裁切范围需在原图内且至少32×32')
    @staticmethod
    def make_mask(size,points,feather):
        ensure(len(points)>=3,'至少需要3个蒙版边界点');w,h=size
        ensure(all(len(p)==2 and 0<=p[0]<=w and 0<=p[1]<=h for p in points),'蒙版点需在工作区内')
        hard=Image.new('L',size,0);ImageDraw.Draw(hard).polygon([tuple(p) for p in points],fill=255)
        # Feather inward. The planned boundary never expands into protected goods.
        mask=ImageChops.multiply(hard,hard.filter(ImageFilter.GaussianBlur(max(0,min(40,feather))))) if feather else hard
        ensure(mask.getbbox() is not None and mask.getextrema()==(0,255),'蒙版必须含有效编辑区与保护区');return mask
    def save_scope(self,batch_id,person_id,data):
        s=self.store.read();b=batch_of(s,batch_id);p=person_of(b,person_id);crop=list(map(int,data.get('crop',p['crop'])));im=image_rgb(self.store.asset_path(p['scene']));self.validate_crop(crop,im.size)
        changed_crop=crop!=p['crop'];points=data.get('polygon');mask_id=p['mask']
        if points is not None:
            mask_id=self.store.derived(self.make_mask((crop[2]-crop[0],crop[3]-crop[1]),points,int(data.get('feather',8))),person_id+'蒙版')
        elif changed_crop:raise ValueError('工作区改变后请重新绘制蒙版')
        def update(st):
            pp=person_of(batch_of(st,batch_id),person_id);mask_changed=mask_id!=pp['mask'];pose=str(data.get('pose',pp['pose']))[:500];pose_changed=pose!=pp['pose'];pp.update(crop=crop,mask=mask_id,scope_status='pass' if data.get('confirmed') else 'pending',pose=pose)
            if points is not None:pp.update(polygon=points,feather=int(data.get('feather',8)))
            if changed_crop:pp['confirmed']=None
            if changed_crop or mask_changed or pose_changed:
                pp['selected']=None
                for c in pp['candidates']:
                    if changed_crop or pose_changed:c['stale']=True
                    else:
                        for key in ['coverage','edge','skin','light']:c['checks'][key]='pending'
            self.store.event(st,person_id+'编辑范围已更新')
        self.store.change(update)
    def save_mapping(self,batch_id,choices,confirm=False):
        def update(s):
            b=batch_of(s,batch_id)
            for identifier,choice in choices.items():
                p=person_of(b,identifier);old=p['choice'];p['choice']=choice
                if choice:references(b,p)
                if old!=choice:
                    p['confirmed']=None;p['selected']=None
                    for c in p['candidates']:c['stale']=True
            if confirm:
                for p in b['people']:
                    references(b,p);p['confirmed']=binding(s,b,p)
            self.store.event(s,'已确认人物对应关系' if confirm else '对应关系草稿已保存')
        self.store.change(update)
    def save_group(self,batch_id,name,refs,group_id=None):
        ensure(name.strip() and refs,'请填写组名并选择参考图')
        def update(s):
            b=batch_of(s,batch_id);ensure(set(refs)<=set(b['references']),'组内参考不存在')
            g={'id':group_id or uid('g_'),'name':name[:50],'refs':list(dict.fromkeys(refs)),'cover':refs[0]}
            b['groups']=[old for old in b['groups'] if old['id']!=g['id']]+[g]
            for p in b['people']:
                if p['choice']=='group:'+g['id'] and not valid_mapping(s,b,p):
                    p['confirmed']=None;p['selected']=None
                    for c in p['candidates']:c['stale']=True
            return g
        return self.store.change(update)
    def prompt(self,batch,person,effect,repair=''):
        refs=references(batch,person);s=self.store.read()
        return (f"编辑目标为{person['id']}（{person['label']}），第一张是干净原图工作区，后续是已绑定身份参考："+', '.join(s['assets'][r]['name'] for r in refs)+'. '+
            f"原图负责头部俯仰、转头、侧倾、视线、光照和遮挡。原图姿态记录：{person['pose']}。参考只提供身份和五官结构，不带入参考角度、服装和背景。"+
            f"将完整可见眉毛含眉尾、眼角、鼻翼、嘴角、必要脸颊与下颌校正为指定模特，保持年龄感和自然皮肤。效果：{effect['prompt']} "+
            '保留原图帽子、发带、头发、耳朵、颈部、衣服、商品标识、手臂、道具和背景；保留遮挡，不露出被遮住的五官。光源和帽檐投影依原图，面部与耳颈自然衔接。输出单张同构图同位置照片，不拼图，不加文字，不改变工作区比例。'+
            (' 本轮仅处理：'+repair if repair else ''))
    def plan(self,batch_id,only_person=None,repair=None):
        def update(s):
            b=batch_of(s,batch_id);ensure(b['people'],'请先添加人物');created=[];reused=0
            targets=[p for p in b['people'] if not only_person or p['id']==only_person]
            for p in targets:
                ensure(valid_mapping(s,b,p),p['id']+'的对应关系尚未确认或素材已变化')
                if p['choice']=='keep':continue
                ensure(p['scope_status']=='pass',p['id']+'的编辑范围尚未确认')
                effects=b.get('effects',EFFECTS)
                if repair:
                    repair_jobs=[j for j in s['jobs'] if j['batch']==batch_id and j.get('person')==p['id'] and j.get('repair') and j['status'] not in ['cancelled','stale']]
                    ensure(len(repair_jobs)<s['settings'].get('max_repairs',2),'已达到该人物的返修上限')
                    effect=next(e for e in effects if e['id']==repair.get('effect','A'));effects=[effect]
                for effect in effects:
                    same=[c for c in p['candidates'] if c['effect']==effect['id'] and not c.get('stale') and not repair]
                    if same:reused+=1;continue
                    snapshot={'batch':batch_id,'provider':s['settings']['provider'],'model':s['settings'].get('model',''),'endpoint':s['settings'].get('endpoint',''),'binding':binding(s,b,p),'pose':p['pose'],'mask':s['assets'][p['mask']]['sha'],'effect':effect,'repair':repair,'revision':len(p['candidates']) if repair else 0}
                    if snapshot['provider']=='seedream':snapshot['resolution']=s['settings'].get('resolution','2K')
                    key=fingerprint(snapshot)
                    existing=next((j for j in s['jobs'] if j.get('key')==key and j['kind']=='generate' and j['status'] not in ['cancelled','stale']),None)
                    if existing:reused+=1;continue
                    for old_job in s['jobs']:
                        if old_job['kind']=='generate' and old_job['batch']==batch_id and old_job.get('person')==p['id'] and old_job.get('effect')==effect['id'] and old_job['status'] in ['queued','waiting_identity'] and old_job['attempts']==0 and old_job['snapshot']['provider']!=snapshot['provider']:
                            old_job.update(status='stale',error='已改用新生成服务，本项由新计划接替',updated=now())
                    basis=identity_basis(p)
                    j={'id':uid('job_'),'key':key,'kind':'generate','batch':batch_id,'person':p['id'],'effect':effect['id'],'status':'queued' if effect['id']=='A' or basis else 'waiting_identity','identity_basis_asset':basis['asset'] if basis and effect['id']!='A' else None,'created':now(),'updated':now(),'error':'','attempts':0,'snapshot':snapshot,'repair':repair,'prompt':self.prompt(b,p,effect,(repair or {}).get('reason',''))}
                    s['jobs'].append(j);created.append(j['id'])
            self.store.event(s,f'计划已保存：新增{len(created)}项，复用{reused}项');return {'created':created,'reused':reused}
        result=self.store.change(update)
        for job_id in result['created']:self.write_request(job_id)
        return result
    def write_request(self,job_id):
        s=self.store.read();j=next(j for j in s['jobs'] if j['id']==job_id);b=batch_of(s,j['batch']);p=person_of(b,j['person'])
        crop_path=self.store.path('requests/'+job_id+'-original.png');current_scope(self.store,p).save(crop_path)
        data={**j,'original_path':str(crop_path),'mask_path':str(self.store.asset_path(p['mask'])),'identity_basis_path':str(self.store.asset_path(j['identity_basis_asset'])) if j.get('identity_basis_asset') else None,'reference_paths':[str(self.store.asset_path(r)) for r in references(b,p)],'reference_ids':references(b,p),'output_directory':str(self.store.root/'assets'),'instructions':'使用已授权图像编辑工具逐项生成；身份基准路径非空时，各表情分支使用同一个已通过身份与姿态的基础；原图继续负责姿态与光照。不要用代码重绘面部；完成后通过worker_cli.py complete导入真实结果。'}
        self.store.path('requests/'+job_id+'.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8');return data
    def claim(self,job_id=None,provider='codex'):
        def update(s):
            if s['settings'].get('paused'):return None
            j=next((j for j in s['jobs'] if j['status']=='queued' and j['kind']=='generate' and j['snapshot']['provider']==provider and (not job_id or j['id']==job_id)),None)
            if j:
                b=batch_of(s,j['batch']);p=person_of(b,j['person'])
                if not job_inputs_current(s,b,p,j):
                    j.update(status='stale',error='人物对应或蒙版变化，请重新生成计划',updated=now());return None
                if j['effect']!='A':
                    basis=identity_basis(p)
                    if not basis:
                        j.update(status='waiting_identity',error='先完成A的身份与原图姿态复核',updated=now());return None
                    j['identity_basis_asset']=basis['asset']
                if provider in ['http','seedream'] and (j['snapshot']['model']!=s['settings']['model'] or j['snapshot'].get('endpoint')!=s['settings']['endpoint'] or (provider=='seedream' and j['snapshot'].get('resolution','2K')!=s['settings'].get('resolution','2K'))):
                    j.update(status='stale',error='生成服务参数已变化，请重新保存计划',updated=now());return None
                j.update(status='running',attempts=j['attempts']+1,updated=now())
                return j['id']
        identifier=self.store.change(update);return self.write_request(identifier) if identifier else None
    def complete(self,job_id,path):
        s=self.store.read();j=next((j for j in s['jobs'] if j['id']==job_id),None);ensure(j is not None and j['kind']=='generate','生成任务不存在')
        ensure(j['status'] in ['running','queued','interrupted','failed'],'该任务已完成，请勿重复导入')
        identifier=self.store.asset(path,'candidate',j['person']+' · '+j['effect']);im=image_rgb(self.store.asset_path(identifier));b=batch_of(s,j['batch']);p=person_of(b,j['person']);w=p['crop'][2]-p['crop'][0]
        c={'id':uid('candidate_'),'effect':j['effect'],'name':j['snapshot']['effect']['name'],'asset':identifier,'created':now(),'native_size':list(im.size),'alignment':{'scale':w/im.width,'x':0,'y':0},'checks':pending_checks(),'stale':not job_inputs_current(s,b,p,j),'origin':'Seedream · '+j['snapshot']['model'] if j['snapshot']['provider']=='seedream' else '图像生成服务','generation_receipt':j.get('provider_receipt'),'repair':j.get('repair'),'job':job_id,'note':''}
        def update(st):
            bb=batch_of(st,j['batch']);pp=person_of(bb,j['person']);c['stale']=not job_inputs_current(st,bb,pp,j)
            if j['effect']!='A':
                c['stale']=c['stale'] or not any(x['effect']=='A' and x['asset']==j.get('identity_basis_asset') and not x.get('stale') and all(x['checks'][k]=='pass' for k in ['coverage','pose','identity']) for x in pp['candidates'])
            pp['candidates'].append(c)
            jj=next(x for x in st['jobs'] if x['id']==job_id);jj.update(status='done',result=c['id'],updated=now(),error='');self.store.event(st,j['person']+' '+j['effect']+'生成完成，等待复核')
        self.store.change(update);return c['id']
    def fail(self,job_id,message):
        def update(s):
            j=next(j for j in s['jobs'] if j['id']==job_id);j.update(status='failed',error=message[:500],updated=now());self.store.event(s,message[:250],'error')
        self.store.change(update)
    def job_action(self,job_id,action):
        def update(s):
            j=next((j for j in s['jobs'] if j['id']==job_id),None);ensure(j is not None,'任务不存在')
            ensure(j['status'] not in ['running','done'],'运行中或已完成任务不能重置')
            ensure(action in ['retry','cancel'],'未知操作');j.update(status='queued' if action=='retry' else 'cancelled',error='',updated=now())
        self.store.change(update)
    def review(self,batch_id,candidate_id,data):
        def update(s):
            b=batch_of(s,batch_id);p,c=candidate_of(b,candidate_id)
            history={'time':now(),'checks':copy.deepcopy(c['checks']),'note':c.get('note',''),'alignment':copy.deepcopy(c['alignment']),'was_selected':p.get('selected')==c['id']}
            c.setdefault('review_history',[]).append(history);c['review_history']=c['review_history'][-100:];c['review_source']='manual';c['reviewed_at']=now()
            for k,v in data.get('checks',{}).items():
                ensure(k in CHECKS and v in ['pass','fail','pending'],'检查状态无效');c['checks'][k]=v
            if 'note' in data:c['note']=str(data['note'])[:1000]
            if 'alignment' in data:
                a=data['alignment'];ensure(.05<=float(a['scale'])<=8 and abs(float(a['x']))<20000 and abs(float(a['y']))<20000,'定位参数超出范围');c['alignment']={k:float(a[k]) for k in ['scale','x','y']}
                for k in ['coverage','edge','skin','light']:c['checks'][k]='pending'
            if data.get('select'):
                ensure(not c.get('stale'),'素材对应已变化，请生成当前版本')
                ensure(all(c['checks'][k]=='pass' for k in ['coverage','pose','identity']),'先完成五官覆盖、原图姿态和人物还原检查');p['selected']=c['id']
                if c['effect']=='A':
                    for j in s['jobs']:
                        if j['batch']==batch_id and j.get('person')==p['id'] and j['status']=='waiting_identity':j.update(status='queued',identity_basis_asset=c['asset'],updated=now())
            return c
        return self.store.change(update)
    def compose_person(self,p,c):
        base=current_scope(self.store,p);mask=mask_image(self.store,p);raw=image_rgb(self.store.asset_path(c['asset']));a=c['alignment'];layer=Image.new('RGB',base.size)
        resized=raw.resize((max(1,round(raw.width*a['scale'])),max(1,round(raw.height*a['scale']))),Image.Resampling.BICUBIC)
        layer.paste(resized,(round(a['x']),round(a['y'])))
        # Only covered image pixels may be used; missing crop pixels are protected.
        covered=Image.new('L',base.size);covered.paste(Image.new('L',resized.size,255),(round(a['x']),round(a['y'])))
        effective=ImageChops.multiply(mask,covered);return Image.composite(layer,base,effective),layer,effective
    def preview(self,batch_id,person_id,candidate_id=None,focus=False):
        s=self.store.read();b=batch_of(s,batch_id);p=person_of(b,person_id)
        if candidate_id:
            _,c=candidate_of(b,candidate_id);ensure(any(x['id']==candidate_id for x in p['candidates']),'候选不属于该人物');im=self.compose_person(p,c)[0]
        else:im=current_scope(self.store,p)
        if focus:
            box=mask_image(self.store,p).getbbox()
            if box:im=im.crop((max(0,box[0]-40),max(0,box[1]-40),min(im.width,box[2]+40),min(im.height,box[3]+40)))
        return im
    def enqueue_export(self,batch_id,allow_draft=False):
        s=self.store.read();b=batch_of(s,batch_id)
        ensure(b['people'],'批次没有人物')
        for p in b['people']:
            ensure(valid_mapping(s,b,p),'对应关系已变化，请先确认')
            if p['choice']=='keep':continue
            ensure(p['selected'],p['id']+'尚未选定候选');c=next(c for c in p['candidates'] if c['id']==p['selected'])
            ensure(not c.get('stale'),'选定候选已过期')
            ensure(allow_draft or all(v=='pass' for v in c['checks'].values()),'仍有待复核或需返修项目，可完成复核或导出评审稿')
        j={'id':uid('export_'),'kind':'export','batch':batch_id,'status':'queued','created':now(),'updated':now(),'error':'','attempts':0,'snapshot':copy.deepcopy(b),'allow_draft':allow_draft}
        self.store.change(lambda st:st['jobs'].append(j));return j['id']
    def export(self,job):
        from psd_tools import PSDImage
        from psd_tools.api.layers import PixelLayer
        from psd_tools.constants import Compression
        import gc
        b=job['snapshot'];folder=self.store.path('exports/'+job['id']);folder.mkdir(exist_ok=True);records=[]
        for index,scene_id in enumerate(b['scenes']):
            original=image_rgb(self.store.asset_path(scene_id));psd=PSDImage.new('RGB',original.size,depth=8)
            base=PixelLayer.frompil(original,psd,name='Original',compression=Compression.ZIP);base.name='00_完整原图_锁定';base.lock();union=Image.new('L',original.size);full=original.copy();people=[]
            for p in [p for p in b['people'] if p['scene']==scene_id and p['choice']!='keep']:
                c=next(c for c in p['candidates'] if c['id']==p['selected']);preview,pixels,mask=self.compose_person(p,c);l,t=p['crop'][:2]
                layer=PixelLayer.frompil(pixels,psd,name=p['id'],top=t,left=l,compression=Compression.ZIP);layer.name=p['id']+'_'+c['effect']+'_面部_可编辑蒙版';layer.create_mask(mask,top=t,left=l,compression=Compression.ZIP)
                full.paste(pixels,(l,t),mask);m=Image.new('L',original.size);m.paste(mask,(l,t));union=ImageChops.lighter(union,m)
                people.append({'id':p['id'],'candidate':c['id'],'effect':c['effect'],'checks':c['checks'],'refs':references(b,p),'mask_bbox':list(mask.getbbox() or ())})
                sheet=Image.new('RGB',(960,400),(240,242,246))
                refs=references(b,p);reference=image_rgb(self.store.asset_path(refs[0])) if refs else original.crop(p['crop'])
                for k,image in enumerate([original.crop(p['crop']),preview,reference]):
                    image=image.copy();image.thumbnail((310,385));sheet.paste(image,(320*k+(320-image.width)//2,8))
                sheet.save(folder/(p['id']+'_原图-结果-参考.jpg'),quality=92)
            stem=f'S{index+1:03d}';path=folder/(stem+'_模特换脸.psd');psd.save(path);del psd;gc.collect()
            reopened=PSDImage.open(path);reopened._record.image_data.set_data([ch.tobytes() for ch in full.split()],reopened._record.header);reopened.save(path)
            reread=PSDImage.open(path);cache=reread.topil(apply_icc=False).convert('RGB');ensure(ImageChops.difference(cache,full).getbbox() is None,'PSD合并预览重读不一致')
            ensure(len(reread)==len(people)+1 and all(l.has_mask() for l in list(reread)[1:]),'PSD图层或蒙版缺失')
            difference=ImageChops.difference(original,full);delta=ImageChops.lighter(ImageChops.lighter(*difference.split()[:2]),difference.split()[2]);protected=union.point(lambda v:0 if v else 255);outside=ImageChops.multiply(delta,protected);count=original.width*original.height-outside.histogram()[0]
            ensure(count==0,'保护区像素发生变化，已停止交付')
            full.save(folder/(stem+'_检查.png'));union.save(folder/(stem+'_实际蒙版.png'))
            compare=Image.new('RGB',(900,700),(240,242,246))
            for k,image in enumerate([original.copy(),full.copy()]):image.thumbnail((440,680));compare.paste(image,(450*k+(450-image.width)//2,10))
            compare.save(folder/(stem+'_全图对比.jpg'),quality=92)
            records.append({'scene':scene_id,'psd':path.name,'size':list(original.size),'layers':len(reread),'people':people,'protected_changed_pixels':count,'file_reopen':'pass','photoshop_reopen':'pending','review':'pending' if job['allow_draft'] else 'visual_pass'})
            del reread,reopened;gc.collect()
        report={'batch':b['name'],'created':now(),'items':records,'photoshop_note':'未启动Photoshop；软件内重开检查待完成。文件读取复核与像素检查独立记录。'}
        (folder/'复核记录.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        (folder/'对应与版本.json').write_text(json.dumps(b,ensure_ascii=False,indent=2),encoding='utf-8')
        archive=folder/'PSD与对比.zip'
        with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED,compresslevel=3) as z:
            for path in folder.iterdir():
                if path!=archive and not path.name.endswith('_检查.png') and not path.name.endswith('_实际蒙版.png'):z.write(path,path.name)
        def update(s):
            export={'id':job['id'],'created':now(),'file':'exports/'+job['id']+'/PSD与对比.zip','items':records,'status':'native_pending'}
            batch_of(s,b['id'])['exports'].append(export);j=next(j for j in s['jobs'] if j['id']==job['id']);j.update(status='done',updated=now(),result=export['id']);self.store.event(s,'PSD与对比已导出；Photoshop重开待复核')
        self.store.change(update);return records
    def get_key(self,provider=None):
        provider=provider or self.store.read()['settings']['provider']
        key=(os.environ.get('FACE_WORKBENCH_SEEDREAM_API_KEY') or os.environ.get('ARK_API_KEY')) if provider=='seedream' else (os.environ.get('FACE_WORKBENCH_API_KEY') or os.environ.get('OPENAI_API_KEY'))
        if key:return key
        file=self.store.root/('seedream-key.bin' if provider=='seedream' else 'provider-key.bin')
        if not file.exists():return ''
        try:
            import ctypes
            from ctypes import wintypes
            class Blob(ctypes.Structure):_fields_=[('size',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_char))]
            raw=file.read_bytes();buf=ctypes.create_string_buffer(raw);inp=Blob(len(raw),ctypes.cast(buf,ctypes.POINTER(ctypes.c_char)));out=Blob()
            if ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(inp),None,None,None,None,1,ctypes.byref(out)):
                text=ctypes.string_at(out.data,out.size).decode();ctypes.windll.kernel32.LocalFree(out.data);return text
        except (OSError,AttributeError,UnicodeDecodeError):pass
        return ''
    def save_settings(self,data):
        from seedream import ENDPOINT,MODEL,SIZES,validate_endpoint
        current=self.store.read()['settings'];settings=copy.deepcopy(current);configs=settings.setdefault('provider_configs',{})
        provider=data.get('provider',current['provider']);ensure(provider in ['codex','http','seedream'],'生成服务类型不正确')
        configs[current['provider']]={k:current.get(k,'') for k in ['endpoint','model']}
        if provider!=current['provider']:
            defaults={'endpoint':ENDPOINT,'model':MODEL} if provider=='seedream' else {'endpoint':'','model':''}
            settings.update(configs.get(provider,defaults))
        for k in ['endpoint','model','send_mask','paused','max_repairs','resolution']:
            if k in data:settings[k]=data[k]
        settings['provider']=provider;settings.setdefault('resolution','2K')
        settings['max_repairs']=int(settings['max_repairs']);ensure(0<=settings['max_repairs']<=10,'返修上限需在0到10之间')
        if provider=='seedream':
            settings['endpoint']=settings.get('endpoint') or ENDPOINT;settings['model']=settings.get('model') or MODEL
            validate_endpoint(settings['endpoint']);ensure(settings['resolution'] in SIZES,'Seedream 分辨率需为1K、1.5K或2K')
        configs[provider]={k:settings.get(k,'') for k in ['endpoint','model']}
        if data.get('key'):
            ensure(os.name=='nt','此环境请用FACE_WORKBENCH_API_KEY环境变量配置密钥')
            import ctypes
            from ctypes import wintypes
            class Blob(ctypes.Structure):_fields_=[('size',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_char))]
            raw=data['key'].strip().encode();ensure(bool(raw),'密钥不能为空白');buf=ctypes.create_string_buffer(raw);inp=Blob(len(raw),ctypes.cast(buf,ctypes.POINTER(ctypes.c_char)));out=Blob()
            ensure(ctypes.windll.crypt32.CryptProtectData(ctypes.byref(inp),ctypes.c_wchar_p('Face Workbench'),None,None,None,1,ctypes.byref(out)),'无法保存密钥')
            encrypted=ctypes.string_at(out.data,out.size);ctypes.windll.kernel32.LocalFree(out.data)
            file=self.store.root/('seedream-key.bin' if provider=='seedream' else 'provider-key.bin');temporary=file.with_suffix('.tmp');temporary.write_bytes(encrypted);temporary.replace(file)
        self.store.change(lambda s:s.update(settings=settings))
    def generate_seedream(self,job):
        from seedream import generate
        task=self.write_request(job['id']);key=self.get_key('seedream');blob,receipt=generate(task,job['snapshot'],key)
        destination=self.store.path('derived/'+job['id']+'-seedream.png')
        with Image.open(io.BytesIO(blob)) as image:image.save(destination,format='PNG')
        receipt['received_at']=now()
        self.store.change(lambda s:next(j for j in s['jobs'] if j['id']==job['id']).update(provider_receipt=receipt))
        return self.complete(job['id'],destination)
    def generate_http(self,job):
        import requests
        from urllib.parse import urlparse
        config=job['snapshot'];url=urlparse(config['endpoint']);ensure(bool(url.hostname) and (url.scheme=='https' or (url.scheme=='http' and url.hostname in ['127.0.0.1','localhost'])),'请配置HTTPS服务地址或本机测试地址');ensure(config['model'].strip(),'请填写服务提供的模型名称')
        request=self.write_request(job['id']);key=self.get_key('http');ensure(key,'请先配置图像生成服务密钥')
        handles=[]
        try:
            files=[]
            paths=[request['original_path']]+([request['identity_basis_path']] if request.get('identity_basis_path') else [])+request['reference_paths']
            for path in paths:
                h=open(path,'rb');handles.append(h);files.append(('image[]',(Path(path).name,h,mimetypes.guess_type(path)[0] or 'image/png')))
            if self.store.read()['settings'].get('send_mask',True):
                m=Image.open(request['mask_path']).convert('L');rgba=Image.new('RGBA',m.size,'white');rgba.putalpha(ImageOps.invert(m));buf=io.BytesIO();rgba.save(buf,format='PNG');buf.seek(0);handles.append(buf);files.append(('mask',('editable-mask.png',buf,'image/png')))
            # The service receives clean scene and references. Actual clipping remains
            # controlled by our independently preserved, reviewed editable mask.
            prompt=job['prompt']+(' 第二张图是已通过身份与原图姿态的基础，只辅助保持同一身份；首张干净原图继续负责头部姿态与光照，后续照片为身份实拍参考。' if request.get('identity_basis_path') else '')
            response=requests.post(config['endpoint'],headers={'Authorization':'Bearer '+key},data={'model':config['model'],'prompt':prompt,'n':'1'},files=files,timeout=(20,300));ensure(response.ok,'生成服务返回错误 '+str(response.status_code))
            data=response.json().get('data',[]);ensure(data,'生成服务未返回图片');entry=data[0]
            if entry.get('b64_json'):blob=base64.b64decode(entry['b64_json'],validate=True)
            else:
                url=entry.get('url','');ensure(url.startswith('https://'),'服务返回的图片地址无效');download=requests.get(url,timeout=(20,120));download.raise_for_status();blob=download.content
            ensure(len(blob)<80*1024*1024,'生成图片超过80MB');image=Image.open(io.BytesIO(blob));image.load();dest=self.store.path('derived/'+job['id']+'-generated.png');image.save(dest);self.complete(job['id'],dest)
        finally:
            for handle in handles:handle.close()
    def start_worker(self):
        if self.worker:return
        def recover(s):
            for j in s['jobs']:
                if j['status']=='running':j.update(status='interrupted',error='进程中断；请核对生成服务结果后重试，以免重复生成',updated=now())
        self.store.change(recover)
        def loop():
            while not self.stop.wait(.7):
                s=self.store.read()
                if s['settings'].get('paused'):continue
                job=next((j for j in s['jobs'] if j['status']=='queued' and j['kind']=='export'),None)
                if job:
                    self.store.change(lambda st:next(j for j in st['jobs'] if j['id']==job['id']).update(status='running',updated=now()))
                    try:self.export(job)
                    except Exception as e:self.fail(job['id'],type(e).__name__+': '+str(e))
                elif s['settings']['provider'] in ['http','seedream']:
                    if not s['settings'].get('endpoint') or not s['settings'].get('model') or not self.get_key():continue
                    provider=s['settings']['provider'];request=self.claim(provider=provider)
                    if request:
                        try:
                            if provider=='seedream':self.generate_seedream(request)
                            else:self.generate_http(request)
                        except Exception as e:
                            message=str(e);key=self.get_key(provider)
                            if key:message=message.replace(key,'[redacted]')
                            self.fail(request['id'],type(e).__name__+': '+message)
        self.worker=threading.Thread(target=loop,daemon=True,name='face-workbench-queue');self.worker.start()
