#!/usr/bin/env python3
"""GPCR authenticity / cleanliness audit.

Modes:
  local        Audit local pending PDFs under GPCREducation补全 (heuristic + RapidOCR tail pages)
  remote-meta  Audit all remote HF GPCR paths (name/provenance checks only)
  remote       Audit remote GPCR PDFs via HF mirror HTTP Range (resumable, slower)
  report       Build markdown summary from audit JSONL files

Run with the workspace venv python:
  /home/Gold/work/venv/bin/python -u gp_auth_audit.py local --workers 3
"""
import argparse
import collections
import concurrent.futures
import io
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import warnings

sys.path.insert(0, '/home/Gold/pylibs')
warnings.filterwarnings('ignore')

WORK = '/storage/emulated/0/Download/资料/VOMEBOOK补全/_work'
BASE_LOCAL = '/storage/emulated/0/Download/资料/GPCREducation补全'
JOURNAL = os.path.join(WORK, 'hf_upload_journal.json')
LOCAL_STATE = os.path.join(WORK, 'gp_auth_local.jsonl')
REMOTE_STATE = os.path.join(WORK, 'gp_auth_remote.jsonl')
REMOTE_META = os.path.join(WORK, 'gp_auth_remote_meta.json')
REPORT = os.path.join(WORK, 'GPCR_真伪与清理审计_报告.md')
SHEET_DIR = os.path.join(WORK, 'gp_audit_sheets')
REPO = 'VoiceOfML/GPCREducation'
EP = 'https://hf-mirror.com'

YEAR_RE = re.compile(r'(?<!\d)(19[4-7]\d)(?!\d)')
FOREIGN_SCRIPT_RE = re.compile(r'[\u3040-\u30ff]|[\u0400-\u04ff]')
# filename hints (only flags; all human-reviewable)
NAME_SUSPECT_RE = re.compile(
    r'ISBN|978-7|重印|影印|整理本|校注|导读|教材全解|同步练习|新课标|学案|'
    r'教辅|二维码|扫码|孔夫子|淘宝|拼多多|京东|当当|'
    r'现代出版社|社会科学文献出版社|国家图书馆出版社|中国书店出版社|'
    r'PDF|OCR|重排'
)
MODERN_TERM_RE = re.compile(
    r'新课标|教材全解|同步练习|'
    r'二维码|扫码|微信公众号|公众号|孔夫子|淘宝|拼多多|'
    r'z-lib|zlib|Anna.s Archive|annas-archive|annas-blog|超星|读秀|'
    r'PDF 重排|OCR 重排|现代排版'
)
ISBN_RE = re.compile(
    r'ISBN(?:-1[03])?[\s:：=]*[0-9Xx][0-9Xx\- ]{8,17}'
    r'|(?<!\d)97[89][-—－\s]*[0-9][-—－\s0-9]{9,16}(?!\d)'
    r'|(?<!\d)7-\d{2,5}-\d{3,5}-\d(?!\d)',
    re.I
)
OLD_MARK_RE = re.compile(r'统一书号|统一书碼|统一书碼|书号[:：]?|定价|初版|第[一1]版|第[一1]次印刷|印次|印数|出版|印刷|发行|书局|书店|出版社|印行')
OLD_PRICE_RE = re.compile(r'定价[^\d0-9O〇零一二三四五六七八九十]{0,4}[0-9O〇零一二三四五六七八九十]{0,4}[.,．，][0-9]{2}\s*元')
FOREIGN_GEO_RE = re.compile(
    r'星加坡|新加坡|马来西亚|吉隆坡|槟城|香港|台北|台湾|'
    r'日本|东京|大阪|苏联|莫斯科|列宁格勒|美国|纽约|芝加哥|'
    r'伦敦|英国|巴黎|法国|柏林|德国|莱比锡|朝鲜|韩国|越南|'
    r'印度尼西亚|菲律宾|泰国|缅甸|加拿大|澳大利亚'
)
# Narrower strong foreign-published imprint pattern (avoid reference-list false positives)
FOREIGN_PUB_STRONG_RE = re.compile(
    r'(?:星加坡|新加坡|马来西亚|吉隆坡|槟城|台北|台湾|香港|东京|大阪|'
    r'莫斯科|列宁格勒|纽约|伦敦|巴黎|柏林|莱比锡)[^。\n]{0,26}'
    r'(?:书局|书店|出版公司|出版社|印行|发行|有限公司|株式会社)'
    r'|Shanghai\s+Book\s+Co\.?|The\s+Shanghai\s+Book\s+Co\.?|'
    r'Yale\s+University\s+Press|Oxford\s+University\s+Press|'
    r'Cambridge\s+University\s+Press|McGraw[- ]Hill|Macmillan|Longman',
    re.I
)
FOREIGN_TEXTBOOK_NAME_RE = re.compile(
    r'(?:苏俄|苏联|俄国|俄罗斯|日本|美国|英国|法国|德国|意大利|新加坡|马来亚|南洋|华侨|'
    r'范氏|温氏|Hall|Wentworth|SMP).{0,30}'
    r'(?:教材|课本|教科书|教学大纲|教学法|全书|代数|几何|物理|化学|算术|数学|博物|植物|动物|'
    r'初级中学|高级中学|小学校|中学校)'
)
MODERN_CREATOR_RE = re.compile(r'Microsoft.*Word|WPS|LaTeX|InDesign|Chromium|Skia/PDF|ReportLab|Canva|Google Docs', re.I)


