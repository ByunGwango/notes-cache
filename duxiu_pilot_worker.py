#!/usr/bin/env python3
"""Duxiu single-book end-to-end pilot on GitHub Actions runner."""
import argparse, glob, hashlib, json, os, re, shutil, subprocess, sys, time, zipfile

def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)

def run(cmd, timeout=None, cwd=None, env=None):
    log('RUN', ' '.join(str(x) for x in cmd)[:500])
    p=subprocess.run(cmd, cwd=cwd, env=env, timeout=timeout)
    log('RC', p.returncode)
    return p.returncode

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
        if c.isdigit():
            e=data.index(b':',idx); n=int(data[idx:e]); idx=e+1
            s=data[idx:idx+n]; idx+=n
            return s.decode('utf-8','replace')
        raise ValueError('bad bencode at %d'%idx)
    return dec()

def md5file(path):
    h=hashlib.md5()
    with open(path,'rb') as f:
        while True:
            b=f.read(4*1024*1024)
            if not b: break
            h.update(b)
    return h.hexdigest()

def find_torrent(workdir):
    cands=[]
    for pat in ('*.torrent','**/*.torrent'):
        cands += glob.glob(os.path.join(workdir,pat),recursive=True)
    cands=sorted(set(cands), key=lambda p: os.path.getmtime(p), reverse=True)
    return cands[0] if cands else None

