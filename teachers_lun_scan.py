#!/usr/bin/env python3
"""Scan z-lib for five-mentor '论xxx' / '关于xxx' compilations for Teachers."""
import argparse, base64, gzip, json, os, re, subprocess, sys, time, urllib.parse
from collections import Counter

for k in list(os.environ):
    if 'PROXY' in k.upper():
        os.environ.pop(k, None)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from zls_curl import CZ
from huggingface_hub import HfApi

MENTORS = ['马克思', '恩格斯', '列宁', '斯大林', '毛泽东', '毛主席']
TOPICS = ['教育', '文化', '文艺', '哲学', '历史', '军事', '经济', '社会主义',
          '阶级斗争', '党建', '民族', '国家', '和平', '外交']
GENERIC_QUERIES = [
    '马克思恩格斯论', '马克思论', '恩格斯论', '马恩论', '马恩列斯论', '马列论',
    '列宁论', '斯大林论', '毛泽东论', '毛主席论', '毛泽东同志论', '经典作家论',
    '马克思恩格斯关于', '马克思关于', '恩格斯关于', '列宁关于', '斯大林关于',
    '毛泽东关于', '毛主席关于', '马恩列斯关于', '马列关于',
]
FAILED_QUERIES = [
    '毛泽东论和平', '毛泽东论生产运动', '毛泽东论世界大战', '毛泽东论阶级斗争',
    '毛泽东论外交', '毛泽东论合作社化', '毛泽东论独立自主', '毛泽东论自力更生',
    '毛泽东论反修防修', '关于百花齐放百家争鸣', '关于生产自救', '关于西安事变',
    '毛泽东思想史',
]
FAILED_CORES = ['论和平', '论生产运动', '论世界大战', '论阶级斗争', '论外交',
                '论合作社化', '论独立自主', '论自力更生', '论反修防修',
                '关于百花齐放百家争鸣', '关于生产自救', '关于西安事变', '毛泽东思想史']
TOPIC_PATTERNS = {
    '马克思': ['教育', '文艺', '哲学', '历史', '军事', '经济', '民族', '国家'],
    '恩格斯': ['教育', '文艺', '哲学', '历史', '军事', '经济', '民族', '国家'],
    '列宁': ['教育', '文艺', '哲学', '历史', '军事', '经济', '民族', '党建'],
    '斯大林': ['教育', '文化', '文艺', '哲学', '历史', '军事', '经济', '社会主义'],
    '毛泽东': ['教育', '文化', '和平', '外交', '阶级斗争', '经济', '军事', '哲学'],
    '毛主席': ['教育', '文化', '文艺', '哲学', '历史', '军事', '经济', '阶级斗争'],
}
TOPIC_QUERIES = ['%s论%s' % (m, t) for m, ts in TOPIC_PATTERNS.items() for t in ts]

BAD_RE = re.compile(r'词典|辞典|手册|教程|指南|概论|导论|评传|述评|探析|探微|思考|启示|'
                    r'当代价值|年谱|传记|期刊|杂志|全集|选集|文库|丛书|诗集|小说|连环画|'
                    r'试题|题库|教材|课本|大纲|学习辅导|研究|论文集|研讨|纪念|学术|思想|理论|'
                    r'讲话|辅导|学习|体会|心得|读本|资料|邓小平|江泽民|胡锦涛|习近平')
MENTOR_RE = re.compile(r'马克思恩格斯|马克思|恩格斯|马恩列斯|马恩|马列|列宁|斯大林|毛泽东同志|毛泽东|毛主席|经典作家|导师')
LUN_RE = re.compile(r'论|关于|谈|说|论述|言论|语录|摘编|指示|批语|书信|讲话|谈话|文章|文献|文选')


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def norm(s):
    s = os.path.basename(str(s or ''))
    s = re.sub(r'\.(pdf|djvu|epub|mobi|azw3)$', '', s, flags=re.I)
    s = re.sub(r'[（(]\s*(?:19|20)\d{2}\s*[）)]$', '', s)
    return re.sub(r'[^0-9a-zA-Z\u4e00-\u9fff]+', '', s).lower()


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
        if slug.endswith('.html'): slug = slug[:-5]
        out.append(dict(hash=h, dl=g('download'), ext=g('extension'), size=g('filesize'),
                        year=g('year'), title=urllib.parse.unquote(slug)))
    return out


def decode_pool(raw):
    if not raw:
        return {}
    raw = raw.strip()
    try:
        data = gzip.decompress(base64.b64decode(raw))
        pool = json.loads(data.decode('utf-8'))
    except Exception:
        pool = json.loads(raw)
    out = {}
    if isinstance(pool, list):
        for a in pool:
            f = a.get('file') or ('zlib_acct_' + str(a.get('email', 'x')) + '.json')
            out[f] = a
    elif isinstance(pool, dict):
        for f, a in pool.items():
            if isinstance(a, dict): out[f] = a
    return {f: a for f, a in out.items() if a.get('cookies')}