def norm(s):
    return re.sub(r'\s+', ' ', s or '').strip()


def load_jsonl(path):
    out = {}
    if not os.path.exists(path):
        return out
    with open(path, errors='ignore') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            k = r.get('rel') or r.get('dst') or r.get('path')
            if k:
                out[k] = r
    return out


def append_jsonl(path, rec):
    with open(path, 'a') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        f.flush()


# ---------- OCR worker ----------
_OCR = None
_OCR_LOCK = threading.Lock()


def _init_worker():
    global _OCR
    if _OCR is None:
        from rapidocr_onnxruntime import RapidOCR
        _OCR = RapidOCR()


def _ocr_page_doc(doc, idx):
    import numpy as np
    pix = doc[idx].get_pixmap(dpi=110)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    res, _ = _OCR(arr)
    parts = [x[1] for x in (res or []) if len(x) > 1 and x[1]]
    return ' '.join(parts)


def _analyze_text(text):
    """Extract heuristic flags from OCR/text-layer tail text."""
    txt = text or ''
    normtxt = norm(txt)
    lines = [norm(x) for x in txt.splitlines() if norm(x)]
    flags = []
    high = []
    medium = []
    info = {}

    if ISBN_RE.search(normtxt):
        flags.append('isbn_modern')
        high.append('isbn_modern')

    MODERN_YEAR_PAT = r'(?<!\d)(?:19(?:7[7-9]|[89]\d)|20[0-2]\d)(?!\d)'
    modern_years = sorted({int(y) for y in re.findall(MODERN_YEAR_PAT, normtxt)})
    info['modern_years_seen'] = modern_years[:10]
    modern_year_context = []
    # Only years explicitly written as YYYY年 near colophon/edition wording count;
    # this avoids page-number ranges such as (2001-3036) or prose dates in references.
    for m in re.finditer(r'(?<!\d)((?:19(?:7[7-9]|[89]\d)|20[0-2]\d))\s*年', normtxt):
        ctx = normtxt[max(0, m.start() - 32):m.end() + 32]
        if re.search(r'出版|印刷|版次|印次|年版|年\s*第?\s*\d*\s*版|定价|ISBN|印数|初版|再版|书局|书店|出版社|发行', ctx):
            modern_year_context.append(normtxt[max(0, m.start() - 70):m.end() + 80])
    if modern_year_context:
        flags.append('modern_year_in_colophon')
        high.append('modern_year_in_colophon')
        info['modern_year_context'] = modern_year_context[:3]

    old_years = sorted({int(y) for y in re.findall(r'(?<!\d)(19[4-7]\d)(?!\d)', normtxt)})
    info['old_years_seen'] = old_years[:10]

    if re.search(r'统一书号|统一书碼|统一书码', normtxt):
        flags.append('unified_book_no')
    if OLD_PRICE_RE.search(normtxt):
        flags.append('old_price')
    if re.search(r'初版|第[一1]版|第[一1]次印刷', normtxt):
        flags.append('old_edition_word')
    if re.search(r'新华书店|人民出版社|教育出版社|中华书局|商务印书馆|各省|人民出版社|出版', normtxt):
        flags.append('old_publisher_word')

    # foreign-published colophon clues: require a colophon-like line with explicit imprint,
    # and ignore reference-list lines (which mention foreign publishers/authors legitimately).
    foreign_lines = []
    for line in lines:
        if re.search(r'参考|文献|目录|年版|原版|引自|选自|翻译自|年版', line):
            continue
        if FOREIGN_PUB_STRONG_RE.search(line):
            foreign_lines.append(line[:220])
    if foreign_lines:
        flags.append('foreign_pub_suspect')
        high.append('foreign_pub_suspect')
        info['foreign_pub_lines'] = foreign_lines[:3]

    mt = sorted(set(MODERN_TERM_RE.findall(normtxt)))
    if mt:
        flags.append('modern_term')
        medium.append('modern_term')
        info['modern_terms'] = mt[:8]

    info['old_marker'] = any(x in flags for x in ('unified_book_no', 'old_price', 'old_edition_word'))
    info['verified_old'] = bool(
        info['old_marker'] or
        (old_years and re.search(r'出版|初版|印刷|书局|书店|人教|教育出版|新华', normtxt))
    )
    return flags, high, medium, info


