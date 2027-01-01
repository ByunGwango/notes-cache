#!/usr/bin/env python3
"""Fast, robust remote GPCR authenticity audit.

Downloads each remote PDF directly from hf-mirror (no proxy) to a temp file,
opens with PyMuPDF, checks filename + first/last pages with text layer or RapidOCR,
and appends resumable records to gp_auth_remote.jsonl.

Run with venv python.
"""
import argparse
import collections
import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import urllib.error
import warnings

sys.path.insert(0, '/home/Gold/pylibs')
warnings.filterwarnings('ignore')

WORK = '/storage/emulated/0/Download/资料/VOMEBOOK补全/_work'
sys.path.insert(0, WORK)
import gp_auth_audit as ga

REMOTE_STATE = ga.REMOTE_STATE
REMOTE_META = ga.REMOTE_META
JOURNAL = ga.JOURNAL
REPO = ga.REPO
EP = ga.EP
TMP_DIR = os.path.join(WORK, '_remote_tmp')
SHEET_DIR = os.path.join(WORK, 'gp_audit_sheets', 'remote')
AUDIT_V = 'fast2'

for k in list(os.environ):
    if 'PROXY' in k.upper():
        os.environ.pop(k, None)


def log(*a):
    print(time.strftime('%m-%d %H:%M:%S'), *a, flush=True)


def _urlopen_retry(req, timeout=45, attempts=8):
    last = None
    for i in range(attempts):
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 500, 502, 503, 504):
                ra = e.headers.get('Retry-After') if e.headers else None
                try:
                    wait = float(ra) if ra else 0
                except Exception:
                    wait = 0
                if not wait:
                    wait = min(60, 2 ** min(i, 5)) + (i % 3)
                log('HTTP_RETRY', e.code, 'wait', round(wait, 1), 'attempt', i + 1)
                time.sleep(wait)
                continue
            raise
        except Exception as e:
            last = e
            time.sleep(min(30, 2 + i * 2))
    raise last


def fetch_paths():
    url = f'{EP}/api/datasets/{REPO}'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with _urlopen_retry(req, timeout=45) as r:
        data = json.loads(r.read().decode('utf-8'))
    return sorted(x['rfilename'] for x in (data.get('siblings') or []) if x['rfilename'].lower().endswith('.pdf'))


def download_pdf(dst, out_path):
    url = f'{EP}/datasets/{REPO}/resolve/main/' + urllib.parse.quote(dst, safe='/')
    env = os.environ.copy()
    for k in list(env):
        if 'PROXY' in k.upper():
            env.pop(k, None)
    cmd = [
        'curl', '-4', '--noproxy', '*', '-L', '--fail', '--silent', '--show-error',
        '--connect-timeout', '20', '--max-time', '360', '--retry', '2', '--retry-delay', '2',
        '-o', out_path, '-w', '%{http_code} %{size_download} %{speed_download}', url,
    ]
    p = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=420)
    if p.returncode != 0:
        raise RuntimeError('curl rc=%s %s' % (p.returncode, p.stderr.decode('utf-8', 'ignore')[:160]))
    sz = os.path.getsize(out_path) if os.path.exists(out_path) else 0
    if sz < 1024:
        raise RuntimeError('downloaded too small %d' % sz)
    with open(out_path, 'rb') as f:
        head = f.read(5)
    if not head.startswith(b'%PDF'):
        raise RuntimeError('not a PDF header %r' % head)
    return sz


def _init_worker():
    ga._init_worker()


def _extract_page(doc, idx, do_ocr):
    import numpy as np
    page = doc[idx]
    txt = ''
    try:
        txt = page.get_text() or ''
    except Exception:
        pass
    if len(re.sub(r'\s+', '', txt)) >= 50:
        return txt, False
    if not do_ocr:
        return txt, False
    pix = page.get_pixmap(dpi=105)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    res, _ = ga._OCR(arr)
    out = ' '.join(x[1] for x in (res or []) if len(x) > 1 and x[1])
    return out, True


def _make_sheet(doc, idxs, dst, tag):
    try:
        from PIL import Image
        ims = []
        for i in idxs[:6]:
            pix = doc[i].get_pixmap(dpi=45)
            im = Image.frombytes('RGB', [pix.width, pix.height], pix.samples)
            im.thumbnail((220, 310))
            ims.append(im)
        if not ims:
            return None
        W = sum(x.width for x in ims)
        H = max(x.height for x in ims)
        sh = Image.new('RGB', (W, H), 'white')
        x = 0
        for im in ims:
            sh.paste(im, (x, 0))
            x += im.width
        os.makedirs(SHEET_DIR, exist_ok=True)
        h = hashlib.sha1((dst + tag).encode('utf-8')).hexdigest()[:12]
        fn = os.path.join(SHEET_DIR, h + '.jpg')
        sh.save(fn, quality=82)
        return fn
    except Exception:
        return None


