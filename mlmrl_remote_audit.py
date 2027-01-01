#!/usr/bin/env python3
"""Remote audit for MLMRL-Hub (existing book/document files + new uploads).

Covers:
- Existing Hub book/document files (~13k): fast light metadata/path thematic scan
  for every file; deep download/OCR check for new uploads, flagged items, and a
  deterministic sample of existing files.
- Future 全国总书目/<volume>/<category>/... uploads: light + deep checks for rough
  publication-year match against the catalog volume, child/comic exclusion, path.
- New MLMRL-Hub uploads from relay state/zlib_shards/mlmrl_*.json: full deep check
  plus thematic fit / no random off-topic intrusion checks.

State: state/audit_shards/mlmrl_<shard>.jsonl.gz (audit_v=hub2), resumable.
"""
import argparse, base64, collections, concurrent.futures, gzip, hashlib, io, json
import os, re, subprocess, sys, tempfile, time, urllib.parse, urllib.request
import warnings
warnings.filterwarnings('ignore')

AUDIT_V = 'hub2'
ALLOWED_EXT = ('pdf', 'epub', 'djvu', 'chm', 'mobi', 'azw3')
BOOK_EXTS = {'.pdf', '.epub', '.docx', '.doc', '.txt', '.md', '.html', '.htm',
             '.mobi', '.azw3', '.chm', '.djvu'}
ALLOWED_PREFIXES = ('书刊/马哲/', '书刊/经济/', '书刊/政治/', '书刊/历史/', '书刊/其他/')
CAT_DST = {
    '马克思主义与左翼理论': '书刊/马哲/',
    '党史与革命史': '书刊/历史/',
    '哲学与政治经济学': '书刊/经济/',
    '国际共运': '书刊/政治/',
    '苏联东欧研究': '书刊/政治/',
    '稀缺版本与卷册': '书刊/其他/',
}

CHILD_COMIC_TITLE_RE = re.compile(
    r'(连环画|小人书|低幼|少儿|儿童绘本|绘本|注音本|注音版|拼音读物|幼儿园|学前班|'
    r'小学生|小学课本|初中课本|高中课本|寒假作业|暑假作业|同步练习|教辅|中考|高考|奥数|'
    r'中小学课本|中小学教材|少年儿童出版社|儿童出版社)')
NOISE_TITLE_RE = re.compile(
    r'(风水|八字|算命|星座|塔罗|占卜|起名|相面|营销|微商|成功学|传销|股票|炒股|基金|'
    r'理财|彩票|赌|养生|菜谱|美食|旅游攻略|宠物|游戏攻略|美容|减肥|穿搭|情感|恋爱)')
EXAM_TITLE_RE = re.compile(
    r'(考研|英语四级|英语六级|四级真题|六级真题|公务员考试|教师资格考试|司法考试|'
    r'法律职业资格考试|中考真题|高考真题|课后习题答案|名师辅导|高考志愿|'
    r'雅思考试|托福考试|新概念英语|商务英语|旅游英语|英语会话|英语口语|'
    r'英语语法|英语词汇|日语语法|日语词汇|基础日语|现代日语|大学英语|中学英语)')
OFF_TOPIC_RE = re.compile(
    r'(英语|日语|俄语|法语|德语|韩语|西班牙语|外语|口语|会话手册|语法|词汇|英汉|汉英|'
    r'四级|六级|雅思|托福|新概念英语|商务英语|旅游英语|单词手册|考研|考博|高考|中考|'
    r'公务员考试|司法考试|教师资格|注册会计师|法考|真题|模拟题|押题|题库|教辅|同步练习|'
    r'课后习题|教材全解|辅导书|中小学教材|小学课本|初中课本|高中课本|菜谱|烹饪|食谱|养生|'
    r'保健|美容|减肥|穿搭|旅游|旅行|攻略|育儿|亲子|宠物|游戏|编程|Python|Java|C\\+\\+|'
    r'网页设计|Photoshop|CAD|室内设计|装修|电工|焊工|汽修|汽车维修|机械维修|会计|审计|'
    r'税务|股票|炒股|基金|理财|保险|营销|销售|微商|电商|成功学|传销|风水|八字|算命|'
    r'星座|塔罗|占卜|起名|相面|恋爱|情感|婚姻|言情|武侠|玄幻|修仙|网络小说|漫画|绘本|'
    r'连环画|少儿|低幼|儿童读物|中小学|易经|周易|南怀瑾|灵修|冥想|瑜伽|励志|鸡汤|口才|'r'职场|创业|投资|期货|比特币|区块链|房地产|房产|家居|驾驶|驾照|美食|烘焙|茶艺|花艺|'r'手机|电脑|办公|Excel|Word|PPT|编程|算法|人工智能|大数据|机器学习|医学|护理|临床|'r'药理|中医|针灸|按摩|健身|运动|球类|钓鱼|园艺|种植|养殖|兽医|农业技术|机械|电气|电子|'r'电路|焊工|钳工|车工|数控|模具|建筑|施工|预算|造价|考试|招聘|留学|移民|签证|翻译|'r'写作|作文|范文|'
    r'english|japanese|russian|french|german|korean|spanish|grammar|vocabulary|conversation|'
    r'exam|test prep|cookbook|recipe|travel guide|programming|python|java|cad|photoshop|'
    r'marketing|sales|stock|invest|real estate|feng shui|horoscope|astrology|beauty|weight loss|'
    r'parenting|pet|game|romance|fantasy|manga|comic)', re.I)
