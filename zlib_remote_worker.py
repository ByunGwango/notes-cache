#!/usr/bin/env python3
"""Remote z-lib worker for GitHub Actions.

Reads a queue + encrypted repo account pool shards, searches/downloads z-lib PDFs, validates them,
uploads to HF, and updates a small state file in the private relay repo.
"""
import argparse, base64, gzip, hashlib, json, os, re, subprocess, sys, tempfile, time, urllib.parse
from collections import Counter

for k in list(os.environ):
    if 'PROXY' in k.upper():
        os.environ.pop(k, None)

import requests
from pypdf import PdfReader, PdfWriter
from huggingface_hub import HfApi, CommitOperationAdd
from zls_curl import CZ, UA

WORK = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, WORK)
from account_pool import load_repo_pool


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def acct_label(af):
    if not af:
        return '-'
    return 'acct:' + hashlib.sha1(str(af).encode('utf-8')).hexdigest()[:8]


def norm_fname(s):
    s = re.sub(r'\.(pdf|djvu|epub|mobi|azw3)$', '', str(s or ''), flags=re.I)
    s = re.sub(r'[（(]\s*\d{4}\s*[）)]$', '', s)
    return re.sub(r'[^0-9a-zA-Z\u4e00-\u9fff]+', '', s).lower()


def decode_pool(raw):
    raw = (raw or '').strip()
    if not raw:
        return {}
    try:
        data = gzip.decompress(base64.b64decode(raw))
        pool = json.loads(data.decode('utf-8'))
    except Exception:
        pool = json.loads(raw)
    # normalize to {filename: {email, cookies}}
    out = {}
    if isinstance(pool, list):
        for a in pool:
            f = a.get('file') or a.get('filename') or ('zlib_acct_' + str(a.get('email', 'unknown')) + '.json')
            out[f] = {'email': a.get('email'), 'cookies': a.get('cookies') or {}}
    elif isinstance(pool, dict):
        for f, a in pool.items():
            if isinstance(a, dict) and 'cookies' in a:
                out[f] = {'email': a.get('email'), 'cookies': a['cookies'] or {}}
            elif isinstance(a, dict):
                out[f] = {'email': a.get('email'), 'cookies': a}
    return out


def parse_cards(t):
    out = []
    for m in re.finditer(r'<z-bookcard\b(.*?)>', t, re.S):
        s = m.group(1)
        def g(k):
            mm = re.search(r'\b' + k + r'="([^"]*)"', s)
            return mm.group(1) if mm else ''
        href = g('href')
        parts = href.split('/')
        h = parts[2] if len(parts) > 2 else ''
        slug = parts[3] if len(parts) > 3 else ''
        if slug.endswith('.html'):
            slug = slug[:-5]
        out.append(dict(hash=h, dl=g('download'), ext=g('extension'), size=g('filesize'),
                        year=g('year'), title=urllib.parse.unquote(slug)))
    return out


def size_bytes(s):
    m = re.match(r'([\d.]+)\s*([KMG]?B)', str(s or '').strip())
    if not m:
        return 0
    mult = {'B': 1, 'KB': 1024, 'MB': 1024**2, 'GB': 1024**3}.get(m.group(2), 1)
    return int(float(m.group(1)) * mult)


def title_key(s):
    s = os.path.splitext(str(s or ''))[0]
    s = re.sub(r'[（(]\s*(?:19|20)\d{2}\s*年?(?:版)?\s*[）)]', '', s)
    s = re.sub(r'[《》〈〉“”"\'『』\[\]【】（）()，,。.、；;：:！!？?—–\-_/\\·•&]', '', s)
    return re.sub(r'\s+', '', s).lower()


PREFIXES = ['中等农业学校教科书初稿', '中等农业学校教科书', '技工学校教材', '全国技工学校教材',
            '工人技术学校教学用书', '高等学校教学用书', '高等学校教材', '高等农业院校',
            '中央人民政府高等教育部推荐', '苏联高等医学院校教学用书', '苏联高等学校教学用书',
            '苏联中等专业学校教学用书', '中等专业学校教材']
VOL_RE = re.compile(r'[-—–_\s]*(?:第[一二三四五六七八九十百零〇0-9]+(?:分册|册|卷|篇|辑|集|期|版|部|章|种)'
                    r'|[上下中](?:册|卷|册)?|续编|续集|附册|试用本|修订本|增订本)(?:[-—–_\s].*)?$')


