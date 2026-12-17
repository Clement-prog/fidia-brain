"""Private, bounded attachment inventory. Never imports or executes uploaded code."""
import base64,datetime,hashlib,json,os,re,shutil,stat,threading,uuid,zipfile
from pathlib import Path,PurePosixPath
from xml.etree import ElementTree as ET

MAX_UPLOAD=50*1024*1024
MAX_TOTAL=100*1024*1024
MAX_FILES=1000
LOCK=threading.RLock()
TEXT_EXT={'.txt','.md','.html','.htm','.css','.js','.mjs','.ts','.tsx','.jsx','.py','.json','.csv','.xml','.yaml','.yml','.toml','.ini','.sql','.r','.sh','.svg','.log'}
OFFICE={'.docx','.xlsx','.pptx','.odt','.ods','.odp'}
class AttachmentError(ValueError):pass

def safe_name(name):
 if not isinstance(name,str) or not name or len(name)>400 or '\\' in name or ':' in name or any(ord(c)<32 for c in name):raise AttachmentError('Nom de fichier non accepté.')
 p=PurePosixPath(name)
 if p.is_absolute() or any(x in ('..','.') for x in name.split('/')):raise AttachmentError('Chemin non accepté dans l’archive.')
 if any(x.lower() in {'.env','id_rsa','id_ed25519','credentials.json'} or x.lower().endswith(('.pem','.p12','.pfx','.key')) for x in p.parts):raise AttachmentError('Un fichier potentiellement confidentiel est présent. Retirez-le avant l’import.')
 return p.as_posix()

def zip_plan(z):
 files=[];seen=set();total=0;compressed=0
 infos=z.infolist()
 if len(infos)>MAX_FILES*2:raise AttachmentError('Archive trop volumineuse : trop d’entrées.')
 for info in infos:
  name=safe_name(info.filename.rstrip('/'));mode=info.external_attr>>16
  if stat.S_IFMT(mode) not in (0,stat.S_IFREG,stat.S_IFDIR) or info.flag_bits&1:raise AttachmentError('Les liens, fichiers spéciaux et archives chiffrées ne sont pas acceptés.')
  if name.casefold() in seen:raise AttachmentError('L’archive contient des chemins en double.')
  seen.add(name.casefold())
  if info.is_dir():continue
  total+=info.file_size;compressed+=info.compress_size
  if total>MAX_TOTAL or info.file_size>MAX_UPLOAD:raise AttachmentError('Archive trop volumineuse après décompression (100 Mo maximum).')
  if info.file_size>1024*1024 and info.file_size>100*max(1,info.compress_size):raise AttachmentError('Taux de compression excessif.')
  files.append(info)
  if len(files)>MAX_FILES:raise AttachmentError('Archive limitée à 1 000 fichiers.')
 if total>10*1024*1024 and total>50*max(1,compressed):raise AttachmentError('Taux de compression global excessif.')
 return files

def xml(data):
 if len(data)>4*1024*1024 or b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():raise AttachmentError('Document XML trop complexe pour une lecture sûre.')
 return ET.fromstring(data)

def office_text(path):
 with zipfile.ZipFile(path) as z:
  zip_plan(z);names=z.namelist();ext=path.suffix.lower();parts=[]
  if ext=='.docx':
   root=xml(z.read('word/document.xml'));parts=[' '.join(t.text or '' for t in p.iter() if t.tag.endswith('}t')) for p in root.iter() if p.tag.endswith('}p')]
  elif ext=='.pptx':
   for n in sorted(n for n in names if re.fullmatch(r'ppt/slides/slide\d+\.xml',n))[:80]:parts.append(n+'\n'+' '.join(t.text or '' for t in xml(z.read(n)).iter() if t.tag.endswith('}t')))
  elif ext=='.xlsx':
   shared=[]
   if 'xl/sharedStrings.xml' in names:shared=[''.join(t.text or '' for t in e.iter() if t.tag.endswith('}t')) for e in xml(z.read('xl/sharedStrings.xml'))]
   for n in sorted(n for n in names if re.fullmatch(r'xl/worksheets/sheet\d+\.xml',n))[:30]:
    parts.append(n)
    for cell in xml(z.read(n)).iter():
     if not cell.tag.endswith('}c'):continue
     value=next((x.text or '' for x in cell if x.tag.endswith('}v')),'')
     if cell.get('t')=='s':value=shared[int(value)] if value.isdigit() and int(value)<len(shared) else value
     if cell.get('t')=='inlineStr':value=''.join(x.text or '' for x in cell.iter() if x.tag.endswith('}t'))
     formula=next((x.text or '' for x in cell if x.tag.endswith('}f')),'')
     parts.append(cell.get('r','')+' = '+value+(' [formule : '+formula+']' if formula else ''))
     if len(parts)>12000:break
  else:parts=[' '.join(xml(z.read('content.xml')).itertext())]
 return '\n'.join(parts)