CHILD_CONTENT_RE = re.compile(
    r'(连环画|小人书|低幼|少儿|儿童绘本|绘本|注音版|注音本|拼音读物|幼儿园|学前班|'
    r'小学生|少年儿童出版社|儿童出版社)')
NOISE_CONTENT_RE = re.compile(
    r'(风水|八字|算命|成功学|传销|星座|塔罗|占卜|理财|炒股|菜谱|旅游攻略|游戏攻略|美容|减肥|恋爱)')
EXAM_CONTENT_RE = re.compile(
    r'(全国硕士研究生|公务员考试|教师资格考试|司法考试|英语四级|英语六级|中考真题|'
    r'高考真题|课后习题答案|同步练习)')
# Broad thematic evidence: leftist/Marxist/revolution/party history + history/politics/
# philosophy/economics/society/literature/memoir/region studies (CJK + English).
CORE_THEME_RE = re.compile(
    r'(马克思|恩格斯|列宁|斯大林|毛泽东|毛主席|马列|共产党|共产国际|共产主义|社会主义|'
    r'资本主义|无产阶级|资产阶级|阶级斗争|革命|解放|工人运动|工农|红军|八路军|解放军|'
    r'延安|抗日|抗战|文革|文化大革命|红卫兵|知青|上山下乡|苏联|苏维埃|俄国|俄罗斯|东欧|'
    r'波兰|匈牙利|捷克|罗马尼亚|南斯拉夫|阿尔巴尼亚|托洛茨基|布哈林|卢森堡|葛兰西|'
    r'考茨基|伯恩施坦|第二国际|第三国际|第四国际|国际共运|左翼|激进|无政府|巴黎公社|'
    r'十月革命|布尔什维克|孟什维克|民粹|帝国主义|殖民|民族解放|第三世界|不结盟|古巴|'
    r'越南|朝鲜|政治经济学|哲学|唯物|辩证|唯心|资本论|剩余价值|剥削|压迫|反帝|反修|'
    r'批修|斗批改|五七干校|人民公社|合作社|计划经济|国营|工会|学生运动|青年运动|妇女运动|'
    r'鲁迅|左联|革命文学|样板戏|红色|长征|井冈山|南昌起义|秋收起义|根据地|解放区|土改|'
    r'土地改革|三反五反|反右|大跃进|四清|林彪|四人帮|江青|周恩来|刘少奇|邓小平|陈独秀|'
    r'李大钊|瞿秋白|王明|张国焘|彭德怀|贺龙|陈毅|刘伯承|叶剑英|朱德|华国锋|胡耀邦|'
    r'戈尔巴乔夫|叶利钦|勃列日涅夫|赫鲁晓夫|铁托|卡斯特罗|格瓦拉|胡志明|金日成|霍查|'
    r'齐奥塞斯库|卢卡奇|阿尔都塞|萨特|马尔库塞|哈贝马斯|齐泽克|巴迪欧|朗西埃|阿甘本|'
    r'奈格里|情境主义|法兰克福|批判理论|文化研究|后殖民|女性主义|性别|种族|黑人|民权|'
    r'反战|和平运动|生态社会主义|意识形态|辩证法|异化|帝国|民族问题|战争|军事|教育革命|'
    r'宗教|法律|法学|伦理|逻辑|美学|人类学|社会学|传记|回忆录|回忆|生平|日记|年谱|文集|'
    r'全集|选集|著作|手稿|书信|访谈|口述|史料|档案|报刊|社论|传$|抗战|内战|解放战争|'
    r'国际|外交|政治|经济|历史|社会|文学|艺术|文化|思想|理论|主义|批判|国家|阶级|运动|'
    r'组织|政策|制度|改革|开放|建国|劳动|世界|亚洲|非洲|欧洲|美洲|中东|巴勒斯坦|以色列|'
    r'乌克兰|美国|英国|法国|德国|日本|中国|矛盾论|实践论|选集|文选|语录|袖珍|小红书|'r'刘少奇|周恩来|任弼时|陈云|彭真|薄一波|李先念|聂荣臻|徐向前|罗荣桓|粟裕|习仲勋|'r'王洪文|张春桥|姚文元|康生|陈伯达|张闻天|王稼祥|博古|李立三|向忠发|顾顺章|李德|'r'联共|季诺维也夫|加米涅夫|李可夫|齐奥塞斯库|波尔布特|卡扎菲|恩维尔|阿尔巴尼亚|'r'南斯拉夫|罗马尼亚|匈牙利|捷克斯洛伐克|东德|民主德国|波罗的海|高加索|中亚|'r'柬埔寨|老挝|巴基斯坦|孟加拉|斯里兰卡|尼泊尔|不丹|缅甸|泰国|马来|新加坡|印尼|菲律宾|'r'伊朗|伊拉克|叙利亚|黎巴嫩|埃及|利比亚|阿尔及利亚|突尼斯|摩洛哥|苏丹|埃塞俄比亚|'r'索马里|南非|拉丁美洲|拉美|墨西哥|巴西|智利|阿根廷|秘鲁|哥伦比亚|委内瑞拉|玻利维亚|'r'厄瓜多尔|加拿大|葡萄牙|希腊|土耳其|欧盟|北约|第三世界|霸权|新自由主义|凯恩斯|'r'全球化|金融危机|经济危机|商品|货币|价值|社会民主|民主社会主义|托派|罢工|改良|'r'政党|政权|意识形态|异化|后人类|媒介|传播|文艺|音乐|电影|戏剧|诗歌|小说|'r'历史学|政治学|经济学|教育学|心理学|神学|科学|技术|医学|谍报|情报|提纲|大纲|讲义|'r'liushaoqi|maozedong|zhouenlai|dengxiaoping|zhude|linbiao|selectedworks|'r'arab|spring|revolution|socialism|communism|'
    r'marx|engels|lenin|stalin|mao|soviet|russia|capital|class|imperial|colonial|anarch|'
    r'leftist|radical|labour|labor|worker|peasant|party|history|politic|philosoph|econom|'
    r'critical|theory|feminist|race|empire|war|military|women|gender|memoir|biograph|'
    r'communist|socialist|proletariat|bourgeois|movement|independence|decolon|asia|africa|'
    r'europe|america|china|france|germany|japan|italy|spain|mexico|cuba|vietnam|korea|'
    r'palestine|israel|ukraine)', re.I)

