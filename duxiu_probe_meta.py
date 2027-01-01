import glob,os,sys
def bd(d):
 i=0
 def dec():
  nonlocal i
  c=d[i:i+1]
  if c==b'i':
   i+=1;e=d.index(b'e',i);n=int(d[i:e]);i=e+1;return n
  if c==b'l':
   i+=1;o=[]
   while d[i:i+1]!=b'e':o.append(dec())
   i+=1;return o
  if c==b'd':
   i+=1;o={}
   while d[i:i+1]!=b'e':
    k=dec();v=dec()
    if isinstance(k,bytes):k=k.decode('utf-8','replace')
    o[k]=v
   i+=1;return o
  e=d.index(b':',i);n=int(d[i:e]);i=e+1;s=d[i:i+n];i+=n;return s.decode('utf-8','replace')
 return dec()
t=glob.glob('/tmp/p/*.torrent')[0]
m=bd(open(t,'rb').read()); info=m.get('info',{})
print('TOP_KEYS',list(m.keys()))
print('INFO_KEYS',list(info.keys()))
print('URL_LIST',m.get('url-list'),'HTTP_SEEDS',m.get('httpseeds'))
print('ANNOUNCE',m.get('announce'),'ANNOUNCE_LIST',m.get('announce-list'))
pl=info.get('piece length'); total=info.get('length') or sum(f['length'] for f in info.get('files',[]))
print('PIECE_LENGTH',pl,'TOTAL',total,'PIECES',len(info.get('pieces',b''))//20 if isinstance(info.get('pieces'),bytes) else len(info.get('pieces',[])))
print('name',info.get('name'))
off=0; target=os.environ.get('TARGET'); found=None; files=[]
for f in info.get('files',[]):
 path='/'.join(x.decode('utf-8','replace') if isinstance(x,bytes) else str(x) for x in f['path'])
 ln=f['length']; files.append((off,off+ln,ln,path))
 if target in path: found=(off,off+ln,ln,path)
 off+=ln
print('FOUND',found)
if found:
 s,e,ln,p=found
 p0=s//pl; p1=(e-1)//pl
 print('TARGET_PIECES',p0,p1,'span',p1-p0+1)
 for a,b,l,pa in files:
  fa=a//pl; fb=(b-1)//pl
  if not (fb<p0 or fa>p1):
   print('OVERLAP_FILE',a,b,l,fa,fb,pa)
