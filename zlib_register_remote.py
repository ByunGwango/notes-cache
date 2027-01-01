#!/usr/bin/env python3
"""Register new z-lib accounts from GitHub Actions runner using unused Outlook tokens.

Cookies/accounts are written encrypted (SecretBox, key derived from HF_TOKEN) to a
state file committed via gh_put_state.py; plaintext credentials never enter git/logs.
"""
import argparse, base64, gzip, hashlib, imaplib, json, os, re, ssl, subprocess, sys, time
import email
from email.header import decode_header
from collections import Counter

for k in list(os.environ):
    if 'PROXY' in k.upper():
        os.environ.pop(k, None)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import zls_curl
from account_pool import load_repo_pool

PW = 'Passw0rd!2026x'


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def mask(addr):
    return 'id:' + hashlib.sha1(str(addr or '').strip().lower().encode('utf-8')).hexdigest()[:8]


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
            f = a.get('file') or a.get('filename') or ('zlib_acct_' + str(a.get('email', 'x')) + '.json')
            out[f] = a
    elif isinstance(pool, dict):
        for f, a in pool.items():
            if isinstance(a, dict):
                out[f] = a
    return out


def pool_emails(pool):
    em = set()
    for a in pool.values():
        if isinstance(a, dict) and a.get('email'):
            em.add(str(a['email']).lower())
    return em


def load_tokens(raw):
    data = gzip.decompress(base64.b64decode(raw.strip())).decode('utf-8', 'ignore')
    out = []
    for line in data.splitlines():
        p = line.strip().split('----')
        if len(p) >= 4:
            out.append(p[:4])
    out.sort(key=lambda x: x[0])
    return out


def http_json(args, timeout=40):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return json.loads(p.stdout) if p.stdout.strip() else {}
    except Exception as e:
        return {'_err': repr(e)[:120]}


def get_graph_token(cid, rt):
    data = {'grant_type': 'refresh_token', 'client_id': cid, 'refresh_token': rt,
            'scope': 'https://graph.microsoft.com/.default'}
    args = ['curl', '-4', '-s', '--max-time', '30', '-X', 'POST',
            'https://login.microsoftonline.com/consumers/oauth2/v2.0/token']
    for k, v in data.items():
        args += ['--data-urlencode', f'{k}={v}']
    return http_json(args, 40)


def graph_messages(at):
    msgs = []
    for folder in ('inbox', 'junkemail'):
        url = ('https://graph.microsoft.com/v1.0/me/mailFolders/%s/messages?$top=20'
               '&$select=id,subject,bodyPreview,receivedDateTime,from' % folder)
        j = http_json(['curl', '-4', '-s', '--max-time', '25', '-H', 'Authorization: Bearer ' + at, url], 30)
        if isinstance(j, dict):
            msgs += j.get('value', []) or []
    return msgs


def extract_code(m):
    t = (m.get('subject') or '') + '\n' + (m.get('bodyPreview') or '')
    m1 = re.search(r'(?:code|验证码|代码)\s*[:：]?\s*(\d{4,6})', t, re.I)
    if m1:
        return m1.group(1)
    m1 = re.search(r'\b(\d{4,6})\b', t)
    return m1.group(1) if m1 else None


def is_zmail(m):
    blob = ((m.get('subject') or '') + ' ' + (m.get('bodyPreview') or '') + ' ' + str(m.get('from') or '')).lower()
    return ('z-lib' in blob or 'z-library' in blob or 'confirmation code' in blob)


def get_code_from_msgs(msgs, skip_ids=None):
    best = None
    for m in msgs:
        if not is_zmail(m):
            continue
        if skip_ids and m.get('id') in skip_ids:
            continue
        cc = extract_code(m)
        if cc:
            dt = m.get('receivedDateTime') or ''
            if best is None or dt > best[0]:
                best = (dt, cc)
    return best[1] if best else None