def check_local_one(args):
    path, do_ocr = args
    import fitz
    b = os.path.basename(path)
    rel = os.path.relpath(path, BASE_LOCAL)
    try:
        st = os.stat(path)
    except Exception as e:
        return {'rel': rel, 'path': path, 'file': b, 'err': 'stat: ' + str(e)[:120],
                'risk': 'error', 'high': ['file_missing'], 'flags': ['file_missing'], 't': time.time()}
    rec = {
        'rel': rel,
        'path': path,
        'file': b,
        'size': st.st_size,
        'mtime': int(st.st_mtime),
        't': time.time(),
        'ocr_done': do_ocr,
    }
    years = [int(x) for x in YEAR_RE.findall(b)]
    rec['year_name'] = years[-1] if years else None
    rec['flags'] = []
    rec['high'] = []
    rec['medium'] = []
    rec['cleanup'] = []

    if not years:
        rec['flags'].append('no_year_in_filename')
    if any(y < 1949 or y > 1976 for y in years):
        rec['flags'].append('year_out_of_range')
        rec['high'].append('year_out_of_range')
    if FOREIGN_SCRIPT_RE.search(b):
        rec['flags'].append('foreign_script_filename')
        rec['high'].append('foreign_script_filename')
    if NAME_SUSPECT_RE.search(b):
        rec['flags'].append('suspect_name')
        rec['medium'].append('suspect_name')
    if FOREIGN_TEXTBOOK_NAME_RE.search(b):
        rec['flags'].append('foreign_textbook_title')
        rec['medium'].append('foreign_textbook_title')

    try:
        doc = fitz.open(path)
        meta = {k: v for k, v in (doc.metadata or {}).items() if v}
        rec['meta'] = meta
        rec['pages'] = doc.page_count
        rec['encrypted'] = bool(doc.is_encrypted)
        if doc.page_count <= 0:
            rec['high'].append('zero_pages')
            rec['risk'] = 'high'
            return rec

        # Find generated tail pages (Anna's Archive metadata/attribution pages)
        generated = []
        tail_start = max(0, doc.page_count - 6)
        for i in range(tail_start, doc.page_count):
            try:
                t = doc[i].get_text() or ''
            except Exception:
                t = ''
            if ('Document generated by Anna' in t or 'annas-blog.org' in t or
                    ('Generated by Anna' in t and 'Archive' in t)):
                generated.append(i)
        rec['generated_pages'] = len(generated)
        if generated:
            rec['cleanup'].append('modern_generated_tail_page')
        content_idx = [i for i in range(doc.page_count) if i not in set(generated)]
        if not content_idx:
            content_idx = [doc.page_count - 1]
        last = content_idx[-1]
        prev = content_idx[-2] if len(content_idx) >= 2 else None
        rec['content_last_idx'] = last

        # text layer on first / tail content pages
        text0 = ''
        for i in content_idx[:3]:
            try:
                text0 += (doc[i].get_text() or '')[:1000]
            except Exception:
                pass
        img_pages = 0
        for i in [0, last] + ([prev] if prev is not None else []):
            try:
                if doc[i].get_images(full=True):
                    img_pages += 1
            except Exception:
                pass
        rec['tail_has_image'] = img_pages > 0
        rec['text_layer_chars'] = len(text0.strip())
        rec['born_digital'] = bool(rec['text_layer_chars'] > 150 and img_pages == 0)
        if rec['born_digital']:
            rec['flags'].append('born_digital_no_scan')
            rec['medium'].append('born_digital_no_scan')
        if MODERN_CREATOR_RE.search(meta.get('creator', '') + ' ' + meta.get('producer', '') or ''):
            rec['flags'].append('modern_typeset_creator')
            rec['medium'].append('modern_typeset_creator')
        if doc.page_count < 20:
            rec['flags'].append('short_pages')
            rec['medium'].append('short_pages')

        # text-layer heuristic (if any text exists)
        flags_t, high_t, med_t, info_t = _analyze_text(text0)
        rec['text_flags'] = flags_t
        rec['high'].extend([x for x in high_t if x not in rec['high']])
        rec['medium'].extend([x for x in med_t if x not in rec['medium']])
        rec['flags'].extend([x for x in flags_t if x not in rec['flags']])

        # OCR tail pages
        ocr_texts = []
        if do_ocr:
            try:
                t1 = _ocr_page_doc(doc, last)
                ocr_texts.append((last, t1))
                # If the last page already looks like a full colophon, don't spend OCR on prev.
                strong_tail = bool(re.search(r'统一书号|ISBN', t1) or
                                   (re.search(r'定价', t1) and re.search(r'出版|印刷|初版|书局|书店', t1)))
                looks_like_content = bool(len(t1.strip()) > 100 and not re.search(
                    r'版权|出版|印刷|书局|书店|定价|统一书号|初版|发行', t1))
                if prev is not None and not strong_tail and not looks_like_content:
                    t2 = _ocr_page_doc(doc, prev)
                    ocr_texts.append((prev, t2))
            except Exception as e:
                rec['ocr_err'] = str(e)[:120]
        rec['ocr_pages'] = [list(x) for x in ocr_texts]
        ocr_joined = '\n'.join(t for _, t in ocr_texts)
        rec['ocr_text_snippet'] = norm(ocr_joined)[:700]
        rec['ocr_chars'] = len(ocr_joined.strip())
        flags_o, high_o, med_o, info_o = _analyze_text(ocr_joined)
        rec['ocr_flags'] = flags_o
        rec['ocr_info'] = info_o
        rec['high'].extend([x for x in high_o if x not in rec['high']])
        rec['medium'].extend([x for x in med_o if x not in rec['medium']])
        rec['flags'].extend([x for x in flags_o if x not in rec['flags']])
        rec['verified_old'] = bool(info_t.get('verified_old') or info_o.get('verified_old'))
        rec['old_years'] = sorted(set(info_t.get('old_years_seen', []) + info_o.get('old_years_seen', [])))

        # final risk tier
        rec['high'] = sorted(set(rec['high']))
        rec['medium'] = sorted(set(rec['medium']))
        rec['flags'] = sorted(set(rec['flags']))
        if rec['high']:
            rec['risk'] = 'high'
        elif rec['medium']:
            rec['risk'] = 'medium'
        elif rec['verified_old']:
            rec['risk'] = 'ok'
        else:
            rec['risk'] = 'unverified'
        doc.close()
    except Exception as e:
        rec['err'] = str(e)[:180]
        rec['high'] = sorted(set(rec.get('high', []) + ['pdf_error']))
        rec['risk'] = 'high'
    return rec


