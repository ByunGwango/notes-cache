#!/usr/bin/env python3
"""VOMEDIA audio relay bulk: Bilibili audio -> m4a -> HF VOMEDIA.
Batches 100 files / 800MB, pacing, Retry-After, basename dedup."""
import argparse, json, os, random, re, sys, time, hashlib
from pathlib import Path
import requests
from huggingface_hub import CommitOperationAdd, HfApi
UA='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
HF_REPO=os.environ.get('HF_REPO','VoiceOfML/VOMEDIA'); HF_TOKEN=os.environ.get('HF_TOKEN','')
DRY=os.environ.get('DRY_RUN','').lower() in ('1','true','yes','on')
LAST_COMMIT_TS=0.0
def log(*a): print(time.strftime('%H:%M:%S'),*a,flush=True)
class Bili:
    def __init__(self):
        self.s=requests.Session(); self.s.headers.update({'User-Agent':UA})
        r=self.s.get('https://www.bilibili.com/',timeout=(15,30)); log('BILI_HOME',r.status_code,'cookies',len(self.s.cookies))
    def api(self,path,params):
        h={'Referer':'https://www.bilibili.com/'}; last=None
        for i in range(6):
            try:
                r=self.s.get('https://api.bilibili.com'+path,params=params,headers=h,timeout=(15,30))
                if r.status_code==412: time.sleep(5+i*3); continue
                return r.json()
            except Exception as e:
                last=repr(e); time.sleep(2+i)
        return {'code':-1,'message':last}
    def get_audio(self,bvid):
        v=self.api('/x/web-interface/view',{'bvid':bvid})
        if v.get('code')!=0: raise RuntimeError('view failed %s %s'%(v.get('code'),str(v.get('message'))[:100]))
        d=v.get('data') or {}; pages=d.get('pages') or []
        if len(pages)!=1: raise RuntimeError('not single page: %d'%len(pages))
        cid=d.get('cid') or pages[0].get('cid'); dur=int(d.get('duration') or 0)
        p=self.api('/x/player/playurl',{'bvid':bvid,'cid':cid,'qn':64,'fnval':16,'fourk':1})
        if p.get('code')!=0: raise RuntimeError('playurl failed %s'%p.get('code'))
        pd=p.get('data') or {}; auds=(pd.get('dash') or {}).get('audio') or []
        if not auds: raise RuntimeError('no dash audio')
        auds.sort(key=lambda a:int(a.get('bandwidth') or 0),reverse=True)
        aud=auds[0]; urls=[]
        for u in [aud.get('baseUrl') or aud.get('base_url')]+list(aud.get('backupUrl') or aud.get('backup_url') or []):
            if u and u not in urls: urls.append(u)
        if not urls: raise RuntimeError('no audio url')
        return {'title':d.get('title'),'dur':dur,'cid':cid,'quality':aud.get('id'),'bandwidth':aud.get('bandwidth'),'urls':urls,'vowner':(d.get('owner') or {}).get('name')}
    def download(self,bvid,out_path):
        info=self.get_audio(bvid); tmp=str(out_path)+'.part'; last=None
        for attempt in range(8):
            url=info['urls'][attempt % len(info['urls'])]
            try:
                cur=os.path.getsize(tmp) if os.path.exists(tmp) else 0
                h={'User-Agent':UA,'Referer':'https://www.bilibili.com/','Accept':'*/*','Range':'bytes=%d-'%cur}
                with self.s.get(url,headers=h,stream=True,timeout=(20,300)) as r:
                    if r.status_code not in (200,206): raise RuntimeError('HTTP %s'%r.status_code)
                    if r.status_code==200 and cur>0: cur=0
                    mode='ab' if cur>0 else 'wb'; total=cur
                    with open(tmp,mode) as f:
                        for chunk in r.iter_content(512*1024):
                            if chunk: f.write(chunk); total+=len(chunk)
                if total<20000: raise RuntimeError('too small %d'%total)
                head=open(tmp,'rb').read(16)
                if b'ftyp' not in head and head[:4]!=b'RIFF' and not head.startswith(b'ID3'):
                    raise RuntimeError('bad audio header %r'%head[:12])
                os.replace(tmp,out_path); size=os.path.getsize(out_path)
                return {**info,'size':size,'urls':None,'vtitle':info['title']}
            except Exception as e:
                last=e; log('AUDIO_DL_RETRY',bvid,attempt,repr(e)[:150])
                if attempt<7: time.sleep(min(2+attempt*1.5,10))
                if attempt in (3,5):
                    try: info=self.get_audio(bvid)
                    except Exception as e2: log('AUDIO_REFRESH_ERR',bvid,repr(e2)[:120])
        raise RuntimeError('audio download failed: %r'%last)
