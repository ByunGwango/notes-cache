#!/usr/bin/env python3
"""VOMEDIA audio relay: Bilibili audio stream (dash) -> download m4a -> upload to HF VOMEDIA.
No media committed to GitHub; no artifacts. Only target repo: VoiceOfML/VOMEDIA.
"""
import argparse, json, os, random, re, shutil, sys, time
from pathlib import Path
import requests
from huggingface_hub import CommitOperationAdd, HfApi

UA='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
HF_REPO=os.environ.get('HF_REPO','VoiceOfML/VOMEDIA')
HF_TOKEN=os.environ.get('HF_TOKEN','')
DRY=os.environ.get('DRY_RUN','').lower() in ('1','true','yes','on')

def log(*a): print(time.strftime('%H:%M:%S'),*a,flush=True)

class Bili:
    def __init__(self):
        self.s=requests.Session()
        self.s.headers.update({'User-Agent':UA})
        r=self.s.get('https://www.bilibili.com/',timeout=(15,30))
        log('BILI_HOME',r.status_code,'cookies',list(self.s.cookies.keys()))
    def refresh(self):
        try:
            self.s.cookies.clear()
            self.s.get('https://www.bilibili.com/',timeout=(15,30))
        except Exception: pass
    def api(self,path,params):
        h={'Referer':'https://www.bilibili.com/'}
        last=None
        for i in range(6):
            try:
                r=self.s.get('https://api.bilibili.com'+path,params=params,headers=h,timeout=(15,30))
                try: return r.json()
                except Exception:
                    last='non-json status=%s body=%r'%(r.status_code,r.text[:100]); log('API_NONJSON',path,last); self.refresh()
            except Exception as e:
                last=repr(e); log('API_ERR',path,last[:180])
            if i<5: time.sleep(2+i)
        return {'code':-1,'message':last}
    def get_audio(self,bvid):
        v=self.api('/x/web-interface/view',{'bvid':bvid})
        if v.get('code')!=0: raise RuntimeError('view failed %s %s'%(v.get('code'),str(v.get('message'))[:120]))
        d=v.get('data') or {}; pages=d.get('pages') or []
        if len(pages)!=1: raise RuntimeError('not single page: %d'%len(pages))
        cid=d.get('cid') or pages[0].get('cid'); dur=int(d.get('duration') or 0)
        p=self.api('/x/player/playurl',{'bvid':bvid,'cid':cid,'qn':64,'fnval':16,'fourk':1})
        if p.get('code')!=0: raise RuntimeError('playurl failed %s %s'%(p.get('code'),str(p.get('message'))[:120]))
        pd=p.get('data') or {}; dash=pd.get('dash') or {}; auds=dash.get('audio') or []
        if not auds: raise RuntimeError('no dash audio')
        auds.sort(key=lambda a:int(a.get('bandwidth') or 0),reverse=True)
        aud=auds[0]
        urls=[]
        for u in [aud.get('baseUrl') or aud.get('base_url')]+list(aud.get('backupUrl') or aud.get('backup_url') or []):
            if u and u not in urls: urls.append(u)
        if not urls: raise RuntimeError('no audio url')
        return {'title':d.get('title'),'dur':dur,'cid':cid,'quality':aud.get('id'),'bandwidth':aud.get('bandwidth'),
                'urls':urls,'vowner':(d.get('owner') or {}).get('name')}
    def download(self,bvid,out_path):
        info=self.get_audio(bvid)
        tmp=str(out_path)+'.part'; last=None
        size=0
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
                            if not chunk: continue
                            f.write(chunk); total+=len(chunk)
                if total<20000: raise RuntimeError('too small %d'%total)
                head=open(tmp,'rb').read(16)
                if b'ftyp' not in head and head[:4]!=b'RIFF' and not head.startswith(b'ID3'):
                    raise RuntimeError('bad audio header %r'%head[:12])
                os.replace(tmp,out_path); size=os.path.getsize(out_path)
                return {**info,'size':size,'urls':None,'vtitle':info['title']}
            except Exception as e:
                last=e; log('AUDIO_DL_RETRY',bvid,attempt,repr(e)[:180],'have',os.path.getsize(tmp) if os.path.exists(tmp) else 0)
                if attempt<7: time.sleep(min(2+attempt*1.5,10))
                if attempt in (3,5):
                    try: info=self.get_audio(bvid)
                    except Exception as e2: log('AUDIO_REFRESH_ERR',bvid,repr(e2)[:120])
        raise RuntimeError('audio download failed: %r'%last)