def run_local_audit(args):
    files = []
    for root, _, fs in os.walk(BASE_LOCAL):
        for f in fs:
            if f.lower().endswith('.pdf'):
                files.append(os.path.join(root, f))
    files.sort()
    old = load_jsonl(LOCAL_STATE) if not args.force else {}
    todo = []
    for p in files:
        rel = os.path.relpath(p, BASE_LOCAL)
        st = os.stat(p)
        r = old.get(rel)
        if (r and r.get('size') == st.st_size and r.get('mtime') == int(st.st_mtime)
                and r.get('risk') and not r.get('ocr_err')
                and bool(r.get('ocr_done')) == (not args.no_ocr)):
            continue
        todo.append(p)
    print(f'local files={len(files)} done={len(files)-len(todo)} todo={len(todo)} workers={args.workers}', flush=True)
    if args.limit:
        todo = todo[:args.limit]
    if not todo:
        return make_report()
    t0 = time.time()
    done = 0
    # resume: remove any stale duplicate lines? We append only for new/updated; latest wins.
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers, initializer=_init_worker) as ex:
        futs = [ex.submit(check_local_one, (p, not args.no_ocr)) for p in todo]
        for fut in concurrent.futures.as_completed(futs):
            try:
                rec = fut.result()
            except Exception as e:
                print('worker err', e, flush=True)
                continue
            append_jsonl(LOCAL_STATE, rec)
            done += 1
            if done % 10 == 0 or done == len(todo):
                el = time.time() - t0
                print(f'local {done}/{len(todo)} elapsed={el:.0f}s rate={done/el:.2f}/s last={rec.get("rel","")[:60]} risk={rec.get("risk")}', flush=True)
    return make_report()


