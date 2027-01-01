#!/usr/bin/env python3
import gzip,hashlib,json,os,re,subprocess,sys,time,urllib.parse
sys.path.insert(0,'.')
from zls_curl import CZ
from account_pool import load_repo_pool
UA='Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/110 Safari/536.36'
def log(*a): print(time.strftime('%H:%M:%S'),*a,flush=True)
def fetch(c,dl,tag):
 url='https://z-lib.ms'+dl
 out='/tmp/delprobe_%s.bin'%tag
 for _ in range(2):
  ck='; '.join(f'{k}={v}' for k,v in c.cookies.items())
  p=subprocess.run(['curl','-sS','-L','--max-time','10','-A',UA,'-H','Cookie: '+ck,'-H','Referer: https://z-lib.ms/','-o',out,'-w','%{http_code} %{size_download}',url],capture_output=True,text=True)
  sz=os.path.getsize(out) if os.path.exists(out) else 0
  body=open(out,'rb').read(12000) if sz else b''
  if body.startswith(b'%PDF'): return 'pdf_ok '+p.stdout.strip()
  if b'Checking your browser' in body:
   try: c.solve_pow(body)
   except Exception as e: return 'pow_err '+str(e)[:50]
   continue
  if b'Daily limit reached' in body: return 'quota_limit '+p.stdout.strip()
  if sz and not body.lstrip().startswith(b'<'): return 'file_ok '+p.stdout.strip()
  return 'http '+(p.stdout or '').strip()
 return 'exhausted'
def main():
 pool=load_repo_pool(os.environ.get('HF_TOKEN',''))
 key,acct=list(pool.items())[0]
 queries=['020新疆人民少数民族文字圆著目中国草命的世界意菱','10252-5','35-6机械原理上沈嘉欲署机麟学增訂本金一新等耦著','趣味代数学']
 for qi,q in enumerate(queries):
  c=CZ(proxy=None); c.timeout=35; c.cookies=dict(acct.get('cookies') or {})
  code,_,b=c.request('/s/'+urllib.parse.quote(q),retry=3)
  log('SEARCH',q,'http',code,'len',len(b or b''))
  html=(b or b'').decode('utf-8','ignore')
  cards=re.findall(r'<z-bookcard\b(.*?)>',html,re.S)
  log(' CARDS',len(cards))
  shown=0
  for s in cards:
   def g(k):
    m=re.search(r'\b'+k+r'="([^"]*)"',s); return m.group(1) if m else ''
   dl=g('download'); href=g('href'); deleted=g('deleted'); ext=g('extension'); year=g('year')
   title=urllib.parse.unquote(href.split('/')[3]) if len(href.split('/'))>3 else ''
   if not dl: continue
   if shown<4:
    r=fetch(c,dl,'%d_%d'%(qi,shown)) if shown==0 else ''
    log('  CARD',shown,'deleted="%s"'%deleted,'ext',ext,'year',year,'dl',dl,'title',title[:40], 'fetch_same' if r else r, r)
    shown+=1
  # explicitly fetch the first card even if we already did? done for shown0
 open('/tmp/delprobe.out','w').write('done\n')
 log('DONE')
if __name__=='__main__': main()
