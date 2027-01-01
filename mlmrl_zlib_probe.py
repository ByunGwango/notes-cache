#!/usr/bin/env python3
"""Calibration scan: z-lib topic coverage for expanding VoiceOfML/MLMRL-Hub."""
import argparse, base64, gzip, json, os, re, sys, time, urllib.parse
from collections import Counter

for k in list(os.environ):
    if 'PROXY' in k.upper():
        os.environ.pop(k, None)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from zls_curl import CZ
from account_pool import load_repo_pool
from huggingface_hub import HfApi

CATEGORIES = {
    '马克思主义与左翼理论': [
        '马克思主义', '马克思恩格斯文集', '列宁选集', '西方马克思主义', '法兰克福学派',
        '卢森堡', '托洛茨基', '葛兰西', '阿尔都塞', '左翼理论', '马克思主义哲学',
        '科学社会主义', '国外马克思主义', '马克思主义发展史',
    ],
    '党史与革命史': [
        '中国共产党历史', '中共党史', '党史资料', '中国革命史', '共产国际与中国',
        '土地改革运动', '文化大革命史', '红卫兵', '毛泽东年谱', '毛泽东传',
        '党史人物', '革命根据地', '中国共产党组织史', '党史研究',
    ],
    '哲学与政治经济学': [
        '辩证唯物主义', '历史唯物主义', '马克思主义哲学', '政治经济学', '资本论',
        '帝国主义论', '社会主义政治经济学', '计划经济', '哲学史', '马克思主义伦理学',
        '价值形式', '经济危机', '政治经济学批判', '哲学笔记',
    ],
    '国际共运': [
        '国际共产主义运动', '共产国际', '第一国际', '第二国际', '工人运动',
        '巴黎公社', '各国共产党', '社会主义运动', '民族解放运动', '左翼运动',
        '国际工人协会', '共产党和工人党', '工人运动史', '社会主义国际',
    ],
    '苏联东欧研究': [
        '苏联史', '苏联共产党', '苏共党史', '斯大林', '托洛茨基', '赫鲁晓夫',
        '勃列日涅夫', '苏联东欧', '东欧社会主义', '波兰', '匈牙利事件', '南斯拉夫',
        '苏联档案', '苏联经济', '苏联政治', '东欧剧变',
    ],
    '稀缺版本与卷册': [
        '内部资料', '内部发行', '灰皮书', '黄皮书', '人民出版社', '商务印书馆',
        '三联书店', '外国文书籍出版局', '学习资料', '会议文件', '第一辑', '第二辑',
        '第三卷', '第四卷', '上册', '下册',
    ],
}


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def norm(s):
    s = str(s or '')
    s = re.sub(r'\.(pdf|epub|mobi|azw3|djvu|txt|chm|fb2|zip)$', '', s, flags=re.I)
    s = re.sub(r'[_ ]+[czpwdxh](_[a-z_]+)?$', '', s)
    s = re.sub(r'\s*[_\-\s]+\d{6,}\s*$', '', s)
    s = re.sub(r'[（(]\s*(?:19|20)\d{2}\s*[）)]\s*$', '', s)
    return re.sub(r'[\s\(\)（）\[\]【】\-—_·、,，.。:：;；!！?？\'"“”‘’《》<>〈〉]+', '', s).lower()


def parse_cards(t):
    out = []
    for m in re.finditer(r'<z-bookcard\b(.*?)>', t, re.S):
        s = m.group(1)
        def g(k):
            mm = re.search(r'\b' + k + r'="([^"]*)"', s)
            return mm.group(1) if mm else ''
        href = g('href'); parts = href.split('/')
        h = parts[2] if len(parts) > 2 else ''
        slug = parts[3] if len(parts) > 3 else ''
        if slug.endswith('.html'):
            slug = slug[:-5]
        out.append(dict(hash=h, dl=g('download'), ext=g('extension'), size=g('filesize'),
                        year=g('year'), title=urllib.parse.unquote(slug)))
    return out