def z_get_regpage(z):
    c, _, b = z.request('/registration?redirectUrl=/', retry=3)
    if c != 200:
        return None, c
    s = b.decode('utf-8', 'ignore')
    rx = (re.search(r"jsRXValue'\)\.value = (\d+)", s) or [None, '215'])[1]
    return rx, s


def z_login(addr, pw):
    for attempt in range(3):
        z = zls_curl.CZ(proxy=None)
        z.timeout = 30
        c, _, b = z.request('/login', retry=2)
        if c != 200:
            time.sleep(3); continue
        s = b.decode('utf-8', 'ignore')
        rx = (re.search(r"jsRXValue'\)\.value = (\d+)", s) or [None, '215'])[1]
        ck = '; '.join(f'{k}={v}' for k, v in z.cookies.items())
        hdrfile = '/tmp/zl_reg_login_hdr.txt'
        args = ['curl', '-4', '-s', '--max-time', '30', '-A', zls_curl.UA,
                '-H', 'Cookie: ' + ck, '-D', hdrfile, '-o', '/dev/null', '--data-binary',
                f'email={addr}&password={pw}&redirectUrl=&rx={rx}&action=login',
                'https://z-lib.ms/login']
        subprocess.run(args, capture_output=True)
        try:
            hdr = open(hdrfile).read()
        except Exception:
            hdr = ''
        m = re.search(r'remix_userid=(\d+)', hdr)
        kk = re.search(r'remix_userkey=([0-9a-f]+)', hdr)
        if m and kk:
            cookies = dict(z.cookies)
            cookies.update({'remix_userid': m.group(1), 'remix_userkey': kk.group(1),
                            'selectedSiteMode': 'books'})
            return cookies
        time.sleep(3)
    return None


def z_quota(cookies):
    z = zls_curl.CZ(proxy=None)
    z.timeout = 25
    z.cookies = dict(cookies)
    c, _, b = z.request('/', retry=4)
    t = b.decode('utf-8', 'ignore')
    m = re.search(r'caret-scroll__title">\s*([0-9]+)\s*/\s*([0-9]+)', t)
    if m:
        return int(m.group(1)), int(m.group(2)), z.cookies
    return None, None, z.cookies


def register_account(addr, pw, code):
    z = zls_curl.CZ(proxy=None)
    z.timeout = 30
    rx, pc = z_get_regpage(z)
    if rx is None:
        return None, 'regpage%d' % (pc or 0)
    body = (f'email={addr}&password={pw}&name=reader&rx={rx}&action=registration'
            f'&redirectUrl=&verifyCode={code}&submit=true')
    c2, _, b2 = z.request('/registration', data=body,
                          headers={'Content-Type': 'application/x-www-form-urlencoded'})
    if c2 != 200:
        return None, 'post%d' % c2
    cookies = z_login(addr, pw)
    if not cookies:
        return None, 'login'
    u, t, nc = z_quota(cookies)
    if nc:
        cookies = nc
    return {'email': addr, 'pw': pw, 'cookies': cookies}, 'ok quota=%s/%s' % (u, t)