# ---------- remote metadata ----------
def fetch_remote_paths():
    url = f'{EP}/api/datasets/{REPO}'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=45) as r:
        data = json.loads(r.read().decode('utf-8'))
    paths = [x['rfilename'] for x in (data.get('siblings') or [])]
    return sorted(paths)


def run_remote_meta(args):
    paths = fetch_remote_paths()
    journal = json.load(open(JOURNAL))
    added = {v.get('dst') for v in journal.values() if v.get('repo') == REPO and v.get('dst')}
    rows = []
    for p in paths:
        b = os.path.basename(p)
        if not p.lower().endswith('.pdf'):
            continue
        years = [int(x) for x in YEAR_RE.findall(b)]
        paren = [int(x) for x in re.findall(r'[（(](19\d{2})[）)]', b)]
        origin = 'added' if p in added else 'original'
        flags = []
        if not years:
            if origin == 'added':
                flags.append('no_year_in_filename')
        if (paren and any(y < 1949 or y > 1976 for y in paren)) or any(y > 1976 for y in years):
            flags.append('year_out_of_range')
        if FOREIGN_SCRIPT_RE.search(b):
            flags.append('foreign_script_filename')
        if NAME_SUSPECT_RE.search(b):
            flags.append('suspect_name')
        rows.append({
            'path': p,
            'file': b,
            'origin': origin,
            'year': (paren[-1] if paren else (years[-1] if years else None)),
            'flags': flags,
        })
    cnt = collections.Counter()
    for r in rows:
        cnt[r['origin']] += 1
        for f in r['flags']:
            cnt['flag:' + f] += 1
    data = {
        'generated': time.strftime('%Y-%m-%d %H:%M:%S'),
        'total_repo_paths': len(paths),
        'pdf_files': len(rows),
        'counts': dict(cnt),
        'flagged': [r for r in rows if r['flags']],
        'rows': rows,
    }
    json.dump(data, open(REMOTE_META, 'w'), ensure_ascii=False)
    print(json.dumps({'total_repo_paths': len(paths), 'pdf_files': len(rows), 'counts': dict(cnt),
                      'flagged_count': len(data['flagged'])}, ensure_ascii=False))
    for r in data['flagged'][:30]:
        print(' FLAG', r['origin'], r['year'], r['flags'], r['path'][:100])
    make_report()


# ---------- remote content via HTTP range + pypdf ----------
class RangeFile(io.RawIOBase):
    """Seekable read-only file over HTTP Range (256KB block cache)."""
    def __init__(self, url, client, max_bytes=8 * 1024 * 1024, timeout=35):
        self.client = client
        self.url = url
        self.max_bytes = max_bytes
        self.timeout = timeout
        self.pos = 0
        self.cache = {}
        self.reqs = 0
        self.bytes = 0
        self.final = None
        self.len = 0
        self._resolve()

    def _resolve(self):
        last = None
        for attempt in range(3):
            try:
                r = self.client.get(self.url, headers={'Range': 'bytes=0-0'}, follow_redirects=True)
                if r.status_code not in (200, 206):
                    raise RuntimeError(f'resolve HTTP {r.status_code}')
                self.final = str(r.url)
                cr = r.headers.get('content-range', '')
                self.len = int(cr.split('/')[-1]) if '/' in cr else int(r.headers.get('content-length') or 0)
                if self.len <= 0:
                    raise RuntimeError('zero length')
                return
            except Exception as e:
                last = e
                time.sleep(1 + attempt)
        raise last

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        if whence == 0:
            self.pos = off
        elif whence == 1:
            self.pos += off
        elif whence == 2:
            self.pos = self.len + off
        return self.pos

    def _get_block(self, bi):
        if bi in self.cache:
            return self.cache[bi]
        if self.bytes > self.max_bytes:
            raise RuntimeError('range_byte_limit')
        bo = bi * 262144
        re_ = min(self.len, bo + 262144) - 1
        last = None
        for attempt in range(3):
            try:
                r = self.client.get(self.final, headers={'Range': f'bytes={bo}-{re_}'}, timeout=self.timeout)
                if r.status_code not in (200, 206):
                    raise RuntimeError(f'HTTP {r.status_code}')
                dd = r.content
                self.cache[bi] = dd
                self.reqs += 1
                self.bytes += len(dd)
                return dd
            except Exception as e:
                last = e
                # refresh signed URL once
                if attempt == 0:
                    try:
                        self._resolve()
                    except Exception:
                        pass
                time.sleep(1 + attempt)
        raise last

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.len - self.pos
        if n <= 0 or self.pos >= self.len:
            return b''
        end = min(self.len, self.pos + n)
        out = []
        while self.pos < end:
            bi = self.pos // 262144
            bo = bi * 262144
            blk = self._get_block(bi)
            st = self.pos - bo
            take = min(end - self.pos, len(blk) - st)
            if take <= 0:
                break
            out.append(blk[st:st + take])
            self.pos += take
        return b''.join(out)


