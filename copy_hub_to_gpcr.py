#!/usr/bin/env python3
"""Copy selected 全国总书目 education/textbook PDFs from MLMRL-Hub into GPCREducation."""
import hashlib,json,os,re,sys,time,urllib.parse
import requests
from huggingface_hub import HfApi, CommitOperationAdd
SRC='VoiceOfML/MLMRL-Hub'; DST='VoiceOfML/GPCREducation'
TOK=os.environ.get('HF_TOKEN','')
MANIFEST=os.environ.get('COPY_MANIFEST','state/hub_to_gpcr_manifest.json')
BLPATH=os.environ.get('GPCR_BLOCKLIST','state/gpcr_blocklist.json')
WORK='/tmp/hub_gpcr_copy'
os.makedirs(WORK,exist_ok=True)
def log(*a): print(time.strftime('%H:%M:%S'),*a,flush=True)
def norm(s):
 s=re.sub(r'\.pdf$','',s,flags=re.I)
 s=re.sub(r'[（(]\d{4}[）)]','',s)
 return re.sub(r'[\s\-—_·、,，.。:：;；!！?？\'"“”‘’《》<>〈〉]+','',s).lower()
def sha256(path):
 h=hashlib.sha256()
 with open(path,'rb') as f:
  for b in iter(lambda:f.read(1<<20),b''): h.update(b)
 return h.hexdigest()
def main():
 items=json.load(open(MANIFEST,encoding='utf-8'))['items']
 bl={'paths':[],'basenames':[],'norms':[],'hashes':[],'keys':[]}
 if os.path.exists(BLPATH):
  try: bl=json.load(open(BLPATH,encoding='utf-8'))
  except Exception as e: log('BL_ERR',e)
 bl_base=set(bl.get('basenames') or []); bl_norm=set(bl.get('norms') or []); bl_hash=set(bl.get('hashes') or [])
 log('START items',len(items),'bytes',sum(x['size'] for x in items),'blocklist',len(bl_base),len(bl_norm),len(bl_hash))
 api=HfApi(token=TOK, endpoint='https://huggingface.co')
 sess=requests.Session(); sess.headers.update({'Authorization':'Bearer '+TOK,'User-Agent':'vomebook-copy'})
 copied=0; copied_bytes=0; skipped=0; failed=0
 BATCH_FILES=18; BATCH_BYTES=300*1024*1024
 batch=[]; batch_bytes=0
 def flush(batch):
  nonlocal copied,copied_bytes,skipped,failed
  if not batch: return True
  # target existence check
  try:
   paths=[x['dst'] for x in batch]
   info=api.get_paths_info(DST,paths=paths,repo_type='dataset')
   exist={p.path for p in info}
   if exist:
    log('TARGET_EXISTS',len(exist),sorted(exist)[:3])
    # drop existing
    batch=[x for x in batch if x['dst'] not in exist]
    if not batch: return True
  except Exception as e:
   log('PATH_CHECK_ERR',type(e).__name__,str(e)[:100])
  ops=[CommitOperationAdd(path_in_repo=x['dst'],path_or_fileobj=x['local']) for x in batch]
  for att in range(8):
   try:
    res=api.create_commit(repo_id=DST,repo_type='dataset',operations=ops,
        commit_message='Copy %d 全国总书目 education/textbook PDFs from MLMRL-Hub' % len(batch))
    cid=getattr(res,'oid',str(res))
    log('COMMIT_OK',len(batch),str(cid)[:16])
    for x in batch:
     copied+=1; copied_bytes+=x['size']
     try: os.remove(x['local'])
     except OSError: pass
    return True
   except Exception as e:
    s=str(e); log('COMMIT_ERR',att,type(e).__name__,s[:180])
    if '429' in s or 'rate limit' in s.lower() or 'Too Many' in s:
     time.sleep(min(300,30+att*30)); continue
    if 'already exists' in s.lower() or '409' in s:
     # retry smaller? split batch
     if len(batch)>1:
      mid=len(batch)//2
      ok1=flush(batch[:mid]); ok2=flush(batch[mid:]); return ok1 and ok2
     skipped+=1
     try: os.remove(batch[0]['local'])
     except OSError: pass
     return False
    if len(batch)>1:
     mid=len(batch)//2
     ok1=flush(batch[:mid]); ok2=flush(batch[mid:]); return ok1 and ok2
    failed+=1; time.sleep(5); continue
  failed+=len(batch); return False
 for i,x in enumerate(items):
  base=os.path.basename(x['dst'])
  if base in bl_base or norm(base) in bl_norm:
   log('SKIP_BLOCKLIST',base); skipped+=1; continue
  local=os.path.join(WORK, x['dst'].replace('/','__'))
  if not os.path.exists(local) or os.path.getsize(local)!=x['size']:
   ok=False; last=''
   for att in range(6):
    try:
     repo=x.get('repo') or SRC
     url='https://huggingface.co/datasets/%s/resolve/main/%s' % (repo,urllib.parse.quote(x['src'],safe='/'))
     with sess.get(url,stream=True,timeout=(30,180)) as r:
      if r.status_code==200:
       tmp=local+'.part'
       with open(tmp,'wb') as f:
        for chunk in r.iter_content(1<<20): f.write(chunk)
       os.replace(tmp,local); ok=True; break
      last=f'{r.status_code} {r.text[:100]}'
    except Exception as e: last=type(e).__name__+':'+str(e)[:120]
    log('DL_RETRY',att,x['src'][:80],last); time.sleep(2+att*2)
   if not ok or os.path.getsize(local)!=x['size']:
    log('DL_FAIL',x['src'][:100],last); failed+=1; continue
  h=sha256(local)
  if h in bl_hash:
   log('SKIP_HASH_BLOCKLIST',base); skipped+=1
   try: os.remove(local)
   except OSError: pass
   continue
  x['local']=local
  batch.append(x); batch_bytes+=x['size']
  if len(batch)>=BATCH_FILES or batch_bytes>=BATCH_BYTES:
   flush(batch); batch=[]; batch_bytes=0
  if i%10==0: log('PROGRESS',i+1,'/',len(items),'copied',copied,'failed',failed)
 if batch: flush(batch)
 log('COPY_DONE copied',copied,'skipped',skipped,'failed',failed,'copied_bytes',copied_bytes)
 return 0 if failed==0 else 2
if __name__=='__main__': sys.exit(main())
