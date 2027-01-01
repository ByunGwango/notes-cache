#!/usr/bin/env python3
"""Probe selective download from Anna's Archive / Pirate Library Mirror zlib torrents."""
import argparse, json, os, subprocess, sys, time


def bdecode(data):
    def dec(i):
        c = data[i:i+1]
        if c == b'i':
            j = data.index(b'e', i)
            return int(data[i+1:j]), j+1
        if c == b'l':
            i += 1; out = []
            while data[i:i+1] != b'e':
                v, i = dec(i); out.append(v)
            return out, i+1
        if c == b'd':
            i += 1; out = {}
            while data[i:i+1] != b'e':
                k, i = dec(i); v, i = dec(i); out[k] = v
            return out, i+1
        if c.isdigit():
            j = data.index(b':', i); n = int(data[i:j]); j += 1
            return data[j:j+n], j+n
        raise ValueError('bad bencode at %d %r' % (i, c))
    v, _ = dec(0)
    return v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--torrent-path', default='torrent/torrent-zlib2/pilimi-zlib2-21180000-21229999.torrent')
    ap.add_argument('--zids', default='21192115,21196609,21188401,21192465,21193357,21195804,21196493')
    ap.add_argument('--timeout', type=int, default=420)
    args = ap.parse_args()
    zids = set(x.strip() for x in args.zids.split(',') if x.strip())
    url = 'https://raw.githubusercontent.com/GeorgeBin/AZLibrary/main/' + args.torrent_path
    tpath = '/tmp/zl_probe.torrent'
    p = subprocess.run(['curl', '-4', '-sS', '-L', '--max-time', '120', '-o', tpath, url],
                       capture_output=True, text=True)
    print('TORRENT_FETCH', p.returncode, os.path.getsize(tpath) if os.path.exists(tpath) else 0, p.stderr[:200], flush=True)
    if not os.path.exists(tpath) or os.path.getsize(tpath) < 1000:
        raise SystemExit('torrent download failed')
    info = bdecode(open(tpath, 'rb').read())
    ti = info.get(b'info', {})
    files = []
    if b'files' in ti:
        for idx, f in enumerate(ti[b'files'], 1):
            parts = [x.decode('utf-8', 'replace') for x in f.get(b'path', [])]
            files.append((idx, '/'.join(parts), int(f.get(b'length', 0))))
    else:
        files.append((1, ti.get(b'name', b'f').decode('utf-8', 'replace'), int(ti.get(b'length', 0))))
    print('TORRENT_FILES', len(files), 'total_gb', round(sum(x[2] for x in files)/1024**3, 2), flush=True)
    matches = []
    for idx, path, size in files:
        base = os.path.basename(path)
        stem = os.path.splitext(base)[0]
        if base in zids or stem in zids:
            matches.append((size, idx, path))
    matches.sort()
    print('MATCHES', len(matches), [(s, i, p) for s, i, p in matches[:10]], flush=True)
    if not matches:
        raise SystemExit('no matching file')
    size, idx, path = matches[0]
    dl = '/tmp/zl_dl'
    os.makedirs(dl, exist_ok=True)
    cmd = ['timeout', str(args.timeout) + 's', 'aria2c',
           '--select-file=' + str(idx), '--seed-time=0', '--file-allocation=none',
           '--max-connection-per-server=16', '--console-log-level=notice',
           '--summary-interval=10', '--dir=' + dl, tpath]
    print('DOWNLOAD_START', 'idx', idx, 'size', size, 'path', path, 'timeout', args.timeout, flush=True)
    t0 = time.time()
    p2 = subprocess.run(cmd, capture_output=True, text=True)
    print('DOWNLOAD_RC', p2.returncode, 'sec', round(time.time()-t0, 1), flush=True)
    print((p2.stdout or '')[-1500:], flush=True)
    print((p2.stderr or '')[-1000:], flush=True)
    found = []
    for dp, dn, fn in os.walk(dl):
        for f in fn:
            fp = os.path.join(dp, f)
            found.append((fp, os.path.getsize(fp)))
    print('DOWNLOADED_FILES', [(f, s, open(f, 'rb').read(5)) for f, s in found], flush=True)
    if found:
        fp, sz = found[0]
        head = open(fp, 'rb').read(8)
        print('VALID_PDF', head.startswith(b'%PDF'), 'size', sz, flush=True)
    print('PROBE_DL_DONE', flush=True)


if __name__ == '__main__':
    main()