OCR = None
def init_worker():
    global OCR
    from rapidocr_onnxruntime import RapidOCR
    OCR = RapidOCR()

def norm(s):
    return re.sub(r'\s+', ' ', str(s or '')).strip()

def load_state_gz(path):
    out = {}
    if not path or not os.path.exists(path):
        return out
    try:
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                r = json.loads(line)
                if r.get('dst'):
                    out[r['dst']] = r
    except Exception as e:
        print('load state error', repr(e)[:200], flush=True)
    return out

def save_state_gz(path, state):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    tmp = path + '.tmp'
    with gzip.open(tmp, 'wt', encoding='utf-8', compresslevel=6) as f:
        for k in sorted(state):
            f.write(json.dumps(state[k], ensure_ascii=False, separators=(',', ':')) + '\n')
    os.replace(tmp, path)

def load_uploaded(repo_root, state_tag='mlmrl'):
    sdir = os.path.join(repo_root, 'state', 'zlib_shards')
    out = {}
    if not os.path.isdir(sdir):
        return out
    for name in sorted(os.listdir(sdir)):
        if not name.endswith('.json'):
            continue
        if not name.startswith(state_tag + '_'):
            continue
        if 'canary' in name:
            continue
        try:
            d = json.load(open(os.path.join(sdir, name), encoding='utf-8'))
        except Exception:
            continue
        for key, rec in (d.get('done') or {}).items():
            if not isinstance(rec, dict):
                continue
            if rec.get('status') != 'uploaded' or not rec.get('dst'):
                continue
            dst = rec['dst']
            old = out.get(dst)
            if old is None or float(rec.get('t') or 0) >= float(old.get('t') or 0):
                out[dst] = {'key': key, 't': rec.get('t') or 0, 'commit': rec.get('commit') or '',
                            'size': rec.get('size'), 'pages': rec.get('pages'), 'sha256': rec.get('sha256') or ''}
    return out

def load_queues(repo_root):
    qdir = os.path.join(repo_root, 'queues')
    by_key = {}; by_dst = {}
    if not os.path.isdir(qdir):
        return by_key, by_dst
    for name in sorted(os.listdir(qdir)):
        if not (name.endswith('.json') or name.endswith('.json.gz')):
            continue
        try:
            p = os.path.join(qdir, name)
            if name.endswith('.gz'):
                with gzip.open(p, 'rt', encoding='utf-8') as f:
                    q = json.load(f)
            else:
                q = json.load(open(p, encoding='utf-8'))
        except Exception:
            continue
        items = q.get('items') if isinstance(q, dict) else q
        for x in (items or []):
            if not isinstance(x, dict):
                continue
            if x.get('key'):
                by_key[x['key']] = x
            if x.get('dst'):
                by_dst[x['dst']] = x
    return by_key, by_dst

def load_rejected(repo_root, state_tag='mlmrl'):
    rels = ('state/mlmrl_audit_rejected.json', 'state/audit_shards/mlmrl_rejected.json') if state_tag == 'mlmrl' else (f'state/{state_tag}_audit_rejected.json',)
    for rel in rels:
        p = os.path.join(repo_root, rel)
        if os.path.exists(p):
            try:
                d = json.load(open(p, encoding='utf-8'))
                return set(d.get('paths') or [])
            except Exception:
                pass
    return set()

def _urlopen_hf_retry(req, timeout=60, attempts=8):
    last = None
    for i in range(attempts):
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 500, 502, 503, 504):
                ra = e.headers.get('Retry-After') if e.headers else None
                try:
                    wait = float(ra) if ra else 0
                except Exception:
                    wait = 0
                if not wait:
                    wait = min(60, 2 ** min(i, 5)) + (i % 3)
                print('TREE_HTTP_RETRY', e.code, 'wait', round(wait, 1), 'attempt', i + 1, flush=True)
                time.sleep(wait)
                continue
            raise
        except Exception as e:
            last = e
            time.sleep(min(30, 2 + i * 2))
    raise last


def fetch_remote_tree(endpoint, repo):
    """Fetch recursive HF repo tree with Link pagination."""
    token = os.environ.get('HF_TOKEN', '')
    base = endpoint.rstrip('/') + '/api/datasets/' + repo + '/tree/main?recursive=true&limit=1000'
    out = {}
    url = base
    for _ in range(40):
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        if token:
            req.add_header('Authorization', 'Bearer ' + token)
        with _urlopen_hf_retry(req, timeout=60) as r:
            data = json.loads(r.read().decode('utf-8'))
            link = r.headers.get('Link') or ''
        for x in (data or []):
            if x.get('type') == 'file' or (x.get('type') is None and x.get('path')):
                out[x['path']] = int(x.get('size') or 0)
        m = re.search(r'<([^>]+)>;\s*rel="next"', link)
        if not m:
            break
        url = m.group(1)
        if url.startswith('/'):
            url = endpoint.rstrip('/') + url
    return out

