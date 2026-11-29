#!/usr/bin/env python3
"""Manual staging-only delivery adapter. Never schedules or deploys itself."""
import argparse,re,hashlib,importlib.util,json,mimetypes,os,pathlib,subprocess,sys,tempfile,urllib.error,urllib.parse,urllib.request,uuid
ORIGIN='https://salmcnhexlftrgtiryyo.supabase.co'
BUCKET='company-publication-artifacts-staging'
ROUTE=ORIGIN+'/functions/v1/company-public-profile/'
LIMIT=5242880

def load_module(name):
 s=importlib.util.spec_from_file_location(name,pathlib.Path(__file__).with_name(name));m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m

class StagingPublisher:
 def __init__(self,key,transport=None):
  if not key:raise ValueError('staging service key required')
  self.key=key;self.transport=transport or self.http;self.worker=load_module('company-publication-worker.py');self.media=load_module('company-publication-media.py')
 def http(self,url,method,headers,data):
  if not url.startswith(ORIGIN+'/'):raise ValueError('non-staging request denied')
  class NoRedirect(urllib.request.HTTPRedirectHandler):
   def redirect_request(self,*args,**kwargs):raise ValueError('redirect denied')
  req=urllib.request.Request(url,method=method,headers=headers,data=data)
  try:
   with urllib.request.build_opener(NoRedirect).open(req,timeout=30) as r:return r.status,r.read(LIMIT+1)
  except urllib.error.HTTPError as e:return e.code,b''
 def request(self,url,method='GET',data=None,mime=None,auth=True):
  if not url.startswith(ORIGIN+'/'):raise ValueError('non-staging request denied')
  headers={'apikey':self.key,'Authorization':'Bearer '+self.key} if auth else {}
  if mime:headers['Content-Type']=mime
  if method=='POST' and '/storage/' in url:headers['x-upsert']='false'
  status,body=self.transport(url,method,headers,data)
  if len(body)>LIMIT:raise ValueError('oversize response')
  return status,body
 def rpc(self,name,args):
  status,body=self.request(ORIGIN+'/rest/v1/rpc/'+name,'POST',json.dumps(args).encode(),'application/json')
  if status!=200:raise ValueError('staging RPC failed: '+name)
  return json.loads(body)
 def prepare(self,attempt_id,renderer=None):
  status,body=self.request(ROUTE+'health',auth=False)
  if status!=200 or json.loads(body)!={'project_id':'salmcnhexlftrgtiryyo','protocol':'company-publication-v1'}:raise ValueError('staging route is not ready')
  run=str(uuid.uuid4());job=self.rpc('company_publish_worker_claim_one',{'p_attempt':str(uuid.UUID(attempt_id)),'p_run':run})
  if job is None:return None
  attempt=str(uuid.UUID(job['id']));identity={'p_attempt':attempt,'p_run':run}
  registering=False
  try:
   snapshot=job['snapshot'];self.worker.validate_snapshot(snapshot)
   if str(uuid.UUID(snapshot['id']))!=job['company_id'] or snapshot['slug']!=job['slug'] or len(snapshot['media'])>20:raise ValueError('invalid job scope')
   def heartbeat():
    if self.rpc('company_publish_worker_heartbeat',identity) is not True:raise ValueError('lease lost')
   with tempfile.TemporaryDirectory(prefix='otzovik-company-staging-') as t:
    root=pathlib.Path(t);payload=json.loads(json.dumps(snapshot))
    def fetch_image(obj):
     heartbeat();status,body=self.request(ORIGIN+'/storage/v1/object/authenticated/company-media/'+urllib.parse.quote(obj,safe='/'))
     if status!=200:raise ValueError('source image unavailable')
     return body
    if payload['media']:self.media.export_media(payload,root/'media',fetch=fetch_image)
    src=root/'input.json';src.write_text(json.dumps(payload,ensure_ascii=False),encoding='utf-8')
    heartbeat();subprocess.run([sys.executable,str(renderer or pathlib.Path(__file__).with_name('render-profile.py')),'--slug',payload['slug'],'--data',str(src),'--output',str(root/'render')],check=True,capture_output=True,env={k:v for k,v in os.environ.items() if k!='OTZOVIK_STAGING_SERVICE_KEY'})
    artifact=root/'render'/payload['slug']
    if (root/'media').exists():(root/'media').rename(artifact/'media')
    if json.loads((artifact/'profile.json').read_text(encoding='utf-8'))!=payload:raise ValueError('rendered identity mismatch')
    manifest=self.worker.manifest(artifact);digest=self.worker.digest(manifest)
    for name,expected in manifest.items():
     heartbeat();raw=(artifact/name).read_bytes()
     if len(raw)>LIMIT:raise ValueError('artifact too large')
     object_name=job['company_id']+'/'+digest+'/'+name
     upload=ORIGIN+'/storage/v1/object/'+BUCKET+'/'+urllib.parse.quote(object_name,safe='/')
     mime={'.html':'text/html','.css':'text/css','.json':'application/json','.md':'text/plain','.txt':'text/plain','.png':'image/png','.jpg':'image/jpeg','.jpeg':'image/jpeg','.webp':'image/webp'}[pathlib.Path(name).suffix]
     status,_=self.request(upload,'POST',raw,mime)
     if status not in (200,201,400,409):raise ValueError('artifact upload failed')
     status,readback=self.request(ORIGIN+'/storage/v1/object/authenticated/'+BUCKET+'/'+urllib.parse.quote(object_name,safe='/'))
     if status!=200 or hashlib.sha256(readback).hexdigest()!=expected:raise ValueError('artifact readback mismatch')
    registering=True
    registered=self.rpc('company_publish_worker_register',dict(identity,p_manifest=manifest,p_digest=digest))
    if registered is not True:raise ValueError('registration denied')
    return {'attempt_id':attempt,'run_id':run,'slug':job['slug'],'revision':digest,
            'index_sha256':manifest['index.html'],'status':'integrity_verified'}
  except Exception:
   if not registering:self.rpc('company_publish_worker_fail',identity)
   raise

 def confirm_public(self,attempt_id,run_id,slug,revision,index_sha256):
  if not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,61}[a-z0-9]',slug) or '--' in slug:
   raise ValueError('invalid slug')
  identity={'p_attempt':str(uuid.UUID(attempt_id)),'p_run':str(uuid.UUID(run_id))}
  status,public=self.request(ROUTE+slug+'/',auth=False)
  if status!=200 or hashlib.sha256(public).hexdigest()!=index_sha256:
   raise ValueError('public HTTPS verification failed')
  receipt=dict(identity,p_digest=revision,p_index_sha256=index_sha256)
  for retry in range(2):
   try:
    if self.rpc('company_publish_worker_confirm_delivery',receipt) is not True:
     raise ValueError('public delivery receipt rejected')
    break
   except (OSError,ValueError):
    if retry:raise
  return {'attempt_id':attempt_id,'revision':revision,'public_url':ROUTE+slug+'/','status':'public_https_verified'}

def main():
 p=argparse.ArgumentParser(description=__doc__)
 modes=p.add_subparsers(dest='mode',required=True)
 prepare=modes.add_parser('prepare')
 prepare.add_argument('attempt')
 confirm=modes.add_parser('confirm-public')
 for field in ('attempt','run','slug','revision','index_sha256'):confirm.add_argument(field)
 args=p.parse_args()
 try:
  publisher=StagingPublisher(os.environ.get('OTZOVIK_STAGING_SERVICE_KEY'))
  result=(publisher.prepare(args.attempt) if args.mode=='prepare' else
          publisher.confirm_public(args.attempt,args.run,args.slug,args.revision,args.index_sha256))
  if result is None:raise ValueError('attempt is not queued')
  print(json.dumps(result))
 except Exception:raise SystemExit('Staging publication step failed; inspect private operator diagnostics')

if __name__=='__main__':main()
