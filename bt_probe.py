import socket,struct,random,time,sys,os,glob,subprocess,hashlib
MAG='magnet:?xt=urn:btih:ae1033ea55be2b8c900fb9fa7493f51e422e75d8&dn=annas_archive_data__aacid__duxiu_files__20240613T190114Z--20240613T190115Z.torrent&tr=udp://tracker.opentrackr.org:1337/announce'
INFO_HASH=bytes.fromhex('ae1033ea55be2b8c900fb9fa7493f51e422e75d8')
PEER_ID=b'-DX0001-'+os.urandom(12)
def log(*a): print(time.strftime('%T'),*a,flush=True)
# 1 metadata
os.makedirs('/tmp/bp/t',exist_ok=True)
log('metadata start')
p=subprocess.run(['aria2c','--bt-metadata-only=true','--bt-save-metadata=true','--seed-time=0','--console-log-level=notice','--timeout=30','--dir=/tmp/bp/t',MAG],capture_output=True,text=True,timeout=90)
log('metadata rc',p.returncode)
print(p.stdout[-1000:])
tors=glob.glob('/tmp/bp/t/*.torrent'); log('torrents',tors)
if not tors: sys.exit(1)
# 2 UDP tracker
def udp_announce(host,port):
    tid=random.randint(0,0xffffffff)
    s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.settimeout(8)
    infos=socket.getaddrinfo(host,port,socket.AF_INET,socket.SOCK_DGRAM)
    ip=infos[0][4][0]; log('tracker',host,port,ip)
    s.connect((ip,port))
    s.send(struct.pack('>QII',0x41727101980,0,tid))
    d=s.recv(2048); log('connect resp',len(d),d.hex()[:80])
    action,rtid,cid=struct.unpack('>IIQ',d[:16]); log('connect',action,rtid==tid,cid)
    tid2=random.randint(0,0xffffffff)
    # announce: cid, action=1, tid, info_hash, peer_id, downloaded, left, uploaded, event, ip, key, num_want, port
    req=struct.pack('>QII20s20sQQQIIIiH',cid,1,tid2,INFO_HASH,PEER_ID,0,1,0,0,0,random.randint(0,0xffffffff),-1,6881)
    s.send(req); d=s.recv(4096); log('announce resp',len(d),d.hex()[:100])
    action,rtid,interval,leechers,seeders=struct.unpack('>IIIII',d[:20])
    log('announce',action,rtid==tid2,'interval',interval,'leech',leechers,'seed',seeders)
    peers=[]
    for i in range(20,len(d)-5,6):
        ipb=d[i:i+4]; port=struct.unpack('>H',d[i+4:i+6])[0]
        peers.append((socket.inet_ntoa(ipb),port))
    log('peers',len(peers),peers[:10])
    return peers
peers=udp_announce('tracker.opentrackr.org',1337)
# 3 handshake first peers
for ip,port in peers[:10]:
    log('try peer',ip,port)
    try:
        s=socket.create_connection((ip,port),timeout=5); s.settimeout(5)
        hs=bytes([19])+b'BitTorrent protocol'+bytes(8)+INFO_HASH+PEER_ID
        s.sendall(hs); d=s.recv(68)
        if len(d)<68: log('short hs',len(d)); continue
        log('handshake',d[:20], 'ih_ok',d[28:48]==INFO_HASH)
        s.sendall(struct.pack('>I',1)+bytes([2]))
        # read messages 5 sec
        avail=None; unchoked=False
        s.settimeout(3)
        for _ in range(10):
            try:
                hdr=s.recv(4)
                if len(hdr)<4: break
                ln=struct.unpack('>I',hdr)[0]
                if ln==0: log('keepalive'); continue
                msg=b''
                while len(msg)<ln:
                    b=s.recv(ln-len(msg))
                    if not b: break
                    msg+=b
                log('msg id',msg[0] if msg else None,'len',ln)
                if msg and msg[0]==5:
                    avail=msg[1:]; log('bitfield bytes',len(avail),'has piece 940?', bool(avail[940//8] & (1<<(7-940%8))))
                if msg and msg[0]==1: unchoked=True; log('unchoked')
                if msg and msg[0]==0: log('choked')
                if avail is not None and unchoked: break
            except socket.timeout:
                log('read timeout'); break
        log('avail',avail is not None,'unchoked',unchoked)
        if avail is not None and unchoked:
            # request block containing target file start
            target_start=252529187582; pl=268435456; piece=target_start//pl; rel=target_start%pl
            begin=(rel//16384)*16384
            log('request piece',piece,'begin',begin)
            s.sendall(struct.pack('>I',13)+bytes([6])+struct.pack('>III',piece,begin,16384))
            while True:
                hdr=s.recv(4)
                if len(hdr)<4: break
                ln=struct.unpack('>I',hdr)[0]
                if ln==0: continue
                msg=b''
                while len(msg)<ln: msg+=s.recv(ln-len(msg))
                log('got msg',msg[0],'len',ln)
                if msg[0]==7:
                    idx,beg,data=struct.unpack('>II',msg[1:9]),None,None
                    pi,bi=struct.unpack('>II',msg[1:9]); data=msg[9:]
                    log('PIECE',pi,bi,len(data),'head',data[:32])
                    break
            break
    except Exception as e:
        log('peer err',type(e).__name__,e)
