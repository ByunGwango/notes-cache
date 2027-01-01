#!/usr/bin/env python3
"""Duxiu duxiu_files -> GPCR expansion worker (partial BitTorrent block download)."""
import argparse, collections, glob, hashlib, json, os, random, re, shutil, socket, struct, subprocess, sys, tempfile, threading, time, urllib.parse
from huggingface_hub import HfApi, CommitOperationAdd

BLOCK = 16384
TRACKERS = [('tracker.opentrackr.org',1337),('open.stealth.si',80),('tracker.torrent.eu.org',451),
            ('explodie.org',6969),('tracker.dler.org',6969),('tracker.qu.ax',6969),
            ('tracker.moeking.me',6969),('tracker2.dler.org',80),('tracker-udp.gbitt.info',80),
            ('tracker.ololosh.space',6969),('tracker.lebu.xyz',6969),('tracker.bitsearch.to',1337),
            ('9.rarbg.to',2710),('tracker.internetwarriors.net',1337),('tracker.cyberia.is',6969),
            ('tracker.birkenwald.de',6969),('tracker.pirateparty.gr',6969),
            ('tracker.tiny-vps.com',6969),('tracker.openbittorrent.com',6969)]

def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)

def bdecode(data):
    idx=0
    def dec():
        nonlocal idx
        c=data[idx:idx+1]
        if c==b'i':
            idx+=1; e=data.index(b'e',idx); n=int(data[idx:e]); idx=e+1; return n
        if c==b'l':
            idx+=1; out=[]
            while data[idx:idx+1]!=b'e': out.append(dec())
            idx+=1; return out
        if c==b'd':
            idx+=1; out={}
            while data[idx:idx+1]!=b'e':
                k=dec(); v=dec()
                if isinstance(k,bytes): k=k.decode('utf-8','replace')
                out[k]=v
            idx+=1; return out
        if c and c.isdigit():
            e=data.index(b':',idx); n=int(data[idx:e]); idx=e+1
            s=data[idx:idx+n]; idx+=n
            return s.decode('utf-8','replace')
        raise ValueError('bad bencode %r at %d'%(c,idx))
    return dec()

def md5file(p):
    h=hashlib.md5()
    with open(p,'rb') as f:
        while True:
            b=f.read(4*1024*1024)
            if not b: break
            h.update(b)
    return h.hexdigest()

def msg(mid, payload=b''):
    return struct.pack('>I',1+len(payload))+bytes([mid])+payload

def fetch_torrent(magnet, tdir):
    os.makedirs(tdir, exist_ok=True)
    cmd=['aria2c','--bt-metadata-only=true','--bt-save-metadata=true','--seed-time=0',
         '--file-allocation=none','--console-log-level=notice','--summary-interval=0',
         '--timeout=30','--retry-wait=5','--max-tries=0','--dir='+tdir, magnet]
    p=subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=180)
    tors=sorted(glob.glob(os.path.join(tdir,'*.torrent')), key=os.path.getmtime, reverse=True)
    if not tors:
        log('NO_TORRENT', p.stdout[-300:])
        return None
    return tors[0]

