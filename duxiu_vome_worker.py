#!/usr/bin/env python3
"""Duxiu partial-BT fallback worker for VoiceOfML/VOMEBOOK pending items."""
import argparse, collections, hashlib, json, os, re, sys, time, bisect
from huggingface_hub import HfApi, CommitOperationAdd
from pypinyin import lazy_pinyin
from duxiu_gpcr_worker import fetch_torrent, parse_torrent, discover_peers, BlockDownloader, build_blocks, assemble, log, md5file

def _pkey(name):
    name=os.path.splitext(name)[0]
    c0=name[0] if name else ''
    if not ('\u4e00'<=c0<='\u9fff'): return (0,'')
    sx=re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]','',name)
    py=' '.join(lazy_pinyin(sx,style=0,errors='default'))
    return (1,py)

class VomeTree:
    def __init__(self, api, repo):
        self.api=api; self.repo=repo; self.files={}; self.parts={}; self.loaded=set(); self.vmap={}
        roots=[]; 
        for x in api.list_repo_tree(repo_id=repo, repo_type='dataset', recursive=False):
            p=getattr(x,'path',None)
            if p: roots.append(p)
        self.roots=sorted(roots)
        for r in self.roots:
            if '赞助' in r or '额外' in r: continue
            m=re.search(r'第(.+?)批成果集成', r)
            if not m: continue
            key='第'+m.group(1)+'批'
            if key=='第二批' and '2018.7' not in r: continue
            self.vmap.setdefault(key,r)
        log('VOME roots',len(self.roots),'batches',len(self.vmap))
    def _load_root(self,root):
        if root in self.loaded: return
        entries=list(self.api.list_repo_tree(repo_id=self.repo, repo_type='dataset', path_in_repo=root, recursive=True))
        fs={}
        for x in entries:
            p=getattr(x,'path',None); sz=getattr(x,'size',None)
            if p and sz is not None: fs[p]=int(sz)
        self.files.update(fs)
        g={}
        for p in fs:
            if not p.lower().endswith('.pdf'): continue
            rootp=p.split('/')[0]
            if '赞助' in rootp or '额外' in rootp: continue
            parent='/'.join(p.split('/')[:-1]); bn=parent.split('/')[-1]
            m=re.search(r'part\s*(\d+)', bn, re.I)
            if not m: continue
            g.setdefault(int(m.group(1)),{}).setdefault(parent,[]).append(p.rsplit('/',1)[1])
        if g:
            parts={}
            for num,parents in g.items():
                parent=max(parents,key=lambda q:len(parents[q]))
                parts[num]=(parent,parents[parent])
            if '第三批' in root: parts={k:v for k,v in parts.items() if k<=4}
            elif '第五批' in root: parts={k:v for k,v in parts.items() if k==1}
            ks=sorted(parts); items=[]
            for num in ks:
                parent,names=parts[num]
                for nm in names: items.append((_pkey(nm),num))
            items.sort(key=lambda t:t[0])
            self.parts[root]={'parts':parts,'nums':ks,'keys':[t[0] for t in items],'nums_sorted':[t[1] for t in items]}
        self.loaded.add(root)
        log('VOME_LOAD_ROOT',root,'files',len(fs),'parts',sorted(self.parts.get(root,{}).get('nums',[])))
    def pick_part(self,root,basename):
        info=self.parts.get(root)
        if not info: raise RuntimeError('no parts under '+root)
        k=_pkey(basename)
        if k[0]==0: return info['parts'][info['nums'][0]][0]
        keys=info['keys']; nums=info['nums_sorted']
        pos=bisect.bisect_left(keys,k)
        lo=max(0,pos-5); hi=min(len(nums),pos+5)
        c=collections.Counter(nums[lo:hi])
        if not c: num=info['nums'][-1]
        else:
            best=c.most_common(); mx=best[0][1]
            tied=[n for n,v in best if v==mx]
            near=nums[pos] if pos<len(nums) else nums[-1]
            num=near if near in tied else tied[0]
        return info['parts'][num][0]
    def safe_dst(self,dst,size):
        base,ext=os.path.splitext(dst); i=0; cur=dst
        while cur in self.files:
            if self.files[cur]==size: return None
            i+=1; cur='%s_补%d%s'%(base,i,ext)
        return cur
    def resolve_dst(self,batch,filename,size):
        root=self.vmap.get(batch)
        if not root: raise RuntimeError('unknown batch %r available %s'%(batch,sorted(self.vmap.keys())))
        self._load_root(root)
        parent=self.pick_part(root,filename)
        return self.safe_dst(parent+'/'+filename,size)

