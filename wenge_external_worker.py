#!/usr/bin/env python3
"""GitHub Actions worker: crawl external URLs from queue, clean/convert to Markdown
or keep original attachments, and upload directly to HF dataset (no raw HTML mirror).
"""
import argparse, gzip, hashlib, json, os, re, sys, time, tempfile, threading, shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlsplit, unquote
import requests
from huggingface_hub import HfApi, CommitOperationAdd

for k in list(os.environ):
    if 'PROXY' in k.upper():
        os.environ.pop(k, None)

try:
    import trafilatura
except Exception:
    trafilatura = None
from bs4 import BeautifulSoup

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36'
KEYWORDS = [
    '文革','文化大革命','红卫兵','大字报','造反','毛泽东','毛主席','林彪','江青','张春桥','姚文元','王洪文',
    '四人帮','走资派','夺权','革委会','革命委员会','军宣队','工宣队','知青','上山下乡','批林批孔',
    '反击右倾翻案风','六六通令','十六条','五一六','牛棚','五七干校','斗批改','破四旧','大串联','串联',
    '刘少奇','邓小平','彭德怀','贺龙','陈毅','周恩来','文革史','文革研究','文化大革命研究','中央文革',
    '红卫兵运动','派性','武斗','三结合','革命造反派','工总司','造反派','支左','军管','革干','牛鬼蛇神'
]
JUNK_RE = re.compile(r'(?:spacer|blank|pixel|transparent|1x1|icon|button|logo)\.(?:gif|png|jpe?g)|/images?/face/|/images?/smilies/|/images?/medals/|/templates?/|/uc_server/data/avatar/|/data/avatar/', re.I)
HTML_SOFT404_RE = re.compile(r'(404\s*not\s*found|页面不存在|找不到页面|访问受限|just a moment|attention required|安全验证|请开启javascript|not acceptable)', re.I)
EXT_CTYPE = {
    'application/pdf': '.pdf', 'image/jpeg': '.jpg', 'image/png': '.png', 'image/gif': '.gif',
    'image/webp': '.webp', 'image/bmp': '.bmp', 'text/plain': '.txt', 'text/csv': '.csv',
    'application/zip': '.zip', 'application/x-rar-compressed': '.rar', 'application/x-7z-compressed': '.7z',
    'application/msword': '.doc', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx',
    'application/vnd.ms-excel': '.xls', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': '.xlsx',
    'application/vnd.ms-powerpoint': '.ppt', 'application/vnd.openxmlformats-officedocument.presentationml.presentation': '.pptx',
    'application/epub+zip': '.epub', 'audio/mpeg': '.mp3', 'video/mp4': '.mp4'
}
MAX_HTML_BYTES = 6 * 1024 * 1024
MAX_FILE_BYTES = 80 * 1024 * 1024
MAX_MD_BYTES = 2 * 1024 * 1024
local = threading.local()
log_lock = threading.Lock()

def log(*a):
    s = time.strftime('%H:%M:%S') + ' ' + ' '.join(str(x) for x in a)
    with log_lock:
        print(s, flush=True)

def get_session(proxy=None):
    s = getattr(local, 's', None)
    if s is None:
        s = requests.Session(); s.trust_env = False
        if proxy:
            s.proxies = {'http': proxy, 'https': proxy}
        s.headers.update({'User-Agent': UA, 'Accept': '*/*'})
        local.s = s
    return s

def safe_name(s, maxlen=100):
    s = unquote(str(s or ''))
    s = re.sub(r'[\x00-\x1f\x7f\\/:*?"<>|]+', '_', s)
    s = re.sub(r'\s+', ' ', s).strip(' ._')
    if len(s) > maxlen:
        base, ext = os.path.splitext(s)
        if len(ext) > 12: ext = ext[:12]
        s = base[:maxlen-len(ext)] + ext
    return s or 'file'

def clean_html_text(data, enc_hint=''):
    hint = (enc_hint or '').lower()
    encs = ['utf-8']
    if hint and hint not in ('utf-8', 'utf8'):
        encs.append(hint)
    encs += ['gb18030', 'gbk']
    # dedupe
    seen = set(); ordered = []
    for e in encs:
        if e and e not in seen:
            seen.add(e); ordered.append(e)
    for e in ordered:
        try:
            return data.decode(e)
        except Exception:
            continue
    return data.decode('utf-8', 'ignore')

