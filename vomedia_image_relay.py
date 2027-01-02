#!/usr/bin/env python3
"""VOMEDIA image relay: Wikimedia Commons category -> download -> HF VOMEDIA.
No media committed to GitHub; no artifacts. Target: VoiceOfML/VOMEDIA.
"""
import argparse, json, os, re, sys, time, random, hashlib
from pathlib import Path
import requests
from huggingface_hub import CommitOperationAdd, HfApi
UA='VoiceOfML-media-relay/1.0 (https://huggingface.co/datasets/VoiceOfML/VOMEDIA)'
HF_REPO=os.environ.get('HF_REPO','VoiceOfML/VOMEDIA'); HF_TOKEN=os.environ.get('HF_TOKEN','')
DRY=os.environ.get('DRY_RUN','').lower() in ('1','true','yes','on')
def log(*a): print(time.strftime('%H:%M:%S'),*a,flush=True)
S=requests.Session(); S.headers.update({'User-Agent':UA})
TRUSTED_CAT_RE=re.compile(r'''(?ix)(
historical|history|old\ (?:maps|photographs|photos|city)|19th-century|20th-century\ photographs|
18\d\d|19[0-7]\d|
war|battle|army|soldier|military|revolution|rebellion|uprising|massacre|occupation|invasion|
republic\ of\ china|qing\ dynasty|ming\ dynasty|yuan\ dynasty|tang\ dynasty|han\ dynasty|song\ dynasty|sui\ dynasty|
imperial|emperor|empress|dynasty|nationalist|communist|red\ army|eighth\ route|long\ march|yan'an|
cultural\ revolution|great\ leap\ forward|land\ reform|people's\ commune|
propaganda|poster|woodcut|caricature|boxer|taiping|opium|treaty|legation|consul|missionar|
portraits?\ of|people\ of\ the\ qing|politicians\ of\ the\ republic|members\ of\ the\ .*\ plenary|
mao\ zedong|zhou\ enlai|liu\ shaoqi|lin\ biao|jiang\ qing|peng\ dehuai|zhu\ de|deng\ xiaoping|song\ qingling|sun\ yat|chiang\ kai-shek|yuan\ shikai|pu\ yi|
photographs?\ from\ the\ .*\ collection|album\ de|carte\ du|china\ in\ the\ (?:18|19)\d0s|亜東印画|亜細亜大観|写真週報|george\ ernest\ morrison|wujing|huolongjing|old\ summer\ palace|mukden|清代學者象傳|百美新詠|bai\ mei\ xin\ yong|yun\ ch.?i?ho|illustrations\ in\ chinese|six\ dynasties
)''')

def api(params):
    params={**params,'format':'json','formatversion':'2'}
    last=None
    for i in range(5):
        try:
            r=S.get('https://commons.wikimedia.org/w/api.php',params=params,timeout=(15,40))
            return r.json()
        except Exception as e:
            last=e; time.sleep(2+i)
    return {'_error':repr(last)}
def safe_name(title, ext):
    name=title.split(':',1)[1] if ':' in title else title
    name=re.sub(r'\.[A-Za-z0-9]{2,5}$','',name)
    name=re.sub(r'[\\/:*?"<>|\x00-\x1f]','_',name)
    name=re.sub(r'\s+',' ',name).strip(' .')
    if len(name)>100: name=name[:100].rstrip()
    return name+'.'+ext
