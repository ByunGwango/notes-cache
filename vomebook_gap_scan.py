#!/usr/bin/env python3
"""VOMEBOOK-style gap scan on GitHub Actions.

Fetches the current VoiceOfML/VOMEBOOK remote tree, groups PDFs into
series/volume sets, derives missing volumes (internal gaps, known old gaps,
and continuation volumes), searches z-lib on the runner, and writes
candidate manifests with batch attribution.
"""
import argparse, base64, gzip, json, os, re, sys, time, urllib.parse
from collections import Counter, defaultdict

for k in list(os.environ):
    if 'PROXY' in k.upper():
        os.environ.pop(k, None)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from zls_curl import CZ
from huggingface_hub import HfApi

CN = {'零': 0, '一': 1, '二': 2, '三': 3, '四': 4, '五': 5,
      '六': 6, '七': 7, '八': 8, '九': 9}


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def cn2int(s):
    if s.isdigit():
        return int(s)
    if s == '十':
        return 10
    if '十' in s:
        a, b = s.split('十', 1)
        return (CN.get(a, 1) if a else 1) * 10 + (CN.get(b, 0) if b else 0)
    if len(s) == 1:
        return CN.get(s)
    return None


def clean_base(name):
    s = name.split('/')[-1]
    s = re.sub(r'\.(pdf|epub|mobi|azw3|txt|djvu|chm)$', '', s, flags=re.I)
    s = re.sub(r'[_ ]+[czpwdxh](_[a-z_]+)?$', '', s)
    s = re.sub(r'\s*[_\-\s]+\d{6,}\s*$', '', s)  # z-lib numeric id
    s = re.sub(r'\s*z-lib\.(?:org|com|se|sk|ms)\s*$', '', s, flags=re.I)
    return s.strip()


def norm(s):
    s = clean_base(str(s or '')).lower()
    s = re.sub(r'[（(]\s*(?:19|20)\d{2}\s*[）)]\s*$', '', s)
    return re.sub(r'[\s\(\)（）\[\]【】\-—_·、,，.。:：;；!！?？\'"“”‘’《》<>〈〉]+', '', s)


def extract_volume(name):
    """Return (clean series display, set numeric vol strings, set special vols)."""
    s = clean_base(name)
    nums = set()
    specials = set()
    spans = []
    pat = re.compile(r'第\s*([0-9一二三四五六七八九十百]+)\s*(卷|册|辑|集|编|部|分册|期|篇)')
    for m in pat.finditer(s):
        x = cn2int(m.group(1))
        if x is not None and 0 < x <= 300:
            nums.add(str(x))
            spans.append(m.span())
    for m in re.finditer(r'[（(]([0-9一二三四五六七八九十]{1,3})[）)]', s):
        x = cn2int(m.group(1))
        if x is not None and 0 < x <= 300:
            nums.add(str(x))
            spans.append(m.span())
    # trailing standalone number is only a volume if immediately before marker/end
    m = re.search(r'[-—_·\s]+(\d{1,3})\s*$', s)
    if m:
        x = int(m.group(1))
        if 0 < x <= 300:
            nums.add(str(x))
            spans.append(m.span())
    for m in re.finditer(r'全\s*([二三两三四])\s*册', s):
        # 全三册 etc
        n = {'二': 2, '两': 2, '三': 3, '四': 4}.get(m.group(1), 0)
        if n == 2:
            specials.update(['上', '下'])
        elif n >= 3:
            specials.update(['上', '中', '下'])
        spans.append(m.span())
    if re.search(r'上\s*中\s*下', s):
        specials.update(['上', '中', '下'])
    if re.search(r'(?<![一-龥])上\s*下\s*(?:册|卷|篇|集)', s) or re.search(r'[-—_·]上下$', s):
        specials.update(['上', '下'])
    for m in re.finditer(r'(上|中|下)\s*(?:册|卷|篇|集)', s):
        specials.add(m.group(1))
        spans.append(m.span())
    m = re.search(r'[-—_·\s]+(上|中|下)\s*$', s)
    if m:
        specials.add(m.group(1))
        spans.append(m.span())
    ser = s
    for a, b in sorted(spans, reverse=True):
        ser = ser[:a] + ser[b:]
    for tok in ['上册', '下册', '中册', '上卷', '下卷', '中卷', '上篇', '下篇', '中篇',
                '上集', '下集', '中集', '上中下']:
        ser = ser.replace(tok, '')
    ser = re.sub(r'[（(]\s*[）)]', '', ser)
    ser = re.sub(r'[\s\-—_·、,，:：]+$', '', ser).strip(' -—_·、,，:：')
    ser = ser.replace('_z__', '').replace('_z_', '').replace('_c__', '')
    ser = re.sub(r'\s*z-lib\.\w+\s*$', '', ser, flags=re.I)
    return ser, nums, specials


