#!/usr/bin/env python3
"""Download duxiu_records parts from private HF, stream-filter to compact JSONL.zst, upload compact files."""
import argparse, glob, hashlib, json, os, shutil, subprocess, sys, time
import zstandard as zstd
from huggingface_hub import HfApi, snapshot_download

MARKERS = [
    '"type":"512w_final_csv"',
    '"type":"dx_20240122__books"',
    '"type":"dx_20240122__remote_files"',
    '"type":"aa_catalog_files"',
]
def log(*a): print(time.strftime('%H:%M:%S'), *a, flush=True)
def sha256(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        while True:
            b=f.read(8*1024*1024)
            if not b: break
            h.update(b)
    return h.hexdigest()

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--repo', default=os.environ.get('HF_REPO','VoiceOfML/duxiu-meta-temp'))
    ap.add_argument('--src', default='/tmp/duxiu_src')
    ap.add_argument('--out', default='/tmp/duxiu_out')
    args=ap.parse_args()
    tok=os.environ.get('HF_TOKEN')
    ep=os.environ.get('HF_ENDPOINT','https://huggingface.co')
    api=HfApi(token=tok, endpoint=ep)
    os.makedirs(args.src, exist_ok=True); os.makedirs(args.out, exist_ok=True)
    log('HF_DOWNLOAD_START parts')
    snapshot_download(repo_id=args.repo, repo_type='dataset', allow_patterns=['duxiu_records/parts/*','duxiu_records/manifest.json'],
                      local_dir=args.src, token=tok, endpoint=ep, max_workers=4)
    mpath=os.path.join(args.src,'duxiu_records','manifest.json')
    manifest=json.load(open(mpath))
    parts=manifest.get('parts') or []
    part_paths=[os.path.join(args.src,'duxiu_records','parts',p['name']) for p in parts]
    log('HF_DOWNLOAD_DONE parts',len(parts),'size',sum(os.path.getsize(p) for p in part_paths if os.path.exists(p)))
    for p,info in zip(part_paths,parts):
        if not os.path.exists(p): raise SystemExit('missing part '+p)
        if os.path.getsize(p)!=info['size']: raise SystemExit('size mismatch '+p)
    log('VERIFY_PARTS_OK')
    # stream cat parts | zstd -dc | grep markers
    grep_cmd=['grep','-F']+[x for m in MARKERS for x in ('-e',m)]
    p_cat=subprocess.Popen(['cat']+part_paths, stdout=subprocess.PIPE)
    p_zstd=subprocess.Popen(['zstd','-dc'], stdin=p_cat.stdout, stdout=subprocess.PIPE)
    p_cat.stdout.close()
    p_grep=subprocess.Popen(grep_cmd, stdin=p_zstd.stdout, stdout=subprocess.PIPE, env={**os.environ,'LC_ALL':'C'})
    p_zstd.stdout.close()
    outs={}
    for name in ['books','remote_files','catalog_files']:
        fp=os.path.join(args.out,name+'.jsonl.zst')
        f=open(fp,'wb')
        cw=zstd.ZstdCompressor(level=6).stream_writer(f, closefd=False)
        outs[name]=[f,cw,fp,0]
    counts={'512w_final_csv':0,'dx_20240122__books':0,'dx_20240122__remote_files':0,'aa_catalog_files':0,'bad':0}
    t0=time.time()
    for line in p_grep.stdout:
        try:
            r=json.loads(line)
        except Exception:
            counts['bad']+=1; continue
        m=r.get('metadata') or {}; typ=m.get('type'); rec=m.get('record') or {}
        if typ in ('512w_final_csv','dx_20240122__books'):
            o={'src':typ,'ss':str(rec.get('ss_id') if rec.get('ss_id') is not None else ''),'dx':str(rec.get('dx_id') if rec.get('dx_id') is not None else ''),
               'title':rec.get('title') or '','author':rec.get('author') or '','publisher':rec.get('publisher') or '',
               'year':str(rec.get('year') if rec.get('year') is not None else ''),'pages':str(rec.get('pages') if rec.get('pages') is not None else ''),
               'isbn':str(rec.get('isbn') if rec.get('isbn') is not None else '')}
            k='books'; counts[typ]+=1
        elif typ=='dx_20240122__remote_files':
            o={'ss':str(rec.get('ss_id') if rec.get('ss_id') is not None else ''),'filename':rec.get('filename') or '',
               'md5':rec.get('md5') or '','header_md5':rec.get('header_md5') or '',
               'size':rec.get('size'),'isbn':str(rec.get('isbn') if rec.get('isbn') is not None else '')}
            k='remote_files'; counts[typ]+=1
        elif typ=='aa_catalog_files':
            zc=rec.get('zip_contents') or []
            o={'filename_decoded':rec.get('filename_decoded') or '','filename':rec.get('filename') or '',
               'md5':rec.get('md5') or '','filesize':rec.get('filesize'),'sha1':rec.get('sha1') or '',
               'header_md5':rec.get('header_md5') or '','zip_entries':len(zc) if isinstance(zc,list) else 0}
            k='catalog_files'; counts[typ]+=1
        else:
            continue
        f,cw,fp,n=outs[k]
        cw.write((json.dumps(o,ensure_ascii=False,separators=(',',':'))+'\n').encode('utf-8'))
        outs[k][3]=n+1
        if (sum(x[3] for x in outs.values())) % 500000 == 0:
            log('PARSE_PROGRESS',outs['books'][3],outs['remote_files'][3],outs['catalog_files'][3],round(time.time()-t0,1))
    rc_grep=p_grep.wait(); rc_zstd=p_zstd.wait(); rc_cat=p_cat.wait()
    log('PIPE_RC',rc_cat,rc_zstd,rc_grep,'counts',counts,'time',round(time.time()-t0,1))
    if rc_grep not in (0,1): raise SystemExit('grep failed rc %s'%rc_grep)
    for name,(f,cw,fp,n) in outs.items():
        cw.flush(); cw.close(); f.close()
        log('OUT',name,n,os.path.getsize(fp))
    stats={'counts':counts,'parts':len(parts),'time':time.strftime('%Y-%m-%d %H:%M:%S'),'outputs':{}}
    for name,(f,cw,fp,n) in outs.items():
        s=sha256(fp); stats['outputs'][name]={'records':n,'size':os.path.getsize(fp),'sha256':s}
    sp=os.path.join(args.out,'stats.json'); json.dump(stats,open(sp,'w'),ensure_ascii=False,indent=1)
    log('UPLOAD_COMPACT')
    for name,(f,cw,fp,n) in outs.items():
        dst='duxiu_compact/'+os.path.basename(fp)+''
        log('UPLOAD_START',dst,os.path.getsize(fp))
        ok=False; last=None
        for attempt in range(6):
            try:
                res=api.upload_file(path_or_fileobj=fp, path_in_repo=dst, repo_id=args.repo, repo_type='dataset', commit_message='duxiu compact '+name)
                log('UPLOAD_OK',dst,getattr(res,'oid',str(res))); ok=True; break
            except Exception as e:
                last=e; log('UPLOAD_ERR',attempt,type(e).__name__,str(e)[:160]); time.sleep(8*(attempt+1))
        if not ok: raise SystemExit('upload failed '+dst+': '+repr(last)[:200])
    for attempt in range(6):
        try:
            res=api.upload_file(path_or_fileobj=sp, path_in_repo='duxiu_compact/stats.json', repo_id=args.repo, repo_type='dataset', commit_message='duxiu compact stats')
            log('UPLOAD_OK stats',getattr(res,'oid',str(res))); break
        except Exception as e:
            log('UPLOAD_ERR stats',attempt,type(e).__name__,str(e)[:160]); time.sleep(8*(attempt+1))
    log('COMPACT_DONE',json.dumps(stats,ensure_ascii=False))

if __name__=='__main__':
    main()
