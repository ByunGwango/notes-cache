#!/usr/bin/env python3
"""Remote z-lib search worker for one 全国总书目 1949-1965 volume (GitHub Actions)."""
import argparse, gzip, hashlib, json, os, re, sys, threading, time, urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, '.')
from zls_curl import CZ
from account_pool import load_repo_pool

NONBOOK_RE = re.compile(r'(少年儿童|连环画|单幅剧照|宣传画|画辑|画册|明信片|年画|绘画|摄影|月历画|字帖|毛主席像|马克思、恩格斯、列宁、斯大林像|毛主席手书|剧照|展览图片|画片)')
NONBOOK_TITLE_RE = re.compile(r'(剧照|宣传画|年画|画册|画辑|明信片|月历画|字帖|连环画|画像|塑像|纪念章|挂图|图片|摄影|少儿|低幼|儿童读物|幼儿园|小朋友)')
BAD_TITLE_RE = re.compile(r'^(上册|下册|中册|第[一二三四五六七八九十0-9]+[册辑集卷期]|包括|本书|内部|目录|编后|前言|说明|[0-9]+)$')
ORG_RE = re.compile(r'([\u4e00-\u9fff]{2,}(?:教育局|文教局|卫生局|出版局|公安局|办事处|办公室|政治部|宣传部|政工组|教材编写组|编写组|编辑组|创作组|编译组|写作小组|领导小组|革命委员会|委员会|人民出版社|美术出版社|科学出版社|工业出版社|交通出版社|铁道出版社|卫生出版社|农业出版社|标准出版社|出版社|新华书店|书店|印刷厂|书局|剧团|京剧团|剧组|文工团|演出团|宣传队)[\u4e00-\u9fff0-9，,、·.]{0,20})$')
TARGET_YEAR = {'1949-1954': 1952, '1955': 1955, '1956': 1956, '1957': 1957, '1958': 1958,
               '1959上': 1959, '1959下': 1959, '1960': 1960, '1961': 1961, '1962': 1962,
               '1963': 1963, '1964': 1964, '1965': 1965,
               '1966-1969': 1968, '1970': 1970, '1971': 1971, '1972': 1972,
               '1973': 1973, '1974': 1974, '1975': 1975, '1976': 1976}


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
        href = g('href') or ''
        parts = href.split('/')
        h = parts[2] if len(parts) > 2 else ''
        slug = parts[3] if len(parts) > 3 else ''
        if slug.endswith('.html'):
            slug = slug[:-5]
        title = urllib.parse.unquote(slug)
        if not h or not title:
            continue
        out.append(dict(hash=h, dl=g('download'), ext=(g('extension') or '').lower(),
                        size=g('filesize'), year=g('year'), title=title))
    return out


def clean_query(t):
    t = re.sub(r'\s+', ' ', str(t or '')).strip(' |·.,，。*')
    m = ORG_RE.search(t)
    if m and m.start() >= 8:
        t2 = t[:m.start()].rstrip(' （(，,-—·.')
        if len(t2) >= 4:
            t = t2
    t = re.sub(r'[（(]\s*[）)]', '', t)
    return t.strip()


