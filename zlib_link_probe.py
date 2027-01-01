#!/usr/bin/env python3
"""Probe z-lib /dl token binding: same session/account vs different account/runner."""
import argparse, hashlib, json, os, re, subprocess, sys, time, urllib.parse

sys.path.insert(0, '.')
from zls_curl import CZ
from account_pool import load_repo_pool
from zsm_search_worker import parse_cards

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/110 Safari/536.36'
QUERIES = ['趣味代数学', '煤矿开采', '物理学的进化', '代数']


def mask(key):
    return 'acct:' + hashlib.sha256(str(key).encode()).hexdigest()[:8]


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def mk(pool, idx):
    key, acct = list(pool.items())[idx]
    c = CZ(proxy=None)
    c.timeout = 35
    c.cookies = dict(acct.get('cookies') or {})
    return key, c


def fetch_probe(c, dl, tag):
    url = dl if str(dl).startswith('http') else 'https://z-lib.ms/' + str(dl).lstrip('/')
    out = '/tmp/probe_%s.bin' % re.sub(r'[^A-Za-z0-9_.-]', '_', tag)
    codes = []
    for attempt in range(3):
        try:
            if os.path.exists(out):
                os.remove(out)
        except OSError:
            pass
        ck = '; '.join(f'{k}={v}' for k, v in c.cookies.items())
        cmd = ['curl', '-sS', '-L', '--max-time', '15', '-A', UA,
               '-H', 'Cookie: ' + ck, '-H', 'Referer: https://z-lib.ms/',
               '-o', out, '-w', '%{http_code} %{size_download}', url]
        p = subprocess.run(cmd, capture_output=True, text=True)
        info = (p.stdout or '').strip()
        codes.append(info)
        sz = os.path.getsize(out) if os.path.exists(out) else 0
        head = open(out, 'rb').read(200) if sz else b''
        if head.startswith(b'%PDF'):
            return {'kind': 'pdf_ok', 'codes': codes, 'size': sz}
        if head.startswith(b'PK'):
            return {'kind': 'zip_ok', 'codes': codes, 'size': sz}
        body = open(out, 'rb').read(12000) if sz else b''
        if b'Daily limit reached' in body or b'download-limits-error' in body:
            return {'kind': 'quota_limit', 'codes': codes, 'size': sz}
        if b'Checking your browser' in body:
            try:
                c.solve_pow(body)
            except Exception as e:
                return {'kind': 'pow_error', 'codes': codes, 'size': sz, 'err': str(e)[:80]}
            time.sleep(1)
            continue
        if sz and not head.lstrip().startswith(b'<'):
            return {'kind': 'file_ok', 'codes': codes, 'size': sz, 'magic': head[:8].hex()}
        if sz and b'Downloading' in body:
            return {'kind': 'html_downloading', 'codes': codes, 'size': sz}
        return {'kind': 'http_' + (info.split()[0] if info else '0'), 'codes': codes, 'size': sz}
    return {'kind': 'exhausted', 'codes': codes}


def do_search(s, query):
    url = '/s/' + urllib.parse.quote(query)
    code, _, b = s.request(url, retry=3)
    if code != 200 or not b:
        return None, {'search_code': code, 'search_len': len(b or b'')}
    cards = parse_cards(b.decode('utf-8', 'ignore'))
    cand = [x for x in cards if x.get('dl') and x.get('hash')]
    if not cand:
        return None, {'search_code': code, 'cards': len(cards), 'no_dl_card': True}
    pdf = [x for x in cand if x.get('ext') == 'pdf']
    pick = (pdf or cand)[0]
    return pick, {'search_code': code, 'cards': len(cards)}


