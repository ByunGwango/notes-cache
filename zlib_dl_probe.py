import os, sys, json, re, time, subprocess, urllib.parse, hashlib, tempfile
for k in list(os.environ):
    if 'PROXY' in k.upper():
        os.environ.pop(k, None)
sys.path.insert(0, '.')
from zls_curl import CZ, UA

raw = os.environ.get('ZL_ACCOUNT_JSON', '')
if not raw:
    print('NO_ACCOUNT_SECRET', flush=True)
    raise SystemExit(2)
j = json.loads(raw)
c = CZ(proxy=None)
c.timeout = 30
c.cookies = dict(j.get('cookies', {}))
print('ACCOUNT', (j.get('email') or '')[:40], 'cookies', len(c.cookies), flush=True)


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


q = '电工学'
code, _, b = c.request('/s/' + urllib.parse.quote(q) + '?yearFrom=1949&yearTo=1976', retry=5)
txt = (b or b'').decode('utf-8', 'ignore')
rows = parse_cards(txt)
print('SEARCH code', code, 'len', len(b or b''), 'rows', len(rows), flush=True)
pdfs = []
for r in rows:
    if (r.get('ext') or '').lower() != 'pdf' or not r.get('dl'):
        continue
    try:
        yr = int(str(r.get('year') or '').strip())
    except Exception:
        yr = 0
    if not (1949 <= yr <= 1976):
        continue
    m = re.match(r'([\d.]+)\s*([KMG]?B)', r.get('size') or '')
    sz = 0
    if m:
        mult = {'B': 1, 'KB': 1024, 'MB': 1024**2, 'GB': 1024**3}.get(m.group(2), 1)
        sz = float(m.group(1)) * mult
    pdfs.append((sz, r))
pdfs.sort(key=lambda x: x[0])
print('PDF candidates', len(pdfs), [(r.get('year'), r.get('size'), r.get('title', '')[:40]) for _, r in pdfs[:5]], flush=True)
if not pdfs:
    raise SystemExit(3)


def fetch_pdf(r, out):
    dl = r['dl']
    url = dl if dl.startswith('http') else 'https://z-lib.ms' + dl
    for attempt in range(5):
        if os.path.exists(out):
            os.remove(out)
        ck = '; '.join(f'{k}={v}' for k, v in c.cookies.items())
        cmd = ['curl', '-s', '-L', '--max-time', '300', '-A', UA,
               '-H', 'Cookie: ' + ck, '-H', 'Referer: https://z-lib.ms/',
               '-o', out, '-w', '%{http_code} %{size_download}', url]
        p = subprocess.run(cmd, capture_output=True, text=True)
        info = p.stdout.strip()
        sz = os.path.getsize(out) if os.path.exists(out) else 0
        head = open(out, 'rb').read(5) if sz else b''
        print('DL attempt', attempt, info, 'head', head, flush=True)
        if head.startswith(b'%PDF'):
            return sz
        body = open(out, 'rb').read(3000) if sz else b''
        if b'Checking your browser' in body:
            c.solve_pow(open(out, 'rb').read())
            time.sleep(1)
            continue
        time.sleep(2)
    return 0

with tempfile.TemporaryDirectory() as td:
    ok = False
    for szhint, r in pdfs[:5]:
        out = os.path.join(td, 'probe.pdf')
        print('TRY', r.get('year'), r.get('size'), r.get('title', '')[:60], r.get('dl', '')[:40], flush=True)
        sz = fetch_pdf(r, out)
        if not sz:
            continue
        try:
            from pypdf import PdfReader
            pages = len(PdfReader(out).pages)
        except Exception as e:
            print('PDF VERIFY ERR', type(e).__name__, str(e)[:120], flush=True)
            continue
        h = hashlib.sha256(open(out, 'rb').read()).hexdigest()
        print('SUCCESS_DL', r.get('title', '')[:60], 'size', sz, 'pages', pages, 'sha256', h[:16], flush=True)
        ok = True
        break
    if not ok:
        print('NO_SUCCESS', flush=True)
        raise SystemExit(4)
