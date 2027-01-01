#!/usr/bin/env python3
"""Probe offline Z-Library/Pirate Library Mirror torrent indexes against missing queues.

Downloads the public tree indexes (GeorgeBin/AZLibrary releases), maps Z-Library
numeric IDs to filenames, and checks how many current queue titles are covered.
"""
import argparse, json, os, re, sys, time, zipfile
from collections import Counter

for k in list(os.environ):
    if 'PROXY' in k.upper():
        os.environ.pop(k, None)


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def norm(s):
    s = str(s or '')
    s = re.sub(r'\.(pdf|epub|mobi|azw3|djvu|txt|chm|fb2|zip)$', '', s, flags=re.I)
    s = re.sub(r'[_ ]+[czpwdxh](_[a-z_]+)?$', '', s)
    s = re.sub(r'\s*[_\-\s]+\d{6,}\s*$', '', s)
    s = re.sub(r'[（(]\s*(?:19|20)\d{2}\s*[）)]\s*$', '', s)
    return re.sub(r'[\s\(\)（）\[\]【】\-—_·、,，.。:：;；!！?？\'"“”‘’《》<>〈〉]+', '', s).lower()


def iter_tree_lines(root):
    for dp, dn, fn in os.walk(root):
        for name in sorted(fn):
            if not name.endswith('.txt'):
                continue
            p = os.path.join(dp, name)
            rel = os.path.relpath(p, root)
            try:
                with open(p, encoding='utf-8', errors='ignore') as f:
                    for line in f:
                        yield rel, line.rstrip('\n')
            except Exception as e:
                log('READ_ERR', rel, repr(e)[:100])


def load_targets(queue_files):
    targets = []
    for qf in queue_files:
        if not os.path.exists(qf):
            log('MISSING_QUEUE', qf)
            continue
        q = json.load(open(qf))
        if isinstance(q, dict):
            q = q.get('items') or q.get('jobs') or []
        for j in q:
            title = str(j.get('title') or '')
            n = norm(title)
            if not n:
                continue
            targets.append(dict(queue=os.path.basename(qf), title=title, norm=n,
                                key=j.get('key') or j.get('hash'), hash=j.get('hash')))
    return targets


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--tree-root', default='/tmp/zl_trees')
    ap.add_argument('--out', default='manifests/zl_torrent_probe.json')
    ap.add_argument('--queues', nargs='*',
                    default=['queues/vomebook_gap.json', 'queues/teachers_lun.json', 'queues/gpcr.json'])
    args = ap.parse_args()

    targets = load_targets(args.queues)
    log('targets', len(targets), Counter(t['queue'] for t in targets))
    exact = {}
    by_q = Counter()
    hits = []
    # match exact normalized title first; weak substring fallback for short titles
    tmap = {}
    for t in targets:
        tmap.setdefault(t['norm'], []).append(t)
    for rel, line in iter_tree_lines(args.tree_root):
        parts = line.split('\t')
        if len(parts) < 2:
            continue
        zid, name = parts[0].strip().strip('"'), parts[1].strip().strip('"')
        if not zid.isdigit():
            continue
        n = norm(name)
        if not n:
            continue
        cands = tmap.get(n)
        if not cands:
            continue
        for t in cands:
            if t['norm'] in exact:
                # keep first per target norm + id, but allow multiple ids up to 3
                if any(x['zid'] == zid for x in exact[t['norm']]):
                    continue
                if len(exact[t['norm']]) >= 3:
                    continue
            exact.setdefault(t['norm'], []).append(dict(zid=zid, name=name, tree_file=rel))
            by_q[t['queue']] += 1
            hits.append(dict(queue=t['queue'], title=t['title'], zid=zid, tree_name=name,
                             tree_file=rel, key=t.get('key'), hash=t.get('hash')))
            if len(hits) <= 30:
                log('HIT', t['queue'], zid, name[:80])

    summary = dict(targets=len(targets), exact_hits=len(hits), by_queue=dict(by_q),
                   hits=hits[:5000])
    os.makedirs(os.path.dirname(args.out) or '.', exist_ok=True)
    json.dump(summary, open(args.out, 'w'), ensure_ascii=False, indent=1)
    log('DONE targets', len(targets), 'hits', len(hits), 'by_queue', dict(by_q), 'out', args.out)
    print('PROBE_SUMMARY ' + json.dumps(dict(targets=len(targets), exact_hits=len(hits), by_queue=dict(by_q)),
                                      ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