def register_one(p, pool_emails):
    addr, pw_mail, cid, rt = p
    if addr.lower() in pool_emails:
        return None, 'in_pool'
    j = get_graph_token(cid, rt)
    if 'access_token' not in j:
        return None, 'token_' + str(j.get('error', 'fail'))[:30]
    at = j['access_token']
    old_msgs = graph_messages(at)
    old_ids = {m.get('id') for m in old_msgs}
    log('MAIL', mask(addr), 'msgs', len(old_msgs))
    tried = set()
    existing = get_code_from_msgs(old_msgs)
    if existing:
        tried.add(existing)
        acct, st = register_account(addr, PW, existing)
        if acct:
            return acct, st
    last_stage = 'start'
    for attempt in range(3):
        z = zls_curl.CZ(proxy=None)
        z.timeout = 25
        rx, pc = z_get_regpage(z)
        if rx is None:
            log('REGPAGE_FAIL', mask(addr), attempt, pc)
            last_stage = 'page%d' % (pc or 0)
            time.sleep(3); continue
        ck = '; '.join(f'{k}={v}' for k, v in z.cookies.items())
        args = ['curl', '-4', '-s', '--max-time', '30', '-A', zls_curl.UA,
                '-H', 'Cookie: ' + ck, '-H', 'X-Requested-With: XMLHttpRequest',
                '-H', 'Accept: application/json',
                '-F', 'email=' + addr, '-F', 'password=' + PW, '-F', 'name=reader',
                '-F', 'rx=' + rx, '-F', 'action=registration', '-F', 'redirectUrl=',
                'https://z-lib.ms/papi/user/verification/send-code']
        try:
            out = subprocess.run(args, capture_output=True, text=True, timeout=35).stdout
        except Exception:
            out = ''
        if 'Too many registrations' in out:
            log('SEND_TOOMANY', mask(addr), attempt)
            return None, 'too_many_reg'
        if '"success":1' not in out:
            hint = 'badjson' if not out.strip().startswith('{') else ('error' if ('error' in out.lower() or 'invalid' in out.lower()) else 'fail')
            log('SEND_FAIL', mask(addr), attempt, len(out), hint)
            last_stage = 'send_' + hint
            time.sleep(3); continue
        log('SEND_OK', mask(addr), attempt)
        got = None
        for k in range(8):
            time.sleep(4)
            msgs = graph_messages(at)
            cc = get_code_from_msgs(msgs, skip_ids=old_ids)
            if not cc:
                cc = get_code_from_msgs(msgs)
                if cc in tried:
                    cc = None
            if cc:
                got = cc; break
        if got:
            tried.add(got)
            log('CODE_GOT', mask(addr), attempt)
            acct, st = register_account(addr, PW, got)
            log('REG_TRY', mask(addr), st)
            if acct:
                return acct, st
        else:
            log('NO_MAIL_CODE', mask(addr), attempt)
            last_stage = 'nomail'
            time.sleep(2)
    return None, 'failed_' + last_stage



def decrypt_custom_accounts():
    path = 'state/custom_mail_test_enc.txt'
    if not os.path.exists(path):
        return []
    raw = open(path).read().strip()
    from nacl.secret import SecretBox
    key = hashlib.sha256(('zlib-acct-enc:' + os.environ.get('HF_TOKEN', '')).encode()).digest()
    box = SecretBox(key)
    data = base64.b64decode(raw)
    nonce = data[:SecretBox.NONCE_SIZE]
    ct = data[SecretBox.NONCE_SIZE:]
    return json.loads(box.decrypt(ct, nonce).decode('utf-8'))


def imap_connect(addr, mail_pw):
    domain = addr.split('@', 1)[1]
    last = ''
    hosts = []
    for h in ('mail.' + domain, domain, '159.195.37.180'):
        if h not in hosts:
            hosts.append(h)
    for host in hosts:
        try:
            M = imaplib.IMAP4_SSL(host, 993, ssl_context=ssl._create_unverified_context(), timeout=12)
            typ, data = M.login(addr, mail_pw)
            if typ != 'OK':
                raise RuntimeError(str(data)[:80])
            M.select('INBOX', readonly=True)
            return M
        except Exception as e:
            last = type(e).__name__ + ':' + str(e)[:100]
    raise RuntimeError('imap ' + last)


def imap_uids(M):
    typ, data = M.uid('search', None, 'ALL')
    if typ != 'OK' or not data:
        return set()
    return set((data[0] or b'').split())


