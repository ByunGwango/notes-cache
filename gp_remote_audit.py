#!/usr/bin/env python3
"""Run GPCR authenticity audit on GitHub Actions runner.

Downloads PDFs on the runner (fast), runs first/last-page OCR + text heuristics,
and stores compact results (including small contact sheets as base64 for
medium/high hits) in a gzipped JSONL state file committed to the relay repo.
Local only syncs that small state, avoiding re-downloading complete books.
"""
import argparse
import base64
import collections
import concurrent.futures
import gzip
import hashlib
import json
import os
import sys
import tempfile
import time


def load_jsonl_gz(path):
    out = {}
    if not os.path.exists(path):
        return out
    try:
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                r = json.loads(line)
                if r.get('dst'):
                    out[r['dst']] = r
    except Exception as e:
        print('load state error', repr(e)[:200])
    return out


def save_jsonl_gz(path, state):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    tmp = path + '.tmp'
    with gzip.open(tmp, 'wt', encoding='utf-8', compresslevel=6) as f:
        for k in sorted(state):
            f.write(json.dumps(state[k], ensure_ascii=False, separators=(',', ':')) + '\n')
    os.replace(tmp, path)


def load_baseline(path):
    if not path or not os.path.exists(path):
        return set()
    try:
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            return set(json.load(f))
    except Exception as e:
        print('load baseline error', repr(e)[:200])
        return set()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--repo', default='VoiceOfML/GPCREducation')
    ap.add_argument('--state', default='state/gpcr_remote_audit.jsonl.gz')
    ap.add_argument('--base-state', default='')
    ap.add_argument('--baseline', default='state/gpcr_audit_baseline.json.gz')
    ap.add_argument('--shards', type=int, default=int(os.environ.get('SHARDS', '1')))
    ap.add_argument('--shard-index', type=int, default=int(os.environ.get('SHARD_INDEX', '0')))
    ap.add_argument('--limit', type=int, default=50)
    ap.add_argument('--workers', type=int, default=2)
    ap.add_argument('--endpoint', default=os.environ.get('HF_ENDPOINT_AUDIT', 'https://huggingface.co'))
    ap.add_argument('--no-ocr', action='store_true')
    args = ap.parse_args()

    # Ensure module directory first
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import gp_auth_audit as ga
    import gp_auth_remote_fast as rf

    work = tempfile.mkdtemp(prefix='remote-audit-')
    rf.REPO = args.repo
    rf.EP = args.endpoint
    rf.AUDIT_V = 'remote3'
    rf.TMP_DIR = os.path.join(work, 'tmp')
    rf.SHEET_DIR = os.path.join(work, 'sheets')
    os.makedirs(rf.TMP_DIR, exist_ok=True)
    os.makedirs(rf.SHEET_DIR, exist_ok=True)

    if args.shards < 1 or not (0 <= args.shard_index < args.shards):
        raise SystemExit('bad audit shard args %s/%s' % (args.shard_index, args.shards))
    paths = rf.fetch_paths()
    if args.shards > 1:
        paths = [p for p in paths if int(hashlib.md5(p.encode('utf-8')).hexdigest()[:8], 16) % args.shards == args.shard_index]
    baseline = load_baseline(args.baseline)
    state = load_jsonl_gz(args.state)
    base_state = load_jsonl_gz(args.base_state) if args.base_state else {}
    for _d in (state, base_state):
        for _r in _d.values():
            _r.pop('sheet_b64', None)
            _r.pop('sheet', None)

    def done_ok(p):
        r = state.get(p) or base_state.get(p)
        if not r:
            return False
        if r.get('risk') != 'error':
            return True
        return int(r.get('attempt') or 1) >= 2

    todo = [p for p in paths if p not in baseline and not done_ok(p)]

    # New uploads (tail of repo paths) first, then suspicious names, then rest
    state_only = set(state)
    def prio(p):
        b = os.path.basename(p)
        sus = bool(ga.NAME_SUSPECT_RE.search(b) or ga.FOREIGN_TEXTBOOK_NAME_RE.search(b))
        return (0 if sus else 1, 0 if p in state_only else 1, p)
    todo.sort(key=prio)
    if args.limit:
        todo = todo[:args.limit]
    print('REMOTE_AUDIT repo=%s paths=%d baseline=%d state=%d base=%d todo=%d workers=%d shard=%d/%d ocr=%s endpoint=%s' % (
        args.repo, len(paths), len(baseline), len(state), len(base_state), len(todo), args.workers,
        args.shard_index, args.shards, not args.no_ocr, args.endpoint), flush=True)
    if not todo:
        return

    t0 = time.time()
    counts = collections.Counter()
    def worker_init():
        rf._init_worker()

    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers, initializer=worker_init) as ex:
        futs = {}
        it = iter(todo)
        for _ in range(min(len(todo), max(1, args.workers * 2))):
            p = next(it, None)
            if p is None:
                break
            futs[ex.submit(rf.check_one, (p, not args.no_ocr))] = p
        done = 0
        while futs:
            for fut in concurrent.futures.as_completed(list(futs)):
                p = futs.pop(fut)
                try:
                    rec = fut.result()
                except Exception as e:
                    rec = {'dst': p, 'file': os.path.basename(p), 't': time.time(),
                           'audit_v': 'remote3', 'attempt': 1,
                           'err': '%s: %s' % (type(e).__name__, str(e)[:180]), 'risk': 'error'}
                if rec.get('risk') == 'error':
                    prev = state.get(p) or {}
                    rec['attempt'] = int(prev.get('attempt') or 0) + 1
                else:
                    rec['attempt'] = 1
                # compact: drop large per-page dump; keep snippet/flags/meta
                rec.pop('ocr_pages', None)
                rec['audit_v'] = 'remote3'
                rec['source'] = 'actions_remote'
                rec.pop('sheet', None)
                # Keep state compact: snippets/flags are enough for remote review.
                # (Thumbnails were making state >15MB gz and breaking local sync.)
                state[p] = rec
                counts[rec.get('risk')] += 1
                done += 1
                if rec.get('risk') in ('high', 'medium'):
                    print('HIT', rec.get('dst'), rec.get('risk'), rec.get('high'), rec.get('medium'),
                          '|', (rec.get('ocr_text_snippet') or '')[:160], flush=True)
                if done % 5 == 0 or done == len(todo):
                    save_jsonl_gz(args.state, state)
                    el = max(1e-9, time.time() - t0)
                    print('PROGRESS %d/%d %.1fs %.2f/s last=%s risk=%s' % (
                        done, len(todo), el, done / el, rec.get('file', '')[:60], rec.get('risk')), flush=True)
                np = next(it, None)
                if np is not None:
                    futs[ex.submit(rf.check_one, (np, not args.no_ocr))] = np
                break
    save_jsonl_gz(args.state, state)
    print('REMOTE_AUDIT_DONE', dict(counts), 'state_records', len(state), flush=True)


if __name__ == '__main__':
    main()