def _norm_title(s):
    s = str(s or '').strip()
    s = re.sub(r'[\s_-]*_z__?$', '', s)
    s = re.sub(r'^\d{6,}[\s_-]*', '', s)
    s = re.sub(r'[-_\s]+\d{6,}$', '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def queries_for(title):
    raw = str(title or '').strip()
    base = _norm_title(raw)
    out = []
    def add(x):
        x = re.sub(r'\s+', ' ', str(x or '')).strip(' ,.-—–_/')
        if x and x not in out:
            out.append(x)
    add(raw)
    add(base)
    noyear = re.sub(r'[-—–_\s]*[（(]\s*(?:19|20)\d{2}\s*年?(?:版)?\s*[）)]', '', base)
    noyear = re.sub(r'[-—–_\s]*(?:19|20)\d{2}年?(?:版|修订本|试用本)?\s*$', '', noyear)
    add(noyear)
    stripped = base
    for p in PREFIXES:
        if stripped.startswith(p):
            stripped = stripped[len(p):].lstrip(' -—–_:：')
            break
    add(stripped)
    add(stripped.replace('-', ' ').replace('—', ' ').replace('–', ' ').replace('_', ' '))
    add(VOL_RE.sub('', stripped).strip())
    add(VOL_RE.sub('', stripped.replace('-', ' ').replace('—', ' ').replace('–', ' ').replace('_', ' ')).strip())
    segs = [x.strip(' ._-—–') for x in re.split(r'[-—–_]+', base) if x.strip(' ._-—–')]
    segs = [x for x in segs if x not in PREFIXES]
    if segs:
        add(max(segs, key=len))
    return out[:6]

def pick_from_rows(job, rows, is_gp):
    tk = title_key(job.get('title', ''))
    target_hash = str(job.get('hash') or '').strip()
    best = None
    for r in rows:
        if (r.get('ext') or '').lower() != 'pdf' or not r.get('dl'):
            continue
        try:
            yr = int(str(r.get('year') or '').strip())
        except Exception:
            yr = 0
        if is_gp and not (1949 <= yr <= 1976):
            continue
        ck = title_key(r.get('title') or '')
        if not ck:
            continue
        if target_hash:
            # z-lib book hash is a stable identity; never substitute another edition/volume
            if str(r.get('hash') or '') != target_hash:
                continue
            rank = 4
        elif ck == tk:
            rank = 3
        elif len(tk) >= 5 and (tk in ck or ck in tk):
            import re as _re
            tv = _re.findall(r'第[一二三四五六七八九十百零〇0-9]+[集册卷辑期篇部]', tk)
            cv = _re.findall(r'第[一二三四五六七八九十百零〇0-9]+[集册卷辑期篇部]', ck)
            if tv and cv and tv != cv:
                continue
            ratio = min(len(tk), len(ck)) / max(len(tk), len(ck))
            if ratio < 0.6:
                continue
            rank = 2
        else:
            continue
        yrdiff = 9999
        try:
            if job.get('year'):
                yrdiff = abs(yr - int(job['year']))
        except Exception:
            pass
        key = (-rank, yrdiff, len(ck))
        if best is None or key < best[0]:
            best = (key, r, rank)
    return best

def search_job(c, job, is_gp):
    for q in queries_for(job.get('title', '')):
        path = '/s/' + urllib.parse.quote(q)
        if is_gp:
            path += '?yearFrom=1949&yearTo=1976'
        for attempt in range(2):
            try:
                code, _, b = c.request(path, retry=5)
            except Exception as e:
                code, b = 0, b''
            t = (b or b'').decode('utf-8', 'ignore')
            rows = parse_cards(t) if code == 200 else []
            if rows:
                best = pick_from_rows(job, rows, is_gp)
                if best:
                    return best[1], best[2]
            break
    return None, 0


class QuotaExceeded(Exception):
    pass


def fetch_pdf(c, dl, out):
    url = dl if str(dl).startswith('http') else 'https://z-lib.ms/' + str(dl).lstrip('/')
    for attempt in range(5):
        try:
            if os.path.exists(out):
                os.remove(out)
        except OSError:
            pass
        ck = '; '.join(f'{k}={v}' for k, v in c.cookies.items())
        cmd = ['curl', '-s', '-L', '--max-time', '360', '-A', UA,
               '-H', 'Cookie: ' + ck, '-H', 'Referer: https://z-lib.ms/',
               '-o', out, '-w', '%{http_code} %{size_download}', url]
        p = subprocess.run(cmd, capture_output=True, text=True)
        info = (p.stdout or '').strip()
        sz = os.path.getsize(out) if os.path.exists(out) else 0
        head = open(out, 'rb').read(5) if sz else b''
        if head.startswith(b'%PDF'):
            return sz
        body = open(out, 'rb').read(12000) if sz else b''
        if b'Daily limit reached' in body or b'download-limits-error' in body:
            raise QuotaExceeded('daily limit reached')
        if b'Checking your browser' in body:
            try:
                c.solve_pow(open(out, 'rb').read())
            except Exception:
                pass
            time.sleep(1)
            continue
        log('FETCH_TRY', attempt, info, head)
        time.sleep(2)
    return 0


def fetch_book(c, dl, out, ext):
    ext = (ext or 'pdf').lower().lstrip('.')
    url = dl if str(dl).startswith('http') else 'https://z-lib.ms/' + str(dl).lstrip('/')
    for attempt in range(5):
        try:
            if os.path.exists(out):
                os.remove(out)
        except OSError:
            pass
        ck = '; '.join(f'{k}={v}' for k, v in c.cookies.items())
        cmd = ['curl', '-s', '-L', '--max-time', '360', '-A', UA,
               '-H', 'Cookie: ' + ck, '-H', 'Referer: https://z-lib.ms/',
               '-o', out, '-w', '%{http_code} %{size_download}', url]
        p = subprocess.run(cmd, capture_output=True, text=True)
        info = (p.stdout or '').strip()
        sz = os.path.getsize(out) if os.path.exists(out) else 0
        head = open(out, 'rb').read(200) if sz else b''
        ok = False
        if ext == 'pdf':
            ok = head.startswith(b'%PDF')
        elif ext in ('epub', 'docx', 'odt', 'zip'):
            ok = head.startswith(b'PK')
        elif ext == 'djvu':
            ok = head.startswith(b'AT&TFORM')
        elif ext == 'chm':
            ok = head.startswith(b'ITSF')
        else:
            ok = sz > 10000 and not head.lstrip().startswith(b'<')
        if ok:
            return sz
        body = open(out, 'rb').read(12000) if sz else b''
        if b'Daily limit reached' in body or b'download-limits-error' in body:
            raise QuotaExceeded('daily limit reached')
        if b'Checking your browser' in body:
            try:
                c.solve_pow(open(out, 'rb').read())
            except Exception:
                pass
            time.sleep(1)
            continue
        log('FETCH_TRY', attempt, info, head[:8])
        time.sleep(2)
    return 0


def verify_pdf(path, min_pages=6):
    if not open(path, 'rb').read(5).startswith(b'%PDF'):
        raise RuntimeError('not PDF')
    reader = PdfReader(path)
    n = len(reader.pages)
    if n < min_pages:
        raise RuntimeError('pages %d < %d' % (n, min_pages))
    gen = []
    for i in range(max(0, n - 6), n):
        try:
            t = reader.pages[i].extract_text() or ''
        except Exception:
            t = ''
        if ('Document generated by Anna' in t or 'annas-blog.org' in t or
                ('Generated by Anna' in t and 'Archive' in t)):
            gen.append(i)
    if gen:
        gset = set(gen)
        w = PdfWriter()
        for i in range(n):
            if i not in gset:
                w.add_page(reader.pages[i])
        tmp = path + '.clean.pdf'
        with open(tmp, 'wb') as f:
            w.write(f)
        os.replace(tmp, path)
        n = len(PdfReader(path).pages)
        log('TAIL_CLEAN', len(gen), '->', n)
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return {'pages': n, 'size': os.path.getsize(path), 'sha256': h.hexdigest()}


def load_remote_tree(api, repo):
    files = {}
    for e in api.list_repo_tree(repo_id=repo, repo_type='dataset', recursive=True):
        p = getattr(e, 'path', None)
        sz = getattr(e, 'size', None)
        if p and sz is not None:
            files[p] = int(sz)
    return files


def load_mlmrl_rejected():
    p = 'state/mlmrl_audit_rejected.json'
    if not os.path.exists(p):
        return set(), set(), set()
    try:
        d = json.load(open(p, encoding='utf-8'))
        return (set(str(x) for x in (d.get('paths') or [])),
                set(str(x) for x in (d.get('keys') or [])),
                set(str(x) for x in (d.get('hashes') or [])))
    except Exception:
        return set(), set(), set()


def verify_any(path, ext, min_pages=6):
    ext = (ext or 'pdf').lower().lstrip('.')
    if ext == 'pdf':
        return verify_pdf(path, min_pages=min_pages)
    if not os.path.exists(path) or os.path.getsize(path) < 10000:
        raise RuntimeError('small file')
    head = open(path, 'rb').read(16)
    if head.lstrip().startswith(b'<'):
        raise RuntimeError('html-like content')
    if ext in ('epub', 'docx', 'odt', 'zip') and not head.startswith(b'PK'):
        raise RuntimeError('bad zip header')
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return {'pages': 0, 'size': os.path.getsize(path), 'sha256': h.hexdigest()}


def gpcr_basic_guard(job):
    title = str(job.get('title') or '')
    try:
        yr = int(str(job.get('year') or '0'))
    except Exception:
        yr = 0
    if not (1949 <= yr <= 1976):
        raise RuntimeError('year out of GPCR range: %s' % yr)
    if re.search(r'[\u3040-\u30ff\u0400-\u04ff]', title):
        raise RuntimeError('foreign script in title')
    if re.search(r'外文版|英文版|日文版|俄文版|法文版|德文版|原版|影印本|English edition', title):
        raise RuntimeError('foreign-original title')
    return title



def choose_account(pool, state, account_buckets=1, account_rem=0):
    q = state.setdefault('quota', {})
    cands = []
    for f, a in pool.items():
        if not a.get('cookies'):
            continue
        if account_buckets > 1:
            h = int(hashlib.md5(f.encode('utf-8')).hexdigest()[:8], 16)
            if h % account_buckets != account_rem:
                continue
        u, t = q.get(f, [0, 10])
        if u is None:
            u, t = 0, 10
        if u < t:
            cands.append((u, f))
    if not cands:
        return None, None
    cands.sort()
    f = cands[0][1]
    return f, pool[f]


def server_quota(c):
    """Fetch real used/total quota from the z-lib home page."""
    try:
        code, _, b = c.request('/', retry=3)
        if code != 200:
            return None, None
        t = b.decode('utf-8', 'ignore')
        m = re.search(r'caret-scroll__title">\s*([0-9]+)\s*/\s*([0-9]+)', t)
        if m:
            return int(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return None, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--queue', required=True)
    ap.add_argument('--repo', default=os.environ.get('HF_REPO', 'VoiceOfML/VOMEBOOK'))
    ap.add_argument('--state', default='state/zlib_remote_state.json')
    ap.add_argument('--limit', type=int, default=int(os.environ.get('LIMIT', '5')))
    ap.add_argument('--shards', type=int, default=int(os.environ.get('SHARDS', '1')))
    ap.add_argument('--shard-index', type=int, default=int(os.environ.get('SHARD_INDEX', '0')))
    ap.add_argument('--account-buckets', type=int, default=int(os.environ.get('ACCOUNT_BUCKETS', '0')))
    ap.add_argument('--account-rem', type=int, default=int(os.environ.get('ACCOUNT_REM', '-1')))
    ap.add_argument('--dry-run', action='store_true', default=os.environ.get('DRY_RUN', 'false').lower() in ('1', 'true', 'yes', 'on'))
    args = ap.parse_args()
    if args.shards < 1 or not (0 <= args.shard_index < args.shards):
        raise SystemExit('bad shard args %s/%s' % (args.shard_index, args.shards))
    if args.account_buckets <= 0:
        args.account_buckets = args.shards
    if args.account_rem < 0:
        args.account_rem = args.shard_index
    if args.account_rem >= args.account_buckets:
        raise SystemExit('bad account shard args %s/%s' % (args.account_rem, args.account_buckets))
    state = json.load(open(args.state)) if os.path.exists(args.state) else {}
    state.setdefault('quota', {})
    state.setdefault('done', {})
    hf_token = os.environ.get('HF_TOKEN', '')
    pool = load_repo_pool(hf_token) if hf_token else {}
    pool_source = 'repo_shards' if pool else ''
    if not pool:
        pool = decode_pool(os.environ.get('ZL_POOL_B64', ''))
        if pool:
            pool_source = 'secret_fallback'
    if not pool and os.environ.get('ZL_ACCOUNT_JSON'):
        pool = decode_pool(os.environ.get('ZL_ACCOUNT_JSON'))
        pool_source = 'account_json_fallback'
    if pool_source == 'repo_shards':
        legacy_map = {a.get('legacy'): k for k, a in pool.items() if a.get('legacy')}
        if legacy_map:
            q = state.setdefault('quota', {})
            moved = 0
            for oldk in list(q):
                if oldk not in pool and oldk in legacy_map:
                    q[legacy_map[oldk]] = q.pop(oldk)
                    moved += 1
            if moved:
                log('QUOTA_STATE_MIGRATE', moved)
    log('REMOTE_ZLIB start queue', args.queue, 'repo', args.repo, 'pool', len(pool),
        'pool_source', pool_source or 'none', 'limit', args.limit,
        'dry_run', args.dry_run, 'state_done', len(state.get('done', {})),
        'shard', '%d/%d' % (args.shard_index, args.shards),
        'account_slot', '%d/%d' % (args.account_rem, args.account_buckets))
    if not pool:
        raise SystemExit('account pool is empty/missing')
    _is_gz = str(args.queue).endswith('.gz')
    if not _is_gz:
        try:
            with open(args.queue, 'rb') as _qf:
                _is_gz = (_qf.read(2) == b'\x1f\x8b')
        except Exception:
            _is_gz = False
    if _is_gz:
        with gzip.open(args.queue, 'rt', encoding='utf-8') as f:
            queue = json.load(f)
    else:
        queue = json.load(open(args.queue))
    if isinstance(queue, dict):
        queue = queue.get('items') or queue.get('jobs') or []
    if not queue:
        raise SystemExit('empty queue')
    full_queue_len = len(queue)
    if args.shards > 1:
        queue = [j for i, j in enumerate(queue) if i % args.shards == args.shard_index]
        log('QUEUE_SHARD', args.shard_index, '/', args.shards, 'selected', len(queue), 'of', full_queue_len)

    token = os.environ.get('HF_TOKEN')
    if not token and not args.dry_run:
        raise SystemExit('HF_TOKEN missing')
    hf_endpoint = os.environ.get('HF_ENDPOINT', 'https://huggingface.co')
    api = HfApi(token=token or '', endpoint=hf_endpoint)

    vtree = None
    remote_files = None
    remote_basenames = set()
    remote_by_basename = {}
    remote_norm_map = {}
    gp_classify = None
    mlmrl_rej_paths, mlmrl_rej_keys, mlmrl_rej_hashes = set(), set(), set()
    if 'VOMEBOOK' in args.repo:
        os.environ['HF_REPO'] = args.repo
        import relay
        relay.HF_REPO = args.repo
        vtree = relay.VomeTree(api)
    elif 'GPCREducation' in args.repo:
        from gp_classify import classify as gp_classify
        from gp_reorg_v2 import route_dst as gpcr_route_dst
        log('loading GPCR remote tree...')
        remote_files = load_remote_tree(api, args.repo)
        remote_basenames = {p.split('/')[-1] for p in remote_files}
        remote_by_basename = {p.split('/')[-1]: p for p in remote_files}
        remote_norm_map = {norm_fname(p.split('/')[-1]): p for p in remote_files}
        log('GPCR remote files', len(remote_files), 'basenames', len(remote_basenames))
    elif 'Teachers' in args.repo:
        log('loading Teachers remote tree...')
        remote_files = load_remote_tree(api, args.repo)
        remote_basenames = {p.split('/')[-1] for p in remote_files}
        remote_by_basename = {p.split('/')[-1]: p for p in remote_files}
        remote_norm_map = {norm_fname(p.split('/')[-1]): p for p in remote_files}
        log('Teachers remote files', len(remote_files), 'basenames', len(remote_basenames))
    elif ('MLMRL-Hub' in args.repo or 'MLMRL-Library' in args.repo):
        log('loading', args.repo, 'remote tree...')
        remote_files = load_remote_tree(api, args.repo)
        remote_basenames = {p.split('/')[-1] for p in remote_files}
        remote_by_basename = {p.split('/')[-1]: p for p in remote_files}
        remote_norm_map = {norm_fname(p.split('/')[-1]): p for p in remote_files}
        log(args.repo, 'remote files', len(remote_files), 'basenames', len(remote_basenames))
        mlmrl_rej_paths, mlmrl_rej_keys, mlmrl_rej_hashes = load_mlmrl_rejected()
        log('MLMRL_REJECTED_GUARD', len(mlmrl_rej_paths), 'paths', len(mlmrl_rej_keys), 'keys', len(mlmrl_rej_hashes), 'hashes')
    else:
        raise SystemExit('unsupported repo ' + args.repo)

    # Daily z-lib quota reset (CST 05:20, matching observed reset window)
    cst = time.gmtime(time.time() + 8 * 3600)
    cst_date = time.strftime('%Y-%m-%d', cst)
    cst_min = cst.tm_hour * 60 + cst.tm_min
    if cst_min >= 320 and state.get('quota_date') != cst_date:
        for qk in list(state.get('quota', {})):
            state['quota'][qk] = [0, 10]
        state['quota_date'] = cst_date
        state['quota_refresh_at'] = time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(time.time() + 8 * 3600))
        log('QUOTA_DAILY_RESET', cst_date, 'accounts', len(state.get('quota', {})))
    done = state['done']
    processed = 0
    scanned = 0
    batch_files = int(os.environ.get('HF_BATCH_FILES', '8'))
    batch_bytes = int(float(os.environ.get('HF_BATCH_MB', '250')) * 1024 * 1024)
    log('BATCH_CONFIG files', batch_files, 'mb', round(batch_bytes / 1048576, 1))
    with tempfile.TemporaryDirectory(prefix='zremote-') as td:
        pending_uploads = []
        pending_bytes = [0]

        def save_state():
            os.makedirs(os.path.dirname(args.state) or '.', exist_ok=True)
            with open(args.state + '.tmp', 'w') as f:
                json.dump(state, f, ensure_ascii=False)
            os.replace(args.state + '.tmp', args.state)

        def flush_uploads():
            if not pending_uploads:
                return
            batch = list(pending_uploads)
            ops = [CommitOperationAdd(path_in_repo=p['dst'], path_or_fileobj=p['tmp']) for p in batch]
            msg = 'zlib remote batch: %d files' % len(batch)
            last = None; res = None
            for attempt in range(7):
                try:
                    res = api.create_commit(repo_id=args.repo, repo_type='dataset', operations=ops,
                                            commit_message=msg)
                    break
                except Exception as e:
                    last = e
                    log('BATCH_UPLOAD_TRY', attempt, type(e).__name__, str(e)[:180])
                    if ('429' in str(e) or 'rate limit' in str(e).lower()) and attempt < 6:
                        time.sleep(30 * (attempt + 1))
                        continue
                    break
            if res is not None:
                cid = getattr(res, 'oid', str(res))
                for p in batch:
                    rec = p['rec']
                    rec.pop('_pending', None)
                    rec['status'] = 'uploaded'
                    rec['commit'] = cid
                    rec['t'] = time.time()
                    if not args.dry_run:
                        done[p['key']] = rec
                    log('UPLOADED', p['key'], p['dst'])
                    if p['kind'] == 'VOMEBOOK':
                        vtree.files[p['dst']] = p['size']
                    elif p['kind'] in ('GPCR', 'Teachers', 'MLMRL'):
                        remote_files[p['dst']] = p['size']
                    try:
                        os.remove(p['tmp'])
                    except Exception:
                        pass
            else:
                log('BATCH_UPLOAD_FAILED', len(batch), type(last).__name__ if last else '?', str(last)[:200])
                for p in batch:
                    if p['kind'] in ('GPCR', 'Teachers', 'MLMRL'):
                        if remote_files.get(p['dst']) == p['size']:
                            remote_files.pop(p['dst'], None)
            pending_uploads.clear()
            pending_bytes[0] = 0
            save_state()

        def queue_upload(tmp, dst, rec, key, fname, size, kind):
            rec['_pending'] = True
            rec['status'] = 'queued_upload'
            rec['dst'] = dst
            rec['t'] = time.time()
            pending_uploads.append({'tmp': tmp, 'dst': dst, 'rec': rec, 'key': key,
                                    'fname': fname, 'size': size, 'kind': kind})
            pending_bytes[0] += size
            if len(pending_uploads) >= batch_files or pending_bytes[0] >= batch_bytes:
                flush_uploads()

        server_checked = set()
        bucket_accounts = []
        for _f in sorted(pool):
            _a = pool.get(_f) or {}
            if not _a.get('cookies'):
                continue
            if args.account_buckets > 1:
                _h = int(hashlib.md5(_f.encode('utf-8')).hexdigest()[:8], 16)
                if _h % args.account_buckets != args.account_rem:
                    continue
            bucket_accounts.append(_f)
        log('QUOTA_BUCKET_ACCOUNTS', len(bucket_accounts), 'buckets', args.account_buckets, 'rem', args.account_rem)

        for job in queue:
            if processed >= args.limit or scanned >= 200000:
                break
            key = job.get('key') or job.get('hash')
            if not key or key in done:
                continue
            if 'MLMRL-Hub' in args.repo:
                jd = job.get('dst') or ''
                jh = str(job.get('hash') or '')
                if ((jd and jd in mlmrl_rej_paths) or key in mlmrl_rej_keys or
                        (jh and jh in mlmrl_rej_hashes)):
                    done[key] = {'ok': True, 'status': 'rejected_skip', 'dst': jd, 't': time.time()}
                    save_state()
                    log('SKIP_REJECTED', key, jd)
                    continue
            scanned += 1
            is_gp = 'GPCREducation' in args.repo or 'GPCREducation补全' in str(job.get('out', ''))
            title = job.get('title', '')
            ext = (job.get('ext') or 'pdf').lower().lstrip('.')
            if 'Teachers' in args.repo or ('MLMRL-Hub' in args.repo or 'MLMRL-Library' in args.repo):
                dst0 = job.get('dst') or ''
                if not dst0:
                    log('ERROR_NO_DST', key, title[:40]); continue
                if not dst0.lower().endswith('.' + ext):
                    dst0 = dst0 + '.' + ext
                fname = os.path.basename(dst0)
            else:
                fname = os.path.basename(job.get('out') or (str(title) + '.pdf'))
            batch = None
            if 'VOMEBOOK' in args.repo:
                m = re.search(r'/VOMEBOOK补全/(第[^/]+批)/', str(job.get('out', '')))
                if not m:
                    log('ERROR_NO_BATCH', key, job.get('out'))
                    done[key] = {'ok': False, 'status': 'error', 'error': 'cannot determine batch', 't': time.time()}
                    save_state(); continue
                batch = m.group(1)
                try:
                    root = vtree.vmap.get(batch)
                    if root:
                        vtree._load_root(root)
                        existing = [p for p in vtree.files if p.split('/')[-1] == fname]
                        if existing:
                            done[key] = {'ok': True, 'status': 'exists_precheck', 'dst': existing[0], 't': time.time()}
                            log('SKIP_EXISTS_PRECHECK', key, existing[0])
                            save_state(); continue
                except Exception as e:
                    log('PRECHECK_ERR', key, type(e).__name__, str(e)[:120])
            elif 'GPCREducation' in args.repo:
                existing = remote_by_basename.get(fname) or remote_norm_map.get(norm_fname(fname))
                if existing:
                    done[key] = {'ok': True, 'status': 'exists_precheck', 'dst': existing, 't': time.time()}
                    log('SKIP_EXISTS_PRECHECK', key, existing)
                    save_state(); continue
            elif 'Teachers' in args.repo:
                existing = (dst0 if dst0 in remote_files else None) or remote_by_basename.get(fname) or remote_norm_map.get(norm_fname(fname))
                if existing:
                    done[key] = {'ok': True, 'status': 'exists_precheck', 'dst': existing, 't': time.time()}
                    log('SKIP_EXISTS_PRECHECK', key, existing)
                    save_state(); continue
            elif ('MLMRL-Hub' in args.repo or 'MLMRL-Library' in args.repo):
                existing = (dst0 if dst0 in remote_files else None) or remote_by_basename.get(fname) or remote_norm_map.get(norm_fname(fname))
                if existing:
                    done[key] = {'ok': True, 'status': 'exists_precheck', 'dst': existing, 't': time.time()}
                    log('SKIP_EXISTS_PRECHECK', key, existing)
                    save_state(); continue
            af = acct = c = None
            used = total = 0
            for _pick in range(80):
                af0, acct0 = choose_account(pool, state, args.account_buckets, args.account_rem)
                if not acct0:
                    # Local state may be stale (failed downloads were previously counted).
                    # Probe an unvisited bucket account against the server quota.
                    af0 = next((f for f in bucket_accounts if f not in server_checked), None)
                    if not af0:
                        break
                    acct0 = pool.get(af0) or {}
                c0 = CZ(proxy=None)
                c0.timeout = 30
                c0.cookies = dict(acct0.get('cookies') or {})
                if af0 not in server_checked:
                    server_checked.add(af0)
                    su, st = server_quota(c0)
                    if su is not None and st:
                        old_q = state['quota'].get(af0)
                        new_q = [min(su, st), st]
                        state['quota'][af0] = new_q
                        if old_q != new_q:
                            save_state()
                            log('QUOTA_SYNC', acct_label(af0),
                                'local', old_q, 'server', new_q)
                u0, t0 = state['quota'].get(af0, [0, 10])
                if u0 is None:
                    u0 = 0
                if not t0:
                    t0 = 10
                if u0 >= t0:
                    log('QUOTA_EXHAUSTED_SERVER', acct_label(af0),
                        u0, '/', t0)
                    continue
                af, acct, c = af0, acct0, c0
                used, total = u0, t0
                break
            if not acct:
                log('NO_QUOTA_LEFT'); break
            log('JOB', key, title[:50], 'account', acct_label(af),
                'used', used, '/', total)
            rec = None
            downloaded = False
            try:
                if 'GPCREducation' in args.repo:
                    gpcr_basic_guard(job)
                if ('MLMRL-Hub' in args.repo or 'MLMRL-Library' in args.repo):
                    dl = job.get('dl')
                    log('MLMRL_USE_JOB_DL', key, dl)
                else:
                    pick, rank = search_job(c, job, is_gp)
                    if pick:
                        dl = pick.get('dl')
                        log('SEARCH_HIT', key, pick.get('hash'), pick.get('year'), pick.get('title', '')[:50], 'rank', rank)
                    else:
                        dl = job.get('dl')
                        log('SEARCH_MISS_USE_JOB_DL', key, dl)
                if not dl:
                    raise RuntimeError('no dl link')
                tmp = os.path.join(td, key.replace('/', '_') + '_' + fname)
                sz = fetch_book(c, dl, tmp, ext) if ('MLMRL-Hub' in args.repo or 'MLMRL-Library' in args.repo) else fetch_pdf(c, dl, tmp)
                if not sz:
                    raise RuntimeError('download failed')
                downloaded = True
                info = verify_any(tmp, ext, 1 if ('Teachers' in args.repo or 'MLMRL-Library' in args.repo) else 6)
                log('VERIFIED', key, fname, 'ext', ext, 'pages', info['pages'], 'size', info['size'])
                if 'VOMEBOOK' in args.repo:
                    dst = vtree.resolve_dst({'batch': batch}, fname, info['size'])
                    if dst is None:
                        rec = {'ok': True, 'status': 'exists_same_size', 'dst': '(exists)', **info, 't': time.time()}
                        log('SKIP_EXISTS', key, fname)
                    elif args.dry_run:
                        rec = {'ok': True, 'status': 'dry_run', 'dst': dst, **info, 't': time.time()}
                        log('DRY_RUN_DST', key, dst)
                    else:
                        rec = {'ok': True, 'status': 'queued_upload', 'dst': dst, **info, 't': time.time()}
                        queue_upload(tmp, dst, rec, key, fname, info['size'], 'VOMEBOOK')
                elif 'GPCREducation' in args.repo:
                    cat = gp_classify(title)
                    cat = gpcr_route_dst(cat, fname)
                    dst = cat + '/' + fname
                    base, e = os.path.splitext(dst)
                    i = 0
                    while dst in remote_files:
                        if remote_files[dst] == info['size']:
                            dst = None; break
                        i += 1; dst = '%s_补%d%s' % (base, i, e)
                    if dst is None:
                        rec = {'ok': True, 'status': 'exists_same_size', **info, 't': time.time()}
                        log('SKIP_EXISTS', key, fname)
                    elif args.dry_run:
                        rec = {'ok': True, 'status': 'dry_run', 'dst': dst, **info, 't': time.time()}
                        log('DRY_RUN_DST', key, dst)
                    else:
                        remote_files[dst] = info['size']
                        rec = {'ok': True, 'status': 'queued_upload', 'dst': dst, **info, 't': time.time()}
                        queue_upload(tmp, dst, rec, key, fname, info['size'], 'GPCR')
                elif ('MLMRL-Hub' in args.repo or 'MLMRL-Library' in args.repo):
                    dst = dst0
                    if dst in remote_files:
                        if remote_files[dst] == info['size']:
                            rec = {'ok': True, 'status': 'exists_same_size', **info, 't': time.time()}
                            log('SKIP_EXISTS', key, dst)
                        else:
                            base, e = os.path.splitext(dst)
                            i = 0
                            while dst in remote_files:
                                i += 1; dst = '%s_补%d%s' % (base, i, e)
                            if args.dry_run:
                                rec = {'ok': True, 'status': 'dry_run', 'dst': dst, **info, 't': time.time()}
                                log('DRY_RUN_DST', key, dst)
                            else:
                                remote_files[dst] = info['size']
                                rec = {'ok': True, 'status': 'queued_upload', 'dst': dst, **info, 't': time.time()}
                                queue_upload(tmp, dst, rec, key, fname, info['size'], 'MLMRL')
                    elif args.dry_run:
                        rec = {'ok': True, 'status': 'dry_run', 'dst': dst, **info, 't': time.time()}
                        log('DRY_RUN_DST', key, dst)
                    else:
                        remote_files[dst] = info['size']
                        rec = {'ok': True, 'status': 'queued_upload', 'dst': dst, **info, 't': time.time()}
                        queue_upload(tmp, dst, rec, key, fname, info['size'], 'MLMRL')
                else:
                    dst = dst0
                    if dst in remote_files:
                        rec = {'ok': True, 'status': 'exists_same_size', **info, 't': time.time()}
                        log('SKIP_EXISTS', key, dst)
                    elif args.dry_run:
                        rec = {'ok': True, 'status': 'dry_run', 'dst': dst, **info, 't': time.time()}
                        log('DRY_RUN_DST', key, dst)
                    else:
                        remote_files[dst] = info['size']
                        rec = {'ok': True, 'status': 'queued_upload', 'dst': dst, **info, 't': time.time()}
                        queue_upload(tmp, dst, rec, key, fname, info['size'], 'Teachers')
            except QuotaExceeded:
                tt = total or 10
                state['quota'][af] = [tt, tt]
                save_state()
                log('QUOTA_LIMIT_ACCOUNT', acct_label(af), tt, '/', tt)
                continue
            except Exception as e:
                rec = {'ok': False, 'status': 'error', 'error': '%s: %s' % (type(e).__name__, str(e)[:300]), 't': time.time()}
                log('ERROR', key, rec['error'])
            u, t = state['quota'].get(af, [0, 10])
            if u is None:
                u = 0
            if downloaded:
                state['quota'][af] = [min(t or 10, (u or 0) + 1), t or 10]
            else:
                log('QUOTA_NOT_COUNTED', acct_label(af),
                    rec.get('status'), (rec.get('error') or '')[:80])
            if not args.dry_run and not rec.get('_pending'):
                done[key] = rec
            processed += 1
            save_state()
        flush_uploads()
    log('REMOTE_ZLIB DONE processed', processed, 'scanned', scanned)


if __name__ == '__main__':
    main()