def process_url(item, proxy=None, dry_run=False):
    url = item['url']; host = item.get('host') or urlsplit(url).netloc.lower()
    if JUNK_RE.search(url):
        return {'url': url, 'status': 'skip:junk_url'}
    s = get_session(proxy)
    try:
        r = s.get(url, timeout=(8, 25), allow_redirects=True, stream=True)
    except Exception as e:
        return {'url': url, 'status': 'fail:' + type(e).__name__ + ':' + str(e)[:120]}
    try:
        sc = r.status_code
        if sc != 200:
            return {'url': url, 'status': f'fail:http{sc}', 'bytes': 0}
        ctype = (r.headers.get('content-type', '') or '').split(';')[0].strip().lower()
        clen = r.headers.get('content-length', '')
        try: clen = int(clen) if clen else 0
        except Exception: clen = 0
        is_html = ('html' in ctype) or (not ctype and item.get('kind') == 'page') or (item.get('kind') == 'page' and not item.get('ext'))
        cap = MAX_HTML_BYTES if is_html else MAX_FILE_BYTES
        if clen and clen > cap:
            return {'url': url, 'status': 'skip:too_large', 'bytes': clen}
        enc_hint = r.encoding or ''
        data = b''
        for chunk in r.iter_content(65536):
            data += chunk
            if len(data) > cap:
                return {'url': url, 'status': 'skip:too_large', 'bytes': len(data)}
        final_url = r.url
    except Exception as e:
        return {'url': url, 'status': 'fail:read:' + type(e).__name__ + ':' + str(e)[:100]}
    finally:
        try: r.close()
        except Exception: pass
    if not data:
        return {'url': url, 'status': 'skip:empty'}
    # 判断实际是否 HTML
    head = data[:500].lstrip().lower()
    looks_html = head.startswith(b'<!doctype html') or head.startswith(b'<html') or b'<html' in head[:300]
    if ctype == 'text/html' or looks_html:
        if item.get('kind') == 'file' and item.get('ext'):
            return {'url': url, 'status': 'skip:html_instead'}
        html_s = clean_html_text(data, enc_hint)
        if trafilatura:
            try:
                md = trafilatura.extract(html_s, output_format='markdown', include_tables=True,
                                         include_links=True, include_images=False, favor_recall=True)
                meta = trafilatura.extract_metadata(html_s)
                title = (meta.title if meta and meta.title else '')
            except Exception:
                md = None; title = ''
        else:
            md = None; title = ''
        if not title:
            try:
                soup = BeautifulSoup(html_s, 'html.parser')
                if soup.title: title = soup.title.get_text(' ', strip=True)
            except Exception:
                soup = None
        if not md:
            try:
                soup = soup or BeautifulSoup(html_s, 'html.parser')
                for t in soup(['script','style','noscript','nav','header','footer','aside']): t.decompose()
                md = soup.get_text('\n', strip=True)
            except Exception:
                md = ''
        md = (md or '').strip()
        title = (title or '').strip()
        if len(md) < 200:
            return {'url': url, 'status': 'skip:short_html', 'bytes': len(md.encode('utf-8','ignore'))}
        if HTML_SOFT404_RE.search(title + '\n' + md[:2000]) and len(md) < 1200:
            return {'url': url, 'status': 'skip:soft404', 'bytes': len(md)}
        hay = title + '\n' + md
        if not any(k in hay for k in KEYWORDS):
            return {'url': url, 'status': 'skip:not_relevant', 'bytes': len(md.encode('utf-8','ignore'))}
        clean_title = safe_name(title or host, 80)
        h = hashlib.sha1(url.encode()).hexdigest()[:8]
        host_s = re.sub(r'[^a-zA-Z0-9._-]', '_', host)[:70]
        rel = f'外链/网页/{host_s}/{clean_title}_{h}.md'
        header = f'# {title or clean_title}\n\n来源：{final_url}\n\n'
        body = (header + md).encode('utf-8', 'ignore')
        if len(body) > MAX_MD_BYTES:
            body = body[:MAX_MD_BYTES].rstrip() + '\n\n[内容超长，已截断]\n'.encode('utf-8')
        return {'url': url, 'status': 'ready', 'path': rel, 'bytes': len(body), 'data': body, 'kind': 'md'}
    # 非 HTML：原格式附件
    if ctype in ('text/css','text/javascript','application/javascript','application/json','application/xml','text/xml'):
        return {'url': url, 'status': 'skip:code'}
    if len(data) < 120:
        return {'url': url, 'status': 'skip:tiny', 'bytes': len(data)}
    base = os.path.basename(unquote(urlsplit(final_url).path or urlsplit(url).path)) or 'file'
    name = safe_name(base, 110)
    ext = os.path.splitext(name)[1].lower()
    if not ext:
        ext = EXT_CTYPE.get(ctype, '')
        name = name + ext
    if item.get('ext') and not os.path.splitext(name)[1]:
        name += item['ext']
    h = hashlib.sha1(url.encode()).hexdigest()[:8]
    host_s = re.sub(r'[^a-zA-Z0-9._-]', '_', host)[:70]
    rel = f'外链/附件/{host_s}/{h}_{name}'
    return {'url': url, 'status': 'ready', 'path': rel, 'bytes': len(data), 'data': data, 'kind': 'file'}