def check_remote_one(args):
    dst, do_ocr = args
    import httpx
    import pypdf
    import fitz  # noqa: only for color constant? not used here
    url = f'{EP}/datasets/{REPO}/resolve/main/' + urllib.parse.quote(dst)
    client = httpx.Client(timeout=httpx.Timeout(60, connect=20), follow_redirects=False)
    rec = {'dst': dst, 'file': os.path.basename(dst), 't': time.time()}
    try:
        rf = RangeFile(url, client)
        rec['size'] = rf.len
        reader = pypdf.PdfReader(rf)
        rec['pages'] = len(reader.pages)
        try:
            rec['meta'] = {str(k): str(v)[:300] for k, v in (reader.metadata or {}).items() if v}
        except Exception:
            rec['meta'] = {}
        rec['reqs'] = rf.reqs
        rec['range_bytes'] = rf.bytes
        # tail text
        texts = []
        for i in range(max(0, len(reader.pages) - 3), len(reader.pages)):
            try:
                texts.append((i, reader.pages[i].extract_text() or ''))
            except Exception:
                pass
        joined = '\n'.join(t for _, t in texts)
        rec['tail_text'] = norm(joined)[:500]
        rec['generated_pages'] = sum(1 for _, t in texts if 'Document generated by Anna' in t or 'annas-blog.org' in t)
        flags_o, high_o, med_o, info_o = _analyze_text(joined)
        rec['flags'] = sorted(set(flags_o))
        rec['high'] = sorted(set(high_o))
        rec['medium'] = sorted(set(med_o))
        rec['ocr_info'] = info_o
        # Try to OCR last non-generated page image if present
        ocr_text = ''
        if do_ocr:
            for i, t in reversed(texts):
                if 'Document generated by Anna' in t or 'annas-blog.org' in t:
                    continue
                try:
                    imgs = list(reader.pages[i].images)
                except Exception:
                    imgs = []
                for im in imgs:
                    try:
                        from PIL import Image
                        import numpy as np
                        pil = Image.open(io.BytesIO(im.data)).convert('RGB')
                        arr = np.array(pil)
                        global _OCR
                        if _OCR is None:
                            _init_worker()
                        with _OCR_LOCK:
                            res, _ = _OCR(arr)
                        ocr_text += ' '.join(x[1] for x in (res or []) if len(x) > 1)
                        if len(ocr_text) > 100:
                            break
                    except Exception:
                        continue
                if ocr_text:
                    break
        rec['ocr_text_snippet'] = norm(ocr_text)[:500]
        if ocr_text:
            flags2, high2, med2, info2 = _analyze_text(ocr_text)
            rec['flags'] = sorted(set(rec['flags'] + flags2))
            rec['high'] = sorted(set(rec['high'] + high2))
            rec['medium'] = sorted(set(rec['medium'] + med2))
            rec['verified_old'] = bool(info_o.get('verified_old') or info2.get('verified_old'))
        else:
            rec['verified_old'] = bool(info_o.get('verified_old'))
        if rec['high']:
            rec['risk'] = 'high'
        elif rec['medium']:
            rec['risk'] = 'medium'
        elif rec['verified_old']:
            rec['risk'] = 'ok'
        else:
            rec['risk'] = 'unverified'
    except Exception as e:
        rec['err'] = f'{type(e).__name__}: {str(e)[:160]}'
        rec['risk'] = 'error'
    finally:
        client.close()
    return rec