def parse_cards(t):
    out = []
    for m in re.finditer(r'<z-bookcard\b(.*?)>', t, re.S):
        s = m.group(1)
        def g(k):
            mm = re.search(r'\b' + k + r'="([^"]*)"', s)
            return mm.group(1) if mm else ''
        href = g('href')
        parts = href.split('/')
        h = parts[2] if len(parts) > 2 else ''
        slug = parts[3] if len(parts) > 3 else ''
        if slug.endswith('.html'):
            slug = slug[:-5]
        out.append(dict(hash=h, dl=g('download'), ext=g('extension'), size=g('filesize'),
                        year=g('year'), title=urllib.parse.unquote(slug)))
    return out


def decode_pool(raw):
    if not raw:
        return {}
    raw = raw.strip()
    try:
        data = gzip.decompress(base64.b64decode(raw))
        pool = json.loads(data.decode('utf-8'))
    except Exception:
        pool = json.loads(raw)
    out = {}
    if isinstance(pool, list):
        for a in pool:
            f = a.get('file') or ('zlib_acct_' + str(a.get('email', 'x')) + '.json')
            out[f] = a
    elif isinstance(pool, dict):
        for f, a in pool.items():
            if isinstance(a, dict):
                out[f] = a
    return {f: a for f, a in out.items() if a.get('cookies')}


def batch_from_path(p):
    root = p.split('/')[0]
    m = re.search(r'第([^批]+)批', root)
    return ('第' + m.group(1) + '批') if m else ''


def is_excluded_series(series):
    # Per VOMEBOOK rules: do not keep filling Marx/Engels/Lenin/Stalin/Mao
    # complete works / selected works / collected works.
    s = series or ''
    return bool(re.search(r'(马克思|恩格斯|列宁|斯大林|毛泽东|毛主席).{0,18}'
                          r'(全集|选集|文集|文稿|著作集|著作选|书信集|哲学笔记)', s))


