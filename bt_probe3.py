import socket,struct,random,time,sys,os,glob,subprocess,threading
MAG='magnet:?xt=urn:btih:ae1033ea55be2b8c900fb9fa7493f51e422e75d8&dn=annas_archive_data__aacid__duxiu_files__20240613T190114Z--20240613T190115Z.torrent&tr=udp://tracker.opentrackr.org:1337/announce'
INFO_HASH=bytes.fromhex('ae1033ea55be2b8c900fb9fa7493f51e422e75d8')
PEER_ID=b'-DX0001-'+os.urandom(12)
def log(*a): print(time.strftime('%T'),*a,flush=True)
os.makedirs('/tmp/bp3/t',exist_ok=True)
p=subprocess.run(['aria2c','--bt-metadata-only=true','--bt-save-metadata=true','--seed-time=0','--console-log-level=notice','--timeout=30','--dir=/tmp/bp3/t',MAG],capture_output=True,text=True,timeout=90)
log('meta rc',p.returncode)
def udp_peers(host,port):
    try:
        tid=random.randint(0,0xffffffff); s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.settimeout(4)
        ip=socket.getaddrinfo(host,port,socket.AF_INET,socket.SOCK_DGRAM)[0][4][0]; s.connect((ip,port))
        s.send(struct.pack('>QII',0x41727101980,0,tid)); d=s.recv(2048); _,rtid,cid=struct.unpack('>IIQ',d[:16])
        tid2=random.randint(0,0xffffffff)
        req=struct.pack('>QII20s20sQQQIIIiH',cid,1,tid2,INFO_HASH,PEER_ID,0,1,0,0,0,random.randint(0,0xffffffff),-1,6881)
        s.send(req); d=s.recv(4096); action,rtid,interval,leech,seed=struct.unpack('>IIIII',d[:20])
        peers=[(socket.inet_ntoa(d[i:i+4]),struct.unpack('>H',d[i+4:i+6])[0]) for i in range(20,len(d)-5,6)]
        log('tracker',host,port,'peers',len(peers),'seed',seed); return peers
    except Exception as e:
        log('tracker',host,port,'ERR',type(e).__name__,e); return []
TRACKERS=[('tracker.opentrackr.org',1337),('open.stealth.si',80),('tracker.torrent.eu.org',451),('explodie.org',6969),('tracker.openbittorrent.com',6969),('tracker.tiny-vps.com',6969),('tracker.dler.org',6969),('opentracker.i2p.rocks',6969),('tracker.qu.ax',6969)]
peers=[]; seen=set()
for h,po in TRACKERS:
    for pi in udp_peers(h,po):
        if pi not in seen: seen.add(pi); peers.append(pi)
log('TOTAL PEERS',len(peers))
target_start=252529187582; pl=268435456; piece=target_start//pl; rel=target_start%pl; begin=(rel//16384)*16384
def recv_exact(s,n):
    b=b''
    while len(b)<n:
        x=s.recv(n-len(b))
        if not x: raise EOFError()
        b+=x
    return b
found=threading.Event(); results=[]
def worker(ip,port):
    if found.is_set(): return
    try:
        s=socket.create_connection((ip,port),timeout=4); s.settimeout(1)
        s.sendall(bytes([19])+b'BitTorrent protocol'+bytes(8)+INFO_HASH+PEER_ID)
        hs=recv_exact(s,68)
        if hs[28:48]!=INFO_HASH: return
        s.sendall(struct.pack('>I',141)+bytes([5])+bytes(140))
        s.sendall(struct.pack('>I',1)+bytes([2]))
        avail=None; unchoked=False; t0=time.time(); sid=None
        while time.time()-t0<75 and not found.is_set():
            try:
                hdr=recv_exact(s,4); ln=struct.unpack('>I',hdr)[0]
                if ln==0: continue
                msg=recv_exact(s,ln); typ=msg[0]
                if typ==5:
                    avail=msg[1:]
                    if len(avail)<=piece//8 or not (avail[piece//8]&(1<<(7-piece%8))):
                        return
                    log('HAS_PIECE',ip,port,'unchoked?',unchoked)
                elif typ==1:
                    unchoked=True; log('UNCHOKED',ip,port,'at',round(time.time()-t0,1),'has',avail is not None)
                    # request block immediately
                    s.sendall(struct.pack('>I',13)+bytes([6])+struct.pack('>III',piece,begin,16384))
                elif typ==0:
                    return
                elif typ==7:
                    pi,bi=struct.unpack('>II',msg[1:9]); data=msg[9:]
                    log('PIECE',ip,port,pi,bi,len(data),'head',data[:30]); found.set(); return
            except socket.timeout:
                continue
        log('TIMEOUT',ip,port,'avail',avail is not None,'unchoked',unchoked)
    except Exception as e:
        pass
threads=[threading.Thread(target=worker,args=(ip,port),daemon=True) for ip,port in peers[:120]]
for t in threads: t.start()
t0=time.time()
while time.time()-t0<70 and not found.is_set(): time.sleep(1)
log('DONE found',found.is_set(),'waited',round(time.time()-t0,1))