def vdownload(info_hash,total,plen,needed,refs,group,args):
    peers=discover_peers(info_hash,total,[])
    if not peers: return None, 'no peers'
    dl=BlockDownloader(info_hash,total,plen,needed,peers,timeout=args.peer_timeout)
    ok=dl.run(); log('VOME_DOWNLOAD_DONE',ok,len(dl.got),'/',len(needed))
    target_ok=[all(k in dl.got for k,_,_,_ in tr) for tr in refs]
    for rnd in range(1,args.retry_rounds+1):
        if all(target_ok): break
        missing={}
        for i,t in enumerate(group):
            if target_ok[i]: continue
            for k,_,_,_ in refs[i]:
                if k not in dl.got: missing[k]=needed[k]
        if not missing: break
        log('VOME_RETRY',rnd,'missing',len(missing))
        peers2=discover_peers(info_hash,total,[]) or peers
        dl2=BlockDownloader(info_hash,total,plen,missing,peers2,timeout=args.peer_timeout)
        dl2.run(); log('VOME_RETRY_DONE',len(dl2.got),'/',len(missing))
        dl.got.update(dl2.got)
        target_ok=[all(k in dl.got for k,_,_,_ in tr) for tr in refs]
    return (dl, target_ok), None

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--manifest',required=True)
    ap.add_argument('--repo',default='VoiceOfML/VOMEBOOK')
    ap.add_argument('--state',default='state/duxiu_vome_results.json')
    ap.add_argument('--work',default='/tmp/duxiu_vome_work')
    ap.add_argument('--peer-timeout',type=int,default=300)
    ap.add_argument('--retry-rounds',type=int,default=2)
    ap.add_argument('--dry-run',action='store_true')
    args=ap.parse_args()
    targets=json.load(open(args.manifest))
    os.makedirs(args.work,exist_ok=True)
    state={}
    if os.path.exists(args.state):
        try: state=json.load(open(args.state))
        except: state={}
    state.setdefault('records',{})
    log('VOME_START',len(targets),'repo',args.repo,'dry',args.dry_run)
    token=os.environ.get('HF_TOKEN')
    api=HfApi(token=token) if token else None
    vtree=VomeTree(api,args.repo) if api else None
    groups=collections.OrderedDict()
    for t in targets: groups.setdefault(t['data_folder'],[]).append(t)
    pending=[]; pending_bytes=[0]
    def save_state():
        os.makedirs(os.path.dirname(args.state) or '.',exist_ok=True)
        tmp=args.state+'.tmp'; json.dump(state,open(tmp,'w'),ensure_ascii=False,indent=1); os.replace(tmp,args.state)
    def flush():
        if not pending: return
        batch=list(pending)
        ops=[CommitOperationAdd(path_in_repo=p['dst'],path_or_fileobj=p['tmp']) for p in batch]
        res=None; last=None
        for attempt in range(6):
            try:
                res=api.create_commit(repo_id=args.repo,repo_type='dataset',operations=ops,commit_message='Duxiu VOMEBOOK fill: %d files'%len(batch)); break
            except Exception as e:
                last=e; log('VOME_UPLOAD_ERR',attempt,type(e).__name__,str(e)[:160])
                time.sleep(15 if '429' in str(e) else 5*(attempt+1))
        for p in batch:
            rec=state['records'].setdefault(p['key'],{})
            if res is not None:
                cid=str(getattr(res,'oid',res)); rec.update({'status':'uploaded','dst':p['dst'],'src_md5':p['md5'],'pages':p['pages'],'commit':cid,'t':time.time(),'repo':args.repo})
                log('VOME_UPLOADED',p['key'],p['dst']); 
                try: os.remove(p['tmp'])
                except: pass
            else:
                rec.update({'status':'upload_error','dst':p['dst'],'t':time.time()})
        pending.clear(); pending_bytes[0]=0; save_state()
    for gi,(df,group) in enumerate(groups.items()):
        log('VOME_GROUP',gi,df,'targets',len(group))
        tor=fetch_torrent(group[0]['magnet'],os.path.join(args.work,'tor','g%d'%gi))
        if not tor:
            for t in group: state['records'][t['ss']]={'status':'error','error':'no torrent metadata','t':time.time()}
            save_state(); continue
        meta,info,root,files,trs=parse_torrent(tor)
        btih=os.path.splitext(os.path.basename(tor))[0]
        try: info_hash=bytes.fromhex(btih)
        except Exception: continue
        plen=int(info['piece length']); total=sum(l for l,_ in files)
        files_info={}; off=0; want={t['aacid'] for t in group}
        for ln,path in files:
            for w in list(want):
                if w in path: files_info[w]=(off,ln); want.discard(w)
            off+=ln
        group=[t for t in group if t['aacid'] in files_info]
        # precheck remote & assign dst
        check=[]
        for t in group:
            try: dst=vtree.resolve_dst(t['batch'],t['filename'],t['pdf_size']) if vtree else ('/tmp/dry/'+t['filename'])
            except Exception as e:
                state['records'][t['ss']]={'status':'error','error':'resolve dst: %s'%str(e)[:160],'t':time.time()}; log('VOME_DST_ERR',t['ss'],e); continue
            if dst is None:
                state['records'][t['ss']]={'status':'skip','reason':'exists_same_size','title':t['title'],'t':time.time()}; log('VOME_SKIP_EXISTS',t['ss']); continue
            t['dst']=dst; check.append(t)
        group=check; save_state()
        if not group: continue
        needed,refs=build_blocks(group,files_info,total,plen)
        log('VOME_BLOCKS',len(needed),'files',len(group),'pieces',len(set(k[0] for k in needed)))
        got,err=vdownload(info_hash,total,plen,needed,refs,group,args)
        if err:
            for t in group: state['records'][t['ss']]={'status':'error','error':err,'t':time.time()}
            save_state(); continue
        dl,target_ok=got
        rgroup=[]; rrefs=[]
        for i,t in enumerate(group):
            if target_ok[i]: rgroup.append(t); rrefs.append(refs[i])
            else:
                miss=sum(1 for k,_,_,_ in refs[i] if k not in dl.got)
                state['records'][t['ss']]={'status':'error','error':'partial missing_blocks=%d'%miss,'title':t['title'],'t':time.time()}; log('VOME_PARTIAL',t['ss'],miss)
        if not rgroup: save_state(); continue
        blobs=assemble(dl.got,rrefs,rgroup)
        for t,blob in zip(rgroup,blobs):
            ss=t['ss']; rec={'title':t['title'],'pending_title':t['pending_title'],'aacid':t['aacid'],'data_folder':df,'pdf_size':len(blob),'t':time.time()}
            try:
                md5=hashlib.md5(blob).hexdigest()
                if md5!=t['file_md5']:
                    rec.update({'status':'error','error':'md5 mismatch %s != %s'%(md5,t['file_md5'])}); state['records'][ss]=rec; log('VOME_MD5_FAIL',ss); continue
                if not blob[:5].startswith(b'%PDF'):
                    rec.update({'status':'error','error':'not pdf'}); state['records'][ss]=rec; continue
                pdir=os.path.join(args.work,'pdf'); os.makedirs(pdir,exist_ok=True)
                p=os.path.join(pdir,ss+'.pdf'); open(p,'wb').write(blob)
                import fitz
                doc=fitz.open(p); pages=doc.page_count; repaired=bool(getattr(doc,'is_repaired',False)); render_ok=False
                try:
                    for pi in sorted(set([0,min(1,pages-1),pages//2,pages-1])):
                        if pages<=0: break
                        pix=doc[pi].get_pixmap(dpi=36)
                        if pix.width<=0 or pix.height<=0: raise RuntimeError('empty render')
                    render_ok=True
                except Exception as e: log('VOME_RENDER_FAIL',ss,repr(e)[:100])
                doc.close()
                rec['pages']=pages; rec['integrity']={'md5_ok':True,'size':len(blob),'pages':pages,'render_ok':render_ok,'is_repaired':repaired,'src_md5':t['file_md5']}
                if pages<2 or not render_ok:
                    rec.update({'status':'error','error':'integrity_fail render_ok=%s'%render_ok}); state['records'][ss]=rec; os.remove(p); log('VOME_INTEGRITY_FAIL',ss,pages,render_ok); continue
                rec['status']='pending_upload'
                if args.dry_run or not api:
                    rec['status']='dry_run'; state['records'][ss]=rec; log('VOME_DRY_RUN',ss,pages); os.remove(p); continue
                state['records'][ss]=rec
                pending.append({'key':ss,'tmp':p,'dst':t['dst'],'size':len(blob),'pages':pages,'md5':md5})
                pending_bytes[0]+=len(blob)
                if len(pending)>=8 or pending_bytes[0]>=200*1024*1024: flush()
            except Exception as e:
                rec.update({'status':'error','error':'%s: %s'%(type(e).__name__,str(e)[:200])}); state['records'][ss]=rec; log('VOME_TARGET_ERR',ss,rec['error'])
                save_state()
        save_state()
    flush(); save_state(); log('VOME_DONE',len(state['records']))

if __name__=='__main__': main()