def fullpiece_fetch(tor, files, t, work, timeout=900, extra_trackers=None):
    idx=None
    for i,(ln,path) in enumerate(files):
        if t['aacid'] in path:
            idx=i+1; break
    if idx is None:
        log('FP_NO_INDEX', t['ss'], t['aacid']); return None
    outdir=os.path.join(work,'fp',t['ss'])
    shutil.rmtree(outdir, ignore_errors=True); os.makedirs(outdir, exist_ok=True)
    cmd=['aria2c','--select-file=%d'%idx, '--dir='+outdir, '--seed-time=0', '--file-allocation=none',
         '--enable-dht=true','--bt-max-peers=200','--timeout=60','--max-tries=0','--retry-wait=10',
         '--console-log-level=notice','--summary-interval=30',
         '--bt-tracker-connect-timeout=30','--bt-tracker-timeout=30']
    if extra_trackers:
        cmd += ['--bt-tracker='+','.join(extra_trackers)]
    cmd += [tor]
    try:
        pr=subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
        log('FP_ARIA2_DONE', t['ss'], 'rc', pr.returncode, 'tail', (pr.stdout or '')[-240:].replace('\n',' '))
    except subprocess.TimeoutExpired as e:
        out = e.stdout or ''
        if isinstance(out, bytes): out = out.decode('utf-8','replace')
        log('FP_ARIA2_TIMEOUT', t['ss'], 'after', timeout, 's', 'tail', out[-400:].replace('\n',' '))
    except Exception as e:
        log('FP_ARIA2_ERR', t['ss'], type(e).__name__, str(e)[:120]); return None
    cand=[]
    for root,dirs,fs in os.walk(outdir):
        for f in fs:
            fp=os.path.join(root,f)
            rel=os.path.relpath(fp,outdir)
            try: sz=os.path.getsize(fp)
            except Exception: continue
            if t['aacid'] in rel or sz==t.get('pdf_size'):
                cand.append((0 if t['aacid'] in rel else 1, 0 if sz==t.get('pdf_size') else 1, fp, sz))
    if not cand:
        log('FP_NO_FILE', t['ss']); return None
    cand.sort(); fp=cand[0][2]
    log('FP_FOUND', t['ss'], 'size', cand[0][3], 'path', fp[-100:])
    return fp

def parse_torrent(path):
    meta=bdecode(open(path,'rb').read())
    info=meta.get('info') or {}
    root=info.get('name','')
    if isinstance(root,bytes): root=root.decode('utf-8','replace')
    files=[]
    if info.get('files'):
        for f in info['files']:
            path='/'.join(x if isinstance(x,str) else x.decode('utf-8','replace') for x in f.get('path',[]))
            files.append((int(f['length']), path))
    else:
        files=[(int(info.get('length',0)), root)]
    # announce trackers
    trs=[]
    al=meta.get('announce-list')
    if isinstance(al,list):
        for row in al:
            if isinstance(row,list):
                for u in row:
                    if isinstance(u,str): trs.append(u)
            elif isinstance(row,str): trs.append(row)
    if isinstance(meta.get('announce'),str): trs.append(meta['announce'])
    return meta, info, root, files, trs

def udp_tracker(host, port, info_hash, peer_id, total):
    try:
        tid=random.randint(0,0xffffffff)
        s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(2.5)
        ip=socket.getaddrinfo(host,port,socket.AF_INET,socket.SOCK_DGRAM)[0][4][0]
        s.connect((ip,port))
        s.send(struct.pack('>QII',0x41727101980,0,tid))
        d=s.recv(2048)
        if len(d)<16: return [],0
        action,rtid,cid=struct.unpack('>IIQ',d[:16])
        if action!=0 or rtid!=tid: return [],0
        tid2=random.randint(0,0xffffffff)
        req=struct.pack('>QII20s20sQQQIIIiH',cid,1,tid2,info_hash,peer_id,0,total,0,0,0,random.randint(0,0xffffffff),-1,6881)
        s.send(req); d=s.recv(4096)
        if len(d)<20: return [],0
        action,rtid,interval,leech,seed=struct.unpack('>IIIII',d[:20])
        if action!=1 or rtid!=tid2: return [],0
        peers=[]
        for i in range(20,len(d)-5,6):
            peers.append((socket.inet_ntoa(d[i:i+4]), struct.unpack('>H',d[i+4:i+6])[0]))
        return peers, seed
    except Exception:
        return [],0

def discover_peers(info_hash, total, extra_trackers):
    hosts=[]
    for u in extra_trackers:
        try:
            p=urllib.parse.urlparse(u)
            if p.scheme=='udp' and p.hostname:
                hosts.append((p.hostname, p.port or 80))
        except Exception: pass
    for h,p in TRACKERS: hosts.append((h,p))
    seen=set(); uh=[]
    for h,p in hosts:
        if (h,p) in seen: continue
        seen.add((h,p)); uh.append((h,p))
    out=[]; lock=threading.Lock(); results=[]
    def one(h,p):
        peers,seed=udp_tracker(h,p,info_hash,PEER_ID,total)
        with lock: results.append((h,p,len(peers),seed,peers))
    ts=[threading.Thread(target=one,args=(h,p),daemon=True) for h,p in uh]
    for t in ts: t.start()
    for t in ts: t.join(timeout=4.0)
    for h,p,n,seed,peers in results:
        if n or seed: log('TRACKER',h,p,'peers',n,'seed',seed)
        for x in peers:
            if x not in out: out.append(x)
    return out