def check_one(args):
    dst, do_ocr = args
    import fitz
    rec = {
        'dst': dst, 'file': os.path.basename(dst), 't': time.time(),
        'audit_v': AUDIT_V, 'attempt': 1, 'flags': [], 'high': [], 'medium': [],
    }
    b = os.path.basename(dst)
    os.makedirs(TMP_DIR, exist_ok=True)
    tmp = os.path.join(TMP_DIR, 'w_%d_%d.pdf' % (os.getpid(), int(time.time() * 1000) % 1000000))
    doc = None
    try:
        # filename-level checks
        years = [int(x) for x in ga.YEAR_RE.findall(b)]
        if years:
            # use the last year (usually the publication-year suffix) so title
            # historical years like 1946 in '...1946...（1976）.pdf' don't false-flag
            pub_year = years[-1]
            if pub_year < 1949 or pub_year > 1976 or any(y > 1976 for y in years):
                rec['high'].append('year_out_of_range')
                rec['flags'].append('year_out_of_range')
        if ga.FOREIGN_SCRIPT_RE.search(b):
            rec['high'].append('foreign_script_filename')
            rec['flags'].append('foreign_script_filename')
        if ga.NAME_SUSPECT_RE.search(b):
            rec['medium'].append('suspect_name')
            rec['flags'].append('suspect_name')
        if ga.FOREIGN_TEXTBOOK_NAME_RE.search(b):
            rec['medium'].append('foreign_textbook_title')
            rec['flags'].append('foreign_textbook_title')

        rec['size'] = download_pdf(dst, tmp)
        doc = fitz.open(tmp)
        rec['pages'] = doc.page_count
        meta = {str(k): str(v)[:300] for k, v in (doc.metadata or {}).items() if v}
        rec['meta'] = meta
        if any(ga.MODERN_CREATOR_RE.search(v) for v in meta.values()):
            rec['medium'].append('modern_typeset_creator')
            rec['flags'].append('modern_typeset_creator')

        # generated tail pages
        generated = []
        for i in range(max(0, doc.page_count - 8), doc.page_count):
            try:
                t = doc[i].get_text() or ''
            except Exception:
                t = ''
            if ('Document generated by Anna' in t or 'annas-blog.org' in t or
                    ('Generated by Anna' in t and 'Archive' in t)):
                generated.append(i)
        rec['generated_pages'] = len(generated)
        if generated:
            rec['flags'].append('modern_generated_tail_page')
        content_idx = [i for i in range(doc.page_count) if i not in set(generated)]
        if not content_idx:
            content_idx = [doc.page_count - 1]
        if doc.page_count < 20:
            rec['medium'].append('short_pages')
            rec['flags'].append('short_pages')

        # first 3 + last 3 content pages (unique, max 6)
        chosen = []
        for i in content_idx[:3] + content_idx[-3:]:
            if i not in chosen:
                chosen.append(i)
        ocr_pages = []
        front_text = ''
        tail_text = ''
        any_text_layer = False
        for i in chosen:
            try:
                t, used_ocr = _extract_page(doc, i, do_ocr)
            except Exception as e:
                t, used_ocr = '', False
            t = ga.norm(t)
            if t:
                ocr_pages.append([i, t[:1800]])
            if i in content_idx[:3]:
                front_text += '\n' + t
            else:
                tail_text += '\n' + t
            if not used_ocr and len(t) > 50:
                any_text_layer = True
        joined = '\n'.join(t for _, t in ocr_pages)
        rec['ocr_pages'] = ocr_pages
        rec['ocr_text_snippet'] = ga.norm(joined)[:900]
        rec['ocr_chars'] = len(joined.strip())
        rec['born_digital'] = bool(any_text_layer and len(generated) == 0 and not any(
            f'image_text' for f in []))
        # Heuristic: if all pages had text layer and no images on front/tail
        try:
            img_count = sum(len(doc[i].get_images(full=True)) for i in chosen)
        except Exception:
            img_count = 1
        rec['born_digital'] = bool(any_text_layer and img_count == 0)
        if rec['born_digital']:
            rec['medium'].append('born_digital_no_scan')
            rec['flags'].append('born_digital_no_scan')

        flags_o, high_o, med_o, info_o = ga._analyze_text(joined)
        rec['flags'] = sorted(set(rec['flags'] + flags_o))
        rec['high'] = sorted(set(rec['high'] + high_o))
        rec['medium'] = sorted(set(rec['medium'] + med_o))
        rec['ocr_info'] = info_o
        if ga.FOREIGN_SCRIPT_RE.search(front_text) or ga.FOREIGN_SCRIPT_RE.search(joined):
            rec['flags'].append('foreign_script_content')
            if not re.search(r'日语|俄语|英语|法语|德语|西班牙语|外语|广播讲座|外国语|外语教材', b):
                rec['medium'].append('foreign_script_content')
        rec['verified_old'] = bool(info_o.get('verified_old'))

        if rec['high']:
            rec['risk'] = 'high'
        elif rec['medium']:
            rec['risk'] = 'medium'
        elif rec['verified_old']:
            rec['risk'] = 'ok'
        else:
            rec['risk'] = 'unverified'
        if rec['risk'] in ('high', 'medium'):
            rec['sheet'] = _make_sheet(doc, chosen, dst, AUDIT_V)
    except Exception as e:
        rec['err'] = f'{type(e).__name__}: {str(e)[:180]}'
        rec['risk'] = 'error'
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
    rec['flags'] = sorted(set(rec.get('flags', [])))
    rec['high'] = sorted(set(rec.get('high', [])))
    rec['medium'] = sorted(set(rec.get('medium', [])))
    return rec