def imap_message_text(M, uid):
    typ, data = M.uid('fetch', uid, '(RFC822)')
    if typ != 'OK':
        return ''
    for part in (data or []):
        if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
            msg = email.message_from_bytes(bytes(part[1]))
            subj = str(msg.get('Subject') or '')
            try:
                subj = ''.join((x[0].decode(x[1] or 'utf-8', 'ignore') if isinstance(x[0], bytes) else str(x[0])) for x in decode_header(subj))
            except Exception:
                pass
            sender = str(msg.get('From') or '')
            body = ''
            try:
                if msg.is_multipart():
                    for p in msg.walk():
                        if p.get_content_type() in ('text/plain', 'text/html'):
                            payload = p.get_payload(decode=True)
                            if payload:
                                body += payload.decode(p.get_content_charset() or 'utf-8', 'ignore')
                else:
                    payload = msg.get_payload(decode=True)
                    body = payload.decode(msg.get_content_charset() or 'utf-8', 'ignore') if payload else str(msg.get_payload())
            except Exception:
                pass
            return subj + ' ' + sender + ' ' + body
    return ''


def imap_poll_code(addr, mail_pw, old_uids, wait=36):
    for k in range(max(1, wait // 4)):
        try:
            M = imap_connect(addr, mail_pw)
            uids = imap_uids(M)
            for uid in sorted(uids - old_uids):
                txt = imap_message_text(M, uid)
                low = txt.lower()
                if ('z-lib' in low or 'z-library' in low or 'zlib' in low or 'confirmation code' in low or 'confirmation' in low):
                    mm = re.search(r'(?:code|验证码|代码|confirmation)\D{0,15}(\d{4,6})', txt, re.I) or re.search(r'\b(\d{4,6})\b', txt)
                    if mm:
                        M.logout()
                        return mm.group(1)
            M.logout()
        except Exception:
            pass
        time.sleep(4)
    return None


def imap_send_code(addr):
    z = zls_curl.CZ(proxy=None)
    z.timeout = 25
    rx, pc = z_get_regpage(z)
    if rx is None:
        return False, 'regpage%d' % (pc or 0)
    ck = '; '.join(f'{k}={v}' for k, v in z.cookies.items())
    args = ['curl', '-4', '-s', '--max-time', '35', '-A', zls_curl.UA,
            '-H', 'Cookie: ' + ck, '-H', 'X-Requested-With: XMLHttpRequest',
            '-H', 'Accept: application/json',
            '-F', 'email=' + addr, '-F', 'password=' + PW, '-F', 'name=reader',
            '-F', 'rx=' + rx, '-F', 'action=registration', '-F', 'redirectUrl=',
            'https://z-lib.ms/papi/user/verification/send-code']
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=40).stdout
    except Exception as e:
        return False, 'send_exc_' + type(e).__name__
    if 'Too many registrations' in out:
        return False, 'too_many_reg'
    if '"success":1' not in out:
        return False, 'send_fail_' + re.sub(r'\s+', ' ', out.strip())[:140]
    return True, 'SEND_OK'


def register_imap_one(addr, mail_pw, pool_emails):
    if addr.lower() in pool_emails:
        return None, 'in_pool'
    try:
        M = imap_connect(addr, mail_pw)
        old = imap_uids(M)
        M.logout()
    except Exception as e:
        return None, 'imap_fail_' + type(e).__name__
    log('IMAP_MAIL', mask(addr), 'existing', len(old))
    ok, st = imap_send_code(addr)
    safe = st.replace(addr, mask(addr))
    log('SEND_OK' if ok else 'SEND_FAIL', mask(addr), safe[:160])
    if not ok:
        return None, st.split()[0]
    code = imap_poll_code(addr, mail_pw, old, wait=36)
    if not code:
        log('NO_MAIL_CODE', mask(addr))
        return None, 'failed_nomail'
    log('CODE_GOT', mask(addr))
    acct, st2 = register_account(addr, PW, code)
    log('REG_TRY', mask(addr), st2)
    if acct:
        return acct, st2
    return None, st2


def new_temp_mail():
    url = 'https://api.internal.temp-mail.io/api/v3/email/new'
    args = ['curl', '-4', '-s', '--max-time', '60', '-X', 'POST', url,
            '-H', 'Content-Type: application/json',
            '--data-binary', '{"min_name_length":8,"max_name_length":12}']
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=70).stdout
        return json.loads(out).get('email')
    except Exception:
        return None


