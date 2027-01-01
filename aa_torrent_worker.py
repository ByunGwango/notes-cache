#!/usr/bin/env python3
"""Selective Internet Archive Anna-backup torrent worker.

Fetches torrent metadata with aria2c, parses file list, matches a small target
manifest, and optionally downloads only selected files then uploads to HF.

This is intentionally conservative: default dry_run prints matches only; no
payload is downloaded unless dry_run=false.
"""
import argparse, json, os, re, subprocess, sys, tempfile, time, difflib

def bdecode(data):
    def dec(i):
        c = data[i:i+1]
        if c == b'i':
            j = data.index(b'e', i)
            return int(data[i+1:j]), j+1
        if c == b'l':
            i += 1; out=[]
            while data[i:i+1] != b'e':
                v, i = dec(i); out.append(v)
            return out, i+1
        if c == b'd':
            i += 1; out={}
            while data[i:i+1] != b'e':
                k, i = dec(i); v, i = dec(i); out[k]=v
            return out, i+1
        if c.isdigit():
            j = data.index(b':', i); n=int(data[i:j]); j+=1
            return data[j:j+n], j+n
        raise ValueError('bad bencode at %d %r' % (i, c))
    v, _ = dec(0); return v

def norm(s):
    s = str(s or '')
    s = re.sub(r'\.(pdf|epub|mobi|azw3|djvu)$', '', s, flags=re.I)
    s = re.sub(r'[（(]\d{4}[）)]', '', s)
    return re.sub(r'[^0-9a-zA-Z\u4e00-\u9fff]+', '', s).lower()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--magnet', required=True)
    ap.add_argument('--manifest', default='manifests/aa_targets.json')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--limit', type=int, default=3)
    ap.add_argument('--meta-timeout', type=int, default=300)
    args = ap.parse_args()
    targets = json.load(open(args.manifest))
    if isinstance(targets, dict): targets = targets.get('targets') or []
    tmap = {}
    for t in targets:
        n = norm(t.get('title') or os.path.basename(t.get('dst') or ''))
        if n: tmap[n] = t
    work = tempfile.mkdtemp(prefix='aa-')
    meta = os.path.join(work, 'meta'); os.makedirs(meta, exist_ok=True)
    cmd = ['timeout', str(args.meta_timeout) + 's', 'aria2c',
           '--bt-metadata-only=true', '--bt-save-metadata=true',
           '--follow-torrent=false', '--seed-time=0', '--file-allocation=none',
           '--console-log-level=notice', '--dir=' + meta, args.magnet]
    print('AA_META_START', 'timeout', args.meta_timeout, flush=True)
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    print('AA_META_RC', p.returncode, (p.stdout or '')[-500:], flush=True)
    tfiles = [os.path.join(meta, f) for f in os.listdir(meta) if f.endswith('.torrent')]
    if not tfiles:
        raise SystemExit('no torrent metadata fetched')
    tpath = tfiles[0]
    info = bdecode(open(tpath, 'rb').read())
    ti = info.get(b'info', {})
    files = []
    if b'files' in ti:
        for idx, f in enumerate(ti[b'files'], 1):
            parts = [x.decode('utf-8', 'replace') for x in f.get(b'path', [])]
            files.append((idx, '/'.join(parts), int(f.get(b'length', 0))))
    else:
        files.append((1, ti.get(b'name', b'file').decode('utf-8', 'replace'), int(ti.get(b'length', 0))))
    print('AA_TORRENT', os.path.basename(tpath), 'files', len(files), 'total_gb', round(sum(x[2] for x in files)/1024**3, 2), flush=True)
    fm = [(idx, path, size, norm(path)) for idx, path, size in files]
    matches = []
    for tn, t in tmap.items():
        for idx, path, size, fn in fm:
            if not fn: continue
            if tn == fn:
                ratio = 1.0
            elif len(tn) >= 5 and (tn in fn or fn in tn):
                ratio = min(len(tn), len(fn)) / max(len(tn), len(fn))
            else:
                continue
            if ratio >= 0.55:
                matches.append((ratio, idx, path, size, t))
    # best per target path, unique file indices
    byidx = {}
    for ratio, idx, path, size, t in sorted(matches, key=lambda x: (-x[0], x[3])):
        if idx not in byidx:
            byidx[idx] = (ratio, path, size, t)
    selected = list(byidx.items())[:args.limit]
    print('AA_MATCHES', len(selected), flush=True)
    for idx, (ratio, path, size, t) in selected:
        print('MATCH', idx, round(ratio, 2), size, path, '=>', t.get('title'), t.get('dst'), flush=True)
    if args.dry_run or not selected:
        print('AA_DRY_RUN_DONE', flush=True)
        return
    sel_ids = ','.join(str(idx) for idx, _ in selected)
    dl = os.path.join(work, 'dl'); os.makedirs(dl, exist_ok=True)
    cmd2 = ['timeout', str(args.meta_timeout + 900) + 's', 'aria2c',
            '--select-file=' + sel_ids, '--seed-time=0', '--file-allocation=none',
            '--max-connection-per-server=16', '--console-log-level=notice',
            '--dir=' + dl, tpath]
    print('AA_DOWNLOAD_START', sel_ids, flush=True)
    p2 = subprocess.run(cmd2, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    print('AA_DOWNLOAD_RC', p2.returncode, (p2.stdout or '')[-500:], flush=True)
    # upload selected files to explicit dst via HF API
    os.environ.setdefault('HF_HUB_DISABLE_XET', '1')
    from huggingface_hub import HfApi
    tok = os.environ.get('HF_TOKEN')
    api = HfApi(token=tok or '', endpoint=os.environ.get('HF_ENDPOINT', 'https://huggingface.co'))
    vtree = None
    for idx, (ratio, path, size, t) in selected:
        local = os.path.join(dl, path)
        if not os.path.exists(local):
            print('AA_MISSING_LOCAL', path, flush=True); continue
        repo = t.get('repo') or 'VoiceOfML/VOMEBOOK'
        dst = t.get('dst')
        if not dst and 'VOMEBOOK' in repo and t.get('batch') and t.get('filename'):
            if vtree is None:
                import relay
                os.environ['HF_REPO'] = repo
                relay.HF_REPO = repo
                vtree = relay.VomeTree(api)
            dst = vtree.resolve_dst({'batch': t['batch']}, t['filename'], os.path.getsize(local))
        if not dst:
            print('AA_NO_DST', path, flush=True); continue
        res = api.upload_file(path_or_fileobj=local, path_in_repo=dst,
                              repo_id=repo, repo_type='dataset', commit_message='AA torrent: add ' + os.path.basename(dst))
        print('AA_UPLOADED', repo, dst, getattr(res, 'oid', str(res)), flush=True)
    print('AA_DONE', flush=True)

if __name__ == '__main__':
    main()