def parse_torrent(tor):
    data=open(tor,'rb').read()
    meta=bdecode(data)
    info=meta.get('info') or {}
    root=info.get('name','')
    if isinstance(root,bytes): root=root.decode('utf-8','replace')
    files=[]
    if info.get('files'):
        for f in info['files']:
            path='/'.join((x.decode('utf-8','replace') if isinstance(x,bytes) else str(x)) for x in f.get('path',[]))
            length=f.get('length')
            if length is None and f.get('length') is not None: length=int(f.get('length'))
            files.append((length, path))
    elif info.get('length'):
        files=[(int(info['length']), root)]
    return meta, root, files

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--magnet', required=True)
    ap.add_argument('--aacid', required=True)
    ap.add_argument('--orig-md5', required=True)
    ap.add_argument('--file-md5', default='')
    ap.add_argument('--file-size', type=int, default=0)
    ap.add_argument('--catalog-size', type=int, default=0)
    ap.add_argument('--ss', default='')
    ap.add_argument('--title', default='')
    ap.add_argument('--work', default='/tmp/duxiu_pilot')
    ap.add_argument('--upload-repo', default='VoiceOfML/duxiu-pilot')
    ap.add_argument('--upload-path', default='')
    args=ap.parse_args()
    os.makedirs(args.work,exist_ok=True)
    tdir=os.path.join(args.work,'torrent'); os.makedirs(tdir,exist_ok=True)
    ddir=os.path.join(args.work,'dl'); os.makedirs(ddir,exist_ok=True)
    log('TARGET', json.dumps({k:v for k,v in vars(args).items() if k!='magnet'}, ensure_ascii=False))
    # 1 metadata-only
    cmd=['aria2c','--bt-metadata-only=true','--bt-save-metadata=true','--seed-time=0',
         '--file-allocation=none','--console-log-level=notice','--summary-interval=30',
         '--timeout=60','--retry-wait=10','--max-tries=0','--dir='+tdir,args.magnet]
    if run(cmd,timeout=180)!=0:
        log('META_FAIL')
    tor=find_torrent(tdir)
    if not tor:
        log('NO_TORRENT_FILE', os.listdir(tdir)); sys.exit(2)
    log('TORRENT', tor, os.path.getsize(tor))
    meta, root, files=parse_torrent(tor)
    log('TORRENT_META', 'root='+str(root), 'files='+str(len(files)), 'total='+str(sum(x[0] for x in files)))
    # choose candidate
    sizes={args.file_size, args.catalog_size} - {0}
    cands=[(i+1,l,p) for i,(l,p) in enumerate(files) if l in sizes]
    if not cands:
        cands=[(i+1,l,p) for i,(l,p) in enumerate(files) if any(x in p for x in [args.aacid,args.orig_md5,args.file_md5])]
    log('CANDIDATES', json.dumps(cands[:20], ensure_ascii=False))
    if len(cands)!=1:
        # prefer exact aacid/name or exact expected size
        exact=[c for c in cands if args.aacid in c[2] or args.orig_md5 in c[2] or args.file_md5 in c[2]]
        if len(exact)==1: cands=exact
    if len(cands)!=1:
        log('CANDIDATE_AMBIGUOUS', len(cands)); sys.exit(3)
    idx,length,tpath=cands[0]
    log('CHOOSE', idx, length, tpath)
    # 2 selective download using local torrent file
    cmd=['aria2c','--select-file='+str(idx),'--seed-time=0','--file-allocation=none',
         '--console-log-level=notice','--summary-interval=30','--timeout=60','--retry-wait=10',
         '--max-tries=0','--dir='+ddir,tor]
    rc=run(cmd,timeout=900)
    if rc!=0:
        log('DL_FAIL', rc); sys.exit(4)
    # locate downloaded file
    want=os.path.basename(tpath)
    all_files=[f for f in glob.glob(os.path.join(ddir,'**/*'),recursive=True) if os.path.isfile(f) and not f.endswith('.torrent')]
    log('DOWNLOADED_FILES', len(all_files), [(os.path.getsize(f),os.path.relpath(f,ddir)) for f in all_files[:10]])
    matches=[f for f in all_files if os.path.basename(f)==want or os.path.getsize(f)==length]
    if not matches: log('PAYLOAD_NOT_FOUND'); sys.exit(5)
    payload=max(matches,key=os.path.getsize)
    got_size=os.path.getsize(payload); got_md5=md5file(payload)
    log('PAYLOAD', payload, 'size', got_size, 'md5', got_md5, 'expected_sizes', sorted(sizes))
    with open(payload,'rb') as f: head=f.read(16)
    log('MAGIC', head.hex())
    if got_size not in sizes:
        log('SIZE_MISMATCH', got_size, sorted(sizes)); sys.exit(6)
    if args.file_md5 and got_md5==args.file_md5:
        log('MD5_MATCH_FILE')
    elif got_md5==args.orig_md5:
        log('MD5_MATCH_ORIG')
    else:
        log('MD5_NO_MATCH', 'got', got_md5, 'orig', args.orig_md5, 'file', args.file_md5)
    # 3 inspect/extract
    zdir=os.path.join(args.work,'extracted'); shutil.rmtree(zdir,ignore_errors=True); os.makedirs(zdir,exist_ok=True)
    pdf_out=os.path.join(args.work,'out.pdf')
    pdf_source=None
    if head.startswith(b'%PDF'):
        log('PAYLOAD_IS_PDF'); shutil.copy2(payload,pdf_out); pdf_source='direct_pdf'
    else:
        is_zip=False; zf=None; names=[]
        try:
            zf=zipfile.ZipFile(payload); names=zf.namelist(); is_zip=True; zf.close()
        except Exception as e:
            log('NOT_ZIP', repr(e)[:120])
        if is_zip:
            log('ZIP_ENTRIES', len(names), names[:20])
            # detect encryption
            zf=zipfile.ZipFile(payload)
            enc=False; enc_name=None
            for zi in zf.infolist():
                if zi.flag_bits & 0x1:
                    enc=True
                    if enc_name is None or zi.file_size < min(x.file_size for x in zf.infolist() if x.flag_bits & 0x1): enc_name=zi.filename
            zf.close()
            pwd=''
            pwd_files=glob.glob('/tmp/pdg-zip-to-pdf/**/passwords.txt',recursive=True)+glob.glob('/tmp/pdg-zip-to-pdf/**/password*.txt',recursive=True)
            pwds=[]
            if pwd_files:
                log('PWD_FILE', pwd_files[0], os.path.getsize(pwd_files[0]))
                with open(pwd_files[0],'r',errors='replace') as f: pwds=[x.strip() for x in f if x.strip()]
            if enc:
                log('ZIP_ENCRYPTED', enc_name)
                import pyzipper
                zf=pyzipper.AESZipFile(payload) if True else zipfile.ZipFile(payload)
                # test smallest encrypted entry
                try:
                    zf.setpassword(b'')
                    zf.read(enc_name); pwd=''
                except Exception:
                    for pw in pwds:
                        for encod in ('utf-8','gb18030'):
                            try:
                                zf.setpassword(pw.encode(encod))
                                zf.read(enc_name); pwd=pw; break
                            except Exception: continue
                        if pwd: break
                try: zf.close()
                except: pass
                if pwd=='': log('ZIP_PWD_NOT_FOUND'); sys.exit(7)
                log('ZIP_PWD_OK', pwd)
            # extract with 7z (handles AES/zipcrypto); keep files
            os.makedirs(zdir,exist_ok=True)
            cmd=['7z','x','-y','-o'+zdir, payload]
            if pwd: cmd.insert(3,'-p'+pwd)
            rc=run(cmd,timeout=300)
            if rc!=0:
                # fallback python extract try
                log('7Z_EXTRACT_FAIL', rc)
                if pwd:
                    zf=pyzipper.AESZipFile(payload); zf.setpassword(pwd.encode('utf-8'))
                    try: zf.extractall(zdir); rc=0
                    except Exception as e: log('PYZIP_EXTRACT_FAIL',repr(e)[:200])
                    try: zf.close()
                    except: pass
            if rc!=0: sys.exit(8)
            extracted=glob.glob(os.path.join(zdir,'**/*'),recursive=True)
            files_ext=[f for f in extracted if os.path.isfile(f)]
            exts={}
            for f in files_ext:
                e=os.path.splitext(f)[1].lower() or '<none>'
                exts[e]=exts.get(e,0)+1
            log('EXTRACTED', len(files_ext), 'exts', exts)
            pdfs=[f for f in files_ext if f.lower().endswith('.pdf') and os.path.getsize(f)>10000]
            if pdfs:
                log('FOUND_PDF_IN_ZIP', len(pdfs), [(os.path.getsize(f),os.path.basename(f)) for f in pdfs[:5]])
                pdf_source=max(pdfs,key=os.path.getsize); shutil.copy2(pdf_source,pdf_out)
            else:
                # 4 convert with windilt then fallback pure python
                wind=glob.glob('/tmp/pdg2pdf-python/pdg2pdf.py')
                mods=[x for x in files_ext if x.lower().endswith('.pdg')]
                log('PDG_COUNT', len(mods))
                if wind:
                    pwd_file=pwd_files[0] if pwd_files else None
                    cmd=['python','-u',wind[0], zdir,'-o',pdf_out,'--no-prompt']
                    if pwd: cmd += ['-p',pwd]
                    elif pwd_file: cmd += ['--pwd-file',pwd_file]
                    log('WINDILT_INPUT_DIR')
                    rc=run(cmd,timeout=1200)
                    if (not os.path.exists(pdf_out) or os.path.getsize(pdf_out)<10000):
                        log('WINDILT_RETRY_ZIP')
                        cmd=['python','-u',wind[0], payload,'-o',pdf_out,'--no-prompt']
                        if pwd: cmd += ['-p',pwd]
                        elif pwd_file: cmd += ['--pwd-file',pwd_file]
                        rc=run(cmd,timeout=1200)
                if not os.path.exists(pdf_out) or os.path.getsize(pdf_out)<10000:
                    pure=glob.glob('/tmp/pdg-zip-to-pdf/**/zip2pdf_pure.py',recursive=True)
                    log('FALLBACK_PURE', pure)
                    if pure:
                        cmd=['python','-u',pure[0],'-p',pwd_file or '','--workdir',os.path.join(args.work,'purework'), payload]
                        rc=run(cmd,timeout=1200)
                        cands_pdf=glob.glob(os.path.join(os.path.dirname(payload),'*.pdf'))
                        log('PURE_PDFS', cands_pdf)
                        if cands_pdf:
                            shutil.copy2(max(cands_pdf,key=os.path.getmtime),pdf_out)
                pdf_source='converted'
        else:
            log('UNSUPPORTED_PAYLOAD'); sys.exit(9)
    if not os.path.exists(pdf_out) or os.path.getsize(pdf_out)<5000:
        log('NO_PDF_OUTPUT'); sys.exit(10)
    size=os.path.getsize(pdf_out); pdf_md5=md5file(pdf_out)
    log('PDF_OUT', pdf_out, 'size', size, 'md5', pdf_md5, 'source', pdf_source)
    # 5 validate with fitz
    import fitz
    doc=fitz.open(pdf_out)
    pages=doc.page_count
    texts=[]; imgs=0
    for i in range(min(pages,5)):
        p=doc[i]
        texts.append(p.get_text()[:300])
        imgs += len(p.get_images(full=True))
    log('PDF_VALIDATE', 'pages', pages, 'images_first5', imgs, 'text_first', json.dumps(texts[0][:180],ensure_ascii=False))
    if pages<6: log('TOO_FEW_PAGES', pages); sys.exit(11)
    doc.close()
    # 6 upload to HF
    tok=os.environ.get('HF_TOKEN')
    if tok:
        from huggingface_hub import HfApi
        api=HfApi(token=tok, endpoint='https://huggingface.co')
        repo=args.upload_repo
        try: api.create_repo(repo_id=repo, repo_type='dataset', private=True, exist_ok=True)
        except Exception as e: log('CREATE_REPO_WARN', type(e).__name__, str(e)[:160])
        up=args.upload_path or ('duxiu_pilot/%s.pdf'%args.ss)
        res=api.upload_file(path_or_fileobj=pdf_out, path_in_repo=up, repo_id=repo, repo_type='dataset', commit_message='duxiu pilot %s %s'%(args.ss,args.title[:60]))
        log('UPLOAD_OK', repo, up, str(res)[:200])
    result={'ss':args.ss,'title':args.title,'aacid':args.aacid,'pdf_size':size,'pdf_md5':pdf_md5,'pages':pages,'source':pdf_source,'upload_repo':args.upload_repo,'upload_path':args.upload_path}
    open(os.path.join(args.work,'result.json'),'w').write(json.dumps(result,ensure_ascii=False,indent=1))
    log('PILOT_DONE', json.dumps(result,ensure_ascii=False))

if __name__=='__main__':
    main()
