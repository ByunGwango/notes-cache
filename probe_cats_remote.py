#!/usr/bin/env python3
import json,urllib.request,urllib.parse,time,concurrent.futures,os,re
UA='VOMEDIA-cat-probe/2.0'
SEEDS=[
'Category:History of China','Category:Historical images of China','Category:Photographs of China',
'Category:China in the 20th century','Category:20th century in China',
'Category:Republic of China (1912–1949)','Category:Chinese Civil War','Category:Second Sino-Japanese War',
'Category:Cultural Revolution','Category:Great Leap Forward','Category:Mao Zedong',
'Category:Chinese propaganda posters','Category:Propaganda posters of China',
'Category:19th century in China','Category:1900s in China','Category:1910s in China','Category:1920s in China',
'Category:1930s in China','Category:1940s in China','Category:1950s in China','Category:1960s in China','Category:1970s in China',
'Category:Chinese Communist Party','Category:People\'s Republic of China (1949–present)','Category:PRC',
'Category:History of Beijing','Category:History of Shanghai','Category:History of Nanjing','Category:History of Tianjin',
'Category:History of Guangdong','Category:History of Fujian','Category:History of Zhejiang','Category:History of Jiangsu',
'Category:History of Sichuan','Category:History of Yunnan','Category:History of Shandong','Category:History of Henan',
'Category:History of Hubei','Category:History of Hunan','Category:History of Shaanxi','Category:History of Shanxi',
'Category:History of Liaoning','Category:History of Jilin','Category:History of Heilongjiang','Category:History of Hebei',
'Category:History of Anhui','Category:History of Jiangxi','Category:History of Guangxi','Category:History of Guizhou',
'Category:History of Gansu','Category:History of Qinghai','Category:History of Xinjiang','Category:History of Tibet',
'Category:History of Inner Mongolia','Category:History of Hainan','Category:History of Taiwan',
'Category:History of Hong Kong','Category:History of Macau',
]
BAD_RE=re.compile(r'(19[7-9]\d|20\d\d|21st[- ]century)',re.I)
def api(params):
 params={**params,'format':'json','formatversion':'2'}
 u='https://commons.wikimedia.org/w/api.php?'+urllib.parse.urlencode(params)
 for a in range(4):
  try:
   req=urllib.request.Request(u,headers={'User-Agent':UA,'Accept':'application/json'})
   return json.loads(urllib.request.urlopen(req,timeout=30).read().decode())
  except Exception:
   time.sleep(1.5+a)
 return {}
def get_subcats(cat):
 d=api({'action':'query','list':'categorymembers','cmtitle':cat,'cmtype':'subcat','cmlimit':'500'})
 return cat,[x['title'] for x in d.get('query',{}).get('categorymembers',[]) if not BAD_RE.search(x['title'])]
visited=set(SEEDS); bydepth={0:list(SEEDS)}; frontier=list(SEEDS)
for depth in range(1,4):
 nxt=[]
 with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
  futs=[ex.submit(get_subcats,c) for c in frontier]
  for fut in concurrent.futures.as_completed(futs):
   c,subs=fut.result()
   for s in subs:
    if s not in visited and len(visited)<9000:
     visited.add(s); nxt.append(s)
 bydepth[depth]=nxt; print('depth',depth,'new',len(nxt),'total',len(visited),flush=True)
 frontier=nxt
 if len(visited)>=9000 or not frontier: break
cats=list(visited); info={}
batches=[cats[i:i+50] for i in range(0,len(cats),50)]
def get_info(chunk):
 d=api({'action':'query','prop':'categoryinfo','titles':'|'.join(chunk)})
 out={}
 for pg in d.get('query',{}).get('pages',[]):
  ci=pg.get('categoryinfo') or {}; out[pg['title']]={'files':ci.get('files',0) or 0,'subcats':ci.get('subcats',0) or 0,'pages':ci.get('pages',0) or 0}
 return out
with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
 for out in ex.map(get_info,batches): info.update(out)
out={'depth':{str(k):v for k,v in bydepth.items()},'info':info}
raw=json.dumps(out,ensure_ascii=False).encode()
open('cat_probe_result.json','wb').write(raw)
print('CATS',len(info),'FILES',sum(v['files'] for v in info.values()),flush=True)
tok=os.environ.get('GITHUB_TOKEN'); repo=os.environ.get('GITHUB_REPOSITORY')
if tok and repo:
 import base64
 u=f'https://api.github.com/repos/{repo}/contents/data/cat_probe_result.json'
 h={'Authorization':'Bearer '+tok,'Accept':'application/vnd.github+json','User-Agent':'cat-probe'}
 body={'message':'update cat probe result','content':base64.b64encode(raw).decode(),'branch':'main'}
 try:
  r=urllib.request.urlopen(urllib.request.Request(u,headers=h),timeout=20); old=json.load(r); body['sha']=old['sha']
 except Exception: pass
 req=urllib.request.Request(u,data=json.dumps(body).encode(),headers={**h,'Content-Type':'application/json'},method='PUT')
 try:
  r=urllib.request.urlopen(req,timeout=30); print('UPLOADED',r.status,flush=True)
 except Exception as e: print('UPLOAD_ERR',repr(e)[:200],flush=True)
