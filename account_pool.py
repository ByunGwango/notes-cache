#!/usr/bin/env python3
"""Encrypted account pool shards stored under state/account_pool/*.enc.

Plaintext account data (email/cookies) only exists in memory after SecretBox
decryption. The encryption key is derived from HF_TOKEN, matching the key used
by the registration and merge scripts.
"""
import base64
import hashlib
import json
import os
from nacl.secret import SecretBox

KEY_PREFIX = 'zlib-acct-enc:'
SHARD_COUNT = 16
SHARD_DIR = 'state/account_pool'


def derive_key(token):
    return hashlib.sha256((KEY_PREFIX + str(token or '')).encode('utf-8')).digest()


def encrypt_json(obj, token):
    box = SecretBox(derive_key(token))
    nonce = os.urandom(SecretBox.NONCE_SIZE)
    raw = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return base64.b64encode(nonce + box.encrypt(raw, nonce).ciphertext).decode('ascii') + '\n'


def decrypt_json(text, token):
    box = SecretBox(derive_key(token))
    blob = base64.b64decode(str(text or '').strip())
    nonce, ct = blob[:SecretBox.NONCE_SIZE], blob[SecretBox.NONCE_SIZE:]
    return json.loads(box.decrypt(ct, nonce).decode('utf-8'))


def account_id(email):
    em = str(email or '').strip().lower()
    return 'acct_' + hashlib.sha256(em.encode('utf-8')).hexdigest()[:16]


def shard_index(account_key):
    return int(hashlib.md5(str(account_key).encode('utf-8')).hexdigest()[:8], 16) % SHARD_COUNT


def shard_filename(index):
    return 'pool_%02d.enc' % int(index)


def shard_path(index, base_dir=None):
    base_dir = base_dir or SHARD_DIR
    return os.path.join(base_dir, shard_filename(index))


def load_repo_pool(token=None, shard_dir=None):
    """Load all repo shards -> {opaque_id: {'email', 'cookies', 'legacy'}}."""
    token = token if token is not None else os.environ.get('HF_TOKEN', '')
    if not token:
        return {}
    base_dir = shard_dir or os.environ.get('ACCOUNT_POOL_DIR') or SHARD_DIR
    if not os.path.isdir(base_dir):
        return {}
    out = {}
    for fn in sorted(os.listdir(base_dir)):
        if not fn.endswith('.enc'):
            continue
        try:
            text = open(os.path.join(base_dir, fn), 'r', encoding='utf-8').read()
            obj = decrypt_json(text, token)
        except Exception as e:
            print('ACCOUNT_POOL_SHARD_ERR', fn, type(e).__name__, flush=True)
            continue
        accounts = obj.get('accounts') if isinstance(obj, dict) else None
        if not isinstance(accounts, dict):
            if isinstance(obj, list):
                accounts = {}
                for a in obj:
                    if isinstance(a, dict) and a.get('email') and a.get('cookies'):
                        accounts[a.get('id') or account_id(a.get('email'))] = a
            elif isinstance(obj, dict):
                accounts = obj
            else:
                continue
        for key, a in accounts.items():
            if not isinstance(a, dict) or not a.get('cookies'):
                continue
            out[str(key)] = {
                'email': a.get('email'),
                'cookies': a.get('cookies') or {},
                'legacy': a.get('legacy'),
            }
    return out