def build_groups(files, old_gaps):
    groups = {}
    for p in files:
        if not p.lower().endswith('.pdf'):
            continue
        batch = batch_from_path(p)
        if not batch:
            continue
        ser, nums, specials = extract_volume(p)
        if not nums and not specials:
            continue
        key = norm(ser)
        if len(key) < 4:
            continue
        g = groups.setdefault(key, dict(series=ser, names=Counter(), batches=Counter(),
                                         units=Counter(), nums=set(), specials=set(),
                                         titles=[]))
        g['series'] = ser if len(ser) > len(g.get('series', '')) else g['series']
        g['names'][ser] += 1
        g['batches'][batch] += 1
        g['nums'].update(nums)
        g['specials'].update(specials)
        g['titles'].append(p)
        # capture unit from original filename
        s = clean_base(p)
        mu = re.search(r'第\s*[0-9一二三四五六七八九十百]+\s*(卷|册|辑|集|编|部|分册|期|篇)', s)
        if mu:
            g['units'][mu.group(1)] += 1

    entries = {}
    # first, fresh internal gaps and continuation volumes
    for key, g in groups.items():
        if is_excluded_series(g['names'].most_common(1)[0][0] if g['names'] else g['series']):
            continue
        nums = sorted(int(x) for x in g['nums'] if str(x).isdigit())
        have = set(nums)
        miss_num = []
        if len(nums) >= 2:
            miss_num = [n for n in range(nums[0], nums[-1] + 1) if n not in have]
        # special-volume gaps
        miss_sp = []
        if '上' in g['specials'] and '下' not in g['specials']:
            miss_sp.append('下')
        if '中' in g['specials'] and '下' not in g['specials']:
            if '下' not in miss_sp:
                miss_sp.append('下')
        if '上' in g['specials'] and '中' not in g['specials'] and '下' not in g['specials']:
            # only if another title in this series mentions 中/全三册
            if any(re.search(r'中册|中卷|全三册|上中下', x) for x in g['names']):
                miss_sp.append('中')
        if not miss_num and not miss_sp:
            if len(nums) < 2:
                continue
            src = 'cont'
        else:
            src = 'gap'
        disp = g['names'].most_common(1)[0][0] if g['names'] else g['series']
        unit = g['units'].most_common(1)[0][0] if g['units'] else ''
        entries[key] = dict(key=key, series=disp, unit=unit,
                            have_nums=sorted(have), have_specials=''.join(sorted(g['specials'])),
                            missing_nums=miss_num, missing_specials=miss_sp,
                            max_num=max(nums) if nums else 0,
                            batch=g['batches'].most_common(1)[0][0],
                            src=src, srcs={src}, known_missing=[],
                            priority=0)

    # merge old gap list (exact missing volume info) where series still exists
    old_matched = 0
    old_unmatched = 0
    for it in old_gaps:
        os_name = str(it.get('series') or '').strip()
        ov = str(it.get('vol') or '').strip()
        if not os_name:
            continue
        ok = norm(os_name)
        cand_keys = [k for k in groups if len(k) >= 4 and (k == ok or k in ok or ok in k)]
        if not cand_keys:
            old_unmatched += 1
            continue
        k = max(cand_keys, key=len)
        old_matched += 1
        if k in entries:
            e = entries[k]
        else:
            # old gap for a one-volume series: create an entry if batch known
            g = groups[k]
            disp = g['names'].most_common(1)[0][0] if g['names'] else g['series']
            if is_excluded_series(disp):
                continue
            nums = sorted(int(x) for x in g['nums'] if str(x).isdigit())
            entries[k] = dict(key=k, series=disp, unit=(g['units'].most_common(1)[0][0] if g['units'] else ''),
                              have_nums=nums, have_specials=''.join(sorted(g['specials'])),
                              missing_nums=[], missing_specials=[],
                              max_num=max(nums) if nums else 0,
                              batch=g['batches'].most_common(1)[0][0],
                              src='oldgap', srcs={'oldgap'}, known_missing=[],
                              priority=0)
        e = entries[k]
        if ov:
            if ov not in e['known_missing']:
                e['known_missing'].append(ov)
            if ov.isdigit():
                e['known_missing'] = [str(x) for x in e['known_missing']]
        e['srcs'].add('oldgap')
        if e['src'] != 'gap':
            e['src'] = 'oldgap' if e['src'] == 'oldgap' or not e['missing_nums'] and not e['missing_specials'] else 'gap'
        e['priority'] = max(e['priority'], 2)

    # priority: old gaps/internal gaps first, then continuation
    for e in entries.values():
        if e['missing_nums'] or e['missing_specials']:
            e['priority'] = max(e['priority'], 3)
        elif e['known_missing']:
            e['priority'] = max(e['priority'], 2)
        else:
            e['priority'] = 0

    ordered = sorted(entries.values(), key=lambda e: (-e['priority'], -len(e['have_nums']),
                                                       -(len(e['missing_nums']) + len(e['known_missing'])),
                                                       e['series']))
    log('remote pdf files', sum(1 for p in files if p.lower().endswith('.pdf')),
        'series groups', len(groups), 'entries', len(ordered),
        'old_matched', old_matched, 'old_unmatched', old_unmatched,
        'priority_gap', sum(1 for e in ordered if e['priority'] > 0),
        'cont', sum(1 for e in ordered if e['priority'] == 0))
    return groups, ordered


