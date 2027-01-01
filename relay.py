#!/usr/bin/env python3
"""VOMEBOOK IA/Anna relay: download on GitHub runner, verify, upload to HF.

No downloaded files are committed or uploaded as workflow artifacts.
"""
import argparse
import bisect
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.parse
from collections import Counter

import requests
from huggingface_hub import CommitOperationAdd, HfApi
from pypdf import PdfReader, PdfWriter
from pypinyin import lazy_pinyin

HF_REPO = os.environ.get('HF_REPO', 'VoiceOfML/VOMEBOOK')
HF_ENDPOINT = os.environ.get('HF_ENDPOINT', 'https://huggingface.co').rstrip('/')
DRY_RUN = os.environ.get('DRY_RUN', 'false').strip().lower() in ('1', 'true', 'yes', 'on')
MAX_ITEMS = int(os.environ.get('MAX_ITEMS', '20') or 20)
MAX_FILE_MB = float(os.environ.get('MAX_FILE_MB', '600'))
MIN_PAGES = int(os.environ.get('MIN_PAGES', '6'))
UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36 vomebook-relay/1.0'


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def sanitize_filename(name):
    name = str(name or '').strip()
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', name)
    name = re.sub(r'\s+', ' ', name).strip(' .')
    if not name.lower().endswith('.pdf'):
        name += '.pdf'
    return name


def download_url(url, out_path, headers=None, timeout=(20, 60)):
    hdrs = {'User-Agent': UA, 'Accept': '*/*'}
    if headers:
        hdrs.update(headers)
    last = None
    for attempt in range(3):
        try:
            with requests.get(url, headers=hdrs, stream=True, timeout=timeout, allow_redirects=True) as r:
                if r.status_code != 200:
                    raise RuntimeError('HTTP %s for %s' % (r.status_code, url))
                total = 0
                limit = int(MAX_FILE_MB * 1024 * 1024)
                with open(out_path, 'wb') as f:
                    for chunk in r.iter_content(1024 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > limit:
                            raise RuntimeError('file exceeds MAX_FILE_MB=%s' % MAX_FILE_MB)
                        f.write(chunk)
                if total < 1024:
                    raise RuntimeError('downloaded too small: %d' % total)
                return total
        except Exception as e:
            last = e
            time.sleep(3 * (attempt + 1))
    raise RuntimeError('download failed: %s' % (str(last)[:300]))


def resolve_ia(item):
    if item.get('url'):
        return item['url']
    ident = item.get('identifier')
    if not ident:
        raise ValueError('IA item needs identifier or url')
    fname = item.get('file')
    if not fname:
        meta_url = 'https://archive.org/metadata/' + urllib.parse.quote(ident, safe='')
        r = requests.get(meta_url, headers={'User-Agent': UA}, timeout=(20, 60))
        r.raise_for_status()
        meta = r.json()
        cands = []
        for f in meta.get('files', []):
            n = f.get('name') or ''
            if n.lower().endswith('.pdf'):
                try:
                    sz = int(f.get('size') or 0)
                except Exception:
                    sz = 0
                cands.append((sz, n))
        if not cands:
            raise RuntimeError('no PDF file in IA item %s' % ident)
        cands.sort(reverse=True)
        fname = cands[0][1]
    item['_resolved_file'] = fname
    return 'https://archive.org/download/%s/%s' % (urllib.parse.quote(ident, safe=''), urllib.parse.quote(fname, safe=''))


def resolve_aa(item):
    if item.get('url'):
        return item['url']
    md5 = item.get('md5')
    if not md5:
        raise ValueError('Anna item needs url or md5')
    page = 'https://annas-archive.org/md5/' + urllib.parse.quote(md5, safe='')
    r = requests.get(page, headers={'User-Agent': UA}, timeout=(20, 60))
    r.raise_for_status()
    html = r.text
    hrefs = re.findall(r'href=["\']([^"\']+)["\']', html)
    candidates = []
    for h in hrefs:
        if any(k in h for k in ('slow_download', '/fast_download', '.pdf')):
            if h.startswith('/'):
                h = 'https://annas-archive.org' + h
            if h.startswith('http'):
                candidates.append(h)
    if not candidates:
        raise RuntimeError('no download link found on Anna md5 page %s' % md5)
    return candidates[0]


def clean_and_verify_pdf(path, allow_short=False):
    with open(path, 'rb') as f:
        head = f.read(5)
    if not head.startswith(b'%PDF'):
        raise RuntimeError('not a PDF (header=%r)' % head)
    try:
        reader = PdfReader(path)
        n = len(reader.pages)
    except Exception as e:
        raise RuntimeError('pypdf open failed: %s' % e)
    if not allow_short and n < MIN_PAGES:
        raise RuntimeError('too few pages: %d < %d' % (n, MIN_PAGES))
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
        writer = PdfWriter()
        for i in range(n):
            if i not in gset:
                writer.add_page(reader.pages[i])
        tmp = path + '.clean.pdf'
        with open(tmp, 'wb') as f:
            writer.write(f)
        try:
            chk = PdfReader(tmp)
            if len(chk.pages) != n - len(gen):
                raise RuntimeError('tail cleanup page mismatch')
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        os.replace(tmp, path)
        reader = PdfReader(path)
        n = len(reader.pages)
        log('TAIL_CLEAN removed', len(gen), 'remaining', n)
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return {'pages': n, 'size': os.path.getsize(path), 'sha256': h.hexdigest()}


def _pkey(name):
    name = os.path.splitext(name)[0]
    c0 = name[0] if name else ''
    if not ('\u4e00' <= c0 <= '\u9fff'):
        return (0, '')
    sx = re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]', '', name)
    py = ' '.join(lazy_pinyin(sx, style=0, errors='default'))
    return (1, py)


