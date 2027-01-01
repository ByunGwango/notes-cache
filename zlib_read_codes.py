#!/usr/bin/env python3
"""Read latest z-lib confirmation codes for a pending hybrid batch from IMAP."""
import argparse, base64, hashlib, json, os, re, time
from nacl.secret import SecretBox
from zlib_register_remote import imap_connect, imap_uids, imap_message_text, mask

PENDING = 'state/hybrid_pending_enc.txt'

def decrypt_file(path):
    raw = open(path).read().strip()
    key = hashlib.sha256(('zlib-acct-enc:' + os.environ.get('HF_TOKEN', '')).encode()).digest()
    box = SecretBox(key)
    data = base64.b64decode(raw)
    nonce, ct = data[:SecretBox.NONCE_SIZE], data[SecretBox.NONCE_SIZE:]
    return json.loads(box.decrypt(ct, nonce).decode('utf-8'))

def encrypt_to(path, obj):
    key = hashlib.sha256(('zlib-acct-enc:' + os.environ.get('HF_TOKEN', '')).encode()).digest()
    box = SecretBox(key)
    nonce = os.urandom(SecretBox.NONCE_SIZE)
    raw = json.dumps(obj, ensure_ascii=False).encode('utf-8')
    enc = base64.b64encode(nonce + box.encrypt(raw, nonce).ciphertext).decode('ascii')
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    open(path, 'w').write(enc + '\n')

def extract_code(txt):
    m = re.search(r'(?:code|验证码|代码|confirmation)\D{0,15}(\d{4,6})', txt, re.I)
    if m:
        return m.group(1)
    m = re.search(r'\b(\d{4,6})\b', txt)
    return m.group(1) if m else None

def read_one(addr, pw):
    M = imap_connect(addr, pw)
    try:
        uids = sorted(imap_uids(M), reverse=True)
        for uid in uids:
            txt = imap_message_text(M, uid)
            low = txt.lower()
            if ('z-lib' in low or 'z-library' in low or 'zlib' in low or 'confirmation code' in low or 'confirmation' in low):
                c = extract_code(txt)
                if c:
                    return c
    finally:
        try: M.logout()
        except Exception: pass
    return None

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='state/hybrid_codes_enc.txt')
    args = ap.parse_args()
    pend = decrypt_file(PENDING)
    rid = pend.get('request_id') or ''
    accounts = pend.get('accounts') or []
    print('READ_CODES request', rid, 'accounts', len(accounts), flush=True)
    codes = {}
    for i, a in enumerate(accounts):
        addr = a.get('email') or ''
        pw = a.get('mail_pw') or ''
        try:
            c = read_one(addr, pw)
        except Exception as e:
            print('READ_FAIL', i, mask(addr), type(e).__name__, str(e)[:100], flush=True)
            c = None
        if c:
            codes[addr] = c
            print('READ_OK', i, mask(addr), 'found', flush=True)
        else:
            codes[addr] = ''
            print('READ_MISS', i, mask(addr), flush=True)
        time.sleep(0.5)
    out = {'request_id': rid, 't': time.time(), 'codes': codes}
    encrypt_to(args.out, out)
    print('READ_CODES_DONE', rid, 'got', sum(1 for v in codes.values() if v), '/', len(codes), 'out', args.out, flush=True)

if __name__ == '__main__':
    main()
