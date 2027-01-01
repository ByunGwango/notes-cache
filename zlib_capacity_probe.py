#!/usr/bin/env python3
"""Probe z-lib account quota visibility, mirrors, and anonymous download path."""
import argparse, base64, gzip, json, os, re, sys, time, urllib.parse

for k in list(os.environ):
    if 'PROXY' in k.upper():
        os.environ.pop(k, None)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from zls_curl import CZ


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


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


def parse_cards(t):
    out = []
    for m in re.finditer(r'<z-bookcard\b(.*?)>', t, re.S):
        s = m.group(1)
        def g(k):
            mm = re.search(r'\b' + k + r'="([^"]*)"', s)
            return mm.group(1) if mm else ''
        href = g('href')
        parts = href.split('/')
        h = parts[2] if len(parts) > 2 else ''
        slug = parts[3] if len(parts) > 3 else ''
        if slug.endswith('.html'):
            slug = slug[:-5]
        out.append(dict(hash=h, dl=g('download'), ext=g('extension'), size=g('filesize'),
                        year=g('year'), title=urllib.parse.unquote(slug)))
    return out


def quota_from_home(body):
    t = body.decode('utf-8', 'ignore')
    m = re.search(r'caret-scroll__title">\s*([0-9]+)\s*/\s*([0-9]+)', t)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), t, re.sub(r'\s+', ' ', t[max(0, m.start()-180):m.end()+220])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='manifests/zlib_capacity_probe.json')
    ap.add_argument('--accounts', type=int, default=3)
    ap.add_argument('--query', default='广东党史资料')
    args = ap.parse_args()

    pool = decode_pool(os.environ.get('ZL_POOL_B64', ''))
    if not pool:
        raise SystemExit('empty pool')
    accounts = sorted(pool.items())
    res = dict(generated_at=time.strftime('%Y-%m-%d %H:%M:%S'), pool=len(pool),
               accounts=[], mirrors=[], anonymous={})

    for f, a in accounts[:args.accounts]:
        c = CZ(proxy=None)
        c.timeout = 30
        c.cookies = dict(a.get('cookies') or {})
        rec = dict(acct=f[10:-5] if f.startswith('zlib_acct_') else f[-12:])
        try:
            code, _, b = c.request('/', retry=4)
            q = quota_from_home(b)
            rec['home_code'] = code
            rec['home_len'] = len(b)
            if q:
                rec['quota'] = [q[0], q[1]]
                rec['quota_context'] = q[3]
                t = q[2]
                rec['links'] = sorted(set(re.findall(r'href="([^"]*(?:premium|donate|support|profile|upload|referral|invite|settings)[^"]*)"',
                                                     t, re.I)))[:20]
                rec['flags'] = [w for w in ('Premium', 'premium', 'unlimited', 'Unlimited',
                                            'donate', 'Donate', 'quota', 'Quota')
                                if w in t][:20]
            else:
                rec['body_snippet'] = b.decode('utf-8', 'ignore')[:300]
        except Exception as e:
            rec['error'] = repr(e)[:200]
        res['accounts'].append(rec)
        log('ACCOUNT', rec)

    # Compare quota visible on alternate mirror base URLs using first account.
    mirrors = ['https://z-lib.ms', 'https://z-lib.sk', 'https://z-lib.se',
               'https://z-lib.io', 'https://z-lib.id']
    if accounts:
        f, a = accounts[0]
        for base in mirrors:
            mrec = dict(base=base)
            try:
                c = CZ(proxy=None, base=base)
                c.timeout = 20
                c.cookies = dict(a.get('cookies') or {})
                code, _, b = c.request('/', retry=2)
                q = quota_from_home(b)
                mrec['code'] = code
                mrec['len'] = len(b)
                mrec['quota'] = [q[0], q[1]] if q else None
            except Exception as e:
                mrec['error'] = repr(e)[:200]
            res['mirrors'].append(mrec)
            log('MIRROR', mrec)

    # Try anonymous search + download path without any cookies.
    try:
        c = CZ(proxy=None)
        c.timeout = 30
        url = '/s/' + urllib.parse.quote(args.query)
        code, _, b = c.request(url, retry=4)
        rows = parse_cards(b.decode('utf-8', 'ignore')) if code == 200 else []
        anon = dict(query=args.query, search_code=code, cards=len(rows),
                    pdf_cards=[r for r in rows if (r.get('ext') or '').lower() == 'pdf'][:5])
        log('ANON_SEARCH', code, len(rows), 'pdf', len(anon['pdf_cards']))
        pdfs = [r for r in rows if (r.get('ext') or '').lower() == 'pdf']
        if pdfs:
            r = pdfs[0]
            dl = r.get('dl') or ''
            anon['chosen'] = dict(title=r.get('title'), hash=r.get('hash'), dl=dl)
            if dl:
                out = '/tmp/anon_probe.bin'
                if os.path.exists(out):
                    os.remove(out)
                code2, sz2 = c.fetch_to(dl, out)
                head = open(out, 'rb').read(64) if os.path.exists(out) else b''
                anon['download_code'] = code2
                anon['download_size'] = sz2
                anon['head_pdf'] = head.startswith(b'%PDF')
                anon['head_snippet'] = head.decode('utf-8', 'ignore')[:200]
                body_html = open(out, 'rb').read().decode('utf-8', 'ignore') if os.path.exists(out) else ''
                anon['body_text'] = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', body_html))[:800]
                log('ANON_DL', code2, sz2, anon['head_pdf'], anon['body_text'][:400])
        res['anonymous'] = anon
    except Exception as e:
        res['anonymous'] = dict(error=repr(e)[:300])
        log('ANON_ERR', repr(e)[:200])

    os.makedirs(os.path.dirname(args.out) or '.', exist_ok=True)
    json.dump(res, open(args.out, 'w'), ensure_ascii=False, indent=1)
    print('PROBE_RESULT ' + json.dumps(res, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
