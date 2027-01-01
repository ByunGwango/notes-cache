#!/usr/bin/env python3
"""Sync archive items from task manifests to the dataset repository."""
import os, sys, json, time, argparse, urllib.parse, re
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from huggingface_hub import HfApi, CommitOperationAdd

REPO = os.environ.get('HF_REPO', 'VoiceOfML/VOMPAPER')
TOKEN = os.environ.get('HF_TOKEN')
UA = {'User-Agent': 'Mozilla/5.0 (compatible; cache-refresh/1.0; +https://github.com/anftm/vomebook-relay)'}

def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)

def load_existing(api, roots):
    existing = set()
    for root in roots:
        try:
            for x in api.list_repo_tree(repo_id=REPO, repo_type='dataset', path_in_repo=root, recursive=True):
                p = getattr(x, 'path', None)
                if p: existing.add(p)
        except Exception as e:
            log('tree miss/err', root, str(e)[:120])
    return existing

def get_pdf_file(item_id, tmpdir):
    meta_url = f'https://archive.org/metadata/{item_id}'
    r = None
    for attempt in range(4):
        try:
            r = requests.get(meta_url, headers=UA, timeout=(20, 60))
            if r.status_code == 200: break
            log('meta bad status', item_id, r.status_code, 'attempt', attempt)
        except Exception as e:
            log('meta err', item_id, type(e).__name__, str(e)[:120])
        time.sleep(3 + attempt * 4)
    if r is None or r.status_code != 200:
        raise RuntimeError('metadata fetch failed')
    meta = r.json(); md = meta.get('metadata') or {}
    if str(md.get('access-restricted-item', '')).lower() == 'true':
        raise RuntimeError('access restricted')
    files = []
    for f in meta.get('files') or []:
        nm = str(f.get('name') or '')
        if not nm.lower().endswith('.pdf'): continue
        try: size = int(f.get('size') or 0)
        except Exception: size = 0
        files.append((nm, str(f.get('format') or ''), size))
    if not files: raise RuntimeError('no pdf in metadata')
    main = [f for f in files if f[1] == 'Image Container PDF' and '_bw' not in f[0].lower()]
    if not main: main = [f for f in files if f[1] == 'Image Container PDF']
    chosen = max(main or files, key=lambda f: f[2])
    fname, fmt, size = chosen
    url = f'https://archive.org/download/{item_id}/' + urllib.parse.quote(fname)
    local = os.path.join(tmpdir, re.sub(r'[^A-Za-z0-9._-]+', '_', item_id) + '.pdf')
    for attempt in range(5):
        try:
            log('DL', item_id, fname, round(size / 2**20, 1), 'MB attempt', attempt)
            with requests.get(url, headers=UA, timeout=(30, 420), stream=True) as rr:
                if rr.status_code != 200: raise RuntimeError(f'http {rr.status_code}')
                got = 0
                with open(local, 'wb') as fh:
                    for chunk in rr.iter_content(1024 * 512):
                        if chunk: fh.write(chunk); got += len(chunk)
            if not os.path.exists(local) or os.path.getsize(local) < 2048: raise RuntimeError('too small')
            with open(local, 'rb') as fh: head = fh.read(2048)
            if b'%PDF' not in head: raise RuntimeError('not pdf')
            return local, got
        except Exception as e:
            log('DL err', item_id, attempt, type(e).__name__, str(e)[:160])
            try:
                if os.path.exists(local): os.remove(local)
            except Exception: pass
            time.sleep(5 + attempt * 10)
    raise RuntimeError('download failed after retries')

def download_url(url, item_id, tmpdir):
    local = os.path.join(tmpdir, re.sub(r'[^A-Za-z0-9._-]+', '_', item_id) + '.pdf')
    for attempt in range(5):
        try:
            log('DLURL', item_id, urllib.parse.unquote(url)[:120], 'attempt', attempt)
            with requests.get(url, headers=UA, timeout=(30, 300), stream=True) as rr:
                if rr.status_code == 429:
                    wait = int(rr.headers.get('Retry-After') or '30')
                    log('429 wait', wait); time.sleep(min(wait, 120)); continue
                if rr.status_code != 200: raise RuntimeError(f'http {rr.status_code}')
                got = 0
                with open(local, 'wb') as fh:
                    for chunk in rr.iter_content(1024 * 512):
                        if chunk:
                            fh.write(chunk); got += len(chunk)
            if got < 2048: raise RuntimeError('too small')
            with open(local, 'rb') as fh: head = fh.read(2048)
            if b'%PDF' not in head: raise RuntimeError('not pdf')
            return local, got
        except Exception as e:
            log('DLURL err', item_id, attempt, type(e).__name__, str(e)[:160])
            try:
                if os.path.exists(local): os.remove(local)
            except Exception: pass
            time.sleep(5 + attempt * 10)
    raise RuntimeError('url download failed after retries')