def extract_page(doc, idx, do_ocr):
    import numpy as np
    page = doc[idx]
    txt = ''
    try:
        txt = page.get_text() or ''
    except Exception:
        pass
    if len(re.sub(r'\s+', '', txt)) >= 50:
        return txt, False, bool(page.get_images(full=True))
    imgs = False
    try:
        imgs = bool(page.get_images(full=True))
    except Exception:
        pass
    if not do_ocr:
        return txt, False, imgs
    try:
        pix = page.get_pixmap(dpi=105)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        res, _ = OCR(arr)
        out = ' '.join(x[1] for x in (res or []) if len(x) > 1 and x[1])
        return out, True, imgs
    except Exception:
        return txt, False, imgs

def make_sheet_b64(doc, idxs):
    try:
        from PIL import Image
        ims = []
        for i in idxs[:4]:
            pix = doc[i].get_pixmap(dpi=34)
            im = Image.frombytes('RGB', [pix.width, pix.height], pix.samples)
            im.thumbnail((140, 195))
            ims.append(im)
        if not ims:
            return None
        W = sum(x.width for x in ims); H = max(x.height for x in ims)
        sh = Image.new('RGB', (W, H), 'white')
        x = 0
        for im in ims:
            sh.paste(im, (x, 0)); x += im.width
        bio = io.BytesIO()
        sh.save(bio, format='JPEG', quality=62)
        b = bio.getvalue()
        if len(b) > 60000:
            return None
        return base64.b64encode(b).decode('ascii')
    except Exception:
        return None

def download_file(dst, out_path, endpoint, repo):
    url = endpoint.rstrip('/') + '/datasets/' + repo + '/resolve/main/' + urllib.parse.quote(dst, safe='/')
    token = os.environ.get('HF_TOKEN', '')
    env = os.environ.copy()
    for k in list(env):
        if 'PROXY' in k.upper():
            env.pop(k, None)
    cmd = ['curl', '-4', '--noproxy', '*', '-L', '--fail', '--silent', '--show-error',
           '--connect-timeout', '20', '--max-time', '420', '--retry', '2', '--retry-delay', '2']
    if token:
        cmd += ['-H', 'Authorization: Bearer ' + token]
    cmd += ['-o', out_path, '-w', '%{http_code} %{size_download} %{speed_download}', url]
    p = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=480)
    if p.returncode != 0:
        raise RuntimeError('curl rc=%s %s' % (p.returncode, p.stderr.decode('utf-8', 'ignore')[:180]))
    sz = os.path.getsize(out_path) if os.path.exists(out_path) else 0
    if sz < 1024:
        raise RuntimeError('downloaded too small %d' % sz)
    return sz

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()

def modern_year_context(text):
    pat = r'(?<!\d)(20(?:2[0-9]|3[0-9]))\s*年?'
    out = []
    s = norm(text)
    for m in re.finditer(pat, s):
        ctx = s[max(0, m.start() - 36):m.end() + 36]
        if re.search(r'出版|印刷|版次|印次|定价|ISBN|发行|重印', ctx):
            out.append(ctx[:120])
    return out

def parse_volume_years(vol):
    m = re.search(r'(\d{4})(?:\s*[-–—至]\s*(\d{4}))?', str(vol or ''))
    if not m:
        return None
    lo = int(m.group(1)); hi = int(m.group(2) or m.group(1))
    return lo, hi

def colophon_years(text):
    s = norm(text); out = []
    for m in re.finditer(r'(?<!\d)(19[4-7]\d|20[0-2]\d)\s*年?', s):
        ctx = s[max(0, m.start() - 36):m.end() + 36]
        if re.search(r'出版|印刷|版次|印次|发行|初版|再版|修订|年\s*[0-9]{1,2}\s*月', ctx):
            out.append(int(m.group(1)))
    return sorted(set(out))

def metadata_year(qmeta):
    if not qmeta:
        return None
    for k in ('match_year', 'year', 'source_date', 'pub_year'):
        v = qmeta.get(k)
        if v:
            m = re.search(r'(19[4-7]\d|20[0-2]\d)', str(v))
            if m:
                return int(m.group(1))
    return None