PEER_ID = b'-DX0001-' + os.urandom(12)

class BlockDownloader:
    def __init__(self, info_hash, total, plen, needed, peers, timeout=420, stall_timeout=120):
        self.info_hash=info_hash; self.total=total; self.plen=plen; self.needed=needed
        self.peers=peers; self.timeout=timeout; self.stall_timeout=stall_timeout
        self.got={}; self.pending=list(needed.keys()); random.shuffle(self.pending)
        self.inflight={}
        self.lock=threading.Lock(); self.cond=threading.Condition(self.lock)
        self.stop=threading.Event(); self.npieces=(total+plen-1)//plen
        self.active=[0]; self.lastlog=0
    def _finished(self):
        return len(self.got)>=len(self.needed)
    def _initially_available(self, avail, p):
        if avail is None: return True
        if len(avail)<=p//8: return False
        return bool(avail[p//8] & (1 << (7-(p%8))))
    def peer_worker(self, pid, ip, port):
        s=None; requests={}; counted=False
        try:
            s=socket.create_connection((ip,port),timeout=4)
            s.settimeout(4)
            s.sendall(bytes([19])+b'BitTorrent protocol'+bytes(8)+self.info_hash+PEER_ID)
            hs=b''
            while len(hs)<68:
                x=s.recv(68-len(hs))
                if not x: raise EOFError()
                hs+=x
            if hs[28:48]!=self.info_hash:
                return
            bitlen=(self.npieces+7)//8
            s.sendall(msg(5, bytes(bitlen)))
            s.sendall(msg(2))
            s.settimeout(0.25)
            avail=None; all_av=True; unchoked=False; buf=b''
            with self.lock: self.active[0]+=1; counted=True
            while not self.stop.is_set():
                now=time.time()
                # timeout inflight from this peer
                for k,t in list(requests.items()):
                    if now-t>7:
                        requests.pop(k,None)
                        with self.lock:
                            if self.inflight.get(k,(None,))[0]==pid: self.inflight.pop(k,None)
                            if k not in self.got: self.pending.append(k)
                            self.cond.notify_all()
                if unchoked:
                    to_send=[]; skipped=[]
                    with self.lock:
                        if not self.stop.is_set():
                            while len(requests)<40 and self.pending:
                                k=self.pending.pop()
                                if k in self.got or k in self.inflight: continue
                                if avail is not None and not self._initially_available(avail,k[0]):
                                    skipped.append(k); continue
                                requests[k]=time.time(); self.inflight[k]=(pid,time.time()); to_send.append(k)
                            self.pending.extend(skipped)
                    for k in to_send:
                        try: s.sendall(msg(6, struct.pack('>III',k[0],k[1],self.needed[k])))
                        except Exception: raise EOFError()
                try:
                    d=s.recv(65536)
                except socket.timeout:
                    d=b''
                except Exception:
                    raise EOFError()
                if d:
                    buf+=d
                    while len(buf)>=4:
                        ln=struct.unpack('>I',buf[:4])[0]
                        if ln==0:
                            buf=buf[4:]; continue
                        if len(buf)<4+ln: break
                        payload=buf[4:4+ln]; buf=buf[4+ln:]
                        typ=payload[0]; body=payload[1:]
                        if typ==0:
                            unchoked=False
                            for k in list(requests):
                                requests.pop(k,None)
                                with self.lock:
                                    if self.inflight.get(k,(None,))[0]==pid: self.inflight.pop(k,None)
                                    if k not in self.got: self.pending.append(k)
                            with self.lock: self.cond.notify_all()
                        elif typ==1:
                            unchoked=True
                        elif typ==5:
                            avail=body; all_av=False
                        elif typ==0x0e:
                            avail=None; all_av=True
                        elif typ==0x0f:
                            avail=bytes(bitlen); all_av=False
                        elif typ==4 and len(body)>=4:
                            pi=struct.unpack('>I',body[:4])[0]
                            if avail is None:
                                avail=bytearray(bitlen)
                            else:
                                avail=bytearray(avail)
                            if pi//8 < len(avail):
                                avail[pi//8] |= 1 << (7-(pi%8))
                        elif typ==7 and len(body)>=8:
                            pi,bi=struct.unpack('>II',body[:8]); data=body[8:]
                            k=(pi,bi)
                            if k in self.needed and len(data)==self.needed[k]:
                                with self.lock:
                                    if k not in self.got:
                                        self.got[k]=data
                                        self.inflight.pop(k,None)
                                        self.cond.notify_all()
                                requests.pop(k,None)
                                if self._finished():
                                    self.stop.set(); return
                else:
                    if self.stop.is_set(): break
                    # if we have no requests and pending empty but missed? loop; tiny sleep
                # if peer not unchoked, still loop receiving
        except Exception:
            pass
        finally:
            if requests:
                with self.lock:
                    for k in requests:
                        if self.inflight.get(k,(None,))[0]==pid: self.inflight.pop(k,None)
                        if k not in self.got: self.pending.append(k)
                    self.cond.notify_all()
            try:
                if s: s.close()
            except Exception: pass
            if counted:
                with self.lock: self.active[0]-=1
    def run(self):
        threads=[]
        for i,(ip,port) in enumerate(self.peers[:80]):
            t=threading.Thread(target=self.peer_worker,args=(i,ip,port),daemon=True)
            t.start(); threads.append(t)
        t0=time.time(); last_progress=t0; last_done=0
        while not self.stop.is_set() and time.time()-t0<self.timeout:
            with self.lock:
                done=len(self.got); total=len(self.needed)
                self.cond.wait(1.0)
                if done>=total: self.stop.set(); break
            now=time.time()
            if len(self.got)>last_done:
                last_done=len(self.got); last_progress=now
            if now-self.lastlog>=15:
                self.lastlog=now
                with self.lock:
                    log('PROGRESS got',len(self.got),'/',len(self.needed),'pending',len(self.pending),'active',self.active[0])
            if self.got and now-last_progress>self.stall_timeout:
                log('STALL_STOP','no progress',round(now-last_progress,1),'got',len(self.got),'/',len(self.needed))
                break
            if not self.got and now-t0>max(10,self.stall_timeout):
                log('NO_PROGRESS_STOP',round(now-t0,1)); break
        self.stop.set()
        for t in threads: t.join(timeout=0.3)
        return len(self.got)>=len(self.needed)

def build_blocks(targets, files_info, total, plen):
    # files_info: aacid -> (offset,size)
    needed={}; refs=[]
    for idx,t in enumerate(targets):
        off,size=files_info[t['aacid']]
        tr=[]
        p0=off//plen; p1=(off+size-1)//plen
        for p in range(p0,p1+1):
            ps=p*plen; pe=min(total,ps+plen)
            fs=max(off,ps); fe=min(off+size,pe)
            rel0=fs-ps; rel1=fe-ps
            b0=rel0//BLOCK; b1=(rel1-1)//BLOCK
            for b in range(b0,b1+1):
                begin=b*BLOCK
                blen=min(BLOCK, (pe-ps)-begin)
                if blen<=0: continue
                ov0=max(rel0,begin); ov1=min(rel1,begin+blen)
                if ov1<=ov0: continue
                key=(p,begin)
                needed[key]=blen
                tr.append((key, ov0-begin, p*plen+ov0-off, ov1-ov0))
        refs.append(tr)
    return needed, refs

def assemble(files_bytes, refs, targets):
    out=[]
    for tr,t in zip(refs,targets):
        buf=bytearray(t['pdf_size'])
        for key,boff,toff,ln in tr:
            assert 0 <= toff and toff+ln <= len(buf), ('target slice out of range', t['ss'], toff, ln, len(buf))
            data=files_bytes[key]
            buf[toff:toff+ln]=data[boff:boff+ln]
        out.append(bytes(buf))
    return out

def get_remote_tree(api, repo):
    files={}; bybase={}; normbase={}
    try:
        it=api.list_repo_tree(repo_id=repo, repo_type='dataset', recursive=True)
        for e in it:
            p=getattr(e,'path',None)
            if p and not p.startswith('.'):
                sz=getattr(e,'size',None) or 0
                files[p]=sz; bn=p.split('/')[-1]; bybase[bn]=p
                normbase[re.sub(r'[\s（()）_\-]+','',bn.lower())]=p
    except Exception as e:
        log('TREE_ERR',type(e).__name__,str(e)[:160])
    log('REMOTE_FILES',len(files))
    return files, bybase, normbase

def norm_name(s):
    return re.sub(r'[\s（()）_\-]+','',str(s).lower())

def ocr_years(pdf_path, pages_limit=5):
    import tempfile
    from rapidocr_onnxruntime import RapidOCR
    import fitz
    doc=fitz.open(pdf_path)
    ocr=RapidOCR()
    texts=[]; years=set()
    with tempfile.TemporaryDirectory(prefix='ocr-') as td:
        for i in range(min(doc.page_count,pages_limit)):
            pix=doc[i].get_pixmap(dpi=110)
            fp=os.path.join(td,f'p{i}.png'); pix.save(fp)
            res,_=ocr(fp)
            txt=' '.join((r[1] if isinstance(r,(list,tuple)) and len(r)>1 else str(r)) for r in (res or []))
            texts.append(txt)
            for m in re.findall(r'((?:19|20)\d{2})\s*年', txt):
                try: years.add(int(m))
                except: pass
    doc.close()
    return sorted(years), ' | '.join(texts)[:1000]

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--offset', type=int, default=0)
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--work', default='/tmp/duxiu_gpcr_work')
    ap.add_argument('--state', default='state/duxiu_gpcr_results.json')
    ap.add_argument('--repo', default='VoiceOfML/GPCREducation')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--min-pages', type=int, default=6)
    ap.add_argument('--max-print-year', type=int, default=1978)
    ap.add_argument('--peer-timeout', type=int, default=420)
    ap.add_argument('--retry-rounds', type=int, default=2)
    ap.add_argument('--stall-timeout', type=int, default=120)
    ap.add_argument('--aria2-fallback', action='store_true')
    ap.add_argument('--fallback-timeout', type=int, default=900)
    args=ap.parse_args()
    targets=json.load(open(args.manifest))
    if args.offset: targets=targets[args.offset:]
    if args.limit and len(targets)>args.limit: targets=targets[:args.limit]
    os.makedirs(args.work,exist_ok=True)
    log('MANIFEST', args.manifest, 'targets', len(targets), 'dry', args.dry_run)
    # load state
    state={}
    if os.path.exists(args.state):
        try: state=json.load(open(args.state))
        except Exception: state={}
    state.setdefault('records',{})
    token=os.environ.get('HF_TOKEN')
    api=HfApi(token=token) if token else None
    remote_files={}; remote_by_base={}; remote_norm={}
    if api:
        log('loading GPCR remote tree...')
        remote_files, remote_by_base, remote_norm = get_remote_tree(api,args.repo)
    from gp_classify import classify as gp_classify
    # group by data_folder
    groups=collections.OrderedDict()
    for t in targets:
        groups.setdefault(t['data_folder'],[]).append(t)
    pending_uploads=[]; pending_bytes=[0]
    def save_state():
        os.makedirs(os.path.dirname(args.state) or '.',exist_ok=True)
        tmp=args.state+'.tmp'; json.dump(state,open(tmp,'w'),ensure_ascii=False,indent=1); os.replace(tmp,args.state)
    def flush_uploads():
        if not pending_uploads: return
        batch=list(pending_uploads); ops=[]
        for item in batch:
            ops.append(CommitOperationAdd(path_in_repo=item['dst'], path_or_fileobj=item['tmp']))
        ok=False
        for attempt in range(6):
            try:
                res=api.create_commit(repo_id=args.repo, repo_type='dataset', operations=ops,
                                      commit_message='Duxiu GPCR expand: %d files'%len(batch))
                ok=True; cid=str(getattr(res,'oid',res)); break
            except Exception as e:
                log('UPLOAD_ERR', attempt, type(e).__name__, str(e)[:200])
                if '429' in str(e) or 'rate limit' in str(e).lower(): time.sleep(20*(attempt+1))
                else: time.sleep(5*(attempt+1))
        for item in batch:
            rec=state['records'].setdefault(item['key'],{})
            if ok:
                rec.update({'status':'uploaded','dst':item['dst'],'pdf_size':item['size'],'pages':item['pages'],
                            'ocr_years':item['years'],'t':time.time(),'commit':cid})
                remote_files[item['dst']]=item['size']; remote_by_base[os.path.basename(item['dst'])]=item['dst']
                log('UPLOADED', item['key'], item['dst'])
                try: os.remove(item['tmp'])
                except Exception: pass
            else:
                rec.update({'status':'upload_error','dst':item['dst'],'pdf_size':item['size'],'t':time.time()})
                log('UPLOAD_FAILED', item['key'], item['dst'])
        pending_uploads.clear(); pending_bytes[0]=0; save_state()
    for gi,(df,group) in enumerate(groups.items()):
        log('=== GROUP',gi,df,'targets',len(group))
        tdir=os.path.join(args.work,'tor','g%d'%gi)
        tor=fetch_torrent(group[0]['magnet'], tdir)
        if not tor:
            for t in group: state['records'][t['ss']]={'status':'error','error':'no torrent metadata','title':t['title'],'t':time.time()}
            save_state(); continue
        meta,info,root,files,trs=parse_torrent(tor)
        info_hash=socket.inet_aton('0.0.0.0') if False else None
        # info hash bytes from torrent info? compute in Python: bencode info raw? need hash from torrent file? use aria metadata filename btih
        btih=os.path.splitext(os.path.basename(tor))[0]
        try: info_hash=bytes.fromhex(btih)
        except Exception:
            log('BAD_BTIH',btih); continue
        plen=int(info['piece length']); total=sum(l for l,_ in files)
        log('TORRENT',os.path.basename(tor),'files',len(files),'plen',plen,'total',total,'btih',btih)
        # map aacid -> offset,size
        files_info={}; off=0; want={t['aacid'] for t in group}
        for ln,path in files:
            for w in list(want):
                if w in path:
                    files_info[w]=(off,ln); want.discard(w)
            off+=ln
        missing=[t for t in group if t['aacid'] not in files_info]
        for t in missing:
            log('MISSING_FILE_IN_TORRENT',t['ss'],t['aacid'])
            state['records'][t['ss']]={'status':'error','error':'aacid not in torrent','title':t['title'],'t':time.time()}
        group=[t for t in group if t['aacid'] in files_info]
        if not group: save_state(); continue
        for t in group:
            sz=files_info[t['aacid']][1]
            if sz!=t['pdf_size']:
                log('SIZE_MISMATCH_META',t['ss'],sz,t['pdf_size'])
        pre=[]
        for t in group:
            ss0=t['ss']
            cat0=gp_classify(t['title'])
            fname0=re.sub(r'[\\/:*?"<>|\r\n]+','_',t['title']).strip()
            fname0=(f'{fname0}（{t["year"]}）.pdf') if t.get('year') else (fname0+'.pdf')
            dst0=cat0+'/'+fname0
            if dst0 in remote_files or fname0 in remote_by_base or norm_name(fname0) in remote_norm:
                state['records'][ss0]={'status':'skip','reason':'exists_remote','dst':dst0,'title':t['title'],'t':time.time()}
                log('SKIP_EXISTS_PRE',ss0,dst0); continue
            pre.append(t)
        group=pre
        save_state()
        if not group: continue
        needed,refs=build_blocks(group, files_info, total, plen)
        log('BLOCKS',len(needed),'for',len(group),'files','pieces',len(set(k[0] for k in needed)))
        peers=discover_peers(info_hash,total,trs)
        log('PEERS_TOTAL',len(peers))
        if not peers:
            for t in group: state['records'][t['ss']]={'status':'error','error':'no peers','title':t['title'],'t':time.time()}
            save_state(); continue
        dl=BlockDownloader(info_hash,total,plen,needed,peers,timeout=args.peer_timeout,stall_timeout=args.stall_timeout)
        ok=dl.run()
        log('DOWNLOAD_DONE',ok,'got',len(dl.got),'/',len(needed))
        target_ok=[all(k in dl.got for k,_,_,_ in tr) for tr in refs]
        # Retry only the still-missing blocks (per round), then still allow complete targets to proceed.
        for rnd in range(1, args.retry_rounds+1):
            if all(target_ok): break
            missing={}
            for i,t in enumerate(group):
                if target_ok[i]: continue
                for k,_,_,_ in refs[i]:
                    if k not in dl.got: missing[k]=needed[k]
            if not missing: break
            log('RETRY_ROUND',rnd,'missing_blocks',len(missing),'incomplete_targets',sum(1 for x in target_ok if not x))
            peers2=discover_peers(info_hash,total,trs)
            if not peers2: peers2=peers
            dl2=BlockDownloader(info_hash,total,plen,missing,peers2,timeout=args.peer_timeout,stall_timeout=args.stall_timeout)
            ok2=dl2.run()
            log('RETRY_DONE',rnd,ok2,'got',len(dl2.got),'/',len(missing))
            dl.got.update(dl2.got)
            target_ok=[all(k in dl.got for k,_,_,_ in tr) for tr in refs]
        rgroup=[]; rrefs=[]; fb_blobs={}
        for i,t in enumerate(group):
            if target_ok[i]:
                rgroup.append(t); rrefs.append(refs[i])
            else:
                if args.aria2_fallback:
                    log('FALLBACK_START', t['ss'], 'missing', sum(1 for k,_,_,_ in refs[i] if k not in dl.got), 'title', t['title'][:40])
                    fp=None
                    try: fp=fullpiece_fetch(tor, files, t, args.work, args.fallback_timeout, trs)
                    except Exception as e: log('FALLBACK_ERR', t['ss'], type(e).__name__, str(e)[:120])
                    if fp:
                        try: blob=open(fp,'rb').read()
                        except Exception as e:
                            log('FALLBACK_READ_ERR', t['ss'], str(e)[:120]); blob=None
                        if blob is not None:
                            m=hashlib.md5(blob).hexdigest()
                            if m==t['file_md5']:
                                fb_blobs[t['ss']]=blob; rgroup.append(t); rrefs.append(None)
                                log('FALLBACK_OK', t['ss'], 'bytes', len(blob))
                                try: shutil.rmtree(os.path.dirname(fp), ignore_errors=True)
                                except Exception: pass
                                continue
                            log('FALLBACK_MD5_BAD', t['ss'], m, t['file_md5'])
                    log('FALLBACK_FAIL', t['ss'])
                miss_n=sum(1 for k,_,_,_ in refs[i] if k not in dl.got)
                state['records'][t['ss']]={'status':'error','error':'partial download incomplete missing_blocks=%d'%miss_n,'title':t['title'],'t':time.time()}
                log('PARTIAL_INCOMPLETE',t['ss'],'missing',miss_n,'title',t['title'][:50])
        save_state()
        if not rgroup: continue
        normal_idx=[i for i,r in enumerate(rrefs) if r is not None]
        if normal_idx:
            nblobs=assemble(dl.got,[rrefs[i] for i in normal_idx],[rgroup[i] for i in normal_idx])
            itnb=iter(nblobs)
            blobs=[fb_blobs[t['ss']] if t['ss'] in fb_blobs else next(itnb) for t in rgroup]
        else:
            blobs=[fb_blobs[t['ss']] for t in rgroup]
        # per target verify and upload
        for t,blob in zip(rgroup,blobs):
            ss=t['ss']; rec={'title':t['title'],'author':t.get('author',''),'publisher':t.get('publisher',''),'year':t.get('year',''),
                             'aacid':t['aacid'],'data_folder':df,'pdf_size':t['pdf_size'],'t':time.time()}
            try:
                md5=hashlib.md5(blob).hexdigest()
                if md5!=t['file_md5']:
                    dbg={'len':len(blob),'head':blob[:24].hex(),'tail':blob[-16:].hex(),'md5':md5,'expected':t['file_md5']}
                    try:
                        import fitz
                        p=os.path.join(args.work,'pdf',ss+'.bad.pdf'); open(p,'wb').write(blob); d0=fitz.open(p); dbg['pages']=d0.page_count
                        dbg['txt0']=d0[0].get_text()[:120] if d0.page_count else ''; d0.close()
                    except Exception as e: dbg['fitz_err']=repr(e)[:120]
                    log('MD5_DEBUG',ss,json.dumps(dbg,ensure_ascii=False))
                    rec.update({'status':'error','error':'md5 mismatch %s != %s'%(md5,t['file_md5']),'debug':dbg}); state['records'][ss]=rec; log('MD5_MISMATCH',ss,md5,t['file_md5']); continue
                if not blob[:5].startswith(b'%PDF'):
                    rec.update({'status':'error','error':'not pdf magic'}); state['records'][ss]=rec; log('NOT_PDF',ss); continue
                pdir=os.path.join(args.work,'pdf'); os.makedirs(pdir,exist_ok=True)
                pdf_path=os.path.join(pdir,ss+'.pdf'); open(pdf_path,'wb').write(blob)
                import fitz
                doc=fitz.open(pdf_path); pages=doc.page_count
                repaired=bool(getattr(doc,'is_repaired',False))
                render_ok=False
                if pages>=args.min_pages:
                    try:
                        for pi in sorted(set([0, min(1,pages-1), pages//2, pages-1])):
                            pix=doc[pi].get_pixmap(dpi=36)
                            if pix.width<=0 or pix.height<=0: raise RuntimeError('empty render page %d'%pi)
                        render_ok=True
                    except Exception as ee:
                        log('RENDER_FAIL',ss,repr(ee)[:100])
                doc.close()
                rec['pages']=pages
                rec['integrity']={'md5_ok':True,'size':len(blob),'pages':pages,'render_ok':render_ok,'is_repaired':repaired}
                log('INTEGRITY',ss,'pages',pages,'render_ok',render_ok,'repaired',repaired)
                if pages<args.min_pages:
                    rec.update({'status':'skip','reason':'too_few_pages','pages':pages}); state['records'][ss]=rec; log('SKIP_PAGES',ss,pages); os.remove(pdf_path); continue
                if not render_ok:
                    rec.update({'status':'error','error':'pdf_render_check_failed'}); state['records'][ss]=rec; os.remove(pdf_path); continue
                # OCR first pages for print year
                years,ocr_txt=ocr_years(pdf_path,5)
                rec['ocr_years']=years; rec['ocr_snippet']=ocr_txt[:300]
                maxy=max(years) if years else 0
                rec['print_year_max']=maxy
                log('OCR',ss,'years',years,'title',t['title'][:40])
                if maxy and maxy>args.max_print_year:
                    rec.update({'status':'quarantine','reason':'print_year_%d'%maxy,'ocr_years':years}); state['records'][ss]=rec; log('QUARANTINE_YEAR',ss,maxy); os.remove(pdf_path); continue
                # destination
                cat=gp_classify(t['title'])
                fname=re.sub(r'[\\/:*?"<>|\r\n]+','_',t['title']).strip()
                if t.get('year'): fname=f'{fname}（{t["year"]}）.pdf'
                else: fname=fname+'.pdf'
                dst=cat+'/'+fname
                if dst in remote_files or fname in remote_by_base or norm_name(fname) in remote_norm:
                    rec.update({'status':'skip','reason':'exists_remote','dst':dst}); state['records'][ss]=rec; log('SKIP_EXISTS',ss,dst); os.remove(pdf_path); continue
                rec['dst']=dst; rec['status']='pending_upload'
                if args.dry_run or not api:
                    rec['status']='dry_run'; state['records'][ss]=rec; log('DRY_RUN',ss,dst); os.remove(pdf_path); continue
                # queue upload
                state['records'][ss]=rec
                pending_uploads.append({'key':ss,'tmp':pdf_path,'dst':dst,'size':len(blob),'pages':pages,'years':years})
                pending_bytes[0]+=len(blob)
                if len(pending_uploads)>=8 or pending_bytes[0]>=200*1024*1024:
                    flush_uploads(); save_state()
            except Exception as e:
                rec.update({'status':'error','error':'%s: %s'%(type(e).__name__,str(e)[:240])}); state['records'][ss]=rec; log('TARGET_ERR',ss,rec['error'])
                save_state()
        save_state()
    flush_uploads(); save_state()
    log('DONE records',len(state['records']),'uploads_pending',len(pending_uploads))

if __name__=='__main__':
    main()