def mentor_of(title):
    t = title
    has_me = ('马克思' in t or '恩格斯' in t or '马恩' in t)
    has_other = ('列宁' in t or '斯大林' in t or '毛泽东' in t or '毛主席' in t or '马列' in t)
    if has_me and has_other: return '综合'
    if has_me: return 'A1'
    if '列宁' in t: return 'A2'
    if '斯大林' in t: return 'A3'
    if '毛泽东' in t or '毛主席' in t: return 'A4'
    return '综合'


def accept_title(title, q):
    t = str(title or '').strip()
    if not t:
        return False
    if BAD_RE.search(t):
        return False
    if any(c in t for c in FAILED_CORES):
        return True
    if MENTOR_RE.search(t) and re.search(r'(?:论|关于|谈|说)', t) and re.search(
            r'(?:马克思恩格斯|马克思|恩格斯|马恩列斯|马恩|马列|列宁|斯大林|毛泽东同志|毛泽东|毛主席|经典作家|导师)[^。；，,]{0,35}(?:论|关于|谈|说)', t):
        return True
    if q in FAILED_QUERIES and LUN_RE.search(t):
        return True
    # explicit mentor+topic query may return title starting with 论xxx without mentor name
    for m in MENTORS:
        if q.startswith(m + '论'):
            if t.startswith('论') or t.startswith('关于'):
                return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='manifests/teachers_lun_candidates.json')
    ap.add_argument('--max-queries', type=int, default=0)
    ap.add_argument('--pages', type=int, default=2)
    args = ap.parse_args()
    pool = decode_pool(os.environ.get('ZL_POOL_B64', ''))
    if not pool:
        raise SystemExit('empty account pool')
    log('pool accounts', len(pool))
    token = os.environ.get('HF_TOKEN', '')
    remote_files = []
    if token:
        api = HfApi(token=token, endpoint=os.environ.get('HF_ENDPOINT', 'https://huggingface.co'))
        try:
            remote_files = api.list_repo_files('VoiceOfML/Teachers', repo_type='dataset')
            log('remote Teachers files', len(remote_files))
        except Exception as e:
            log('remote list err', repr(e)[:160])
    remote_norm = {norm(p) for p in remote_files}
    remote_norm.discard('')
    remote_base = {os.path.basename(p) for p in remote_files}

    queries = FAILED_QUERIES + GENERIC_QUERIES + TOPIC_QUERIES
    if args.max_queries and args.max_queries > 0:
        queries = queries[:args.max_queries]
    log('queries', len(queries), 'pages', args.pages)

    out = {}
    if os.path.exists(args.out):
        try:
            for x in json.load(open(args.out)):
                if x.get('hash'): out[x['hash']] = x
        except Exception:
            pass
    seen_norm = {norm(x.get('title', '')) for x in out.values()}
    accounts = sorted(pool.items())
    ai = 0
    stats = Counter()

    def fetch(query, page):
        nonlocal ai
        url = '/s/' + urllib.parse.quote(query)
        if page > 1:
            url += '&page=%d' % page
        for attempt in range(min(4, len(accounts))):
            f, a = accounts[ai % len(accounts)]
            ai += 1
            c = CZ(proxy=None)
            c.timeout = 30
            c.cookies = dict(a.get('cookies') or {})
            try:
                code, _, b = c.request(url, retry=3)
            except Exception as e:
                code, b = 0, b''
            if code == 200 and b:
                return b
            log('FETCH_FAIL', query, 'page', page, 'code', code, 'acct', f[-10:])
            time.sleep(2)
        return None

    for qi, q in enumerate(queries, 1):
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
                if (r.get('ext') or '').lower() != 'pdf' or not r.get('hash'):
                    continue
                title = (r.get('title') or '').strip()
                if not title or not accept_title(title, q):
                    continue
                h = r['hash']
                if h in out:
                    continue
                n = norm(title)
                if n in seen_norm or n in remote_norm or title in remote_base:
                    stats['dup_remote_or_seen'] += 1
                    continue
                year = ''
                try: year = int(str(r.get('year') or '').strip())
                except Exception: year = ''
                out[h] = dict(hash=h, title=title, year=year, size=r.get('size', ''),
                              dl=r.get('dl', ''), ext='pdf', q=q, page=page,
                              mentor=mentor_of(title))
                seen_norm.add(n); got += 1; stats['new_candidate'] += 1
            if len(rows) < 20:
                break
            time.sleep(0.5)
        os.makedirs(os.path.dirname(args.out) or '.', exist_ok=True)
        tmp = args.out + '.tmp'
        json.dump(list(out.values()), open(tmp, 'w'), ensure_ascii=False)
        os.replace(tmp, args.out)
        log('QUERY %d/%d %s got=%d total=%d' % (qi, len(queries), q, got, len(out)))
        time.sleep(0.3)
    log('DONE total', len(out), dict(stats), 'out', args.out)


if __name__ == '__main__':
    main()