def run(args):
    old = ga.load_jsonl(REMOTE_STATE)
    rejected = set()
    rejp = os.path.join(WORK, 'gp_auth_rejected_remote.json')
    if os.path.exists(rejp):
        rejected = set(json.load(open(rejp)).get('paths', []))
    paths = fetch_paths()
    added = {v.get('dst') for v in json.load(open(JOURNAL)).values()
             if v.get('repo') == REPO and v.get('dst')}
    paths = [p for p in paths if p not in rejected]
    if args.scope == 'added':
        paths = [p for p in paths if p in added]

    def done_ok(p):
        r = old.get(p)
        if not r or r.get('audit_v') != AUDIT_V:
            return False
        if r.get('risk') != 'error':
            return True
        # retry errors up to 2 attempts
        return int(r.get('attempt') or 1) >= 2

    todo = [p for p in paths if not done_ok(p)]
    # added first, then suspicious names, then rest
    def prio(p):
        b = os.path.basename(p)
        sus = bool(ga.NAME_SUSPECT_RE.search(b) or ga.FOREIGN_TEXTBOOK_NAME_RE.search(b))
        return (0 if p in added else 1, 0 if sus else 1, p)
    todo.sort(key=prio)
    total_all = len(paths)
    log(f'remote-fast paths={total_all} todo={len(todo)} done={total_all-len(todo)} scope={args.scope} workers={args.workers}')
    if args.limit:
        todo = todo[:args.limit]
    if not todo:
        ga.make_report()
        return
    t0 = time.time()
    done = 0
    counts = collections.Counter()
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers, initializer=_init_worker) as ex:
        futs = {}
        it = iter(todo)
        # submit a bounded window to keep memory/network controlled
        for _ in range(min(len(todo), args.workers * 2)):
            p = next(it, None)
            if p is None:
                break
            futs[ex.submit(check_one, (p, not args.no_ocr))] = p
        while futs:
            for fut in concurrent.futures.as_completed(list(futs)):
                p = futs.pop(fut)
                try:
                    rec = fut.result()
                except Exception as e:
                    rec = {'dst': p, 'file': os.path.basename(p), 't': time.time(),
                           'audit_v': AUDIT_V, 'attempt': 1,
                           'err': f'{type(e).__name__}: {str(e)[:180]}', 'risk': 'error'}
                if rec.get('risk') == 'error':
                    prev = old.get(p) or {}
                    rec['attempt'] = int(prev.get('attempt') or 0) + 1
                ga.append_jsonl(REMOTE_STATE, rec)
                old[p] = rec
                counts[rec.get('risk')] += 1
                done += 1
                if rec.get('risk') in ('high', 'medium'):
                    log('HIT', rec.get('dst'), rec.get('risk'), rec.get('high'), rec.get('medium'),
                        '|', (rec.get('ocr_text_snippet') or '')[:160])
                if done % 5 == 0 or done == len(todo):
                    el = max(1e-9, time.time() - t0)
                    log(f'remote-fast {done}/{len(todo)} elapsed={el:.0f}s rate={done/el:.2f}/s total_done={total_all-len(todo)} '
                        f'risk={rec.get("risk")} last={rec.get("dst","")[:70]}')
                    if done % 20 == 0:
                        ga.make_report()
                np = next(it, None)
                if np is not None:
                    futs[ex.submit(check_one, (np, not args.no_ocr))] = np
                break
    ga.make_report()
    log('remote-fast DONE', dict(counts))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--workers', type=int, default=3)
    ap.add_argument('--scope', choices=['all', 'added'], default='all')
    ap.add_argument('--no-ocr', action='store_true')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--report-only', action='store_true')
    args = ap.parse_args()
    if args.report_only:
        ga.make_report()
        return
    run(args)


if __name__ == '__main__':
    main()