def upload_batch(api,batch,msg):
    if not batch: return True,None
    ops=[CommitOperationAdd(path_in_repo=it['dst'],path_or_fileobj=it['local']) for it in batch]
    last=None
    for attempt in range(8):
        try:
            res=api.create_commit(repo_id=HF_REPO,repo_type='dataset',revision='main',operations=ops,commit_message=msg,num_threads=4)
            return True,getattr(res,'oid',str(res))
        except Exception as e:
            last=e; log('UPLOAD_RETRY',msg[:50],attempt,repr(e)[:200])
            if len(batch)>1 and attempt==1:
                mid=len(batch)//2
                ok1,c1=upload_batch(api,batch[:mid],msg+' (part1)')
                ok2,c2=upload_batch(api,batch[mid:],msg+' (part2)')
                return (ok1 and ok2), (c2 or c1)
            if attempt<7: time.sleep(4+3*attempt+random.random()*2)
    log('UPLOAD_FAIL',msg,repr(last)[:200]); return False,None

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--manifest',required=True); ap.add_argument('--limit',type=int,default=0)
    ap.add_argument('--shard-index',type=int,default=0); ap.add_argument('--shard-count',type=int,default=1); args=ap.parse_args()
    manifest=json.load(open(args.manifest,encoding='utf-8')); items=manifest.get('items',manifest)
    if args.shard_count and args.shard_count>1:
        items=[it for i,it in enumerate(items) if i%args.shard_count==args.shard_index]
    if args.limit: items=items[:args.limit]
    log('AUDIO_MANIFEST',args.manifest,'shard',args.shard_index,'/',args.shard_count,'items',len(items))
    api=HfApi(token=HF_TOKEN,endpoint=os.environ.get('HF_ENDPOINT','https://huggingface.co'))
    dsts=[it['dst'] for it in items]; existing=set()
    try:
        for i in range(0,len(dsts),40):
            for x in api.get_paths_info(repo_id=HF_REPO,paths=dsts[i:i+40],repo_type='dataset'): existing.add(x.path)
    except Exception as e: log('PRECHECK_WARN',repr(e)[:150])
    bili=Bili() if any(it.get('source','bilibili')=='bilibili' for it in items) else None
    tmpdir=Path('/tmp/vomedia_audio_relay'); tmpdir.mkdir(exist_ok=True)
    ready=[]; results=[]
    for idx,it in enumerate(items,1):
        title=it['title']; dst=it['dst']; bvid=it.get('bvid')
        if dst in existing:
            log('SKIP_EXISTS',dst); results.append({'title':title,'dst':dst,'status':'skip_exists'}); continue
        log('ITEM',idx,'/',len(items),title,bvid,'->',dst)
        local=tmpdir/('%03d.m4a'%idx)
        try:
            if it.get('source','bilibili')!='bilibili': raise RuntimeError('only bilibili audio implemented')
            meta=bili.download(bvid,local)
            min_sec=int(it.get('min_sec') or 0)
            if min_sec and meta['dur']<min_sec: raise RuntimeError('duration %d < min_sec %d'%(meta['dur'],min_sec))
            if DRY:
                log('DRY_OK',bvid,meta['size']); results.append({'title':title,'dst':dst,'status':'dry_ok',**meta}); local.unlink(); continue
            ready.append({'title':title,'dst':dst,'bvid':bvid,'local':str(local),'meta':meta})
            log('AUDIO_OK',bvid,'dur',meta['dur'],'q',meta['quality'],'MB',round(meta['size']/2**20,2))
        except Exception as e:
            log('ITEM_FAIL',title,bvid,repr(e)[:250]); results.append({'title':title,'dst':dst,'bvid':bvid,'status':'error','error':repr(e)[:250]})
            try: local.unlink()
            except Exception: pass
            try: Path(str(local)+'.part').unlink()
            except Exception: pass
    # upload ready in batches of <=10 files / <=150MB
    batches=[]; cur=[]; csz=0
    for r in ready:
        sz=r['meta']['size']
        if cur and (len(cur)>=10 or csz+sz>150*1024*1024):
            batches.append(cur); cur=[]; csz=0
        cur.append(r); csz+=sz
    if cur: batches.append(cur)
    for bi,b in enumerate(batches,1):
        msg='VOMEDIA 老音频补全: %d files (batch %d/%d)'%(len(b),bi,len(batches))
        log('COMMIT',bi,len(b),round(sum(x['meta']['size'] for x in b)/2**20,1),'MB')
        ok,oid=upload_batch(api,b,msg)
        if not ok:
            for x in b: results.append({'title':x['title'],'dst':x['dst'],'bvid':x['bvid'],'status':'error','error':'upload failed'})
        else:
            for x in b:
                rsize=None
                try:
                    vi=api.get_paths_info(repo_id=HF_REPO,paths=[x['dst']],repo_type='dataset')
                    if vi: rsize=getattr(vi[0],'size',None)
                except Exception: pass
                results.append({'title':x['title'],'dst':x['dst'],'bvid':x['bvid'],'status':'uploaded','commit':oid,'remote_size':rsize,'dur':x['meta']['dur'],'quality':x['meta']['quality'],'size':x['meta']['size'],'vtitle':x['meta'].get('vtitle')})
                log('UPLOAD_OK',x['title'],x['dst'],'size',x['meta']['size'],'remote',rsize,'commit',oid)
        for x in b:
            try: os.remove(x['local'])
            except Exception: pass
    for r in results:
        if r.get('status')=='uploaded' and (r.get('remote_size') is None or int(r.get('remote_size') or 0)!=int(r.get('size') or 0)):
            r['status']='error'; r['error']='remote size mismatch %s vs %s'%(r.get('remote_size'),r.get('size'))
    okn=sum(1 for r in results if r['status']=='uploaded'); failn=sum(1 for r in results if r['status']=='error'); skipn=sum(1 for r in results if r['status']=='skip_exists')
    summary={'repo':HF_REPO,'total':len(items),'ok':okn,'fail':failn,'skipped':skipn,'results':results,'time':time.strftime('%Y-%m-%d %H:%M:%S')}
    print('AUDIO_RELAY_SUMMARY='+json.dumps(summary,ensure_ascii=False,separators=(',',':')))
    log('AUDIO_DONE ok',okn,'fail',failn,'skip',skipn)
if __name__=='__main__': main()