def accepted_vols(entry, title):
    ser, nums, specials = extract_volume(title)
    # title must contain series key (either direction for slightly noisy OCR names)
    nt = norm(title)
    key = entry['key']
    if key not in nt and nt not in key:
        return []
    have_nums = set(str(x) for x in entry['have_nums'])
    have_sp = set(x for x in entry['have_specials'])
    miss = []
    for n in sorted(nums, key=lambda x: int(x) if str(x).isdigit() else 0):
        if n in have_nums:
            continue
        if str(n) in [str(x) for x in entry['known_missing']] or int(n) in entry['missing_nums']:
            miss.append(n)
        elif entry['priority'] == 0 and str(n).isdigit() and int(n) > entry['max_num']:
            miss.append(n)
    for sp in sorted(specials):
        if sp in have_sp:
            continue
        if sp in entry['missing_specials'] or str(sp) in entry['known_missing']:
            miss.append(sp)
    return miss


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='manifests/vomebook_gap_candidates.json')
    ap.add_argument('--old-gaps', default='manifests/vomebook_old_gaps.json')
    ap.add_argument('--max-queries', type=int, default=0)
    ap.add_argument('--pages', type=int, default=1)
    args = ap.parse_args()

    pool = decode_pool(os.environ.get('ZL_POOL_B64', ''))
    if not pool:
        raise SystemExit('empty account pool')
    log('pool accounts', len(pool))

    token = os.environ.get('HF_TOKEN', '')
    if not token:
        raise SystemExit('HF_TOKEN missing')
    api = HfApi(token=token, endpoint=os.environ.get('HF_ENDPOINT', 'https://huggingface.co'))
    files = api.list_repo_files('VoiceOfML/VOMEBOOK', repo_type='dataset')
    log('remote files', len(files))

    old_gaps = []
    if args.old_gaps and os.path.exists(args.old_gaps):
        try:
            old_gaps = json.load(open(args.old_gaps))
            log('old gaps', len(old_gaps))
        except Exception as e:
            log('old gaps load err', repr(e)[:100])
    groups, entries = build_groups(files, old_gaps)
    remote_norm = {norm(p) for p in files}
    remote_norm.discard('')
    remote_base = {os.path.basename(p) for p in files}

    if args.max_queries and args.max_queries > 0:
        entries = entries[:args.max_queries]
    log('queries', len(entries), 'pages', args.pages)

    out = {}
    seen_norm = set()
    stats = Counter()
    accounts = sorted(pool.items())
    ai = 0

    def fetch(query, page):
        nonlocal ai
        url = '/s/' + urllib.parse.quote(query)
        if page > 1:
            url += '&page=%d' % page
        for attempt in range(min(4, len(accounts))):
            f, a = accounts[ai % len(accounts)]
            ai += 1
            c = CZ(proxy=None)
            c.timeout = 30
            c.cookies = dict(a.get('cookies') or {})
            try:
                code, _, b = c.request(url, retry=3)
            except Exception:
                code, b = 0, b''
            if code == 200 and b:
                return b
            log('FETCH_FAIL', query, 'page', page, 'code', code, 'acct', f[-10:])
            time.sleep(1.5)
        return None

    for qi, e in enumerate(entries, 1):
        q = e['series']
        got = 0
        for page in range(1, args.pages + 1):
            b = fetch(q, page)
            if not b:
                stats['query_fail'] += 1
                break
            rows = parse_cards(b.decode('utf-8', 'ignore'))
            if not rows:
                break
            for r in rows:
                if (r.get('ext') or '').lower() != 'pdf' or not r.get('hash'):
                    continue
                title = (r.get('title') or '').strip()
                if not title:
                    continue
                miss = accepted_vols(e, title)
                if not miss:
                    continue
                h = r['hash']
                if h in out:
                    continue
                n = norm(title)
                if not n or n in remote_norm or n in seen_norm or title in remote_base:
                    stats['dup_remote_or_seen'] += 1
                    continue
                tn = norm(title)
                if any(x in tn for x in ('索引', '目录')) and not any('索引' in e['series'] or '目录' in e['series'] for _ in [0]):
                    # skip index/directory editions unless series itself is an index
                    stats['skip_index'] += 1
                    continue
                year = ''
                try:
                    year = int(str(r.get('year') or '').strip())
                except Exception:
                    year = ''
                rec = dict(hash=h, title=title, year=year, size=r.get('size', ''),
                           dl=r.get('dl', ''), ext='pdf', q=q, page=page,
                           series=e['series'], series_key=e['key'], vol=','.join(str(x) for x in miss),
                           missing_nums=e['missing_nums'], missing_specials=e['missing_specials'],
                           have_nums=e['have_nums'], have_specials=e['have_specials'],
                           batch=e['batch'], src=e['src'], srcs=sorted(e['srcs']))
                out[h] = rec
                seen_norm.add(n)
                stats['new_candidate'] += 1
                got += 1
                stats['source_' + e['src']] += 1
            if len(rows) < 20:
                break
            time.sleep(0.4)
        if qi % 10 == 0 or qi == len(entries):
            log('QUERY %d/%d %s got=%d total=%d' % (qi, len(entries), q[:35], got, len(out)))
        if qi % 5 == 0 or qi == len(entries):
            os.makedirs(os.path.dirname(args.out) or '.', exist_ok=True)
            tmp = args.out + '.tmp'
            payload = dict(generated_at=time.strftime('%Y-%m-%d %H:%M:%S'),
                           stats=dict(stats), candidates=list(out.values()))
            json.dump(payload, open(tmp, 'w'), ensure_ascii=False)
            os.replace(tmp, args.out)
        time.sleep(0.25)

    os.makedirs(os.path.dirname(args.out) or '.', exist_ok=True)
    payload = dict(generated_at=time.strftime('%Y-%m-%d %H:%M:%S'),
                   stats=dict(stats), candidates=list(out.values()))
    json.dump(payload, open(args.out, 'w'), ensure_ascii=False)
    log('DONE total', len(out), dict(stats), 'out', args.out)


if __name__ == '__main__':
    main()