def temp_code(addr, max_wait=48):
    url = f'https://api.internal.temp-mail.io/api/v3/email/{addr}/messages'
    for k in range(max(1, max_wait // 4)):
        try:
            out = subprocess.run(['curl', '-4', '-s', '--max-time', '25', url],
                                 capture_output=True, text=True, timeout=30).stdout
            ms = json.loads(out)
        except Exception:
            ms = []
        for m in (ms[:5] if isinstance(ms, list) else []):
            txt = (m.get('body_text') or '') + ' ' + (m.get('body_html') or '') + ' ' + (m.get('subject') or '')
            mm = re.search(r'(?:code|验证码|代码)\D{0,8}(\d{4,6})', txt, re.I) or re.search(r'\b(\d{4,6})\b', txt)
            if mm:
                return mm.group(1)
        time.sleep(4)
    return None


def register_tempmail_one():
    addr = new_temp_mail()
    if not addr:
        return None, 'newmail'
    log('TMPMAIL', mask(addr))
    for attempt in range(3):
        z = zls_curl.CZ(proxy=None)
        z.timeout = 25
        rx, pc = z_get_regpage(z)
        if rx is None:
            log('REGPAGE_FAIL', mask(addr), attempt, pc)
            time.sleep(3); continue
        ck = '; '.join(f'{k}={v}' for k, v in z.cookies.items())
        args = ['curl', '-4', '-s', '--max-time', '40', '-A', zls_curl.UA,
                '-H', 'Cookie: ' + ck, '-H', 'X-Requested-With: XMLHttpRequest',
                '-H', 'Accept: application/json',
                '-F', 'email=' + addr, '-F', 'password=' + PW, '-F', 'name=reader',
                '-F', 'rx=' + rx, '-F', 'action=registration', '-F', 'redirectUrl=',
                'https://z-lib.ms/papi/user/verification/send-code']
        try:
            out = subprocess.run(args, capture_output=True, text=True, timeout=45).stdout
        except Exception:
            out = ''
        if 'Too many registrations' in out:
            log('SEND_TOOMANY', mask(addr), attempt)
            return None, 'too_many_reg'
        if '"success":1' not in out:
            log('SEND_FAIL', mask(addr), attempt, len(out))
            time.sleep(3); continue
        log('SEND_OK', mask(addr), attempt)
        code = temp_code(addr)
        if not code:
            log('NO_MAIL_CODE', mask(addr), attempt)
            time.sleep(2); continue
        log('CODE_GOT', mask(addr), attempt)
        acct, st = register_account(addr, PW, code)
        log('REG_TRY', mask(addr), st)
        if acct:
            return acct, st
    return None, 'failed_tempmail'

def encrypt_accounts(accounts, out_path):
    from nacl.secret import SecretBox
    from nacl.utils import random as nacl_random
    key = hashlib.sha256(('zlib-acct-enc:' + os.environ.get('HF_TOKEN', '')).encode()).digest()
    box = SecretBox(key)
    nonce = nacl_random(SecretBox.NONCE_SIZE)
    raw = json.dumps(accounts, ensure_ascii=False).encode('utf-8')
    enc = base64.b64encode(nonce + box.encrypt(raw, nonce).ciphertext).decode('ascii')
    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    with open(out_path, 'w') as f:
        f.write(enc + '\n')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit', type=int, default=1)
    ap.add_argument('--shard-index', type=int, default=0)
    ap.add_argument('--shard-count', type=int, default=1)
    ap.add_argument('--provider', default='tempmail')
    ap.add_argument('--out', default='state/new_accounts_enc/reg.txt')
    args = ap.parse_args()
    if args.shard_count < 1 or not (0 <= args.shard_index < args.shard_count):
        raise SystemExit('bad shard')
    hf_token = os.environ.get('HF_TOKEN', '')
    pool = load_repo_pool(hf_token) if hf_token else {}
    if not pool:
        pool = decode_pool(os.environ.get('ZL_POOL_B64', ''))
    emails = pool_emails(pool)
    if args.provider in ('imap', 'custom_imap'):
        accounts = decrypt_custom_accounts()
        if args.shard_count > 1:
            accounts = [a for i, a in enumerate(accounts) if i % args.shard_count == args.shard_index]
        log('ZL_REG start provider imap accounts', len(accounts), 'pool', len(pool), 'limit', args.limit, 'shard', args.shard_index, '/', args.shard_count)
        made = []; stats = Counter(); tried = 0
        for a in accounts:
            if tried >= args.limit:
                break
            addr = (a.get('email') or '').strip()
            mail_pw = a.get('mail_pw') or a.get('password') or ''
            if not addr or not mail_pw:
                continue
            if addr.lower() in emails:
                stats['in_pool'] += 1; continue
            tried += 1
            try:
                acct, st = register_imap_one(addr, mail_pw, emails)
            except Exception as e:
                acct, st = None, 'exc_' + type(e).__name__
            stats[st.split()[0]] += 1
            if acct:
                made.append(acct); emails.add(addr.lower())
                log('REG_OK', mask(addr), st)
            else:
                log('REG_MISS', mask(addr), st[:140].replace(addr, mask(addr)))
            if st == 'too_many_reg':
                break
            time.sleep(3)
        encrypt_accounts(made, args.out)
        log('ZL_REG_DONE made', len(made), 'tried', tried, dict(stats), 'out', args.out)
        return
    if args.provider == 'tempmail':
        log('ZL_REG start provider tempmail pool', len(pool), 'limit', args.limit, 'shard', args.shard_index, '/', args.shard_count)
        made = []; stats = Counter(); tried = 0
        for i in range(args.limit):
            tried += 1
            try:
                acct, st = register_tempmail_one()
            except Exception as e:
                acct, st = None, 'exc_' + type(e).__name__
            stats[st.split()[0]] += 1
            if acct:
                made.append(acct)
                log('REG_OK', mask(acct['email']), st)
            else:
                log('REG_MISS', st)
            if st == 'too_many_reg':
                break
            time.sleep(3)
        encrypt_accounts(made, args.out)
        log('ZL_REG_DONE made', len(made), 'tried', tried, dict(stats), 'out', args.out)
        return
    tokens = load_tokens(os.environ.get('ZL_OUTLOOK_TOKENS_B64', ''))
    slice_toks = [p for i, p in enumerate(tokens) if i % args.shard_count == args.shard_index]
    log('ZL_REG start pool', len(pool), 'tokens', len(tokens), 'slice', len(slice_toks),
        'shard', args.shard_index, '/', args.shard_count, 'limit', args.limit)
    made = []
    stats = Counter()
    tried = 0
    for p in slice_toks:
        if tried >= args.limit:
            break
        if p[0].lower() in emails:
            stats['in_pool'] += 1; continue
        tried += 1
        try:
            acct, st = register_one(p, emails)
        except Exception as e:
            acct, st = None, 'exc_' + type(e).__name__
        stats[st.split()[0]] += 1
        if acct:
            made.append(acct)
            emails.add(p[0].lower())
            log('REG_OK', mask(p[0]), st)
        else:
            log('REG_MISS', mask(p[0]), st)
        if st == 'too_many_reg':
            break
        time.sleep(2)
    encrypt_accounts(made, args.out)
    log('ZL_REG_DONE made', len(made), 'tried', tried, dict(stats), 'out', args.out)


if __name__ == '__main__':
    main()