def light_analyze(dst, qmeta, origin):
    b = os.path.basename(dst)
    stem = os.path.splitext(b)[0]
    ext = os.path.splitext(b)[1].lower().lstrip('.')
    is_zsm = dst.startswith('全国总书目/')
    audit_type = 'zongshumu' if is_zsm else 'hub'
    rec = {'dst': dst, 'file': b, 'ext': ext, 't': time.time(), 'audit_v': AUDIT_V,
           'origin': origin, 'audit_type': audit_type, 'depth': 'light', 'light_done': True,
           'attempt': 0, 'flags': [], 'high': [], 'medium': []}
    if qmeta:
        rec['queue'] = {k: qmeta.get(k) for k in
                        ('key', 'hash', 'title', 'year', 'match_year', 'source_date', 'volume',
                         'category', 'query', 'ext', 'size', 'dst', 'source_title') if qmeta.get(k) is not None}
        rec['in_queue'] = True
    if dst.startswith('全国总书目/'):
        parts = dst.split('/')
        vol = parts[1] if len(parts) > 1 else ''
        rec['catalog_volume'] = vol
        yrange = parse_volume_years(vol)
        if yrange:
            rec['catalog_years'] = list(yrange)
        else:
            rec['medium'].append('catalog_volume_unknown'); rec['flags'].append('catalog_volume_unknown')
        if len(parts) < 4:
            rec['medium'].append('bad_catalog_path'); rec['flags'].append('bad_catalog_path')
        if any(p == '_待分类' or '待分类' in p for p in parts):
            rec['medium'].append('uncategorized_path'); rec['flags'].append('uncategorized_path')
        title = str((qmeta or {}).get('title') or stem)
        if CHILD_COMIC_TITLE_RE.search(title) or CHILD_COMIC_TITLE_RE.search(dst):
            rec['high'].append('child_comic_title'); rec['flags'].append('child_comic_title')
        y = metadata_year(qmeta)
        if y is not None:
            rec['meta_year'] = y
            if yrange:
                lo, hi = yrange
                if not (lo - 1 <= y <= hi + 1):
                    rec['high'].append('catalog_year_mismatch'); rec['flags'].append('catalog_year_mismatch')
                elif not (lo <= y <= hi):
                    rec['flags'].append('catalog_year_near_margin')
    else:
        title = str((qmeta or {}).get('title') or stem)
        theme_text = title + ' ' + stem + ' ' + dst + ' ' + ' '.join(
            str((qmeta or {}).get(k) or '') for k in ('category', 'query'))
        has_theme = bool(CORE_THEME_RE.search(theme_text))
        rec['theme_hit'] = has_theme
        if CHILD_COMIC_TITLE_RE.search(title) or CHILD_COMIC_TITLE_RE.search(dst):
            rec['high'].append('child_comic_title'); rec['flags'].append('child_comic_title')
        if NOISE_TITLE_RE.search(title):
            rec['high'].append('noise_title'); rec['flags'].append('noise_title')
        if EXAM_TITLE_RE.search(title):
            rec['medium'].append('exam_or_cram_title'); rec['flags'].append('exam_or_cram_title')
        if OFF_TOPIC_RE.search(title) and not has_theme:
            rec['medium'].append('off_topic_title'); rec['flags'].append('off_topic_title')
        if not has_theme:
            rec['medium'].append('weak_topic_fit'); rec['flags'].append('weak_topic_fit')
    rec['flags'] = sorted(set(rec['flags']))[:]
    rec['high'] = sorted(set(rec['high']))
    rec['medium'] = sorted(set(rec['medium']))
    rec['risk'] = 'high' if rec['high'] else ('medium' if rec['medium'] else 'ok')
    return rec