def load_queue(path, shards, shard_index, limit=0):
    op = gzip.open if path.endswith('.gz') else open
    rows = []
    with op(path, 'rt', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line: continue
            try: item = json.loads(line)
            except Exception: continue
            url = item.get('url','')
            if shards > 1:
                idx = int(hashlib.md5(url.encode()).hexdigest()[:8], 16) % shards
                if idx != shard_index: continue
            rows.append(item)
    if limit:
        rows = rows[:limit]
    return rows

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--queue', required=True)
    ap.add_argument('--repo', required=True)
    ap.add_argument('--state', required=True)
    ap.add_argument('--shards', type=int, default=16)
    ap.add_argument('--shard-index', type=int, default=0)
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--workers', type=int, default=6)
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--proxy', default='')
    args = ap.parse_args()
    HF_TOKEN = os.environ.get('HF_TOKEN')
    if not HF_TOKEN and not args.dry_run:
        raise SystemExit('HF_TOKEN missing')
    api = None if args.dry_run else HfApi(token=HF_TOKEN)
    state = {'done': {}}
    if os.path.exists(args.state):
        try: state = json.load(open(args.state, encoding='utf-8'))
        except Exception: state = {'done': {}}
    done = state.setdefault('done', {})
    rows = [r for r in load_queue(args.queue, args.shards, args.shard_index, args.limit) if r['url'] not in done]
    log('SHARD', args.shard_index, '/', args.shards, 'pending', len(rows), 'done', len(done))
    tmpdir = tempfile.mkdtemp(prefix='wenge_ext_')
    upload_ops = []
    upload_bytes = 0
    flush_count = 0
    def save_state():
        os.makedirs(os.path.dirname(args.state), exist_ok=True)
        tmp = args.state + '.tmp'
        json.dump(state, open(tmp, 'w', encoding='utf-8'), ensure_ascii=False)
        os.replace(tmp, args.state)
    def flush_upload(force=False):
        nonlocal upload_ops, upload_bytes, flush_count
        if args.dry_run or not upload_ops:
            for op in upload_ops:
                try: os.unlink(op[1])
                except Exception: pass
            upload_ops = []; upload_bytes = 0
            return
        if not force and len(upload_ops) < 30 and upload_bytes < 700 * 1024 * 1024:
            return
        ops = [CommitOperationAdd(path_in_repo=rel, path_or_fileobj=lp) for rel, lp in upload_ops]
        last = ''
        for attempt in range(4):
            try:
                commit = api.create_commit(repo_id=args.repo, repo_type='dataset', operations=ops,
                                           commit_message=f'wenge external shard {args.shard_index} batch {flush_count+1}')
                flush_count += 1
                log('COMMIT_OK', flush_count, 'files', len(ops), 'bytes', upload_bytes, 'commit', str(getattr(commit,'commit_id',''))[:12])
                for rel, lp in upload_ops:
                    try: os.unlink(lp)
                    except Exception: pass
                upload_ops = []; upload_bytes = 0
                return
            except Exception as e:
                last = type(e).__name__ + ':' + str(e)[:250]
                log('COMMIT_RETRY', attempt, last)
                time.sleep(5 + attempt * 5)
        raise RuntimeError('commit failed: ' + last)
    n_done = n_ok = n_skip = n_fail = 0
    t0 = time.time()
    try:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(process_url, r, args.proxy or None, args.dry_run): r for r in rows}
            for fut in as_completed(futs):
                item = futs[fut]
                url = item['url']
                try:
                    res = fut.result()
                except Exception as e:
                    res = {'url': url, 'status': 'fail:worker:' + type(e).__name__ + ':' + str(e)[:120]}
                st = res.get('status', '')
                n_done += 1
                if st == 'ready' and res.get('data') is not None:
                    lp = os.path.join(tmpdir, hashlib.sha1(url.encode()).hexdigest())
                    open(lp, 'wb').write(res['data'])
                    upload_ops.append((res['path'], lp)); upload_bytes += res['bytes']
                    done[url] = {'status': 'uploaded' if not args.dry_run else 'dry_ready', 'path': res['path'], 'bytes': res['bytes'], 't': time.time()}
                    n_ok += 1
                    if n_ok <= 3 or n_ok % 20 == 0:
                        log('READY', res.get('kind'), res['path'], res['bytes'])
                    flush_upload(False)
                else:
                    if st.startswith('skip'):
                        n_skip += 1
                    else:
                        n_fail += 1
                    done[url] = {'status': st, 't': time.time()}
                    if st.startswith('fail') and (n_fail <= 10 or n_fail % 50 == 0):
                        log('FAIL', url[:120], st)
                if n_done % 25 == 0:
                    el = max(time.time()-t0, 0.1)
                    log('PROGRESS', n_done, '/', len(rows), 'ok', n_ok, 'skip', n_skip, 'fail', n_fail, 'rate', round(n_done/el,2))
                    save_state()
        flush_upload(True)
        save_state()
    finally:
        try: flush_upload(True)
        except Exception: pass
        try: shutil.rmtree(tmpdir, ignore_errors=True)
        except Exception: pass
    log('DONE shard', args.shard_index, 'processed', n_done, 'ok', n_ok, 'skip', n_skip, 'fail', n_fail)

if __name__ == '__main__':
    main()
