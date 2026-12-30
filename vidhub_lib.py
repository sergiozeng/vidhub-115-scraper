# -*- coding: utf-8 -*-
"""
vidhub_lib.py —— VidHub 刮削助手的共享后端库

把原先散落在 vidhub_autoscrape.py / vidhub_subtitle.py 里的核心能力
抽成可被 GUI 与命令行共同调用的函数。

能力
----
1. 番号提取与候选生成（含资源站域名剔除、素人厂牌编号）
2. MetaTube 元数据查询（两段式：FANZA 优先 -> 全量兜底）
3. 图片下载（poster / backdrop）
4. NFO 生成（Kodi + Jellyfin 兼容，含 metatubeid / uniqueid）
5. 字幕搜索（美亚 迅雷 / 射手 双通道）与下载
6. 按 VidHub 官方规范写入 115 目录

命名规范（VidHub 官方，见 okaapps.com/blog/66d675424a84104810122f20）
    [视频名].nfo
    [视频名]-poster.png / .jpg
    [视频名]-backdrop.png / .jpg
    [视频名]-fanart.png / .jpg
    [视频名].zh-CN.srt          （字幕，与视频同名 + 语言标记）
同时保留通用名 poster.jpg / fanart.jpg / folder.jpg，
以兼容 NFO 内部引用以及 Jellyfin / Emby / Infuse 等其他播放器。
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from xml.dom import minidom

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as CFG  # noqa: E402

# ---------------------------------------------------------------- 常量

METATUBE = CFG.metatube_url()
THUNDER_API = 'https://api-shoulei-ssl.xunlei.com/oracle/subtitle'
SHOOTER_API = 'https://www.shooter.cn/api/subapi.php'
CD2_PROXY = CFG.cd2_proxy_base() or ''

VIDEO_EXTS = ('.mp4', '.mkv', '.avi', '.wmv', '.mov', '.flv', '.ts', '.m4v', '.rmvb')
SUB_EXTS = ('.srt', '.ass', '.ssa', '.sub', '.vtt')

POSTER_NAMES = ['poster.jpg', 'folder.jpg', 'cover.jpg']
FANART_NAMES = ['fanart.jpg', 'backdrop.jpg', 'landscape.jpg']
VIDHUB_POSTER_TPL = '{stem}-poster.jpg'
VIDHUB_BACKDROP_TPL = '{stem}-backdrop.jpg'
VIDHUB_FANART_TPL = '{stem}-fanart.jpg'

TIMEOUT = 45

# 常见资源站域名（含数字的域名会被误判成番号，如 hhd800.com / 4k688.com）
DOMAIN_RE = re.compile(
    r'(?i)\b(?:[a-z0-9-]+\.)+(?:com|net|top|xyz|tv|org|cc|me|info|io|co)\b')


# ---------------------------------------------------------------- 番号

def find_number(text):
    """从文本里提取番号，返回规范化形式 如 JUR-870。

    策略：
    1) 剔除资源站域名（hhd800.com 会被误识别成番号 HHD-800）；
    2) 优先带连字符的匹配（JUR-870 比 JUR870 更可信）；
    3) 同类中取位置靠后者（站点域名@番号 的命名习惯下，番号总在域名之后）。
    """
    if not text:
        return None
    cleaned = re.sub(r'[@\-_]{2,}', ' ', DOMAIN_RE.sub(' ', text))
    hits = []
    for pat, dashed in ((r'(?<![A-Za-z0-9])([A-Za-z]{2,6})-(\d{2,6})(?![0-9])', True),
                        (r'(?<![A-Za-z0-9])([A-Za-z]{2,6})(\d{3,6})(?![0-9])', False)):
        for m in re.finditer(pat, cleaned):
            hits.append((m.start(), dashed, f'{m.group(1)}-{m.group(2)}'))
    if not hits:
        return None
    pool = [h for h in hits if h[1]] or hits
    return max(pool, key=lambda h: h[0])[2]


def number_candidates(folder, video):
    """生成候选番号查询词（按可信度排序）。

    重要：MetaTube 服务端已内置后缀剥离与番号归一化
    （-UC/-C/-LTX/-4K/HD 等，以及 300MIUM-1282 / MKBD-S50 这类特殊写法），
    因此这里**优先把文件名/目录名原样交给服务端**，比本地正则更可靠。
    本地正则仅作兜底。
    """
    stem = os.path.splitext(video)[0]
    base = os.path.basename(folder)
    cands = []

    def add(x):
        if x and x not in cands and len(x) >= 4:
            cands.append(x)

    # 1) 视频名去掉常见后缀后的"纯番号"
    pure = re.sub(r'(?i)[-_.](?:c|uc|ch|hd|4k|ai|uncensored|fhd|1080|2160|hdv|x26[45]|u|un|zh[-_]cn|zh[-_]tw)$',
                  '', stem).strip('-_. ')
    add(pure)
    # 2) 目录名去掉同样的后缀
    add(re.sub(r'(?i)[-_.](?:c|uc|ch|hd|4k|ai|uncensored|fhd|1080|2160)$', '', base).strip('-_. '))
    # 3) 目录名原样
    add(base)
    # 4) 本地正则提取的规范化形式
    add(find_number(stem) or find_number(base))
    return cands


# ---------------------------------------------------------------- HTTP

def api_get(path, **params):
    url = METATUBE + path
    if params:
        url += '?' + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        obj = json.load(r)
    return obj.get('data') if isinstance(obj, dict) and 'data' in obj else obj


def metatube_alive(timeout=8):
    """检查 MetaTube 服务端是否在线（快速探活）。"""
    try:
        req = urllib.request.Request(METATUBE + '/v1/providers',
                                     headers={'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read(64)
        return True
    except Exception:
        return False


def api_bytes(path, **params):
    url = METATUBE + path
    if params:
        url += '?' + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={'Accept': '*/*'})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read()


def _http_get(url, headers=None, timeout=TIMEOUT, raw=False):
    with CFG.urlopen(url, headers=headers or {}, timeout=timeout) as r:
        return r.read() if raw else r.read().decode('utf-8', 'ignore')


# ---------------------------------------------------------------- 元数据

def _cached_ids(number):
    """从 MetaTube 本地缓存库里反查 (provider, id) 映射。

    为什么需要它
    ------------
    MetaTube 的 **搜索接口**（/v1/movies/search?q=XXX）对一部分厂牌番号
    会直接返回 404 —— 典型是 FANZA 的「特别企画」系列（PPPE / HMN 等），
    因为 FANZA 站内没有把它们编进关键词索引。
    但**按精确 id 查**（/v1/movies/FANZA/hmn00933）完全正常。

    而缓存库 metatube.db 的 movie_metadata 表里存着
    (provider, id, number) 的完整映射，用 number 反查即可拿到精确 id。

    返回 [(provider, id), ...]；找不到返回空列表。
    """
    try:
        import sqlite3
    except ImportError:
        return []

    num = (number or '').upper()
    # 只保留字母数字与连字符，避免 SQL 注入式拼接
    safe = re.sub(r'[^A-Za-z0-9\-]', '', num)
    if not safe:
        return []

    for db_path, exists in CFG.metatube_db_candidates():
        if not exists:
            continue
        try:
            con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=5)
        except Exception:
            continue
        try:
            cur = con.cursor()
            rows = cur.execute(
                'select provider, id from movie_metadata '
                'where upper(number) = ? or upper(number) = ?',
                (safe, safe.replace('-', ''))).fetchall()
        except Exception:
            rows = []
        finally:
            try:
                con.close()
            except Exception:
                pass
        if rows:
            # FANZA 优先（JAV 系的 JavBus 源在国内不可达）
            rows.sort(key=lambda r: 0 if (r[0] or '').upper() == 'FANZA' else 1)
            return rows
    return []


def _guess_ids(number):
    """按 FANZA 的 id 命名规律猜测候选 id。

    实测规律：FANZA 的 id = 厂牌小写 + 数字补零到 **5 位**。
        JUR-870  -> jur00870
        JUR-034  -> jur00034
        HMN-933  -> hmn00933
        PPPE-467 -> pppe00467

    注意有些番号带数字前缀（如 `1start00636`、`118abf201`），
    那是从别处（如 JavBus）同步过来的 id，纯猜测猜不到 ——
    那种由 _cached_ids 兜底。

    返回 [(provider, id), ...]。
    """
    m = re.match(r'^([A-Za-z]{2,8})-?(\d{2,6})$', (number or '').strip())
    if not m:
        return []
    prefix, digits = m.group(1).lower(), m.group(2)
    out = []
    for width in (5, 4, 3):
        cand = f'{prefix}{digits.zfill(width)}'
        if cand not in [x[1] for x in out]:
            out.append(('FANZA', cand))
    return out


def _scrape_by_exact_id(number):
    """按精确 id 刮削（search 失败后的兜底）。

    两条路径：
      1) 从 MetaTube 缓存库反查 (provider, id) —— 覆盖带前缀的 id；
      2) 按 FANZA 补零规律猜 id —— 覆盖缓存里没有的番号。
    """
    seen = set()
    # 优先级：FANZA > 猜测的 FANZA id > 缓存里的其它源
    #
    # 为什么 FANZA 优先：缓存库里同一部片可能同时存在 JAV321 / JavBus 条目，
    # 而这些源的 **summary（简介）字段是空的**，而 FANZA 源字段最全
    # （实测同一个 JUR-704：JAV321 简介长度 0，FANZA 简介长度 213）。
    # 如果先用缓存里的 JAV321，NFO 就会写成 <plot />，Emby 里看不到简介。
    cands = ([('FANZA', mid) for _, mid in _guess_ids(number)] +
             _cached_ids(number))
    for provider, mid in cands:
        key = (provider, mid)
        if key in seen:
            continue
        seen.add(key)
        try:
            detail = api_get('/v1/movies/%s/%s' % (
                urllib.parse.quote(str(provider)),
                urllib.parse.quote(str(mid))))
        except Exception:
            continue
        if isinstance(detail, dict) and detail.get('number'):
            detail.setdefault('provider', provider)
            detail.setdefault('id', mid)
            # 简介为空的源不可用，继续找下一个（换个 provider 可能就有）
            if not (detail.get('summary') or '').strip():
                continue
            return detail
    # 退而求其次：拿第一条有 number 的（简介可能为空）
    for provider, mid in cands:
        try:
            detail = api_get('/v1/movies/%s/%s' % (
                urllib.parse.quote(str(provider)),
                urllib.parse.quote(str(mid))))
        except Exception:
            continue
        if isinstance(detail, dict) and detail.get('number'):
            detail.setdefault('provider', provider)
            detail.setdefault('id', mid)
            return detail
    return None


def scrape_detail(number, provider_first=True, allow_fallback=True,
                  retries=2, fallback_timeout=25):
    """按番号刮削，**区分"服务端出错"和"查无此番号"**。

    返回 (info, err)：
      * info 非空        -> 刮到了
      * info 为 None, err 为 None -> 服务端正常响应，但确实没有这个番号
      * info 为 None, err 为字符串 -> 服务端异常（连不上 / 5xx / 超时），需要提示用户

    三段式策略（性能关键）：
      1) 先指定 provider=FANZA —— 日式厂牌番号命中率最高，且**只需 ~2 秒**；
      2) FANZA 未命中时才走全量搜索（并发探测 JavBus 等源）。
         国内 JavBus/JavLibrary 基本连不上，全量搜索要 40~90 秒且常常空手而归，
         所以这里用 fallback_timeout 给它设上限（默认 25 秒），
         让"查不到"快速失败，而不是每条都拖成一分多钟。
         allow_fallback=False 可完全关掉兜底（每条只 ~2 秒）。
      3) 全量也没命中 -> **精确 id 兜底**：从 MetaTube 缓存库反查
         (provider, id)，按 id 直取。专门解决 FANZA「特别企画」系列
         （PPPE / HMN 等）search 返回 404 但 id 查询正常的情况。

    背景：不指定 provider 时服务端并发查所有源，其中 JavBus/JavLibrary
    在国内直连必然 30s 超时，拖垮整个请求（实测 42.7s vs 1.7s）。
    """
    last_err = None
    if provider_first:
        info, err = _search_provider(number, 'FANZA', retries)
        if info:
            return info, None
        if err:
            last_err = err
        # FANZA 没命中 -> 继续全量兜底（如果开启了）
        if not allow_fallback:
            return _scrape_by_exact_id(number), last_err
    info, err = _search_all(number, retries, timeout=fallback_timeout)
    if info:
        return info, None
    if err and not last_err:
        last_err = err
    # 最后一步：精确 id 兜底（search 查不到但 id 查得到的厂牌）
    info = _scrape_by_exact_id(number)
    if info:
        return info, None
    return None, last_err


def scrape(number, provider_first=True, allow_fallback=True):
    """按番号刮削（兼容旧调用：出错时返回 None）。"""
    info, _err = scrape_detail(number, provider_first=provider_first,
                               allow_fallback=allow_fallback)
    return info


def _search_provider(number, provider, retries=2):
    """指定 provider 搜索。"""
    err = None
    for attempt in range(retries + 1):
        try:
            res = api_get('/v1/movies/search', q=number, provider=provider,
                          fallback='true')
            if res:
                return _pick(res, number), None
            return None, None          # 服务端正常应答，只是没这部
        except urllib.error.HTTPError as e:
            err = f'MetaTube 返回 {e.code}（{provider}）'
            if e.code not in (500, 502, 503, 504):
                return None, err
        except Exception as e:
            err = f'MetaTube 无法连接：{type(e).__name__}'
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    return None, err


def _search_all(number, retries=2, timeout=None):
    """全量搜索（所有数据源）。

    默认很慢（40~90 秒）：国内连不上的 JavBus/JavLibrary 会一直等到超时，
    只有其中偶尔能连上的一次才带回来结果。因此这里给一个超时上限，
    让「查不到」快速失败，而不是把每条都拖成 40~90 秒。
    """
    err = None
    for attempt in range(retries + 1):
        try:
            url = METATUBE + '/v1/movies/search?' + urllib.parse.urlencode(
                {'q': number, 'fallback': 'true'})
            req = urllib.request.Request(url,
                                         headers={'Accept': 'application/json'})
            with urllib.request.urlopen(req, timeout=timeout or TIMEOUT) as r:
                obj = json.load(r)
            res = obj.get('data') if isinstance(obj, dict) and 'data' in obj else obj
            if res:
                return _pick(res, number), None
            return None, None
        except urllib.error.HTTPError as e:
            err = f'MetaTube 返回 {e.code}'
            if e.code not in (500, 502, 503, 504):
                return None, err
        except Exception as e:
            err = (f'全源搜索超时（>{timeout}s，已跳过）'
                   if timeout else f'MetaTube 无法连接：{type(e).__name__}')
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    return None, err


def _pick(res, number):
    for r in res:
        if (r.get('number') or '').upper() == number.upper():
            return r
    return res[0]


def enrich(info):
    """补齐详情字段（genres / maker / runtime 等）。"""
    if not info:
        return None
    provider = info.get('provider')
    mid = info.get('id')
    if not provider or not mid:
        return info
    try:
        detail = api_get(f'/v1/movies/{urllib.parse.quote(provider)}/'
                          f'{urllib.parse.quote(mid)}')
        if isinstance(detail, dict):
            merged = dict(info)
            merged.update({k: v for k, v in detail.items() if v not in (None, '', [])})
            return merged
    except Exception:
        pass
    return info


def fetch_images(provider, mid, retries=2):
    """下载海报与背景图二进制。返回 (poster_bytes, fanart_bytes)。"""
    def one(kind):
        for _ in range(retries + 1):
            try:
                return api_bytes(f'/v1/images/{kind}/{urllib.parse.quote(provider)}/'
                                 f'{urllib.parse.quote(mid)}',
                                 ratio='-1', pos='-1', auto='False', quality='100')
            except Exception:
                time.sleep(0.8)
        return None

    poster = one('primary')
    fanart = one('backdrop')
    return poster, fanart


def clean(s):
    if s is None:
        return ''
    return str(s).replace('\r', ' ').replace('\n', ' ').strip()


def build_nfo(info, stem=None):
    """生成 NFO XML（Kodi + Jellyfin 兼容 + metatubeid/uniqueid）。

    `stem` 为视频文件名（不含扩展名）。传入时，NFO 内的
    <poster>/<fanart> 引用会指向 VidHub 规范的前缀名文件
    （如 `JUR-870-poster.jpg`），不再引用通用名 —— 这样即使不写
    通用名副本，NFO 里的引用依然有效。
    不传 stem 时退回通用名（兼容旧行为）。
    """
    nfo = ET.Element('movie')
    title = clean(info.get('title'))
    ET.SubElement(nfo, 'title').text = title
    ET.SubElement(nfo, 'originaltitle').text = title
    ET.SubElement(nfo, 'sorttitle').text = title
    # lockdata=true：告诉 Emby/Kodi「本地 NFO 就是权威数据，不要用在线源覆盖」。
    # 番号片（PPPE / HMN 等特别企画系列）在线元数据源普遍查不到，
    # Emby 每次扫描/刷新都会用查不到的空结果把本地 NFO 覆盖成空壳
    # （只剩番号标题、plot 为空、图片引用丢失）。
    # 加锁后 Emby 会完整采用本地 NFO 的标题/简介/图片。
    ET.SubElement(nfo, 'lockdata').text = 'true'
    if info.get('number'):
        ET.SubElement(nfo, 'number').text = clean(info['number'])
    if info.get('summary'):
        ET.SubElement(nfo, 'plot').text = clean(info['summary'])
    if info.get('series'):
        ET.SubElement(nfo, 'outline').text = clean(info['series'])
    if info.get('release_date'):
        y = str(info['release_date'])[:4]
        if y.isdigit():
            ET.SubElement(nfo, 'year').text = y
        ET.SubElement(nfo, 'premiered').text = str(info['release_date'])[:10]
        ET.SubElement(nfo, 'releasedate').text = str(info['release_date'])[:10]
    if info.get('runtime'):
        try:
            ET.SubElement(nfo, 'runtime').text = str(int(info['runtime']))
        except (TypeError, ValueError):
            pass
    if info.get('score'):
        try:
            ET.SubElement(nfo, 'rating').text = f"{float(info['score']):.1f}"
        except (TypeError, ValueError):
            pass
    ET.SubElement(nfo, 'mpaa').text = 'JP-18+'
    if info.get('director'):
        ET.SubElement(nfo, 'director').text = clean(info['director'])
    for key in ('maker', 'label'):
        if info.get(key):
            ET.SubElement(nfo, 'studio').text = clean(info[key])
    if info.get('homepage'):
        ET.SubElement(nfo, 'website').text = clean(info['homepage'])
    for g in (info.get('genres') or []):
        ET.SubElement(nfo, 'genre').text = clean(g)
    for a in (info.get('actors') or []):
        ac = ET.SubElement(nfo, 'actor')
        ET.SubElement(ac, 'name').text = clean(a)
        ET.SubElement(ac, 'type').text = 'Actor'

    mid_full = f"{info.get('provider')}:{info.get('id')}"
    ET.SubElement(nfo, 'metatubeid').text = mid_full
    uid = ET.SubElement(nfo, 'uniqueid')
    uid.set('type', 'metatube')
    uid.text = mid_full

    # 图片引用：优先指向 VidHub 前缀名文件（不再依赖通用名副本）
    if stem:
        poster_ref = VIDHUB_POSTER_TPL.format(stem=stem)
        fanart_ref = VIDHUB_FANART_TPL.format(stem=stem)
    else:
        poster_ref = POSTER_NAMES[0]
        fanart_ref = FANART_NAMES[0]

    t = ET.SubElement(nfo, 'thumb'); t.set('aspect', 'poster'); t.text = poster_ref
    t = ET.SubElement(nfo, 'thumb'); t.set('aspect', 'landscape'); t.text = fanart_ref
    art = ET.SubElement(nfo, 'art')
    ET.SubElement(art, 'poster').text = poster_ref
    ET.SubElement(art, 'fanart').text = fanart_ref

    raw = ET.tostring(nfo, encoding='utf-8')
    pretty = minidom.parseString(raw).toprettyxml(indent='  ', encoding='utf-8')
    return pretty.decode('utf-8').replace(
        '<?xml version="1.0" encoding="utf-8"?>',
        '<?xml version="1.0" encoding="utf-8" standalone="yes"?>')


# ---------------------------------------------------------------- 字幕

def thunder_search(filename):
    """美亚「迅雷」通道搜索字幕 —— 只需文件名，零文件读取。"""
    url = THUNDER_API + '?&name=' + urllib.parse.quote(filename)
    try:
        raw = _http_get(url, headers={'User-Agent': 'Thunder', 'Accept': '*/*'})
        d = json.loads(raw)
    except Exception:
        return []
    if d.get('code') != 0:
        return []
    out = []
    for it in (d.get('data') or []):
        if not it.get('url') or not it.get('name'):
            continue
        out.append({
            'name': it.get('name'),
            'ext': (it.get('ext') or 'srt').lower(),
            'langs': it.get('languages') or [],
            'url': it.get('url'),
            'cid': it.get('cid'),
            'score': it.get('score') or 0,
            'fp': it.get('fingerprintf_score') or 0,
            'channel': '迅雷',
        })
    return out


def _cd2_range(url_path, offset, size):
    u = CD2_PROXY + urllib.parse.quote(url_path, safe='')
    req = urllib.request.Request(u, headers={'Range': f'bytes={offset}-{offset + size - 1}'})
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read()


def _cd2_length(url_path):
    """用 Range 请求取长度（CD2 的 static 代理对 HEAD 可能返回 404）。"""
    u = CD2_PROXY + urllib.parse.quote(url_path, safe='')
    req = urllib.request.Request(u, headers={'Range': 'bytes=0-0'})
    with urllib.request.urlopen(req, timeout=60) as r:
        cr = r.headers.get('Content-Range', '')
        if '/' in cr:
            tail = cr.rsplit('/', 1)[-1].strip()
            if tail.isdigit():
                return int(tail)
        cl = r.headers.get('Content-Length', '')
        return int(cl) if cl.isdigit() else 0


def cloud_path_for(folder):
    """把本地挂载路径转成 115 云端路径（/115/... 形式）。"""
    p = folder.replace('\\', '/')
    idx = p.find('/115/')
    return p[idx:] if idx >= 0 else None


def shooter_hash(cloud_path, length=None):
    """射手通道所需的 filehash（MD5 抽样：头/1/3/2/3/尾 各 4KB）。

    只读 16KB，**不下载整片**。
    """
    try:
        length = length if length else _cd2_length(cloud_path)
    except Exception:
        return None
    if length < 8192:
        return None
    offsets = [4096, length // 3, length // 3 * 2, length - 8192]
    parts = []
    for off in offsets:
        try:
            buf = _cd2_range(cloud_path, off, 4096)
        except Exception:
            return None
        if len(buf) < 4096:
            buf = buf + b'\x00' * (4096 - len(buf))
        parts.append(hashlib.md5(buf).hexdigest())
    return ';'.join(parts)


def shooter_search(filehash, pathinfo):
    """射手通道搜索。"""
    data = urllib.parse.urlencode({
        'filehash': filehash, 'pathinfo': pathinfo,
        'format': 'json', 'lang': 'chn'}).encode()
    req = urllib.request.Request(SHOOTER_API, data=data, headers={
        'User-Agent': 'Shooter', 'Accept': '*/*'})
    try:
        raw = urllib.request.urlopen(req, timeout=TIMEOUT).read()
        lst = json.loads(raw)
    except Exception:
        return []
    if not isinstance(lst, list):
        return []
    out = []
    for item in lst:
        for f in (item.get('files') or []):
            if not f.get('link'):
                continue
            out.append({
                'name': os.path.basename(f.get('link')) or 'subtitle.srt',
                'ext': (f.get('ext') or 'srt').lower(),
                'langs': ['简体'],
                'url': f.get('link'),
                'cid': None, 'score': 0, 'fp': 0,
                'channel': '射手',
            })
    return out


def score_subtitle(cand, video_stem):
    """按番号吻合度给候选字幕打分。"""
    name = cand['name']
    s = 0
    m = re.search(r'([A-Za-z]{2,6})[-_ ]?(\d{2,6})', name)
    num = f'{m.group(1)}-{m.group(2)}' if m else ''
    vm = re.search(r'([A-Za-z]{2,6})[-_ ]?(\d{2,6})', video_stem)
    vnum = f'{vm.group(1)}-{vm.group(2)}' if vm else ''
    if num and vnum and num.upper() == vnum.upper():
        s += 100
    elif num and num.upper() in video_stem.upper():
        s += 60
    langs = ' '.join(cand.get('langs') or [])
    if '简体' in langs or 'zh' in langs.lower() or 'chi' in langs.lower():
        s += 25
    if '繁体' in langs:
        s += 5
    if num:
        s += 10
    if cand.get('fp'):
        s += min(30, cand['fp'])
    return s


def search_subtitles(folder, video, use_shooter=True):
    """搜索候选字幕，返回按分数降序排列的列表 [(score, cand), ...]。

    迅雷通道常返回多个**同名但不同 URL** 的版本（不同压制组的字幕），
    这里按 URL 去重，避免界面上出现一堆看起来一样的条目。
    """
    stem = os.path.splitext(video)[0]
    cands = thunder_search(video)
    if use_shooter:
        cp = cloud_path_for(folder)
        if cp:
            try:
                fh = shooter_hash(f'{cp}/{video}')
                if fh:
                    cands += shooter_search(fh, video)
            except Exception:
                pass
    # 按 URL 去重（同名不同源保留）
    seen, uniq = set(), []
    for c in cands:
        u = c.get('url')
        if u in seen:
            continue
        seen.add(u)
        uniq.append(c)
    return sorted(((score_subtitle(c, stem), c) for c in uniq),
                  key=lambda t: -t[0])


def download_subtitle(cand):
    """下载字幕，返回 (bytes, 文本预览)。

    文本预览会去掉开头的空行（BOM 后的换行等），否则播放器里
    看到的前几行会像空白。
    """
    try:
        raw = _http_get(cand['url'], headers={'User-Agent': 'Thunder'},
                        timeout=90, raw=True)
    except Exception as e:
        return None, f'下载失败: {type(e).__name__}'
    text = None
    for enc in ('utf-8-sig', 'utf-8', 'gbk', 'big5', 'latin-1'):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode('utf-8', 'ignore')
    # 去掉首尾空行，让预览立刻显示有效时间轴
    lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return raw, '\n'.join(lines)


# ---------------------------------------------------------------- 写入

def write_to_folder(folder, video, nfo_text, poster, fanart, subtitle=None,
                    sub_ext='.srt'):
    """把元数据与字幕写入影片所在目录，按 VidHub 规范命名。

    命名策略（2026-12-22 精简）
    --------------------------
    之前为兼容未知的播放器规范，同时写「前缀名」和「通用名」两套，
    导致每部影片把同一张图存了 3 份（实测全库 9490 个图片文件 / 4.7GB，
    其中 37% 是纯冗余副本）。

    现在 VidHub 官方规范已确认（iOS 版实测通过），改为**只写一套前缀名**，
    并让 NFO 内部的 <poster>/<fanart> 引用直接指向这些前缀名文件 ——
    这样既满足 VidHub，又不会产生冗余副本。

    写入清单：
        [视频名].nfo
        [视频名]-poster.jpg     <- 海报
        [视频名]-backdrop.jpg   <- 背景图
        [视频名]-fanart.jpg     <- 宣传图（与背景图同源，官方规范要求两者都在）
        [视频名].zh-CN.srt      <- 字幕

    说明：`[视频名]-fanart.jpg` 与 `[视频名]-backdrop.jpg` 内容相同
    （MetaTube 的 backdrop 接口出的就是横版图），但官方规范把两者
    列为不同用途，故各存一份。通用名（poster.jpg 等）不再写入。

    所有文件只写入 115 挂载目录（即视频所在目录），不写任何本地副本。

    存量文件不受影响 —— 本函数只写新文件，不删除任何已有内容。

    返回 (写入文件列表, 错误列表)
    """
    stem = os.path.splitext(video)[0]
    written, errors = [], []

    def put(name, data):
        try:
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, name), 'wb') as f:
                f.write(data)
            written.append(name)
        except OSError as e:
            errors.append(f'{name}: {e}')

    if nfo_text:
        put(stem + '.nfo', nfo_text.encode('utf-8'))
    if poster:
        put(VIDHUB_POSTER_TPL.format(stem=stem), poster)
    if fanart:
        put(VIDHUB_BACKDROP_TPL.format(stem=stem), fanart)
        put(VIDHUB_FANART_TPL.format(stem=stem), fanart)
    if subtitle:
        ext = sub_ext if sub_ext in SUB_EXTS else '.srt'
        put(f'{stem}.zh-CN{ext}', subtitle)
    return written, errors



# ---------------------------------------------------------------- 目录扫描

def find_video(folder):
    """返回 (视频文件名, 视频所在目录)，兼容「视频放在子目录」的结构。

    注意：返回的第二个元素是**视频真实所在目录**，写元数据时必须用它，
    否则会出现「视频在子目录、NFO 写在父目录」的错位（VidHub 就找不到）。
    """
    try:
        entries = os.listdir(folder)
    except OSError:
        return None, None
    vids = [f for f in entries if f.lower().endswith(VIDEO_EXTS)]
    if vids:
        vids.sort(key=lambda f: (len(f), f))
        return vids[0], folder
    for sub in entries:
        sd = os.path.join(folder, sub)
        if not os.path.isdir(sd):
            continue
        try:
            sf = os.listdir(sd)
        except OSError:
            continue
        sv = [f for f in sf if f.lower().endswith(VIDEO_EXTS)]
        if sv:
            sv.sort(key=lambda f: (len(f), f))
            return sv[0], sd
    return None, None


def resolve_target(folder):
    """解析条目 -> (视频名, 视频真实目录, 条目根目录)。

    条目根目录是界面上显示的目录名（可能比视频目录高一层）。
    """
    video, vdir = find_video(folder)
    return video, vdir, folder


def list_subtitles(folder):
    """列出目录内已有的字幕。"""
    out = []
    try:
        for n in sorted(os.listdir(folder)):
            if n.lower().endswith(SUB_EXTS):
                out.append(n)
    except OSError:
        pass
    return out


def _count_video_dirs(root):
    """统计 root 下含视频的子目录数量（用于区分两种根目录形态）。"""
    n = 0
    try:
        entries = os.listdir(root)
    except OSError:
        return 0
    for name in entries:
        if name.startswith('.') or name.startswith('@'):
            continue
        d = os.path.join(root, name)
        if not os.path.isdir(d):
            continue
        video, _ = find_video(d)
        if video:
            n += 1
    return n


def scan_folders(root):
    """扫描目录下的影片条目，返回 [(条目根目录, 视频名, 视频真实目录), ...]。

    第三项是视频**真实所在目录** —— 有些条目是「目录里再套一层子目录」，
    元数据必须写到视频旁边，不能写到外层。

    两种根目录形态都要支持：
      A) root 本身就是一个影片目录（直接含视频）-> 返回 1 条
      B) root 下是一堆影片子目录（如 Movies/New）-> 逐个列出

    判定方法：若 root 下**存在含视频的子目录**，就按形态 B 处理；
    否则把 root 自身当作影片目录（形态 A）。
    （影片集合根下既有杂散视频、又有大量影片子目录，必须优先按 B 处理。）
    """
    out = []
    if not os.path.isdir(root):
        return out

    # 先看有没有「影片子目录」——有的话走形态 B
    child_dirs = 0
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        entries = []
    for name in entries:
        if name.startswith('.') or name.startswith('@'):
            continue
        d = os.path.join(root, name)
        if not os.path.isdir(d):
            continue
        video, vdir = find_video(d)
        if video:
            out.append((d, video, vdir))
            child_dirs += 1

    if child_dirs:
        return out

    # 没有影片子目录 -> 形态 A：root 自己就是影片目录
    video, vdir = find_video(root)
    if video:
        out.append((root, video, vdir))
    return out
