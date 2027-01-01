#!/usr/bin/env python3
import subprocess,re,time,hashlib,sys,os
UA='Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/110 Safari/536.36'
class CZ:
    def __init__(self, proxy=None, cookie_file=None, base='https://z-lib.ms'):
        self.proxy=proxy; self.base=base; self.cookies={}; self.timeout=120; self.tmp='/tmp/cz_%d_%d.out'%(os.getpid(),id(self))
        self.cookie_file=cookie_file
        if cookie_file and os.path.exists(cookie_file):
            for line in open(cookie_file):
                if '\t' in line and not line.startswith('#'):
                    p=line.strip().split('\t')
                    if len(p)>=7: self.cookies[p[5]]=p[6]
    def save(self):
        if self.cookie_file:
            with open(self.cookie_file,'w') as f:
                for k,v in self.cookies.items(): f.write(f'.z-lib.ms\tTRUE\t/\tFALSE\t0\t{k}\t{v}\n')
    def _curl(self,args):
        r=subprocess.run(['curl','-s','--compressed','--max-time',str(self.timeout),'-A',UA]+args,capture_output=True)
        return r.stdout
    def request(self,path,data=None,headers=None,retry=6):
        url=path if path.startswith('http') else self.base+path
        for attempt in range(retry):
            args=['-o',self.tmp,'-w','%{http_code}']
            if self.proxy: args+=['-x',self.proxy]
            hdrs=dict(headers or {})
            if self.cookies: hdrs['Cookie']='; '.join(f'{k}={v}' for k,v in self.cookies.items())
            hdrs.setdefault('Accept-Language','en-US,en;q=0.9')
            for k,v in hdrs.items(): args+=['-H',f'{k}: {v}']
            if data is not None:
                args+=['--data-binary',data.decode() if isinstance(data,bytes) else data]
            if os.path.exists(self.tmp): os.remove(self.tmp)
            out=self._curl(args+[url]).decode(errors='ignore')
            if out in ('200','503','400','401','404','204','500','502'):
                body=open(self.tmp,'rb').read() if os.path.exists(self.tmp) else b''
                if out=='503' and b'Checking your browser' in body[:3000]:
                    self.solve_pow(body); continue
                code=int(out); return code,{},body
            time.sleep(2)
        return 0,{},b''
    def solve_pow(self,body):
        c=re.search(rb"a0_0x2a54=\['([0-9A-F]+)','c_token=','array'\]",body).group(1).decode()
        n1=int(c[0],16)
        for i in range(2000000):
            d=hashlib.sha1((c+str(i)).encode()).digest()
            if d[n1]==0xb0 and d[n1+1]==0x0b: break
        self.cookies.pop('bsrv',None)
        self.cookies['c_token']=c+str(i); self.cookies['c_time']=str(int(time.time()))
        print(f'[pow] {c[:16]} n1={n1} i={i}',file=sys.stderr)
    def fetch_to(self,path,out):
        url=path if path.startswith('http') else self.base+path
        for attempt in range(8):
            args=['--compressed','-o',out,'-w','%{http_code}']
            if self.proxy: args+=['-x',self.proxy]
            hdrs={'Cookie':'; '.join(f'{k}={v}' for k,v in self.cookies.items()),'Accept-Language':'en-US,en;q=0.9'}
            for k,v in hdrs.items(): args+=['-H',f'{k}: {v}']
            if os.path.exists(out): os.remove(out)
            outcode=self._curl(args+[url]).decode(errors='ignore')
            if outcode in ('200','503'):
                body=open(out,'rb').read()[:3000] if os.path.exists(out) else b''
                if outcode=='503' and b'Checking your browser' in body:
                    bb=open(out,'rb').read(); self.solve_pow(bb); continue
                return int(outcode), os.path.getsize(out) if os.path.exists(out) else 0
            print('fetch rc',outcode,file=sys.stderr); time.sleep(3)
        return 0,0