def identify(path):
 with path.open('rb') as f:head=f.read(16)
 ext=path.suffix.lower()
 if head.startswith(b'\x89PNG\r\n\x1a\n'):return 'image','image/png'
 if head.startswith(b'\xff\xd8\xff'):return 'image','image/jpeg'
 if head[:4]==b'RIFF' and head[8:12]==b'WEBP':return 'image','image/webp'
 if head.startswith(b'%PDF-'):return 'pdf','application/pdf'
 if ext in OFFICE:return 'document',''
 if ext in TEXT_EXT or not ext:return 'text',''
 return 'stored',''

class Store:
 def __init__(self,state,user):
  self.root=Path(state)/'attachments'/hashlib.sha256(user.encode()).hexdigest()
  self.root.mkdir(parents=True,exist_ok=True,mode=0o700)
 def folder(self,i):
  if not re.fullmatch(r'[a-f0-9]{32}',str(i)):raise AttachmentError('Pièce jointe introuvable.')
  p=self.root/i
  if not (p/'meta.json').is_file():raise AttachmentError('Pièce jointe introuvable pour cet accès.')
  return p
 def get(self,i):return json.loads((self.folder(i)/'meta.json').read_text())
 def list(self):
  out=[]
  for p in self.root.glob('*/meta.json'):
   if p.parent.name.startswith('.'):continue
   m=json.loads(p.read_text());out.append({k:m[k] for k in ('id','name','created','count','bytes')})
  return sorted(out,key=lambda x:x['created'],reverse=True)
 def upload(self,stream,length,name):
  name=safe_name(name)
  if '/' in name or not 0<length<=MAX_UPLOAD:raise AttachmentError('Choisissez un fichier non vide de 50 Mo maximum.')
  with LOCK:
   if len(self.list())>=30:raise AttachmentError('Le carnet contient déjà 30 imports. Retirez un import avant de poursuivre.')
   used=sum(p.stat().st_size for p in self.root.rglob('*') if p.is_file())
   if used+length+MAX_TOTAL>700*1024*1024:raise AttachmentError('L’espace des pièces jointes est rempli. Retirez un import devenu inutile.')
   i=uuid.uuid4().hex;stage=self.root/('.'+i);stage.mkdir(mode=0o700)
   try:
    original=stage/'original';remaining=length
    with original.open('xb') as f:
     while remaining:
      chunk=stream.read(min(65536,remaining))
      if not chunk:raise AttachmentError('Envoi interrompu ; aucun import conservé.')
      f.write(chunk);remaining-=len(chunk)
    content=stage/'content';content.mkdir();ignored=0
    if name.lower().endswith('.zip'):
     with zipfile.ZipFile(original) as z:
      plan=zip_plan(z);budget=0
      for info in plan:
       if any(x in {'.git','node_modules','__pycache__','__MACOSX','.venv','venv'} for x in PurePosixPath(info.filename).parts):ignored+=1;continue
       target=content/info.filename;target.parent.mkdir(parents=True,exist_ok=True)
       with z.open(info) as inp,target.open('xb') as out:
        actual=0
        while True:
         chunk=inp.read(65536)
         if not chunk:break
         actual+=len(chunk);budget+=len(chunk)
         if budget>MAX_TOTAL or actual>info.file_size:raise AttachmentError('Taille décompressée non conforme.')
         out.write(chunk)
    else:shutil.copyfile(original,content/name)
    texts=stage/'texts';texts.mkdir();files=[]
    for n,p in enumerate(sorted(content.rglob('*'))):
     if not p.is_file():continue
     rel=p.relative_to(content).as_posix();kind,mime=identify(p);entry={'path':rel,'bytes':p.stat().st_size,'kind':kind,'mime':mime,'status':'Conservé ; format non lu','sha256':hashlib.sha256(p.read_bytes()).hexdigest()}
     if kind in ('text','document'):
      try:
       if kind=='text':
        with p.open('rb') as f:raw=f.read(200001)
        if b'\x00' in raw:raise ValueError()
        value=raw.decode('utf-8-sig',errors='replace');partial=len(raw)>200000
       else:value=office_text(p);partial=len(value)>200000
       value=value[:200000];key=hashlib.sha256(rel.encode()).hexdigest()+'.txt';(texts/key).write_text(value)
       entry.update(text_key=key,status='Texte partiel' if partial else 'Texte lisible',chars=len(value))
      except Exception:entry['status']='Conservé ; lecture automatique indisponible'
     elif kind in ('image','pdf'):entry['status']='Lecture visuelle par l’IA' if entry['bytes']<=8*1024*1024 else 'Conservé ; trop volumineux pour l’analyse visuelle'
     files.append(entry)
    meta={'id':i,'name':name,'created':datetime.datetime.now(datetime.timezone.utc).isoformat(),'count':len(files),'bytes':sum(f['bytes'] for f in files),'ignored':ignored,'files':files}
    (stage/'meta.json').write_text(json.dumps(meta,ensure_ascii=False));os.replace(stage,self.root/i);return meta
   except Exception as e:
    shutil.rmtree(stage,ignore_errors=True)
    if isinstance(e,AttachmentError):raise
    raise AttachmentError('Ce fichier ou cette archive ne peut pas être lu. Vérifiez son intégrité et son format.') from None
 def remove(self,i):
  with LOCK:shutil.rmtree(self.folder(i))
 def file(self,i,rel):
  m=self.get(i);entry=next((e for e in m['files'] if e['path']==rel),None)
  if not entry:raise AttachmentError('Fichier introuvable dans cet import.')
  return self.folder(i)/'content'/rel,entry
 def read(self,i,rel):
  p,e=self.file(i,rel);out={'path':rel,'kind':e['kind'],'status':e['status']}
  if e.get('text_key'):out['text']=(self.folder(i)/'texts'/e['text_key']).read_text()
  elif e['kind']=='image' and e['bytes']<=8*1024*1024:out['image']='data:'+e['mime']+';base64,'+base64.b64encode(p.read_bytes()).decode()
  return out
 def context(self,ids,visual=True):
  text=[];parts=[];coverage={'included':[],'omitted':[]};chars=0;binary=0;visuals=0
  for i in list(dict.fromkeys(ids))[:20]:
   try:m=self.get(i)
   except AttachmentError:coverage['omitted'].append(str(i)+' : import absent');continue
   text.append('IMPORT '+m['name']+' — '+str(m['count'])+' fichiers, dont '+str(m['ignored'])+' dépendances ignorées.')
   ordered=sorted(m['files'],key=lambda e:(0 if Path(e['path']).name.lower() in ('readme.md','index.html','lisez-moi.md') else 1,e['path']))
   for e in ordered:
    label=m['name']+'/'+e['path']
    if e.get('text_key') and chars<60000:
     value=(self.folder(i)/'texts'/e['text_key']).read_text();available=min(12000,60000-chars);excerpt=value[:available];chars+=len(excerpt);text.append(label+' ['+e['status']+']\n'+excerpt);coverage['included'].append(label+(' (extrait)' if len(value)>len(excerpt) else ''))
    elif visual and e['kind'] in ('image','pdf') and e['bytes']+binary<=8*1024*1024 and visuals<6:
     p,_=self.file(i,e['path']);parts.extend([{'text':'Document joint : '+label},{'inlineData':{'mimeType':e['mime'],'data':base64.b64encode(p.read_bytes()).decode()}}]);binary+=e['bytes'];visuals+=1;coverage['included'].append(label)
    else:coverage['omitted'].append(label+' — '+e['status'])
  text.append('COUVERTURE DE CETTE LECTURE (ne pas prétendre avoir lu les autres fichiers) : '+json.dumps(coverage,ensure_ascii=False))
  return '\n\n'.join(text),parts,coverage