def commit_batch(api, batch, msg):
    ops = [CommitOperationAdd(path_in_repo=x['dst'], path_or_fileobj=x['local']) for x in batch]
    size = sum(x['size'] for x in batch)
    log('COMMIT', len(batch), 'files', round(size / 2**20, 1), 'MB', msg)
    for attempt in range(4):
        try:
            res = api.create_commit(repo_id=REPO, repo_type='dataset', revision='main',
                                    operations=ops, commit_message=msg,
                                    num_threads=int(os.environ.get('HF_COMMIT_THREADS', '8')))
            log('COMMIT ok', getattr(res, 'oid', '?'))
            return True
        except Exception as e:
            log('COMMIT err', attempt, type(e).__name__, str(e)[:300])
            resp = getattr(e, 'response', None)
            ra = None
            try:
                if resp is not None:
                    ra = resp.headers.get('Retry-After') or resp.headers.get('retry-after')
            except Exception:
                ra = None
            if ra:
                try: wait = int(float(ra))
                except Exception: wait = 120
                wait = max(10, min(wait + 5, 900))
                log('429/Retry-After wait', wait)
                time.sleep(wait)
            elif attempt < 3:
                time.sleep(15 + attempt * 25)
    if len(batch) > 1:
        mid = len(batch) // 2
        log('COMMIT split', mid, len(batch) - mid)
        if not commit_batch(api, batch[:mid], msg + ' (part)'): return False
        return commit_batch(api, batch[mid:], msg + ' (part)')
    return False

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--max-items', type=int, default=int(os.environ.get('MAX_ITEMS', '300')))
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    manifest = json.load(open(args.manifest, encoding='utf-8'))
    items = manifest.get('items') or []
    label = manifest.get('label') or os.path.basename(args.manifest)
    log('manifest', label, 'items', len(items), 'max', args.max_items, 'dry', args.dry_run)
    api = HfApi(token=TOKEN)
    roots = sorted({x['dst'].split('/')[0] for x in items})
    existing = load_existing(api, roots)
    log('existing remote files under roots:', len(existing))
    todo = []; seen = set()
    for x in items:
        dst = x['dst']
        if dst in existing or dst in seen: continue
        seen.add(dst); todo.append(x)
    log('todo after skip existing:', len(todo))
    tmpdir = '/tmp/vompaper_ia_dl'; os.makedirs(tmpdir, exist_ok=True)
    MAX_BATCH_FILES = int(os.environ.get('HF_BATCH_FILES', '150'))
    MAX_BATCH_BYTES = int(os.environ.get('HF_BATCH_MB', '5000')) * 1024 * 1024
    WORKERS = int(os.environ.get('DL_WORKERS', '4'))
    uploaded = 0; failed = 0; idx = 0
    while idx < len(todo) and uploaded < args.max_items:
        remain = args.max_items - uploaded
        chunk = []; csize = 0
        while idx < len(todo) and len(chunk) < MAX_BATCH_FILES and len(chunk) < remain:
            x = todo[idx]
            try: est = int(x.get('size') or 0)
            except Exception: est = 0
            if chunk and csize + est > MAX_BATCH_BYTES:
                break
            chunk.append(x); csize += est; idx += 1
        if not chunk: break
        def fetch_one(x):
            if x.get('url'):
                return download_url(x['url'], x.get('id') or x.get('fname') or x['dst'], tmpdir)
            return get_pdf_file(x['id'], tmpdir)
        results = []
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            futs = {ex.submit(fetch_one, x): x for x in chunk}
            for fut in as_completed(futs):
                x = futs[fut]
                try:
                    local, size = fut.result()
                    if args.dry_run:
                        log('DRYRUN ok', x.get('id') or x['dst'], round(size / 2**20, 1), 'MB ->', x['dst'])
                        os.remove(local); uploaded += 1
                    else:
                        results.append({'dst': x['dst'], 'local': local, 'size': size, 'id': x.get('id') or ''})
                except Exception as e:
                    failed += 1; log('FAIL item', x.get('id') or x['dst'], str(e)[:200])
        if args.dry_run:
            continue
        results.sort(key=lambda r: [z['dst'] for z in chunk].index(r['dst']))
        batch = []; bsize = 0
        for r in results:
            if uploaded + len(batch) >= args.max_items:
                # shouldn't normally happen since remaining cap applied to chunk, but guard
                try: os.remove(r['local'])
                except Exception: pass
                continue
            batch.append(r); bsize += r['size']
            if len(batch) >= MAX_BATCH_FILES or bsize >= MAX_BATCH_BYTES:
                msg = f'VOMPAPER 补全: {label} ({uploaded + len(batch)}/{len(todo)})'
                ok = commit_batch(api, batch, msg)
                if ok: uploaded += len(batch)
                else: failed += len(batch)
                for b in batch:
                    try: os.remove(b['local'])
                    except Exception: pass
                log('progress uploaded', uploaded, 'failed', failed, 'of', len(todo))
                batch = []; bsize = 0
        if batch:
            msg = f'VOMPAPER 补全: {label} ({uploaded + len(batch)}/{len(todo)})'
            ok = commit_batch(api, batch, msg)
            if ok: uploaded += len(batch)
            else: failed += len(batch)
            for b in batch:
                try: os.remove(b['local'])
                except Exception: pass
            log('progress uploaded', uploaded, 'failed', failed, 'of', len(todo))
    log('DONE uploaded', uploaded, 'failed', failed, 'remaining', len(todo) - uploaded - failed)

if __name__ == '__main__':
    main()
