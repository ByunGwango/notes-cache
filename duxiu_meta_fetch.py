#!/usr/bin/env python3
"""Fetch Anna's Archive duxiu metadata via BitTorrent and stage to a private HF dataset repo."""
import argparse, glob, hashlib, json, os, subprocess, sys, time
from huggingface_hub import HfApi

MAGNETS = {
 'files': 'magnet:?xt=urn:btih:2582d586211f18f6fae2ee0399b40247f0ec6c47&dn=annas_archive_meta__aacid__duxiu_files__20240613T170516Z--20250127T144745Z.jsonl.seekable.zst.torrent&tr=udp://tracker.opentrackr.org:1337/announce',
 'records': 'magnet:?xt=urn:btih:55b6c0e07afc4b385a1d22c76afcb2873b3327ff&dn=annas_archive_meta__aacid__duxiu_records__20240130T000000Z--20251102T000000Z.jsonl.seekable.zst.torrent&tr=udp://tracker.opentrackr.org:1337/announce',
}
EXPECTED = {'files': 270706500, 'records': 38140212315}

def log(*a): print(time.strftime('%H:%M:%S'), *a, flush=True)
def sha256(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        while True:
            b=f.read(8*1024*1024)
            if not b: break
            h.update(b)
    return h.hexdigest()

def upload_retry(api, path, dst, repo, msg):
    last=None
    for attempt in range(6):
        try:
            log('UPLOAD_START', dst, os.path.getsize(path))
            res=api.upload_file(path_or_fileobj=path, path_in_repo=dst, repo_id=repo, repo_type='dataset', commit_message=msg)
            log('UPLOAD_OK', dst, getattr(res,'oid',str(res)))
            return res
        except Exception as e:
            last=e; log('UPLOAD_ERR', dst, attempt, type(e).__name__, str(e)[:200])
            time.sleep(10*(attempt+1))
    raise RuntimeError('upload failed '+dst+': '+repr(last)[:200])

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--kind', required=True, choices=['files','records'])
    ap.add_argument('--repo', default=os.environ.get('HF_REPO','VoiceOfML/duxiu-meta-temp'))
    ap.add_argument('--outdir', default='/tmp/duxiu_meta')
    ap.add_argument('--chunk-mb', type=int, default=2048)
    args=ap.parse_args()
    os.makedirs(args.outdir, exist_ok=True)
    magnet=os.environ.get('MAGNET') or MAGNETS[args.kind]
    log('START', args.kind, 'repo', args.repo, 'expected', EXPECTED.get(args.kind))
    cmd=['aria2c','--seed-time=0','--file-allocation=none','--console-log-level=notice',
         '--summary-interval=60','--timeout=60','--retry-wait=10','--max-tries=0',
         '--dir='+args.outdir, magnet]
    log('ARIA_START')
    p=subprocess.run(cmd)
    log('ARIA_RC', p.returncode)
    cands=[]
    for pat in ('**/*.seekable.zst','**/*.zst'):
        for f in glob.glob(os.path.join(args.outdir,pat),recursive=True):
            if os.path.isfile(f) and f not in cands: cands.append(f)
    if not cands:
        cands=[f for f in glob.glob(os.path.join(args.outdir,'**/*'),recursive=True) if os.path.isfile(f) and not f.endswith('.torrent')]
    if not cands: raise SystemExit('no downloaded payload found')
    path=max(cands,key=os.path.getsize)
    size=os.path.getsize(path)
    log('PAYLOAD', path, size)
    exp=EXPECTED.get(args.kind)
    if exp and size != exp:
        raise SystemExit('size mismatch: got %d expected %d'%(size,exp))
    api=HfApi(token=os.environ.get('HF_TOKEN'), endpoint=os.environ.get('HF_ENDPOINT','https://huggingface.co'))
    base=os.path.basename(path)
    if args.kind=='files':
        log('HASHING'); out_sha=sha256(path); log('SHA256', out_sha)
        upload_retry(api, path, 'duxiu_files/'+base, args.repo, 'add duxiu_files metadata')
        manifest={'kind':'files','filename':base,'size':size,'sha256':out_sha,
                  'source':'https://annas-archive.org/dyn/torrents/latest_aac_meta/duxiu_files.torrent'}
        mp=os.path.join(args.outdir,'manifest_files.json'); json.dump(manifest,open(mp,'w'),ensure_ascii=False,indent=1)
        upload_retry(api, mp, 'duxiu_files/manifest.json', args.repo, 'duxiu_files manifest')
    else:
        log('HASHING_RECORDS')
        out_sha=sha256(path); log('SHA256', out_sha)
        parts=[]
        chunk=args.chunk_mb*1024*1024
        with open(path,'rb') as src:
            idx=0
            while True:
                data=src.read(chunk)
                if not data: break
                pn='part%03d'%idx
                part_path=os.path.join(args.outdir, pn)
                with open(part_path,'wb') as out: out.write(data)
                ps=os.path.getsize(part_path); psha=sha256(part_path)
                upload_retry(api, part_path, 'duxiu_records/parts/'+pn, args.repo, 'add duxiu_records '+pn)
                parts.append({'name':pn,'size':ps,'sha256':psha})
                os.remove(part_path)
                idx+=1
                log('PART_DONE', pn, ps, 'remaining', size-idx*chunk)
        manifest={'kind':'records','filename':base,'size':size,'sha256':out_sha,
                  'chunk_bytes':chunk,'parts':parts,
                  'source':'https://annas-archive.org/dyn/torrents/latest_aac_meta/duxiu_records.torrent'}
        mp=os.path.join(args.outdir,'manifest_records.json'); json.dump(manifest,open(mp,'w'),ensure_ascii=False,indent=1)
        upload_retry(api, mp, 'duxiu_records/manifest.json', args.repo, 'duxiu_records manifest')
    log('DONE', args.kind, 'size', size, 'sha256', out_sha)

if __name__=='__main__':
    main()