class SEARCHER:
    def __init__(self, pool, target_year):
        self.accounts = list(pool.items())
        self.target_year = target_year
        self.lock = threading.Lock()
        self.next_i = 0
        self.tls = threading.local()

    def get_cz(self):
        c = getattr(self.tls, 'cz', None)
        if c is None:
            with self.lock:
                ai = self.next_i; self.next_i += 1
            _, acct = self.accounts[ai % len(self.accounts)]
            c = CZ(proxy=None); c.timeout = 35
            c.cookies = dict(acct.get('cookies') or {})
            self.tls.cz = c
        return c

    def rotate(self):
        self.tls.cz = None

    def search(self, q):
        c = self.get_cz()
        url = '/s/' + urllib.parse.quote(q)
        for attempt in range(4):
            try:
                code, _, b = c.request(url, retry=2)
            except Exception:
                code, b = 0, b''
            if code == 200 and b:
                return b.decode('utf-8', 'ignore')
            if code in (401, 403):
                self.rotate(); c = self.get_cz()
            time.sleep(1.0 + attempt)
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--tasks', required=True)
    ap.add_argument('--volume', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--workers', type=int, default=8)
    ap.add_argument('--pool-shards', type=int, default=1)
    ap.add_argument('--pool-shard', type=int, default=0)
    args = ap.parse_args()
    vol = args.volume
    target_year = TARGET_YEAR.get(vol, 1955)
    token = os.environ.get('HF_TOKEN', '')
    pool = load_repo_pool(token)
    if not pool:
        raise SystemExit('account pool empty')
    if args.pool_shards > 1:
        sub = {}
        for k, v in pool.items():
            h = int(hashlib.md5(str(k).encode('utf-8')).hexdigest()[:8], 16)
            if h % args.pool_shards == args.pool_shard:
                sub[k] = v
        if sub:
            pool = sub
    data = json.loads(gzip.open(args.tasks, 'rt', encoding='utf-8').read())
    tasks = data['volumes'].get(vol) or []
    log('REMOTE_SEARCH', vol, 'tasks', len(tasks), 'pool', len(pool), 'workers', args.workers)
    s = SEARCHER(pool, target_year)
    out_lock = threading.Lock()
    os.makedirs(os.path.dirname(args.out) or '.', exist_ok=True)
    with gzip.open(args.out, 'wt', encoding='utf-8') as fh:
        def write_rec(r):
            with out_lock:
                fh.write(json.dumps(r, ensure_ascii=False) + '\n')
        def work(e):
            title = e.get('title') or ''
            q = clean_query(title)
            qnorm = norm(q)
            html = s.search(q)
            if not html:
                return {'idx': e.get('idx'), 'status': 'query_fail', 'volume': vol, 'title': title,
                        'path': e.get('path') or [], 'query': q}
            cards = parse_cards(html)
            seen_h = set(); matches = []
            for c in cards:
                h = c.get('hash'); ct = c.get('title') or ''
                if not h or h in seen_h: continue
                seen_h.add(h)
                cn = norm(ct)
                if not cn or not qnorm: continue
                if cn == qnorm:
                    score = 3
                elif qnorm in cn or cn in qnorm:
                    score = 2
                else:
                    continue
                try:
                    yr = int(str(c.get('year') or '')[:4])
                except Exception:
                    yr = 0
                dist = abs(yr - target_year) if yr else 999
                matches.append({'hash': h, 'title': ct, 'year': c.get('year') or '', 'ext': c.get('ext') or '',
                                'size': c.get('size') or '', 'dl': c.get('dl') or '',
                                'score': score, 'year_dist_1970': dist})
            matches.sort(key=lambda x: (-x['score'], x['year_dist_1970'], x['title']))
            matches = matches[:12]
            return {'idx': e.get('idx'), 'status': 'found' if matches else 'no_match', 'volume': vol,
                    'title': title, 'path': e.get('path') or [], 'query': q,
                    'match_count': len(matches), 'matches': matches}
        t0 = time.time(); done_n = 0; found_n = 0
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [ex.submit(work, e) for e in tasks]
            for fu in as_completed(futs):
                try:
                    r = fu.result()
                except Exception as exn:
                    log('TASK_ERR', type(exn).__name__, str(exn)[:120]); continue
                write_rec(r)
                done_n += 1
                if r.get('status') == 'found': found_n += 1
                if done_n % 25 == 0 or done_n == len(tasks):
                    el = time.time() - t0
                    log('PROGRESS', done_n, '/', len(tasks), 'found', found_n,
                        'rate=%.2f/s' % (done_n / max(el, 1)),
                        'eta_min=%.1f' % ((len(tasks) - done_n) / max(done_n / max(el, 1), 0.001) / 60))
    log('REMOTE_SEARCH_DONE', vol, done_n, 'found', found_n, 'sec', round(time.time() - t0, 1))


if __name__ == '__main__':
    main()
