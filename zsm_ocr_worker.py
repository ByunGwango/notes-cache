#!/usr/bin/env python3
"""Remote RapidOCR worker for one chunk of a 全国总书目 1949-1965 volume."""
import gzip, json, os, sys, time
from concurrent.futures import ProcessPoolExecutor, as_completed

REPO = os.environ.get('ZSM_REPO', 'VoiceOfML/MLMRL-Hub')
TOKEN = os.environ.get('HF_TOKEN', '')
KEY = os.environ.get('ZSM_VOL_KEY', '')
START = int(os.environ.get('ZSM_VOL_START', '0') or 0)
END = int(os.environ.get('ZSM_VOL_END', '0') or 0)
WORKERS = int(os.environ.get('OCR_WORKERS', '4'))
DPI = int(os.environ.get('OCR_DPI', '120'))
CHUNK = int(os.environ.get('OCR_CHUNK', '10'))
OUT_DIR = os.environ.get('ZSM_OUT_DIR', '/tmp/zsm_ocr_out')

# key -> (HF path, local volume name)
VOLS = {
    '1958': ('书刊/历史/全国总书目 1958.pdf', '1958'),
    '1959a': ('书刊/历史/全国总书目 1959 上.pdf', '1959上'),
    '1959b': ('书刊/历史/全国总书目 1959 下.pdf', '1959下'),
    '1960': ('书刊/历史/全国总书目 1960.pdf', '1960'),
    '1961': ('书刊/历史/全国总书目 1961.pdf', '1961'),
    '1962': ('书刊/历史/全国总书目 1962.pdf', '1962'),
    '1963': ('书刊/历史/全国总书目 1963.pdf', '1963'),
    '1964': ('书刊/历史/全国总书目 1964.pdf', '1964'),
    '1965': ('书刊/历史/全国总书目 1965.pdf', '1965'),
}

OS_OCR = None


def init_worker():
    global OS_OCR
    import warnings
    warnings.filterwarnings('ignore')
    from rapidocr_onnxruntime import RapidOCR
    OS_OCR = RapidOCR()


def ocr_chunk(task):
    import warnings
    import numpy as np
    import fitz
    warnings.filterwarnings('ignore')
    vol_name, pdf_path, start, end = task
    doc = fitz.open(pdf_path)
    out = []
    try:
        for idx in range(start, min(end, len(doc))):
            pix = doc[idx].get_pixmap(dpi=DPI)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            res, _ = OS_OCR(arr)
            parts = [str(x[1]) for x in (res or []) if len(x) > 1 and x[1]]
            out.append({'volume': vol_name, 'pdf_page': idx + 1, 'nlines': len(parts), 'text': '\n'.join(parts)})
    finally:
        doc.close()
    return vol_name, out


def main():
    if KEY not in VOLS:
        raise SystemExit('unknown key ' + KEY)
    hf_path, vol_name = VOLS[KEY]
    os.makedirs(OUT_DIR, exist_ok=True)
    t0 = time.time()
    from huggingface_hub import hf_hub_download
    print('ZSM_OCR_START', KEY, vol_name, START, END, 'workers', WORKERS, 'dpi', DPI, flush=True)
    pdf_path = hf_hub_download(
        repo_id=REPO,
        filename=hf_path,
        repo_type='dataset',
        token=TOKEN or None,
        cache_dir='/tmp/zsm_hf_cache',
    )
    import fitz
    doc = fitz.open(pdf_path)
    n_pages = len(doc)
    doc.close()
    start = max(1, START)
    end = min(n_pages, END) if END > 0 else n_pages
    if end < start:
        raise SystemExit(f'bad range {start}-{end} / {n_pages}')
    print('ZSM_PDF_READY', KEY, 'pages', n_pages, 'range', start, end, 'download_sec', round(time.time() - t0, 1), flush=True)
    tasks = []
    for s in range(start, end + 1, CHUNK):
        tasks.append((vol_name, pdf_path, s - 1, min(s - 1 + CHUNK, end)))
    rows_by_page = {}
    done_chunks = 0
    with ProcessPoolExecutor(max_workers=WORKERS, initializer=init_worker) as ex:
        futs = [ex.submit(ocr_chunk, t) for t in tasks]
        for fut in as_completed(futs):
            try:
                _, rows = fut.result()
            except Exception as e:
                print('ZSM_CHUNK_ERR', type(e).__name__, str(e)[:200], flush=True)
                raise
            for r in rows:
                rows_by_page[int(r['pdf_page'])] = r
            done_chunks += 1
            if done_chunks % 3 == 0 or done_chunks == len(tasks):
                el = time.time() - t0
                print('ZSM_OCR_PROGRESS', KEY, 'pages', len(rows_by_page), '/', (end - start + 1),
                      'chunks', done_chunks, '/', len(tasks), 'elapsed_s', round(el, 1), flush=True)
    out_path = os.path.join(OUT_DIR, f'vol_{KEY}_{start}_{end}.jsonl.gz')
    with gzip.open(out_path, 'wt', encoding='utf-8') as f:
        for pg in sorted(rows_by_page):
            f.write(json.dumps(rows_by_page[pg], ensure_ascii=False) + '\n')
    print('ZSM_OCR_DONE', KEY, 'pages', len(rows_by_page), 'out', out_path, 'size', os.path.getsize(out_path), flush=True)


if __name__ == '__main__':
    main()
