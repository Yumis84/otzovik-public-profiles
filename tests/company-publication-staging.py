import importlib.util,json,pathlib,uuid
root=pathlib.Path(__file__).resolve().parents[1]
s=importlib.util.spec_from_file_location('stage',root/'scripts/company-publication-staging.py');stage=importlib.util.module_from_spec(s);s.loader.exec_module(stage)
company='4616c65b-5ebb-4c13-b2ef-24e2bc40d623'
snapshot=dict(id=company,slug='synthetic',name='Synthetic',sources=[],reviews=[],questions_answers=[],native_rating={'rating':None,'review_count':0},locations=[],services=[],media=[])
class Transport:
 def __init__(self,mode='ok'):self.mode=mode;self.objects={};self.registered=False;self.failed=False;self.calls=[];self.receipts=0;self.public_checked=False
 def __call__(self,url,method,headers,data):
  self.calls.append(url);assert url.startswith(stage.ORIGIN+'/');assert 'rzhlcszqtuhkhfibygnk' not in url
  if url.endswith('/health'):return 200,json.dumps({'project_id':'salmcnhexlftrgtiryyo','protocol':'company-publication-v1'}).encode()
  if '/rpc/' in url:
   name=url.rsplit('/',1)[-1];p=json.loads(data)
   if name=='company_publish_worker_claim_one':return 200,json.dumps({'id':p['p_attempt'],'company_id':company,'slug':'synthetic','snapshot':snapshot,'run_id':p['p_run']}).encode()
   if name=='company_publish_worker_heartbeat':return 200,b'true'
   if name=='company_publish_worker_register':self.registered=True;return 200,b'true'
   if name=='company_publish_worker_confirm_delivery':
    assert self.public_checked and self.registered
    self.receipts+=1
    assert len(p['p_digest'])==64 and len(p['p_index_sha256'])==64
    if self.mode=='receipt_lost' and self.receipts==1:raise OSError('lost reply')
    return 200,b'false' if self.mode=='receipt_denied' else b'true'
   if name=='company_publish_worker_fail':self.failed=True;return 200,b'true'
  if '/storage/' in url:
   path=url.split(stage.BUCKET+'/')[-1]
   if method=='POST':assert headers['x-upsert']=='false';self.objects[path]=data;return 200,b'{}'
   raw=self.objects[path];return 200,(b'corrupted' if self.mode=='readback' else raw)
  if url==stage.ROUTE+'synthetic/':
   assert 'Authorization' not in headers
   self.public_checked=True
   return (503,b'') if self.mode=='route' else (200,next(v for k,v in self.objects.items() if k.endswith('/index.html')))
  raise AssertionError(url)
for mode in ['ok','readback','route','receipt_lost','receipt_denied']:
 transport=Transport(mode);worker=stage.StagingPublisher('fixture-secret',transport)
 attempt=str(uuid.uuid4())
 if mode=='readback':
  try:
   worker.prepare(attempt)
  except ValueError:
   assert transport.failed and not transport.registered and not transport.public_checked
  else:
   raise AssertionError('corrupt object got integrity confirmation')
  continue
 prepared=worker.prepare(attempt)
 assert prepared['status']=='integrity_verified' and prepared['attempt_id']==attempt
 assert transport.registered and not transport.public_checked and transport.receipts==0
 try:
  public=worker.confirm_public(attempt,prepared['run_id'],prepared['slug'],prepared['revision'],prepared['index_sha256'])
 except ValueError:
  assert mode in {'route','receipt_denied'}
  assert transport.receipts == (2 if mode=='receipt_denied' else 0)
 else:
  assert mode in {'ok','receipt_lost'} and public['status']=='public_https_verified'
  assert transport.receipts == (2 if mode=='receipt_lost' else 1)
 assert not transport.failed
 print('PASS distinct integrity and public HTTPS outcomes: '+mode)

# Exercise the actual nested source fetch callback, without network or renderer.
class SourceProbe(Exception):pass
class SourceTransport(Transport):
 def __call__(self,url,method,headers,data):
  if '/object/authenticated/company-media/' in url:
   assert url==stage.ORIGIN+'/storage/v1/object/authenticated/company-media/'+company+'/photo/a%3Fb%23c%25d%20e.jpg'
   assert headers['Authorization']=='Bearer fixture-secret'
   self.source_checked=True
   return 200,b'fixture'
  return super().__call__(url,method,headers,data)
probe=SourceTransport();probe.source_checked=False
worker=stage.StagingPublisher('fixture-secret',probe)
worker.worker.validate_snapshot=lambda _:None
snapshot['media']=[{}]
def export_probe(payload,root,fetch):
 assert fetch(company+'/photo/a?b#c%d e.jpg')==b'fixture'
 raise SourceProbe()
worker.media.export_media=export_probe
try:worker.prepare(str(uuid.uuid4()))
except SourceProbe:assert probe.source_checked and probe.failed and not probe.registered
else:raise AssertionError('probe did not execute')
print('PASS source path encoding and staging authorization')

# Real renderer subprocess must not inherit the synthetic staging key.
import os,tempfile
snapshot['media']=[]
previous=os.environ.get('OTZOVIK_STAGING_SERVICE_KEY')
os.environ['OTZOVIK_STAGING_SERVICE_KEY']='fixture-secret'
try:
 with tempfile.TemporaryDirectory() as tmp:
  renderer=pathlib.Path(tmp)/'probe.py'
  renderer.write_text("import os,runpy\nassert 'OTZOVIK_STAGING_SERVICE_KEY' not in os.environ\nrunpy.run_path("+repr(str(root/'scripts/render-profile.py'))+",run_name='__main__')\n")
  probe=Transport()
  result=stage.StagingPublisher('fixture-secret',probe).prepare(str(uuid.uuid4()),renderer=renderer)
  assert result['status']=='integrity_verified' and probe.registered
finally:
 if previous is None:os.environ.pop('OTZOVIK_STAGING_SERVICE_KEY',None)
 else:os.environ['OTZOVIK_STAGING_SERVICE_KEY']=previous
print('PASS renderer subprocess excludes staging key')