LAST_COMMIT_TS=0.0
LAST_COMMIT_TS=0.0
def upload_batch(api_hf,batch,msg):
    global LAST_COMMIT_TS
    if not batch: return True,None
    ops=[CommitOperationAdd(path_in_repo=it['dst'],path_or_fileobj=it['local']) for it in batch]
    last=None
    interval=float(os.environ.get('IMG_COMMIT_INTERVAL','90') or 0)
    for attempt in range(5):
        try:
            if interval:
                wait=LAST_COMMIT_TS+interval-time.time()
                if wait>0:
                    log('PACE_WAIT',round(wait,1),'s',msg[:40]); time.sleep(wait)
            res=api_hf.create_commit(repo_id=HF_REPO,repo_type='dataset',revision='main',operations=ops,commit_message=msg,num_threads=4)
            LAST_COMMIT_TS=time.time()
            return True,getattr(res,'oid',str(res))
        except Exception as e:
            last=e; log('UPLOAD_RETRY',msg[:50],attempt,repr(e)[:1200])
            resp=getattr(e,'response',None); ra=None
            try:
                if resp is not None: ra=resp.headers.get('Retry-After') or resp.headers.get('retry-after')
            except Exception: ra=None
            status_code=getattr(resp,'status_code',None) if resp is not None else None
            if status_code==429 or '429 Too Many Requests' in str(e):
                try: w=int(float(ra))+30 if ra else 3600
                except Exception: w=3600
                w=max(60,min(w,3900))
                log('RATE_WAIT',w,'s'); time.sleep(w); continue
            if 'too many files per directory' in str(e).lower():
                log('DIR_LIMIT_ERR',msg[:80]); return False,None
            if attempt<9: time.sleep(8+min(attempt*8,50))
    if len(batch)>1:
        mid=len(batch)//2
        ok1,c1=upload_batch(api_hf,batch[:mid],msg+' (part1)')
        ok2,c2=upload_batch(api_hf,batch[mid:],msg+' (part2)')
        return (ok1 and ok2),(c2 or c1)
    log('UPLOAD_FAIL',msg,repr(last)[:180]); return False,None

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--manifest',required=True); ap.add_argument('--shard-index',type=int,default=0); ap.add_argument('--shard-count',type=int,default=1); ap.add_argument('--limit',type=int,default=0); ap.add_argument('--max-files',type=int,default=int(os.environ.get('IMG_MAX_FILES','0') or 0))
    args=ap.parse_args()
    manifest=json.load(open(args.manifest,encoding='utf-8')); cats=manifest.get('categories',manifest)
    if args.shard_count>1: cats=[c for i,c in enumerate(cats) if i%args.shard_count==args.shard_index]
    log('IMG_MANIFEST',len(cats),'cats')
    api_hf=HfApi(token=HF_TOKEN,endpoint=os.environ.get('HF_ENDPOINT','https://huggingface.co'))
    tmpdir=Path('/tmp/vomedia_image_relay'); tmpdir.mkdir(exist_ok=True)
    results=[]; okn=failn=skipn=0
    pending=[]; pending_bytes=0
    BATCH_FILES=int(os.environ.get('IMG_BATCH_FILES','500'))
    BATCH_BYTES=int(os.environ.get('IMG_BATCH_MB','3000'))*1024*1024
    existing_names=set()
    try:
        for y in api_hf.list_repo_tree(repo_id=HF_REPO,repo_type='dataset',path_in_repo='文艺作品/图片',recursive=True):
            if y.__class__.__name__=='RepoFile': existing_names.add(os.path.basename(y.path).lower())
    except Exception as e: log('EXISTING_NAMES_WARN',repr(e)[:1200])
    log('EXISTING_NAMES',len(existing_names))
    def flush_pending(reason):
        nonlocal pending,pending_bytes,okn,failn,existing_names
        while pending:
            b=[]; cb=0
            while pending and len(b)<BATCH_FILES:
                x=pending[0]
                if b and cb+x['size']>BATCH_BYTES: break
                pending.pop(0); b.append(x); cb+=x['size']
            pending_bytes=sum(x['size'] for x in pending)
            msg='VOMEDIA 老图像补全: %d files (%s)'%(len(b),reason)
            ok,oid=upload_batch(api_hf,b,msg)
            if ok:
                szmap={}
                try:
                    for i in range(0,len(b),40):
                        for vi in api_hf.get_paths_info(repo_id=HF_REPO,paths=[x['dst'] for x in b[i:i+40]],repo_type='dataset'):
                            szmap[vi.path]=getattr(vi,'size',None)
                except Exception as e: log('POSTCHECK_WARN',repr(e)[:600])
                for x in b:
                    rsize=szmap.get(x['dst'])
                    results.append({'title':x['title'],'dst':x['dst'],'status':'uploaded','commit':oid,'remote_size':rsize,'size':x['size'],'category':x['cat'],'source':x['meta']})
                    log('IMG_UPLOADED',x['dst'],'size',x['size'],'remote',rsize)
                    existing_names.add(os.path.basename(x['dst']).lower())
                    okn+=1
            else:
                for x in b:
                    results.append({'title':x['title'],'dst':x['dst'],'status':'error','error':'upload failed'})
                    failn+=1
            for x in b:
                try: os.remove(x['local'])
                except Exception: pass
    for cidx,cat in enumerate(cats,1):
        if args.max_files and okn+len(pending)>=args.max_files:
            flush_pending('target batch')
            break
        cat_name=cat['category']; base_dir=cat.get('dst_dir','文艺作品/图片/Commons')
        trusted_cat=bool(TRUSTED_CAT_RE.search(cat_name))
        per=int(cat.get('limit',20))
        log('CAT',cidx,'/',len(cats),cat_name,'limit',per)
        # category members (files)
        members=[]; cont=None
        for _ in range(8):
            p={'action':'query','list':'categorymembers','cmtitle':cat_name,'cmtype':'file','cmlimit':'200'}
            if cont: p['cmcontinue']=cont
            d=api(p)
            if d.get('error') or d.get('_error'): log('API_ERR',cat_name,d.get('error') or d.get('_error')); break
            members += [x['title'] for x in d.get('query',{}).get('categorymembers',[])]
            cont=(d.get('continue') or {}).get('cmcontinue')
            if not cont or len(members)>=1000: break
        # unique preserve order
        seen=set(); members=[x for x in members if not (x in seen or seen.add(x))]
        log('MEMBERS',len(members))
        chosen=[]
        for i in range(0,len(members),40):
            chunk=members[i:i+40]
            d=api({'action':'query','titles':'|'.join(chunk),'prop':'imageinfo','iiprop':'url|size|mime|extmetadata'})
            pages=d.get('query',{}).get('pages',[]) or []
            for p in pages:
                ii=(p.get('imageinfo') or [{}])[0]
                mime=(ii.get('mime') or '').lower(); size=int(ii.get('size') or 0); w=int(ii.get('width') or 0); h=int(ii.get('height') or 0)
                if mime not in ('image/jpeg','image/png'): continue
                if not (500<=w<=12000 and 350<=h<=12000): continue
                if size<15000 or size>25*1024*1024: continue
                em=ii.get('extmetadata',{}) or {}
                lic=str((em.get('LicenseShortName',{}) or {}).get('value') or '')
                if not re.search(r'public domain|cc|creative commons',lic,re.I): continue
                def _txt(k):
                    v=(em.get(k,{}) or {}).get('value') or ''
                    return re.sub(r'<[^>]+>',' ',str(v))
                def _yrs(x):
                    return [int(y) for y in re.findall(r'(?<!\d)(1[6-9]\d{2}|20\d{2})(?!\d)',x)]
                orig=_txt('DateTimeOriginal'); dig=_txt('DateTimeDigitized')
                desc=_txt('ImageDescription'); cats=_txt('Categories')
                dt_yrs=_yrs(orig+' '+dig)
                if any(y>=1977 for y in dt_yrs): continue
                blob=(p.get('title') or '')+' '+desc+' '+cats+' '+orig+' '+dig
                modern_re=re.compile(r'(self-published|taken with|cc-zero|panoramio|flickr|photos? taken on|photographs? taken on|20\d{2} (in|photographs|works)|covid|olympic|expo|metro|subway|street view|museum|exhibition|diorama|replica|statue|monument|memorial|digital art|screenshot|flag map|locator map|location map|topographic map|population density|photovoltaic|solar[- ]resource|forest cover|hdi|gdp|railway tunnels|universities map|national parks|scenic area|5a|waste sorting|xiongan|soso|language dialects|religion in|climate of|smog|air pollution)',re.I)
                if modern_re.search(blob): continue
                title_yrs=[y for y in _yrs(p.get('title') or '') if 1800<=y<=2029]
                if title_yrs and any(y>=1977 for y in title_yrs): continue
                old_re=re.compile(r'(old maps|historical|pd-old|pd-art|pd china|pd-1996|pd us government|pd-us|dpla|gallica|bundesarchiv|wellcome|postcard|library of congress|national archives|army map service|18th-century|19th-century|1900s|1910s|1920s|1930s|1940s|1950s|1960s|1970s|(19[0-7]\d)|black and white photographs of china|chinese civil war|republic of china|cultural revolution|great leap forward|propaganda posters)',re.I)
                if not (dt_yrs and max(dt_yrs)<=1976) and not old_re.search(blob) and not (title_yrs and max(title_yrs)<=1976) and not trusted_cat:
                    continue
                chosen.append({'title':p.get('title'),'url':ii.get('url'),'mime':mime,'size':size,'w':w,'h':h,'license':lic,'artist':str((em.get('Artist',{}) or {}).get('value') or '')[:160],'date':str((em.get('DateTimeOriginal',{}) or {}).get('value') or '')[:80]})
            time.sleep(0.15)
        # sort big/high resolution first, take per
        chosen.sort(key=lambda x:(x['w']*x['h']),reverse=True)
        chosen=chosen[:per]
        if args.limit: chosen=chosen[:args.limit]
        # precheck remote destinations and skip existing
        for it in chosen:
            ext='jpg' if it['mime']=='image/jpeg' else 'png'
            it['_dst']=base_dir+'/'+safe_name(it['title'],ext)
        existing=set()
        try:
            dsts=[it['_dst'] for it in chosen]
            for i in range(0,len(dsts),40):
                for x in api_hf.get_paths_info(repo_id=HF_REPO,paths=dsts[i:i+40],repo_type='dataset'): existing.add(x.path)
        except Exception as e: log('PRECHECK_WARN',repr(e)[:1200])
        new_chosen=[]
        for it in chosen:
            bn=os.path.basename(it['_dst']).lower()
            if it['_dst'] in existing or bn in existing_names:
                skipn+=1; results.append({'title':it['title'],'dst':it['_dst'],'status':'skip_exists','category':cat_name})
            else: new_chosen.append(it)
        chosen=new_chosen
        if args.max_files:
            rem=max(0,args.max_files-okn-len(pending))
            if len(chosen)>rem: chosen=chosen[:rem]
        log('CHOSEN',len(chosen),'skip_existing',len(existing))
        for idx,it in enumerate(chosen,1):
            ext='jpg' if it['mime']=='image/jpeg' else 'png'
            fn=safe_name(it['title'],ext); dst=it['_dst']
            local=tmpdir/('%s_%03d.%s'%(hashlib.md5(cat_name.encode()).hexdigest()[:6],idx,ext))
            try:
                time.sleep(0.35)
                last_dl=None
                for da in range(5):
                    try:
                        h={'User-Agent':UA,'Accept':'*/*'}
                        with S.get(it['url'],headers=h,stream=True,timeout=(20,120)) as r:
                            if r.status_code==429:
                                ra=int(r.headers.get('Retry-After') or '0') or 0
                                time.sleep(min(max(ra,5*(da+1)),45)); last_dl='HTTP 429'; continue
                            if r.status_code!=200: raise RuntimeError('HTTP %s'%r.status_code)
                            total=0
                            with open(local,'wb') as f:
                                for chunk in r.iter_content(256*1024):
                                    if not chunk: continue
                                    f.write(chunk); total+=len(chunk)
                            break
                    except Exception as e:
                        last_dl=e; time.sleep(min(5*(da+1),25))
                else:
                    raise RuntimeError('download failed: %s'%last_dl)
                head=open(local,'rb').read(8)
                good=(head[:2]==b'\xff\xd8') or (head[:8]==b'\x89PNG\r\n\x1a\n')
                if not good: raise RuntimeError('bad image header %r'%head)
                if total<10000: raise RuntimeError('too small %d'%total)
                bn=os.path.basename(dst).lower()
                if bn in existing_names:
                    log('PEND_DUP_SKIP',it['title'][:60]); skipn+=1
                    try: local.unlink()
                    except Exception: pass
                    time.sleep(0.05); continue
                existing_names.add(bn)
                pending.append({'title':it['title'],'dst':dst,'local':str(local),'size':total,'meta':it,'cat':cat_name})
                pending_bytes += total
                log('IMG_OK',it['title'][:60],round(total/1024,0),'KB',it['w'],'x',it['h'])
                if len(pending)>=BATCH_FILES or pending_bytes>=BATCH_BYTES:
                    flush_pending('cross-category batch')
            except Exception as e:
                log('IMG_FAIL',it['title'][:80],repr(e)[:1200]); failn+=1
                results.append({'title':it['title'],'dst':dst,'status':'error','error':repr(e)[:200]})
                try: local.unlink()
                except Exception: pass
            time.sleep(0.05)
            if args.max_files and okn+len(pending)>=args.max_files:
                flush_pending('target batch'); break
    flush_pending('tail batch')
    summary={'repo':HF_REPO,'ok':okn,'fail':failn,'results':results,'time':time.strftime('%Y-%m-%d %H:%M:%S')}
    print('IMAGE_RELAY_SUMMARY='+json.dumps(summary,ensure_ascii=False,separators=(',',':')))
    log('IMAGE_DONE ok',okn,'fail',failn)
if __name__=='__main__': main()