def run_remote_audit(args):
    # build list
    journal = json.load(open(JOURNAL))
    added = [(v.get('dst'), v.get('size')) for v in journal.values()
             if v.get('repo') == REPO and v.get('dst')]
    if args.remote_scope == 'added':
        todo = [x[0] for x in added if x[0].lower().endswith('.pdf')]
    else:
        try:
            todo = [p for p in fetch_remote_paths() if p.lower().endswith('.pdf')]
        except Exception:
            todo = [x[0] for x in added if x[0].lower().endswith('.pdf')]
    old = load_jsonl(REMOTE_STATE)
    rejp = os.path.join(WORK, 'gp_auth_rejected_remote.json')
    rejected = set(json.load(open(rejp)).get('paths', [])) if os.path.exists(rejp) else set()
    todo = [p for p in todo if p not in old or old[p].get('risk') == 'error']
    todo = [p for p in todo if p not in rejected]
    todo.sort()
    print(f'remote files={len(todo)} scope={args.remote_scope} workers={args.workers}', flush=True)
    if args.limit:
        todo = todo[:args.limit]
    t0 = time.time()
    done = 0
    # use threads: network-bound; OCR is guarded by a global lock via module _OCR? use simple lock per task
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(check_remote_one, (p, not args.no_ocr)): p for p in todo}
        for fut in concurrent.futures.as_completed(futs):
            try:
                rec = fut.result()
            except Exception as e:
                rec = {'dst': futs[fut], 'err': str(e)[:150], 'risk': 'error'}
            append_jsonl(REMOTE_STATE, rec)
            done += 1
            if done % 5 == 0 or done == len(todo):
                el = time.time() - t0
                print(f'remote {done}/{len(todo)} elapsed={el:.0f}s rate={done/el:.2f}/s last={rec.get("dst","")[:60]} risk={rec.get("risk")}', flush=True)
    make_report()


def reclass_state():
    """Recompute text/OCR-derived flags from stored ocr_pages using current rules."""
    rows = load_jsonl(LOCAL_STATE)
    keep_flags = {
        'no_year_in_filename', 'year_out_of_range', 'foreign_script_filename', 'suspect_name',
        'foreign_textbook_title', 'short_pages', 'born_digital_no_scan', 'modern_typeset_creator',
        'pdf_error', 'file_missing', 'modern_generated_tail_page',
    }
    derived = {
        'isbn_modern', 'modern_year_in_colophon', 'unified_book_no', 'old_price',
        'old_edition_word', 'old_publisher_word', 'foreign_pub_suspect', 'modern_term',
        'old_marker',
    }
    decp = os.path.join(WORK, 'gp_auth_decisions_local.json')
    declist = json.load(open(decp)) if os.path.exists(decp) else []
    dec_q = {x.get('rel') for x in declist if x.get('decision') == 'quarantine'}
    dec_r = {x.get('rel') for x in declist if x.get('decision') == 'release'}
    out = {}
    for rel, r in rows.items():
        if rel in dec_q:
            r['risk'] = 'quarantined'
            r['high'] = []
            r['medium'] = []
            r['quarantined'] = True
            out[rel] = r
            continue
        if rel in dec_r:
            r['risk'] = 'ok'
            r['high'] = []
            r['medium'] = []
            r['manual_release'] = True
            out[rel] = r
            continue
        base = [f for f in r.get('flags', []) if f in keep_flags]
        base_high = [f for f in r.get('high', []) if f in ('year_out_of_range', 'foreign_script_filename', 'pdf_error', 'file_missing')]
        base_med = [f for f in r.get('medium', []) if f in ('suspect_name', 'foreign_textbook_title', 'short_pages', 'born_digital_no_scan', 'modern_typeset_creator')]
        ocr_text = '\n'.join(t for _, t in (r.get('ocr_pages') or []))
        flags_o, high_o, med_o, info_o = _analyze_text(ocr_text)
        # also re-use old text-layer info if any (non-OCR text) but only non-OCR-derived flags
        flags_t = [f for f in (r.get('text_flags') or []) if f not in derived and f not in keep_flags]
        all_flags = sorted(set(base + flags_o + flags_t + (['modern_generated_tail_page'] if r.get('generated_pages') else [])))
        all_high = sorted(set(base_high + high_o))
        all_med = sorted(set(base_med + med_o))
        r['flags'] = all_flags
        r['ocr_flags'] = flags_o
        r['ocr_info'] = info_o
        r['high'] = all_high
        r['medium'] = all_med
        r['verified_old'] = bool(info_o.get('verified_old') or (r.get('ocr_info') or {}).get('verified_old') and False)
        if all_high:
            r['risk'] = 'high'
        elif all_med:
            r['risk'] = 'medium'
        elif r['verified_old']:
            r['risk'] = 'ok'
        else:
            r['risk'] = 'unverified'
        out[rel] = r
    with open(LOCAL_STATE, 'w') as f:
        for r in sorted(out.values(), key=lambda x: x.get('rel', '')):
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    make_report()