class VomeTree:
    def __init__(self, api):
        self.api = api
        self.files = {}
        self.parts = {}
        self.loaded = set()
        root_entries = list(api.list_repo_tree(repo_id=HF_REPO, repo_type='dataset', recursive=False))
        self.roots = sorted(getattr(x, 'path', '') for x in root_entries if getattr(x, 'path', None))
        self.vmap = {}
        for r in self.roots:
            if '赞助' in r or '额外' in r:
                continue
            m = re.search(r'第(.+?)批成果集成', r)
            if not m:
                continue
            key = '第' + m.group(1) + '批'
            if key == '第二批' and '2018.7' not in r:
                continue
            self.vmap.setdefault(key, r)
        log('HF roots', len(self.roots), 'batch roots', len(self.vmap))

    def _load_root(self, root):
        if root in self.loaded:
            return
        t0 = time.time()
        entries = list(self.api.list_repo_tree(
            repo_id=HF_REPO, repo_type='dataset', path_in_repo=root, recursive=True))
        fs = {}
        for x in entries:
            p = getattr(x, 'path', None)
            sz = getattr(x, 'size', None)
            if not p or sz is None:
                continue
            fs[p] = int(sz)
        self.files.update(fs)
        g = {}
        for p in fs:
            if not p.lower().endswith('.pdf'):
                continue
            rootp = p.split('/')[0]
            if '赞助' in rootp or '额外' in rootp:
                continue
            parent = '/'.join(p.split('/')[:-1])
            bn = parent.split('/')[-1]
            m = re.search(r'part\s*(\d+)', bn)
            if not m:
                continue
            num = int(m.group(1))
            g.setdefault(num, {}).setdefault(parent, []).append(p.rsplit('/', 1)[1])
        if g:
            parts = {}
            for num, parents in g.items():
                parent = max(parents, key=lambda q: len(parents[q]))
                parts[num] = (parent, parents[parent])
            if '第三批' in root:
                parts = {k: v for k, v in parts.items() if k <= 4}
            elif '第五批' in root:
                parts = {k: v for k, v in parts.items() if k == 1}
            ks = sorted(parts)
            items = []
            for num in ks:
                parent, names = parts[num]
                for nm in names:
                    items.append((_pkey(nm), num))
            items.sort(key=lambda t: t[0])
            self.parts[root] = {
                'parts': parts, 'nums': ks,
                'keys': [t[0] for t in items],
                'nums_sorted': [t[1] for t in items],
            }
        self.loaded.add(root)
        log('LOAD_ROOT', root, 'files', len(fs), 'parts', sorted(self.parts.get(root, {}).get('nums', [])),
            'elapsed', round(time.time() - t0, 1))

    def pick_part(self, root, basename):
        info = self.parts.get(root)
        if not info:
            raise RuntimeError('no part folders found under root %r' % root)
        k = _pkey(basename)
        if k[0] == 0:
            return info['parts'][info['nums'][0]][0]
        keys = info['keys']
        nums = info['nums_sorted']
        pos = bisect.bisect_left(keys, k)
        lo = max(0, pos - 5)
        hi = min(len(nums), pos + 5)
        c = Counter(nums[lo:hi])
        if not c:
            num = info['nums'][-1]
        else:
            best = c.most_common()
            mx = best[0][1]
            tied = [n for n, v in best if v == mx]
            near = nums[pos] if pos < len(nums) else nums[-1]
            num = near if near in tied else tied[0]
        return info['parts'][num][0]

    def safe_dst(self, dst, size):
        base, ext = os.path.splitext(dst)
        i = 0
        cur = dst
        while cur in self.files:
            if self.files[cur] == size:
                return None
            i += 1
            cur = '%s_补%d%s' % (base, i, ext)
        return cur

    def resolve_dst(self, item, filename, size):
        if item.get('dst'):
            dst = item['dst'].lstrip('/')
            self._load_root(dst.split('/')[0])
        else:
            batch = item.get('batch')
            if not batch:
                raise ValueError('item needs dst or batch')
            root = self.vmap.get(batch)
            if not root:
                if batch in self.parts:
                    root = batch
                else:
                    raise RuntimeError('unknown batch %r; available=%s' % (batch, sorted(self.vmap.keys())))
            self._load_root(root)
            parent = self.pick_part(root, filename)
            dst = parent + '/' + filename
        return self.safe_dst(dst, size)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--manifest', required=True)
    args = ap.parse_args()
    manifest = json.load(open(args.manifest))
    items = manifest.get('items') if isinstance(manifest, dict) else manifest
    if not isinstance(items, list):
        raise SystemExit('manifest must be a list or {"items": [...]}')
    if MAX_ITEMS > 0:
        items = items[:MAX_ITEMS]
    log('relay start dry_run=%s items=%d repo=%s endpoint=%s' % (DRY_RUN, len(items), HF_REPO, HF_ENDPOINT))
    token = os.environ.get('HF_TOKEN')
    if not token and not DRY_RUN:
        raise SystemExit('HF_TOKEN secret is missing')
    api = HfApi(token=token or '', endpoint=HF_ENDPOINT)
    vtree = VomeTree(api)
    tmp_root = tempfile.mkdtemp(prefix='vome-relay-')
    results = []
    failed = 0
    try:
        for idx, item in enumerate(items, 1):
            t0 = time.time()
            rec = {'index': idx, 'title': item.get('title'), 'source': item.get('source')}
            try:
                source = (item.get('source') or '').lower()
                headers = item.get('headers') or {}
                if source == 'ia':
                    url = resolve_ia(item)
                elif source == 'aa':
                    url = resolve_aa(item)
                elif source == 'url':
                    url = item['url']
                else:
                    raise ValueError('unsupported source %r' % source)
                fname = sanitize_filename(item.get('filename') or item.get('title') or 'book.pdf')
                out = os.path.join(tmp_root, '%03d_%s' % (idx, fname))
                log('DOWNLOAD', idx, source, url)
                dl_size = download_url(url, out, headers=headers)
                info = clean_and_verify_pdf(out, allow_short=bool(item.get('allow_short')))
                rec.update({'url': url, 'download_size': dl_size, **info})
                log('VERIFIED', idx, fname, 'pages', info['pages'], 'size', info['size'])
                dst = vtree.resolve_dst(item, fname, info['size'])
                if dst is None:
                    rec.update({'status': 'exists_same_size'})
                    log('SKIP_EXISTS', idx, fname)
                elif DRY_RUN:
                    rec.update({'status': 'dry_run_ok', 'dst': dst})
                    log('DRY_RUN_DST', idx, dst)
                else:
                    res = api.upload_file(
                        path_or_fileobj=out,
                        path_in_repo=dst,
                        repo_id=HF_REPO,
                        repo_type='dataset',
                        commit_message='relay: add %s' % fname,
                    )
                    vtree.files[dst] = info['size']
                    rec.update({'status': 'uploaded', 'dst': dst, 'commit': getattr(res, 'oid', str(res))})
                    log('UPLOADED', idx, dst)
            except Exception as e:
                rec.update({'status': 'error', 'error': '%s: %s' % (type(e).__name__, str(e)[:400])})
                failed += 1
                log('ERROR', idx, rec['error'])
            rec['elapsed'] = round(time.time() - t0, 1)
            results.append(rec)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
    summary = {'total': len(items), 'failed': failed, 'dry_run': DRY_RUN, 'results': results}
    print('RELAY_SUMMARY ' + json.dumps(summary, ensure_ascii=False), flush=True)
    if failed:
        raise SystemExit(2)


if __name__ == '__main__':
    main()
