#!/usr/bin/env python3
"""Build queues/mlmrl_hub.json from a z-lib probe manifest, deduped against MLMRL-Hub tree."""
import argparse, json, os, re, time
from collections import Counter

CAT_DST = {
    '马克思主义与左翼理论': '书刊/马哲',
    '党史与革命史': '书刊/历史',
    '哲学与政治经济学': '书刊/经济',
    '国际共运': '书刊/政治',
    '苏联东欧研究': '书刊/政治',
    '稀缺版本与卷册': '书刊/其他',
}
NOISE_RE = re.compile(r'(风水|八字|算命|星座|塔罗|占卜|起名|相面|营销|微商|成功学|传销|股票|炒股|基金|理财|彩票|赌|养生|菜谱|美食|旅游攻略|宠物|游戏攻略|美容|减肥|穿搭|情感|恋爱|英语四级|英语六级|考研政治|高考志愿|中考|小学|初中|高中教辅|课后习题|同步练习|名师辅导)')
ALLOWED_EXT = ('pdf', 'epub', 'djvu', 'chm', 'mobi', 'azw3')


def norm(s):
    s = str(s or '')
    s = re.sub(r'\.(pdf|epub|mobi|azw3|djvu|txt|chm|fb2|zip)$', '', s, flags=re.I)
    s = re.sub(r'[_ ]+[czpwdxh](_[a-z_]+)?$', '', s)
    s = re.sub(r'\s*[_\-\s]+\d{6,}\s*$', '', s)
    s = re.sub(r'[（(]\s*(?:19|20)\d{2}\s*[）)]\s*$', '', s)
    return re.sub(r'[\s\(\)（）\[\]【】\-—_·、,，.。:：;；!！?？\'"“”‘’《》<>〈〉]+', '', s).lower()


def clean_title(t):
    t = str(t or '').strip()
    t = re.sub(r'\s*[\(（]\s*(?:z-lib(?:rary)?\.org|1lib|zlibrary|libgen).*?[\)）]\s*', '', t, flags=re.I)
    t = re.sub(r'\s*[\(（]\s*\d+\s*[\)）]\s*$', '', t)
    t = re.sub(r'[\x00-\x1f]+', ' ', t)
    t = t.replace('/', '／').replace('\\', '＼')
    t = re.sub(r'\s+', ' ', t).strip(' .')
    if len(t) > 120:
        t = t[:120].rstrip(' .')
    return t


def parse_size(s):
    m = re.match(r'^\s*([0-9.]+)\s*([KMG]?B?)\s*$', str(s or ''), re.I)
    if not m:
        return 0
    v = float(m.group(1)); u = (m.group(2) or '').upper()
    mult = {'': 1, 'B': 1, 'KB': 1024, 'K': 1024, 'MB': 1024**2, 'M': 1024**2, 'GB': 1024**3, 'G': 1024**3}.get(u, 1)
    return int(v * mult)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--tree', default='/tmp/mlmrl_tree_before_expand.json')
    ap.add_argument('--out', required=True)
    ap.add_argument('--max-year', type=int, default=0, help='skip year > max-year (0=no limit)')
    ap.add_argument('--include-nonpdf', action='store_true')
    args = ap.parse_args()
    man = json.load(open(args.manifest))
    tree = json.load(open(args.tree)) if os.path.exists(args.tree) else []
    seen_norm = {norm(p) for p in tree if norm(p)}
    seen_norm.discard('')
    out = []
    stats = Counter()
    seen_hash = set()
    for c in man.get('candidates') or []:
        h = str(c.get('hash') or '')
        title = clean_title(c.get('title') or '')
        ext = str(c.get('ext') or '').lower().lstrip('.')
        if not h or not title or not c.get('dl'):
            stats['bad_meta'] += 1; continue
        if h in seen_hash:
            stats['dup_hash'] += 1; continue
        if ext not in ALLOWED_EXT:
            stats['bad_ext'] += 1; continue
        if not args.include_nonpdf and ext != 'pdf':
            stats['skip_nonpdf'] += 1; continue
        if NOISE_RE.search(title):
            stats['noise'] += 1; continue
        try:
            yr = int(str(c.get('year') or '0')[:4])
        except Exception:
            yr = 0
        if args.max_year and yr > args.max_year:
            stats['modern_year'] += 1; continue
        n = norm(title)
        if not n or n in seen_norm:
            stats['dup_remote_or_seen'] += 1; continue
        cat = c.get('category') or ''
        base = CAT_DST.get(cat)
        if not base:
            stats['unknown_cat'] += 1; continue
        fname = title
        if yr and str(yr) not in fname:
            fname += '（%d）' % yr
        fname += '.' + ext
        dst = base + '/' + fname
        seen_norm.add(n); seen_hash.add(h)
        out.append({
            'key': 'mlmrl-' + h,
            'hash': h,
            'title': title,
            'year': c.get('year') or '',
            'size': c.get('size') or '',
            'dl': c.get('dl') or '',
            'ext': ext,
            'category': cat,
            'query': c.get('query') or '',
            'dst': dst,
        })
        stats['queued'] += 1
        stats['cat_' + cat] += 1
    payload = {
        'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'source_manifest': os.path.basename(args.manifest),
        'source_queries': man.get('queries'),
        'source_pages': man.get('pages'),
        'candidate_count': len(man.get('candidates') or []),
        'queue_count': len(out),
        'stats': dict(stats),
        'by_category': dict(Counter(x['category'] for x in out)),
        'items': out,
    }
    os.makedirs(os.path.dirname(args.out) or '.', exist_ok=True)
    json.dump(payload, open(args.out, 'w'), ensure_ascii=False, indent=1)
    print('QUEUE_BUILT', len(out), dict(stats), 'by_cat', payload['by_category'], 'out', args.out, flush=True)


if __name__ == '__main__':
    main()