def check_one(task):
    dst, qmeta, dup_flag, do_ocr, endpoint, repo, origin = task
    import fitz
    b = os.path.basename(dst)
    ext = os.path.splitext(b)[1].lower().lstrip('.')
    is_zsm = dst.startswith('全国总书目/')
    audit_type = 'zongshumu' if is_zsm else 'hub'
    rec = {'dst': dst, 'file': b, 'ext': ext, 't': time.time(), 'audit_v': AUDIT_V,
           'origin': origin, 'audit_type': audit_type, 'depth': 'deep', 'light_done': True,
           'deep_done': True, 'attempt': 1, 'flags': [], 'high': [], 'medium': []}
    title = norm((qmeta or {}).get('title') or os.path.splitext(b)[0])
    if qmeta:
        rec['queue'] = {k: qmeta.get(k) for k in
                        ('key', 'hash', 'title', 'year', 'match_year', 'source_date', 'volume',
                         'category', 'query', 'ext', 'size', 'dst', 'source_title') if qmeta.get(k) is not None}
        rec['in_queue'] = True
    else:
        rec['in_queue'] = False
        rec['medium'].append('not_in_queue')
    if dup_flag:
        rec['medium'].append('duplicate_uploaded_basename')

    def add(kind, name):
        lst = rec[kind]
        if name not in lst:
            lst.append(name)
        if name not in rec['flags']:
            rec['flags'].append(name)

    if not is_zsm:
        if ext not in ALLOWED_EXT:
            add('high', 'bad_ext')
        # Path-layout checks disabled: Hub/Library trees evolved and CAT_DST/ALLOWED_PREFIXES are stale.
    else:
        parts = dst.split('/')
        vol = parts[1] if len(parts) > 1 else ''
        rec['catalog_volume'] = vol
        yrange = parse_volume_years(vol)
        if yrange:
            rec['catalog_years'] = list(yrange)
        else:
            add('medium', 'catalog_volume_unknown')
        if len(parts) < 4:
            add('medium', 'bad_catalog_path')
        if any(p == '_待分类' or '待分类' in p for p in parts):
            add('medium', 'uncategorized_path')
        qv = str((qmeta or {}).get('volume') or '')
        if qv and vol and qv != vol:
            add('medium', 'catalog_volume_mismatch')

    t = norm(title)
    if CHILD_COMIC_TITLE_RE.search(t) or CHILD_COMIC_TITLE_RE.search(dst):
        add('high', 'child_comic_title')
    if not is_zsm:
        if NOISE_TITLE_RE.search(t):
            add('high', 'noise_title')
        if EXAM_TITLE_RE.search(t):
            add('medium', 'exam_or_cram_title')
        try:
            yr = int(str((qmeta or {}).get('year') or '0')[:4] or 0)
        except Exception:
            yr = 0
        if yr > 2019:
            add('high', 'year_after_2019')
        if yr and yr < 1500:
            add('medium', 'bad_year')

    td = tempfile.mkdtemp(prefix='mlmrl-audit-')
    tmp = os.path.join(td, 'f.' + (ext or 'bin'))
    doc = None
    try:
        rec['size'] = download_file(dst, tmp, endpoint, repo)
        head = open(tmp, 'rb').read(300)
        if rec['size'] < 10000:
            add('high', 'file_too_small')
        magic_ok = True
        if ext == 'pdf':
            magic_ok = head.startswith(b'%PDF')
        elif ext in ('epub', 'docx', 'odt', 'zip'):
            magic_ok = head.startswith(b'PK')
        elif ext == 'djvu':
            magic_ok = head.startswith(b'AT&TFORM')
        elif ext == 'chm':
            magic_ok = head.startswith(b'ITSF')
        elif ext in ('mobi', 'azw3'):
            magic_ok = (b'BOOKMOBI' in head or b'TPZ' in head or b'PalmDOC' in head or
                        head[:16].startswith(b'PK'))
        if not magic_ok:
            add('high', 'magic_mismatch')
        rec['sha256'] = sha256_file(tmp)
        rec['magic_ok'] = magic_ok
        joined = ''

        if ext == 'pdf' and magic_ok:
            doc = fitz.open(tmp)
            rec['pages'] = doc.page_count
            try:
                rec['meta'] = {str(k): str(v)[:240] for k, v in (doc.metadata or {}).items() if v}
            except Exception:
                rec['meta'] = {}
            if doc.page_count < 6:
                add('high', 'too_few_pages')
            elif doc.page_count < 20:
                add('medium', 'short_book')
            generated = []
            for i in range(max(0, doc.page_count - 8), doc.page_count):
                try:
                    tx = doc[i].get_text() or ''
                except Exception:
                    tx = ''
                if ('Document generated by Anna' in tx or 'annas-blog.org' in tx or
                        ('Generated by Anna' in tx and 'Archive' in tx)):
                    generated.append(i)
            if generated:
                rec['generated_pages'] = len(generated); rec['flags'].append('generated_tail_page')
            gset = set(generated)
            content_idx = [i for i in range(doc.page_count) if i not in gset] or [doc.page_count - 1]
            chosen = []
            for i in content_idx[:3] + content_idx[-3:]:
                if i not in chosen:
                    chosen.append(i)
            ocr_pages = []; img_pages = 0
            for i in chosen:
                try:
                    tx, used_ocr, has_img = extract_page(doc, i, do_ocr)
                except Exception:
                    tx, used_ocr, has_img = '', False, False
                if has_img:
                    img_pages += 1
                tx = norm(tx)
                if tx:
                    ocr_pages.append([i, tx[:1600]])
            joined = '\n'.join(x for _, x in ocr_pages)
            rec['ocr_text_snippet'] = norm(joined)[:900]
            rec['ocr_chars'] = len(joined.strip())
            rec['chosen_pages'] = len(chosen)
            rec['image_pages'] = img_pages
            if rec['ocr_chars'] < 10:
                add('medium', 'ocr_empty')
            if CHILD_CONTENT_RE.search(joined):
                add('high', 'child_comic_content')
            if (doc.page_count <= 64 and chosen and
                    img_pages >= max(1, len(chosen) - 1) and
                    (rec['ocr_chars'] / max(1, len(chosen))) < 80):
                add('medium', 'picture_book_suspect')
            if rec['high'] or rec['medium']:
                sheet = make_sheet_b64(doc, chosen)
                if sheet:
                    rec['sheet_b64'] = sheet
        elif ext == 'epub' and magic_ok:
            try:
                import zipfile
                with zipfile.ZipFile(tmp) as z:
                    names = z.namelist()[:3000]
                    if 'META-INF/container.xml' not in names:
                        add('high', 'epub_bad_container')
                    opf = z.read('META-INF/container.xml').decode('utf-8', 'ignore')
                    m = re.search(r'full-path="([^"]+)"', opf)
                    if m and m.group(1) in names:
                        data = z.read(m.group(1)).decode('utf-8', 'ignore')
                        tm = re.search(r'<dc:title[^>]*>(.*?)</dc:title>', data, re.S | re.I)
                        if tm:
                            rec['epub_title'] = norm(re.sub(r'<[^>]+>', '', tm.group(1)))[:200]
                        cm = re.search(r'<dc:creator[^>]*>(.*?)</dc:creator>', data, re.S | re.I)
                        if cm:
                            rec['epub_creator'] = norm(re.sub(r'<[^>]+>', '', cm.group(1)))[:120]
                    else:
                        add('high', 'epub_bad_opf')
                rec['flags'].append('epub_basic_check')
            except Exception as e:
                add('high', 'file_broken'); rec['err'] = '%s: %s' % (type(e).__name__, str(e)[:160])
        else:
            rec['flags'].append('nonpdf_basic_check'); rec['check_level'] = 'basic'

        if is_zsm:
            # Catalog year check: metadata year first, else OCR colophon year.
            y = metadata_year(qmeta)
            ocr_years = colophon_years(joined) if joined else []
            if ocr_years:
                rec['colophon_years'] = ocr_years
            if y is None and ocr_years:
                # prefer years close to range if multiple; otherwise all for mismatch check
                y = ocr_years[0]
            if y is not None:
                rec['year_used'] = y
                if yrange:
                    lo, hi = yrange
                    if lo - 1 <= y <= hi + 1:
                        rec['flags'].append('catalog_year_ok')
                    elif lo - 3 <= y <= hi + 3:
                        add('medium', 'catalog_year_near_mismatch')
                    else:
                        add('high', 'catalog_year_mismatch')
            elif yrange:
                add('medium', 'catalog_year_unverified')
        else:
            # Hub thematic fit / no random intrusion + content exclusions.
            joined_n = norm(joined)
            if joined_n:
                if NOISE_CONTENT_RE.search(joined_n):
                    add('high', 'noise_content')
                if EXAM_CONTENT_RE.search(joined_n):
                    add('medium', 'exam_or_cram_content')
                if CHILD_CONTENT_RE.search(joined_n):
                    add('high', 'child_comic_content')
            theme_text = t + ' ' + dst + ' ' + joined_n + ' ' + ' '.join(
                str((qmeta or {}).get(k) or '') for k in ('category', 'query'))
            has_theme = bool(CORE_THEME_RE.search(theme_text))
            rec['theme_hit'] = has_theme
            if OFF_TOPIC_RE.search(t) and not has_theme:
                add('medium', 'off_topic_title')
            if joined_n and OFF_TOPIC_RE.search(joined_n) and not has_theme:
                add('medium', 'off_topic_content')
            if not has_theme:
                add('medium', 'weak_topic_fit')
            my = modern_year_context(joined_n)
            if my:
                rec['modern_years'] = my[:3]
                add('medium', 'post_2019_colophon_year')

        rec['risk'] = 'high' if rec['high'] else ('medium' if rec['medium'] else 'ok')
    except Exception as e:
        rec['err'] = '%s: %s' % (type(e).__name__, str(e)[:200])
        rec['risk'] = 'error'
        rec['deep_done'] = False
    finally:
        if doc is not None:
            try: doc.close()
            except Exception: pass
        try:
            for x in os.listdir(td):
                try: os.remove(os.path.join(td, x))
                except Exception: pass
            os.rmdir(td)
        except Exception:
            pass
    rec['flags'] = sorted(set(rec.get('flags') or []))
    rec['high'] = sorted(set(rec.get('high') or []))
    rec['medium'] = sorted(set(rec.get('medium') or []))
    return rec

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--repo', default='VoiceOfML/MLMRL-Hub')
    ap.add_argument('--repo-root', default='.')
    ap.add_argument('--state', required=True)
    ap.add_argument('--shards', type=int, default=int(os.environ.get('SHARDS', '1')))
    ap.add_argument('--shard-index', type=int, default=int(os.environ.get('SHARD_INDEX', '0')))
    ap.add_argument('--limit', type=int, default=40)
    ap.add_argument('--workers', type=int, default=2)
    ap.add_argument('--endpoint', default=os.environ.get('HF_ENDPOINT_AUDIT', 'https://huggingface.co'))
    ap.add_argument('--no-ocr', action='store_true')
    ap.add_argument('--scope', choices=['all', 'new'], default='all')
    ap.add_argument('--deep-sample', type=float, default=0.02)
    ap.add_argument('--tree-json', default='', help='optional local tree JSON for debugging')
    ap.add_argument('--light-only', action='store_true')
    args = ap.parse_args()

    if args.shards < 1 or not (0 <= args.shard_index < args.shards):
        raise SystemExit('bad audit shard args %s/%s' % (args.shard_index, args.shards))
    import re as _re
    _m = _re.match(r'^(.+)_\d+\.jsonl\.gz$', os.path.basename(args.state))
    state_tag = _m.group(1) if _m else 'mlmrl'
    uploaded = load_uploaded(args.repo_root, state_tag)
    by_key, by_dst = load_queues(args.repo_root)
    rejected = load_rejected(args.repo_root, state_tag)
    uploaded = {k: v for k, v in uploaded.items() if k not in rejected}
    try:
        if args.tree_json:
            tr = json.load(open(args.tree_json, encoding='utf-8'))
            remote_files = {}
            for x in tr:
                if isinstance(x, str):
                    remote_files[x] = 0
                elif isinstance(x, dict) and (x.get('type') == 'file' or x.get('type') is None):
                    remote_files[x.get('path')] = int(x.get('size') or 0)
        else:
            remote_files = fetch_remote_tree(args.endpoint, args.repo)
    except Exception as e:
        print('TREE_FETCH_ERR', repr(e)[:240], flush=True)
        remote_files = {}
    # Candidates: all book/document files in Hub tree + uploaded state records.
    candidate_set = {p for p in remote_files if os.path.splitext(p)[1].lower() in BOOK_EXTS}
    if args.scope == 'all':
        candidate_set |= set(uploaded)
    else:
        candidate_set &= set(uploaded)
    candidate_set = {p for p in candidate_set if p not in rejected}
    all_paths = sorted(candidate_set)
    if args.shards > 1:
        paths = [p for p in all_paths if int(hashlib.md5(p.encode('utf-8')).hexdigest()[:8], 16) % args.shards == args.shard_index]
    else:
        paths = all_paths

    def nb(p):
        s = os.path.splitext(os.path.basename(p))[0]
        s = re.sub(r'[（(]\d{4}[）)]', '', s)
        return re.sub(r'[\s\-—_·、,，.。:：;；!！?？\'"“”‘’《》<>〈〉]+', '', s).lower()
    nb_count = collections.Counter(nb(k) for k in uploaded)
    state = load_state_gz(args.state)
    light_changed = 0
    for p in paths:
        q = by_key.get((uploaded.get(p) or {}).get('key')) or by_dst.get(p)
        origin = 'new_upload' if p in uploaded else 'existing'
        old = state.get(p)
        if not old or old.get('audit_v') != AUDIT_V or not old.get('light_done'):
            lr = light_analyze(p, q, origin)
            state[p] = lr
            light_changed += 1
        else:
            # refresh origin if it became a new upload
            if origin == 'new_upload' and old.get('origin') != 'new_upload':
                old['origin'] = 'new_upload'
                light_changed += 1
    if light_changed:
        save_state_gz(args.state, state)
    if args.light_only:
        print('MLMRL_AUDIT_LIGHT_ONLY candidates=%d state=%d light_done=%d light_todo=%d' % (
            len(all_paths), len(state), sum(1 for r in state.values() if r.get('light_done')), light_changed), flush=True)
        print('MLMRL_AUDIT_DONE {} state_records=%d' % len(state), flush=True)
        return

    def deep_todo(p):
        rec = state.get(p) or {}
        if rec.get('audit_v') != AUDIT_V:
            return False
        if rec.get('deep_done') and rec.get('depth') == 'deep':
            return False
        origin = rec.get('origin')
        risk = rec.get('risk')
        if origin == 'new_upload':
            return True
        if risk in ('high', 'medium'):
            return True
        if args.deep_sample > 0 and (int(hashlib.md5(p.encode('utf-8')).hexdigest()[:8], 16) % 10000) < int(args.deep_sample * 10000):
            return True
        return False

    todo = [p for p in paths if deep_todo(p)]
    def prio(p):
        r = state.get(p) or {}
        b = os.path.basename(p)
        sus = bool(CHILD_COMIC_TITLE_RE.search(b) or NOISE_TITLE_RE.search(b) or EXAM_TITLE_RE.search(b))
        if r.get('origin') == 'new_upload':
            return (0, 0 if sus else 1, -float((uploaded.get(p) or {}).get('t') or 0), p)
        if r.get('risk') in ('high', 'medium'):
            return (1, 0 if r.get('risk') == 'high' else 1, 0, p)
        return (2, 0 if sus else 1, 0, p)
    todo.sort(key=prio)
    if args.limit:
        todo = todo[:args.limit]
    print('MLMRL_AUDIT repo=%s remote_files=%d candidates=%d uploaded=%d rejected=%d state=%d light_done=%d light_todo=%d todo=%d workers=%d shard=%d/%d ocr=%s endpoint=%s' % (
        args.repo, len(remote_files), len(all_paths), len(uploaded), len(rejected), len(state),
        sum(1 for r in state.values() if r.get('light_done')), light_changed, len(todo), args.workers,
        args.shard_index, args.shards, not args.no_ocr, args.endpoint), flush=True)
    if not todo:
        print('MLMRL_AUDIT_DONE {} state_records=%d' % len(state), flush=True)
        return

    t0 = time.time(); counts = collections.Counter(); done = 0
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers, initializer=init_worker) as ex:
        futs = {}
        it = iter(todo)
        for _ in range(min(len(todo), max(1, args.workers * 2))):
            p = next(it, None)
            if p is None:
                break
            q = by_key.get((uploaded.get(p) or {}).get('key')) or by_dst.get(p)
            origin = (state.get(p) or {}).get('origin') or ('new_upload' if p in uploaded else 'existing')
            futs[ex.submit(check_one, (p, q, nb_count[nb(p)] > 1, not args.no_ocr, args.endpoint, args.repo, origin))] = p
        while futs:
            for fut in concurrent.futures.as_completed(list(futs)):
                p = futs.pop(fut)
                try:
                    rec = fut.result()
                except Exception as e:
                    rec = {'dst': p, 'file': os.path.basename(p), 't': time.time(), 'audit_v': AUDIT_V,
                           'attempt': 1, 'err': '%s: %s' % (type(e).__name__, str(e)[:180]), 'risk': 'error',
                           'depth': 'deep', 'deep_done': False, 'light_done': True,
                           'origin': (state.get(p) or {}).get('origin') or 'existing',
                           'audit_type': 'zongshumu' if p.startswith('全国总书目/') else 'hub'}
                if rec.get('risk') == 'error':
                    prev = state.get(p) or {}
                    rec['attempt'] = int(prev.get('attempt') or 0) + 1
                    rec['deep_done'] = False
                else:
                    rec['attempt'] = 1
                    rec['deep_done'] = True
                # preserve light flags/fields not overwritten
                prev = state.get(p) or {}
                if prev.get('light_done'):
                    rec.setdefault('origin', prev.get('origin'))
                    rec.setdefault('audit_type', prev.get('audit_type'))
                    if prev.get('queue') and not rec.get('queue'):
                        rec['queue'] = prev['queue']
                rec['audit_v'] = AUDIT_V
                rec['source'] = 'actions_remote'
                state[p] = rec
                counts[rec.get('risk')] += 1
                done += 1
                if rec.get('risk') in ('high', 'medium'):
                    print('HIT', rec.get('dst'), rec.get('risk'), rec.get('high'), rec.get('medium'),
                          '|', (rec.get('ocr_text_snippet') or rec.get('err') or '')[:180], flush=True)
                if done % 5 == 0 or done == len(todo):
                    save_state_gz(args.state, state)
                    el = max(1e-9, time.time() - t0)
                    print('MLMRL_AUDIT_PROGRESS %d/%d %.1fs %.2f/s last=%s risk=%s' % (
                        done, len(todo), el, done / el, rec.get('file', '')[:60], rec.get('risk')), flush=True)
                np = next(it, None)
                if np is not None:
                    q = by_key.get((uploaded.get(np) or {}).get('key')) or by_dst.get(np)
                    origin = (state.get(np) or {}).get('origin') or ('new_upload' if np in uploaded else 'existing')
                    futs[ex.submit(check_one, (np, q, nb_count[nb(np)] > 1, not args.no_ocr, args.endpoint, args.repo, origin))] = np
                break
    save_state_gz(args.state, state)
    print('MLMRL_AUDIT_DONE', dict(counts), 'state_records', len(state), flush=True)

if __name__ == '__main__':
    main()