def decode_pool(raw):
    if not raw:
        return {}
    raw = raw.strip()
    try:
        pool = json.loads(gzip.decompress(base64.b64decode(raw)).decode('utf-8'))
    except Exception:
        pool = json.loads(raw)
    out = {}
    if isinstance(pool, list):
        for a in pool:
            f = a.get('file') or ('zlib_acct_' + str(a.get('email', 'x')) + '.json')
            out[f] = a
    elif isinstance(pool, dict):
        for f, a in pool.items():
            if isinstance(a, dict):
                out[f] = a
    return {f: a for f, a in out.items() if a.get('cookies')}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='manifests/mlmrl_zlib_probe.json')
    ap.add_argument('--pages', type=int, default=2)
    ap.add_argument('--max-queries', type=int, default=0)
    ap.add_argument('--per-cat', type=int, default=0)
    args = ap.parse_args()
    token = os.environ.get('HF_TOKEN', '')
    if not token:
        raise SystemExit('HF_TOKEN missing')
    api = HfApi(token=token, endpoint=os.environ.get('HF_ENDPOINT', 'https://huggingface.co'))
    remote = api.list_repo_files('VoiceOfML/MLMRL-Hub', repo_type='dataset')
    remote_norm = {norm(p) for p in remote}
    remote_norm.discard('')
    log('MLMRL-Hub remote files', len(remote))

    pool = load_repo_pool(token)
    pool_source = 'repo_shards' if pool else ''
    if not pool:
        pool = decode_pool(os.environ.get('ZL_POOL_B64', ''))
        if pool:
            pool_source = 'secret_fallback'
    log('pool accounts', len(pool), 'source', pool_source or 'none')
    accounts = sorted(pool.items())
    ai = 0

    def fetch(q, page):
        nonlocal ai
        url = '/s/' + urllib.parse.quote(q)
        if page > 1:
            url += '&page=%d' % page
        for attempt in range(4):
            if accounts:
                f, a = accounts[ai % len(accounts)]; ai += 1
                c = CZ(proxy=None); c.timeout = 30
                c.cookies = dict(a.get('cookies') or {})
            else:
                c = CZ(proxy=None); c.timeout = 30
            try:
                code, _, b = c.request(url, retry=3)
            except Exception:
                code, b = 0, b''
            if code == 200 and b:
                return b
            time.sleep(1.5)
        return None

    queries = []
    for cat, qs in CATEGORIES.items():
        if args.per_cat and args.per_cat > 0:
            qs = qs[:args.per_cat]
        for q in qs:
            queries.append((cat, q))
    if args.max_queries and args.max_queries > 0:
        queries = queries[:args.max_queries]
    log('queries', len(queries), 'pages', args.pages)

    out = {}
    stats = Counter()
    qstats = {}
    for qi, (cat, q) in enumerate(queries, 1):
        got = 0
        for page in range(1, args.pages + 1):
            b = fetch(q, page)
            if not b:
                stats['query_fail'] += 1
                break
            rows = parse_cards(b.decode('utf-8', 'ignore'))
            if not rows:
                break
            for r in rows:
                ext = (r.get('ext') or '').lower()
                if ext not in ('pdf', 'epub', 'djvu', 'chm', 'mobi', 'azw3'):
                    stats['nonbook_ext'] += 1; continue
                title = (r.get('title') or '').strip()
                h = r.get('hash') or ''
                if not title or not h:
                    continue
                n = norm(title)
                if not n or n in remote_norm:
                    stats['dup_mlmrl_or_seen'] += 1; continue
                if h in out:
                    stats['dup_hash'] += 1; continue
                out[h] = dict(hash=h, title=title, year=r.get('year', ''), size=r.get('size', ''),
                              dl=r.get('dl', ''), ext=ext, category=cat, query=q, page=page)
                got += 1; stats['new_candidate'] += 1
                stats['cat_' + cat] += 1
            if len(rows) < 20:
                break
            time.sleep(0.3)
        qstats[q] = got
        if qi % 10 == 0 or qi == len(queries):
            log('QUERY %d/%d %s got=%d total=%d' % (qi, len(queries), q, got, len(out)))
    summary = dict(generated_at=time.strftime('%Y-%m-%d %H:%M:%S'),
                   mlmrl_files=len(remote), queries=len(queries), pages=args.pages,
                   stats=dict(stats), stats_by_category=dict(Counter(v['category'] for v in out.values())),
                   qstats=qstats, candidates=list(out.values()))
    os.makedirs(os.path.dirname(args.out) or '.', exist_ok=True)
    json.dump(summary, open(args.out, 'w'), ensure_ascii=False, indent=1)
    log('DONE candidates', len(out), dict(stats), 'by_cat', summary['stats_by_category'], 'out', args.out)
    print('PROBE_SUMMARY ' + json.dumps({k: summary[k] for k in ('mlmrl_files', 'queries', 'stats_by_category', 'stats')}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