def upload_batch(api,batch,msg):
    global LAST_COMMIT_TS
    if not batch: return True,None
    ops=[CommitOperationAdd(path_in_repo=it['dst'],path_or_fileobj=it['local']) for it in batch]
    last=None
    interval=float(os.environ.get('AUDIO_COMMIT_INTERVAL','90') or 0)
    for attempt in range(5):
        try:
            if interval:
                wait=LAST_COMMIT_TS+interval-time.time()
                if wait>0: log('PACE_WAIT',round(wait,1),'s',msg[:40]); time.sleep(wait)
            res=api.create_commit(repo_id=HF_REPO,repo_type='dataset',revision='main',operations=ops,commit_message=msg,num_threads=4)
            LAST_COMMIT_TS=time.time(); return True,getattr(res,'oid',str(res))
        except Exception as e:
            last=e; log('UPLOAD_RETRY',msg[:50],attempt,repr(e)[:1200])
            resp=getattr(e,'response',None); ra=None
            try:
                if resp is not None: ra=resp.headers.get('Retry-After') or resp.headers.get('retry-after')
            except Exception: ra=None
            status=getattr(resp,'status_code',None) if resp is not None else None
            if status==429 or '429 Too Many Requests' in str(e):
                try: w=int(float(ra))+30 if ra else 3600
                except Exception: w=3600
                w=max(60,min(w,3900)); log('RATE_WAIT',w,'s'); time.sleep(w); continue
            if 'too many files per directory' in str(e).lower():
                log('DIR_LIMIT_ERR',msg[:80]); return False,None
            if attempt<4: time.sleep(8+min(attempt*8,50))
    if len(batch)>1:
        mid=len(batch)//2
        ok1,c1=upload_batch(api,batch[:mid],msg+' (p1)')
        ok2,c2=upload_batch(api,batch[mid:],msg+' (p2)')
        return (ok1 and ok2),(c2 or c1)
    log('UPLOAD_FAIL',msg,repr(last)[:250]); return False,None
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--manifest',required=True); ap.add_argument('--limit',type=int,default=0)
    ap.add_argument('--shard-index',type=int,default=0); ap.add_argument('--shard-count',type=int,default=1)
    ap.add_argument('--max-files',type=int,default=int(os.environ.get('AUDIO_MAX_FILES','0') or 0))
    args=ap.parse_args()
    manifest=json.load(open(args.manifest,encoding='utf-8')); items=manifest.get('items',manifest)
    if args.shard_count and args.shard_count>1: items=[it for i,it in enumerate(items) if i%args.shard_count==args.shard_index]
    if args.limit: items=items[:args.limit]
    log('AUDIO_MANIFEST',args.manifest,'shard',args.shard_index,'/',args.shard_count,'items',len(items),'max',args.max_files)
    api=HfApi(token=HF_TOKEN,endpoint=os.environ.get('HF_ENDPOINT','https://huggingface.co'))
    existing=set()
    try:
        for x in api.list_repo_tree(repo_id=HF_REPO,repo_type='dataset',path_in_repo='文艺作品/音频',recursive=True):
            if x.__class__.__name__=='RepoFile' and x.path.lower().endswith(('.m4a','.mp3','.flac','.wav','.aac')): existing.add(os.path.basename(x.path).lower())
    except Exception as e: log('EXISTING_NAMES_WARN',repr(e)[:120])
    # also exact dst precheck
    dsts=[it['dst'] for it in items]
    for i in range(0,len(dsts),40):
        try:
            for x in api.get_paths_info(repo_id=HF_REPO,paths=dsts[i:i+40],repo_type='dataset'): existing.add(os.path.basename(x.path).lower())
        except Exception: pass
    log('EXISTING_NAMES',len(existing))
    bili=Bili() if any(it.get('source','bilibili')=='bilibili' for it in items) else None
    tmpdir=Path('/tmp/vomedia_audio_relay'); tmpdir.mkdir(exist_ok=True)
    pending=[]; pending_bytes=0; okn=failn=skipn=0; results=[]
    BATCH_FILES=int(os.environ.get('AUDIO_BATCH_FILES','100')); BATCH_BYTES=int(os.environ.get('AUDIO_BATCH_MB','800'))*1024*1024
    def flush(reason):
        nonlocal pending,pending_bytes,okn,failn
        while pending:
            b=[]; cb=0
            while pending and len(b)<BATCH_FILES:
                x=pending[0]
                if b and cb+x['size']>BATCH_BYTES: break
                pending.pop(0); b.append(x); cb+=x['size']
            pending_bytes=sum(x['size'] for x in pending)
            msg='VOMEDIA 老音频补全: %d files (%s)'%(len(b),reason)
            ok,oid=upload_batch(api,b,msg)
            if ok:
                for x in b:
                    results.append({'title':x['title'],'dst':x['dst'],'bvid':x['bvid'],'status':'uploaded','commit':oid,'size':x['size']}); log('UPLOAD_OK',x['title'],'->',x['dst'],'size',x['size']); okn+=1
            else:
                for x in b:
                    results.append({'title':x['title'],'dst':x['dst'],'bvid':x['bvid'],'status':'error','error':'upload failed'}); failn+=1
            for x in b:
                try: os.remove(x['local'])
                except Exception: pass
    for idx,it in enumerate(items,1):
        if args.max_files and okn+len(pending)>=args.max_files:
            flush('target batch'); break
        title=it['title']; dst=it['dst']; bvid=it.get('bvid'); bn=os.path.basename(dst).lower()
        if bn in existing:
            log('SKIP_EXISTS',dst); skipn+=1; results.append({'title':title,'dst':dst,'status':'skip_exists'}); continue
        local=tmpdir/('%s_%03d.m4a'%(hashlib.md5(str(bvid or idx).encode()).hexdigest()[:6],idx))
        try:
            meta=bili.download(bvid,local)
            min_sec=int(it.get('min_sec') or 0)
            if min_sec and meta['dur']<min_sec: raise RuntimeError('duration %d < %d'%(meta['dur'],min_sec))
            if DRY:
                log('DRY_OK',bvid,meta['size']); results.append({'title':title,'dst':dst,'bvid':bvid,'status':'dry_ok','size':meta['size']}); local.unlink(); continue
            existing.add(bn)
            pending.append({'title':title,'dst':dst,'bvid':bvid,'local':str(local),'size':meta['size'],'meta':meta})
            pending_bytes+=meta['size']
            log('AUDIO_OK',bvid,'dur',meta['dur'],'q',meta['quality'],'MB',round(meta['size']/2**20,2),'->',dst)
            if len(pending)>=BATCH_FILES or pending_bytes>=BATCH_BYTES: flush('cross-category batch')
        except Exception as e:
            log('ITEM_FAIL',title,bvid,repr(e)[:350]); failn+=1; results.append({'title':title,'dst':dst,'bvid':bvid,'status':'error','error':repr(e)[:300]})
            for p in (local,Path(str(local)+'.part')):
                try: p.unlink()
                except Exception: pass
    flush('tail batch')
    summary={'repo':HF_REPO,'total':len(items),'ok':okn,'fail':failn,'skipped':skipn,'results':results[-200:],'time':time.strftime('%Y-%m-%d %H:%M:%S')}
    print('AUDIO_RELAY_SUMMARY='+json.dumps(summary,ensure_ascii=False,separators=(',',':')))
    log('AUDIO_DONE ok',okn,'fail',failn,'skip',skipn)
if __name__=='__main__': main()
