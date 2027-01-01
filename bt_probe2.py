import socket,struct,random,time,sys,os,glob,subprocess
MAG='magnet:?xt=urn:btih:ae1033ea55be2b8c900fb9fa7493f51e422e75d8&dn=annas_archive_data__aacid__duxiu_files__20240613T190114Z--20240613T190115Z.torrent&tr=udp://tracker.opentrackr.org:1337/announce'
INFO_HASH=bytes.fromhex('ae1033ea55be2b8c900fb9fa7493f51e422e75d8')
PEER_ID=b'-DX0001-'+os.urandom(12)
def log(*a): print(time.strftime('%T'),*a,flush=True)
os.makedirs('/tmp/bp2/t',exist_ok=True)
p=subprocess.run(['aria2c','--bt-metadata-only=true','--bt-save-metadata=true','--seed-time=0','--console-log-level=notice','--timeout=30','--dir=/tmp/bp2/t',MAG],capture_output=True,text=True,timeout=90)
log('meta rc',p.returncode)
def udp_announce(host,port):
    tid=random.randint(0,0xffffffff); s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.settimeout(8)
    ip=socket.getaddrinfo(host,port,socket.AF_INET,socket.SOCK_DGRAM)[0][4][0]; s.connect((ip,port))
    s.send(struct.pack('>QII',0x41727101980,0,tid)); d=s.recv(2048); _,rtid,cid=struct.unpack('>IIQ',d[:16])
    tid2=random.randint(0,0xffffffff)
    req=struct.pack('>QII20s20sQQQIIIiH',cid,1,tid2,INFO_HASH,PEER_ID,0,1,0,0,0,random.randint(0,0xffffffff),-1,6881)
    s.send(req); d=s.recv(4096); action,rtid,interval,leech,seed=struct.unpack('>IIIII',d[:20])
    peers=[(socket.inet_ntoa(d[i:i+4]),struct.unpack('>H',d[i+4:i+6])[0]) for i in range(20,len(d)-5,6)]
    log('tracker peers',len(peers),'seed',seed); return peers
peers=udp_announce('tracker.opentrackr.org',1337)
def recv_exact(s,n):
    b=b''
    while len(b)<n:
        x=s.recv(n-len(b))
        if not x: raise EOFError()
        b+=x
    return b
target_start=252529187582; pl=268435456; piece=target_start//pl; rel=target_start%pl; begin=(rel//16384)*16384
for idx,(ip,port) in enumerate(peers):
    log('peer',idx,ip,port)
    try:
        s=socket.create_connection((ip,port),timeout=4); s.settimeout(1.0)
        s.sendall(bytes([19])+b'BitTorrent protocol'+bytes(8)+INFO_HASH+PEER_ID)
        hs=recv_exact(s,68)
        if hs[28:48]!=INFO_HASH: log('bad hash'); continue
        # send bitfield zeros + interested
        s.sendall(struct.pack('>I',1+140)+bytes([5])+bytes(140))
        s.sendall(struct.pack('>I',1)+bytes([2]))
        avail=None; unchoked=False; t0=time.time(); buf=b''
        while time.time()-t0<15:
            try:
                hdr=recv_exact(s,4); ln=struct.unpack('>I',hdr)[0]
                if ln==0: continue
                msg=recv_exact(s,ln)
                typ=msg[0]; payload=msg[1:]
                if typ==5:
                    avail=payload; has=bool(avail[piece//8] & (1<<(7-piece%8))) if len(avail)>piece//8 else False
                    log('bitfield',len(avail),'has_piece',has)
                    if not has: break
                elif typ==1: unchoked=True; log('unchoked at',round(time.time()-t0,1)); break
                elif typ==0: log('choked')
                elif typ==4: pass
                # ignore
            except socket.timeout:
                # keep waiting but log once
                continue
        if not unchoked: log('not unchoked'); continue
        log('request block',piece,begin)
        s.sendall(struct.pack('>I',13)+bytes([6])+struct.pack('>III',piece,begin,16384))
        t0=time.time(); s.settimeout(10)
        while time.time()-t0<10:
            hdr=recv_exact(s,4); ln=struct.unpack('>I',hdr)[0]
            if ln==0: continue
            msg=recv_exact(s,ln)
            if msg[0]==7:
                pi,bi=struct.unpack('>II',msg[1:9]); data=msg[9:]
                log('PIECE',pi,bi,len(data),'head',data[:40])
                sys.exit(0)
            else: log('msg',msg[0],ln)
        log('no piece')
    except Exception as e:
        log('ERR',type(e).__name__,e)