def mode_search(args):
    pool = load_repo_pool(os.environ.get('HF_TOKEN', ''))
    log('POOL', len(pool))
    if len(pool) < 3:
        raise SystemExit('pool too small')
    results = []
    for qi, q in enumerate(QUERIES[:args.n]):
        ka, ca = mk(pool, 0)
        pick, meta = do_search(ca, q)
        rec = {'query': q, 'search_acct': mask(ka), 'search_meta': meta, 'account_indices': [0, 1]}
        if not pick:
            rec['error'] = 'no_card'; results.append(rec); log('SEARCH_MISS', q, meta); continue
        dl = pick['dl']
        rec.update({'dl': dl, 'hash': pick.get('hash'), 'ext': pick.get('ext'),
                    'title': pick.get('title'), 'year': pick.get('year')})
        # 1) same CZ object/session that searched
        r1 = fetch_probe(ca, dl, 'same_session_%d' % qi)
        # 2) same account, fresh cookies/CZ
        _, ca2 = mk(pool, 0)
        r2 = fetch_probe(ca2, dl, 'same_acct_fresh_%d' % qi)
        # 3) different account, fresh CZ
        kb, cb = mk(pool, 1)
        r3 = fetch_probe(cb, dl, 'other_acct_%d' % qi)
        rec['tests'] = {'same_session': r1, 'same_acct_fresh': r2,
                        'other_acct': r3, 'other_acct_label': mask(kb)}
        results.append(rec)
        log('RESULT', q, 'dl', dl, 'ext', rec['ext'],
            'same_session', r1['kind'], 'same_acct_fresh', r2['kind'],
            'other_acct', r3['kind'])
        time.sleep(1)
    out = {'mode': 'search', 'results': results, 'time': time.strftime('%F %T')}
    open(args.out, 'w', encoding='utf-8').write(json.dumps(out, ensure_ascii=False, indent=1))
    log('WROTE', args.out)


def mode_cross(args):
    pool = load_repo_pool(os.environ.get('HF_TOKEN', ''))
    log('POOL', len(pool))
    data = json.load(open(args.infile, encoding='utf-8'))
    results = []
    for i, rec in enumerate(data.get('results') or []):
        if not rec.get('dl'):
            continue
        ia, ib = rec.get('account_indices') or [0, 1]
        ka, ca = mk(pool, ia)
        kb, cb = mk(pool, ib)
        r1 = fetch_probe(ca, rec['dl'], 'cross_same_acct_%d' % i)
        r2 = fetch_probe(cb, rec['dl'], 'cross_other_acct_%d' % i)
        results.append({'query': rec['query'], 'dl': rec['dl'],
                        'cross_same_account': r1, 'cross_other_account': r2})
        log('CROSS', rec['query'], 'dl', rec['dl'],
            'same_account_other_runner', r1['kind'],
            'other_account_other_runner', r2['kind'])
    # sanity: search + immediate fetch in this runner
    try:
        ka, ca = mk(pool, 0)
        pick, meta = do_search(ca, QUERIES[0])
        if pick:
            r = fetch_probe(ca, pick['dl'], 'cross_sanity_same_runner')
            log('SANITY', 'search+fetch same runner', pick['dl'], r['kind'])
            results.append({'query': QUERIES[0], 'sanity_same_runner': r,
                            'dl': pick['dl'], 'search_meta': meta})
        else:
            log('SANITY_NO_CARD', meta)
    except Exception as e:
        log('SANITY_ERR', type(e).__name__, str(e)[:120])
    out = {'mode': 'cross', 'results': results, 'time': time.strftime('%F %T')}
    open(args.out, 'w', encoding='utf-8').write(json.dumps(out, ensure_ascii=False, indent=1))
    log('WROTE', args.out)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='mode', required=True)
    s = sub.add_parser('search'); s.add_argument('--out', required=True); s.add_argument('--n', type=int, default=4)
    c = sub.add_parser('cross'); c.add_argument('--in', dest='infile', required=True); c.add_argument('--out', required=True)
    args = ap.parse_args()
    if args.mode == 'search':
        mode_search(args)
    else:
        mode_cross(args)


if __name__ == '__main__':
    main()
