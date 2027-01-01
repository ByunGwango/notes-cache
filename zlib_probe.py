import os, sys, json, re, urllib.parse
for k in list(os.environ):
    if 'PROXY' in k.upper():
        os.environ.pop(k, None)
sys.path.insert(0, '.')
from zls_curl import CZ
raw = os.environ.get('ZL_ACCOUNT_JSON', '')
if not raw:
    print('NO_ACCOUNT_SECRET', flush=True)
    raise SystemExit(2)
j = json.loads(raw)
c = CZ(proxy=None)
c.timeout = 30
c.cookies = dict(j.get('cookies', {}))
print('ACCOUNT', j.get('email', '')[:40], 'cookies', len(c.cookies), flush=True)
for path in ['/', '/s/' + urllib.parse.quote('电工学') + '?yearFrom=1949&yearTo=1976']:
    try:
        code, _, b = c.request(path, retry=5)
        t = (b or b'').decode('utf-8', 'ignore')
        cards = len(re.findall(r'<z-bookcard\b', t))
        print('PATH', path[:80], 'code', code, 'len', len(b or b''), 'cards', cards, 'challenge', ('Checking your browser' in t), flush=True)
    except Exception as e:
        print('PATH', path[:80], 'ERR', type(e).__name__, str(e)[:160], flush=True)
