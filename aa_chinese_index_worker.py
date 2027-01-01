#!/usr/bin/env python3
"""Build a compact Chinese Anna torrent file index on GitHub Actions and match it to 3-library targets."""
import concurrent.futures, gzip, json, os, re, subprocess, sys, tempfile, time
import requests
try:
    import ahocorasick
except Exception:
    ahocorasick = None

MANIFEST = 'manifests/aa_chinese_torrents.json'
WORK = tempfile.mkdtemp(prefix='aa-cn-index-')
GATEWAYS = [
    'https://ipfs.io/ipfs/{cid}',
    'https://ipfs.io/ipfs/{cid}?download=1',
    'https://dweb.link/ipfs/{cid}',
    'https://dweb.link/ipfs/{cid}?download=1',
    'https://{cid}.ipfs.dweb.link/',
    'https://gateway.pinata.cloud/ipfs/{cid}',
    'https://ipfs.filebase.io/ipfs/{cid}',
    'https://{cid}.ipfs.w3s.link/',
    'https://cloudflare-ipfs.com/ipfs/{cid}',
    'https://cf-ipfs.com/ipfs/{cid}',
    'https://gateway.lighthouse.storage/ipfs/{cid}',
    'https://ipfs.eth.aragon.network/ipfs/{cid}',
    'https://4everland.io/ipfs/{cid}',
    'https://flk-ipfs.xyz/ipfs/{cid}',
    'https://ipfs.runfission.com/ipfs/{cid}',
    'https://ipfs.leodev.xyz/ipfs/{cid}',
]
AA_HOSTS = ['annas-archive.gd','annas-archive.se','annas-archive.li','annas-archive.org','annas-archive.gs','annas-archive.rocks','annas-archive.is']
HEADERS = {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36', 'Accept': '*/*'}

def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)

def bdecode(data):
    def dec(i):
        c = data[i:i+1]
        if c == b'i':
            j = data.index(b'e', i); return int(data[i+1:j]), j+1
        if c == b'l':
            i += 1; out=[]
            while data[i:i+1] != b'e':
                v, i = dec(i); out.append(v)
            return out, i+1
        if c == b'd':
            i += 1; out={}
            while data[i:i+1] != b'e':
                k, i = dec(i); v, i = dec(i); out[k]=v
            return out, i+1
        if c.isdigit():
            j = data.index(b':', i); n=int(data[i:j]); j+=1
            return data[j:j+n], j+n
        raise ValueError('bad bencode at %d' % i)
    v, _ = dec(0); return v

def norm(s):
    s = str(s or '')
    s = re.sub(r'\.(pdf|epub|mobi|azw3|djvu)$', '', s, flags=re.I)
    return re.sub(r'[^0-9a-zA-Z\u4e00-\u9fff]+', '', s).lower()

def _probe_one(label, u):
    try:
        r = requests.get(u, headers=HEADERS, timeout=(6, 18), stream=True)
        head = r.raw.read(64, decode_content=True)
        ok = r.status_code == 200 and head[:1] in (b'd', b'l')
        snippet = ''
        if not ok:
            try:
                r.raw.decode_content = True
                snippet = r.raw.read(160).decode('utf-8','replace').replace('\n',' ')[:140]
            except Exception: pass
        log('PROBE', label, r.status_code, len(head), ok, snippet)
        r.close()
        return ok
    except Exception as e:
        log('PROBE_ERR', label, type(e).__name__, str(e)[:90])
        return False

def probe_source(t):
    from urllib.parse import urlparse
    cands=[]
    orig=t.get('url') or ''
    if orig:
        pr=urlparse(orig)
        for h in AA_HOSTS:
            cands.append(('url', h, pr.scheme+'://'+h+pr.path))
    cid=t.get('ipfs_cid')
    if cid:
        for gi,g in enumerate(GATEWAYS):
            cands.append(('ipfs', g, g.format(cid=cid)))
    found=[None]
    def run(c):
        typ,val,url=c
        if found[0]: return
        if _probe_one(val.split('/')[2] if '://' in val else val, url):
            found[0]=(typ,val)
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        futs=[ex.submit(run,c) for c in cands]
        for f in concurrent.futures.as_completed(futs):
            try: f.result()
            except Exception: pass
            if found[0]: break
    if found[0]:
        return found[0]
    return (None,None)

def fetch_one(t, src_type, src_val):
    if src_type == 'url':
        urls = [src_val, t.get('url')]
    else:
        cid = t.get('ipfs_cid')
        urls = [src_val.format(cid=cid)] + [g.format(cid=cid) for g in GATEWAYS]
    urls = [u for u in urls if u]
    seen=set(); urls=[u for u in urls if not (u in seen or seen.add(u))]
    for u in urls:
        for attempt in range(3):
            try:
                r = requests.get(u, headers=HEADERS, timeout=(8, 45))
                if r.status_code == 200 and r.content[:1] in (b'd', b'l'):
                    return r.content
                log('FETCH bad', t.get('btih','')[:8], u.split('/')[2], r.status_code, len(r.content))
            except Exception as e:
                log('FETCH err', t.get('btih','')[:8], u.split('/')[2], type(e).__name__, str(e)[:80])
            time.sleep(2 + attempt*2)
    return None

def parse_torrent(data, t):
    info = bdecode(data).get(b'info', {})
    rows=[]
    if b'files' in info:
        for idx, f in enumerate(info[b'files'], 1):
            parts=[x.decode('utf-8','replace') for x in f.get(b'path', [])]
            rows.append((t['btih'], idx, '/'.join(parts), int(f.get(b'length',0))))
    else:
        nm=info.get(b'name', b'file').decode('utf-8','replace')
        rows.append((t['btih'], 1, nm, int(info.get(b'length',0))))
    return rows

def download_4gb_and_extract(manifest, tdir):
    log('FALLBACK 4GB start')
    zpath=os.path.join(WORK,'aa-torrents_20260513.7z')
    urls=[
      'https://ia801402.us.archive.org/22/items/aa-torrents-20260513/aa-torrents_20260513.7z',
      'https://ia601402.us.archive.org/22/items/aa-torrents-20260513/aa-torrents_20260513.7z',
      'https://archive.org/download/aa-torrents-20260513/aa-torrents_20260513.7z',
    ]
    ok=False
    for u in urls:
        log('4GB try', u)
        p=subprocess.run(['curl','-4','-L','--fail','--retry','4','--retry-delay','5','--connect-timeout','20','--max-time','1800','-o',zpath,u])
        if p.returncode==0 and os.path.getsize(zpath)>1000000:
            ok=True; break
    if not ok:
        log('HTTP 4GB failed -> try IA archive torrent via BT')
        iturl='https://archive.org/download/aa-torrents-20260513/aa-torrents-20260513_archive.torrent'
        try:
            tfile=os.path.join(WORK,'ia_archive.torrent')
            cp=subprocess.run(['curl','-4','-L','--fail','--retry','3','--max-time','90','-o',tfile,iturl])
            log('BT archive torrent curl rc', cp.returncode, os.path.getsize(tfile) if os.path.exists(tfile) else -1)
            if cp.returncode==0 and os.path.getsize(tfile)>10000:
                raw=open(tfile,'rb').read()
                log('BT raw head', raw[:24])
                top=bdecode(raw)
                log('BT top keys', [str(k)[:30] for k in list(top)[:8]])
                info=top.get(b'info',{})
                flist=info.get(b'files') or []
                log('BT info keys', [str(k)[:30] for k in list(info)[:8]], 'flist', len(flist))
                target_idx=None
                for i,f in enumerate(flist,1):
                    nm=b'/'.join(f.get(b'path',[])).decode('utf-8','replace')
                    if nm.endswith('aa-torrents_20260513.7z'):
                        target_idx=i; log('BT target', i, nm, f.get(b'length')); break
                if target_idx:
                    cmd=['timeout','1500s','aria2c','--select-file=%d'%target_idx,'--seed-time=0','--file-allocation=none',
                         '--bt-stop-timeout=180','--max-tries=5','--summary-interval=30','--console-log-level=notice','--dir='+WORK,tfile]
                    log('BT aria start', ' '.join(cmd))
                    p=subprocess.run(cmd)
                    log('BT aria rc', p.returncode)
                    import glob
                    cands=[zpath]+glob.glob(os.path.join(WORK,'**','aa-torrents_20260513.7z'),recursive=True)
                    for c in cands:
                        if os.path.exists(c) and os.path.getsize(c)>1000000:
                            zpath=c; ok=True; log('BT got', c, os.path.getsize(c)); break
        except Exception as e:
            log('BT fallback err', repr(e)[:180])
    if not ok:
        raise RuntimeError('4GB pack download failed')
    paths=[t.get('archive_path') for t in manifest if t.get('archive_path')]
    subprocess.run(['7z','x','-y','-o'+tdir,zpath]+paths, check=False)
    log('FALLBACK extract done', len(os.listdir(tdir)))

def load_targets():
    targets=[]
    def add(t, repo=''):
        if not isinstance(t, dict): return
        title=t.get('title') or t.get('name') or ''
        dst=t.get('dst') or t.get('path') or t.get('out') or ''
        n=norm(title or os.path.basename(dst))
        if len(n) >= 5:
            targets.append({'title':title, 'dst':dst, 'repo':repo, 'norm':n})
    try:
        d=json.load(open('manifests/aa_targets.json'))
        items=d.get('targets') if isinstance(d,dict) else d
        for t in items or []:
            add(t, t.get('repo','') if isinstance(t,dict) else '')
    except Exception as e:
        log('targets aa err', repr(e)[:120])
    for q in ['queues/vomebook.json','queues/gpcr.json','queues/teachers.json']:
        try:
            qd=json.load(open(q))
            items=qd.get('items') if isinstance(qd,dict) else qd
            repo={'queues/vomebook.json':'VoiceOfML/VOMEBOOK','queues/gpcr.json':'VoiceOfML/GPCREducation','queues/teachers.json':'VoiceOfML/Teachers'}[q]
            for t in items or []:
                add(t, repo)
        except Exception as e:
            log('targets queue err', q, repr(e)[:120])
    # dedupe normalized title
    seen={}; out=[]
    for t in targets:
        n=t['norm']
        if n in seen: continue
        seen[n]=1; t['pid']=len(out); out.append(t)
    return out

def match_files(all_rows, targets):
    if ahocorasick is None:
        log('NO aho; exact only')
        tmap={t['norm']:t for t in targets}
        out=[]
        for b,i,p,s in all_rows:
            n=norm(os.path.basename(p))
            t=tmap.get(n)
            if t:
                out.append({'btih':b,'idx':i,'path':p,'size':s,'title':t['title'],'dst':t['dst'],'repo':t['repo'],'score':1.0,'match':t['norm']})
        return out
    A=ahocorasick.Automaton()
    for k,t in enumerate(targets):
        A.add_word(t['norm'], k)
    A.make_automaton()
    out=[]; seen=set()
    for b,i,p,s in all_rows:
        name=norm(os.path.basename(p)); full=norm(p)
        found={}
        for end,k in A.iter(full):
            pat=targets[k]['norm']
            # score by relative length to filename/full path
            ratio=len(pat)/max(1,len(name)) if pat in name else len(pat)/max(1,len(full))
            t=targets[k]
            key=(b,i,k)
            if key not in found or ratio>found[key]:
                found[key]=ratio
        for (bb,ii,kk),ratio in list(found.items())[:2]:
            if len(out) >= 80000:
                continue
            t=targets[kk]
            out.append({'btih':bb,'idx':ii,'path':p,'size':s,'title':t['title'],'dst':t['dst'],'repo':t['repo'],'score':round(ratio,3),'match':t['norm']})
    out.sort(key=lambda x:-x['score'])
    return out

def main():
    os.makedirs('state', exist_ok=True)
    md=json.load(open(MANIFEST)); manifest=md.get('torrents') if isinstance(md,dict) else md
    manifest=[t for t in manifest if t.get('btih') and (t.get('ipfs_cid') or t.get('url'))]
    log('manifest torrents', len(manifest))
    src=probe_source(manifest[0])
    log('CHOSEN source', src[0], src[1])
    got={}; failures=[]
    if src[0]:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            futs={ex.submit(fetch_one, t, src[0], src[1]): t for t in manifest}
            for fut in concurrent.futures.as_completed(futs):
                t=futs[fut]
                try: data=fut.result()
                except Exception as e: data=None
                if data:
                    got[t['btih']]=data
                    log('TORRENT_OK', t['btih'][:8], t['display_name'], len(data))
                else:
                    failures.append(t); log('TORRENT_FAIL', t['btih'][:8], t['display_name'])
    else:
        failures=list(manifest)
    if failures:
        log('individual failed', len(failures), '-> fallback 4GB')
        tdir=os.path.join(WORK,'tdir'); os.makedirs(tdir, exist_ok=True)
        try:
            download_4gb_and_extract(failures, tdir)
            for t in list(failures):
                ap=os.path.join(tdir, t.get('archive_path',''))
                if os.path.exists(ap):
                    got[t['btih']]=open(ap,'rb').read(); failures.remove(t); log('TORRENT_FROM_4GB', t['btih'][:8])
        except Exception as e:
            log('FALLBACK_FAIL', repr(e)[:200])
    all_rows=[]; tstats=[]
    for t in manifest:
        data=got.get(t['btih'])
        if not data: continue
        try:
            rows=parse_torrent(data, t)
        except Exception as e:
            log('PARSE_FAIL', t['btih'][:8], repr(e)[:120]); continue
        all_rows.extend(rows)
        tstats.append({'btih':t['btih'],'name':t.get('display_name'),'files':len(rows),'bytes':sum(r[3] for r in rows)})
    log('INDEX rows', len(all_rows), 'torrents_ok', len(tstats), 'failed', len(failures))
    idxp='state/aa_chinese_files.jsonl.gz'
    with gzip.open(idxp,'wt',encoding='utf-8',compresslevel=6) as f:
        for b,i,p,s in all_rows:
            f.write(json.dumps({'b':b,'i':i,'p':p,'s':s},ensure_ascii=False,separators=(',',':'))+'\n')
    targets=load_targets(); log('targets', len(targets))
    matches=match_files(all_rows, targets)
    log('MATCHES', len(matches))
    mp='state/aa_chinese_matches.jsonl.gz'
    with gzip.open(mp,'wt',encoding='utf-8',compresslevel=6) as f:
        for m in matches:
            f.write(json.dumps(m,ensure_ascii=False,separators=(',',':'))+'\n')
    stats={'time':time.strftime('%Y-%m-%d %H:%M:%S'),'manifest_torrents':len(manifest),'ok_torrents':len(tstats),'failed_torrents':len(failures),'files':len(all_rows),'bytes':sum(r[3] for r in all_rows),'targets':len(targets),'matches':len(matches),'files_index':idxp,'matches_index':mp,'failed':[t.get('display_name') for t in failures]}
    json.dump(stats,open('state/aa_chinese_index_stats.json','w'),ensure_ascii=False,indent=1)
    print('AA_INDEX_DONE', json.dumps(stats,ensure_ascii=False), flush=True)
    # sample names for local inspection
    for b,i,p,s in all_rows[:15]:
        print('SAMPLE', i, s, p, flush=True)

if __name__=='__main__':
    main()