def make_report():
    loc = list(load_jsonl(LOCAL_STATE).values())
    rem = list(load_jsonl(REMOTE_STATE).values())
    rmeta = json.load(open(REMOTE_META)) if os.path.exists(REMOTE_META) else None
    lc = collections.Counter(r.get('risk') for r in loc)
    lflags = collections.Counter(f for r in loc for f in r.get('flags', []))
    rrisk = collections.Counter(r.get('risk') for r in rem)
    rflags = collections.Counter(f for r in rem for f in r.get('flags', []))
    lines = []
    lines.append('# GPCR 真伪与清洁度审计报告\n')
    lines.append('生成时间：%s\n' % time.strftime('%Y-%m-%d %H:%M:%S'))
    lines.append('## 本地待上传 PDF\n')
    lines.append('- 已审计：%d\n' % len(loc))
    lines.append('- 风险分层：%s\n' % dict(lc))
    lines.append('- 标记统计：%s\n' % dict(lflags))
    gen = sum(1 for r in loc if r.get('generated_pages'))
    lines.append('- 含 Anna’s Archive 现代生成尾页：%d（属“其他东西”，建议上传前剥除或单独清理）\n' % gen)
    lines.append('- 可确认旧书特征：%d；未找到版权页特征：%d\n' % (
        sum(1 for r in loc if r.get('verified_old')),
        sum(1 for r in loc if not r.get('verified_old') and r.get('risk') != 'high')))
    lines.append('\n### 高风险（需人工复核/暂缓上传）\n')
    for r in sorted([x for x in loc if x.get('risk') == 'high'], key=lambda x: x.get('rel', '')):
        lines.append('- `%s`｜flags=%s｜%s\n' % (r.get('rel'), ','.join(r.get('high', [])), (r.get('ocr_text_snippet') or r.get('err') or '')[:160]))
    lines.append('\n### 中风险\n')
    for r in sorted([x for x in loc if x.get('risk') == 'medium'], key=lambda x: x.get('rel', ''))[:120]:
        lines.append('- `%s`｜flags=%s｜%s\n' % (r.get('rel'), ','.join(r.get('medium', [])), (r.get('ocr_text_snippet') or '')[:120]))
    decp = os.path.join(WORK, 'gp_auth_decisions_local.json')
    if os.path.exists(decp):
        decs = json.load(open(decp))
        lines.append('\n### 本地已隔离/清出（移出上传目录）\n')
        for x in decs:
            lines.append('- `%s`｜%s｜%s\n' % (x.get('rel'), x.get('reason'), x.get('note')))
    rejp = os.path.join(WORK, 'gp_auth_rejected_remote.json')
    if os.path.exists(rejp):
        rej = json.load(open(rejp))
        lines.append('\n## 已上传远程 GPCR\n')
        lines.append('- 已从 HF 删除的远程文件（%s）：%s\n' % (rej.get('time'), '；'.join(rej.get('paths', []))))
        lines.append('- 原因：%s\n' % rej.get('reason'))
    else:
        lines.append('\n## 已上传远程 GPCR\n')
    if rmeta:
        lines.append('- 远程 PDF 文件数：%d；来源统计：%s\n' % (rmeta.get('pdf_files', 0), rmeta.get('counts', {})))
        lines.append('- 路径/文件名初筛异常：%d\n' % len(rmeta.get('flagged', [])))
    if rem:
        lines.append('- 已做内容审计远程文件：%d；风险：%s；flags：%s\n' % (len(rem), dict(rrisk), dict(rflags)))
        for r in sorted([x for x in rem if x.get('risk') == 'high'], key=lambda x: x.get('dst', ''))[:120]:
            lines.append('- `%s`｜flags=%s｜%s\n' % (r.get('dst'), ','.join(r.get('high', [])), (r.get('ocr_text_snippet') or r.get('err') or '')[:140]))
    else:
        lines.append('- 远程内容审计尚未开始/进行中（状态文件 `gp_auth_remote.jsonl`）\n')
    open(REPORT, 'w').write(''.join(lines))
    print('REPORT ->', REPORT, 'local', len(loc), dict(lc), 'remote', len(rem), dict(rrisk), flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('mode', choices=['local', 'remote-meta', 'remote', 'report', 'reclass'])
    ap.add_argument('--workers', type=int, default=3)
    ap.add_argument('--no-ocr', action='store_true')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--remote-scope', choices=['added', 'all'], default='added')
    args = ap.parse_args()
    if args.mode == 'local':
        run_local_audit(args)
    elif args.mode == 'remote-meta':
        run_remote_meta(args)
    elif args.mode == 'remote':
        run_remote_audit(args)
    elif args.mode == 'report':
        make_report()
    elif args.mode == 'reclass':
        reclass_state()


if __name__ == '__main__':
    main()
