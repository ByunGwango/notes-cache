#!/usr/bin/env python3
import gzip, hashlib, json, os, re, subprocess, sys, time
sys.path.insert(0, '.')
from zls_curl import CZ
from account_pool import load_repo_pool
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/110 Safari/536.36'

def log(*a): print(time.strftime('%H:%M:%S'), *a, flush=True)
def label(k): return hashlib.sha1(str(k).encode()).hexdigest()[:8]

def mk(pool, key):
    c = CZ(proxy=None); c.timeout = 35; c.cookies = dict((pool[key].get('cookies') or {})); return c

def quota(c):
    try:
        code, _, b = c.request('/', retry=2)
        if code == 200:
            m = re.search(r'caret-scroll__title">\s*([0-9]+)\s*/\s*([0-9]+)', b.decode('utf-8','ignore'))
            if m: return m.group(1) + '/' + m.group(2)
            return 'no_quota_pattern'
        return 'home_http_' + str(code)
    except Exception as e:
        return 'err:' + type(e).__name__

def fetch_probe(c, dl, tag):
    url = dl if str(dl).startswith('http') else 'https://z-lib.ms/' + str(dl).lstrip('/')
    out = '/tmp/qprobe_%s.bin' % re.sub(r'[^A-Za-z0-9_.-]', '_', tag)
    codes = []
    for attempt in range(2):
        try:
            if os.path.exists(out): os.remove(out)
        except OSError: pass
        ck = '; '.join(f'{k}={v}' for k, v in c.cookies.items())
        p = subprocess.run(['curl','-sS','-L','--max-time','10','-A',UA,'-H','Cookie: '+ck,
                            '-H','Referer: https://z-lib.ms/','-o',out,'-w','%{http_code} %{size_download}',url],capture_output=True,text=True)
        info = (p.stdout or '').strip(); codes.append(info)
        sz = os.path.getsize(out) if os.path.exists(out) else 0
        head = open(out,'rb').read(200) if sz else b''
        body = open(out,'rb').read(12000) if sz else b''
        if head.startswith(b'%PDF'): return {'kind':'pdf_ok','codes':codes,'size':sz}
        if head.startswith(b'PK'): return {'kind':'zip_ok','codes':codes,'size':sz}
        if b'Daily limit reached' in body or b'download-limits-error' in body: return {'kind':'quota_limit','codes':codes,'size':sz}
        if b'Checking your browser' in body:
            try: c.solve_pow(body)
            except Exception as e: return {'kind':'pow_err','codes':codes,'err':str(e)[:60]}
            continue
        if sz and not head.lstrip().startswith(b'<'):
            return {'kind':'file_ok','codes':codes,'size':sz,'magic':head[:8].hex()}
        return {'kind':'http_'+(info.split()[0] if info else '0'),'codes':codes,'size':sz}
    return {'kind':'exhausted','codes':codes}

def main():
    pool = load_repo_pool(os.environ.get('HF_TOKEN',''))
    log('POOL', len(pool))
    # queue
    with gzip.open('queues/zongshumu.json.gz','rt',encoding='utf-8') as f: q=json.load(f)
    items=q.get('items') or q; bykey={str(x.get('key')):x for x in items}
    # state errors
    errkeys=[]; upkeys=[]
    for fn in sorted(os.listdir('state/zlib_shards')):
        if not (fn.startswith('mlmrl_') and fn.endswith('.json')): continue
        try: d=json.load(open('state/zlib_shards/'+fn,encoding='utf-8'))
        except Exception: continue
        for k,v in (d.get('done') or {}).items():
            if not (k.startswith('zsmr49-') or k.startswith('zsmr-')): continue
            if v.get('status')=='error': errkeys.append(k)
            elif v.get('status')=='uploaded': upkeys.append(k)
    log('STATE', 'error', len(errkeys), 'uploaded', len(upkeys))
    samples=[]
    for k in errkeys[:3]:
        x=bykey.get(k)
        if x and x.get('dl'): samples.append((k,x['dl'],x.get('title','')))
    if len(samples)<3:
        for k in errkeys[3:6]:
            x=bykey.get(k)
            if x and x.get('dl'): samples.append((k,x['dl'],x.get('title','')))
    log('SAMPLES', [(k, dl) for k,dl,_ in samples])
    # accounts: pool first two; find worker failing account by label; bucket14 lowest keys
    keys=list(pool.keys())
    accts=[]
    for name,k in [('probe_idx0',keys[0]),('probe_idx1',keys[1])]:
        accts.append((name,k))
    # find account matching known labels from failing logs: fd0ab241, 0362bb88, dbb7774f
    want={'fd0ab241','0362bb88','dbb7774f','0f9e79f7'}
    for k in keys:
        if label(k) in want:
            accts.append(('logfailing_'+label(k),k)); want.discard(label(k))
            if not want: break
    # worker bucket14 rem0 lowest keys (choose_account-like)
    b=sorted(k for k in keys if int(hashlib.md5(k.encode()).hexdigest()[:8],16)%14==0)
    for k in b[:2]:
        accts.append(('bucket14_'+label(k),k))
    log('ACCOUNTS', [(n,label(k)) for n,k in accts])
    qres={}
    for k,dl,title in samples:
        qres[k]=[]
        for name,ak in accts:
            c=mk(pool,ak)
            qu=quota(c)
            r=fetch_probe(c,dl,'%s_%s' % (label(ak), label(k)))
            log('QTEST',k,'dl',dl,'account',name,label(ak),'quota',qu,'kind',r['kind'],'codes',r.get('codes'))
            qres[k].append({'account':name,'label':label(ak),'quota':qu,'result':r})
    out={'pool':len(pool),'samples':samples,'accounts':[(n,label(k)) for n,k in accts],'results':qres}
    open('/tmp/queue_probe_result.json','w',encoding='utf-8').write(json.dumps(out,ensure_ascii=False,indent=1))
    log('DONE')

if __name__=='__main__': main()
