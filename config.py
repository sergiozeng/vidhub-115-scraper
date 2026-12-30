# -*- coding: utf-8 -*-
"""
config.py —— 可移植配置 + 115 挂载盘自动识别

所有可能因机器而异的值都集中在这里，程序启动时读取。
配置来源优先级：
    1) 同目录的 config.json（如果存在）
    2) 环境变量 VIDHUB_CONFIG 指定的文件
    3) 本文件的默认值

关于盘符
--------
不同电脑上 CloudDrive2 挂载 115 的盘符可能不同（Y: / Z: / E: ...），
本文件不做任何写死，改为「运行时自动识别」：
    * 扫描本机所有逻辑盘符，找出 115 挂载点（盘符下的 '115' 目录，
      或盘符本身就是 115 账号根目录）
    * 识别结果缓存进 config.json，下次启动直接复用；
      缓存失效（换电脑 / 换了盘符 / 没挂载）会自动重新识别
    * 目录配置一律写成「相对 115 挂载根」的路径（如 Movies\\New），
      因此盘符变化不需要改任何配置
"""
import json
import os
import socket

_HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get('VIDHUB_CONFIG',
                             os.path.join(_HERE, 'config.json'))

# 115 账号根目录里的典型子目录（用于判断「这个盘就是 115 挂载点」）
_ACCT_DIRS = ('美剧', '电影', '电视剧', 'Movies', 'TV', 'TVshow',
              '下载', '云下载', '备份', '手机相册', '最近接收')
# 影视分类目录（最强特征）
_MEDIA_DIRS = ('美剧', '电影', '电视剧', 'Movies', 'TVshow', 'Movie')
# 盘符下代表「115 账号根」的文件夹名
_MOUNT_NAMES = ('115', '115media', '115网盘', '115 网盘')
# 已知影片集合目录名（用于自动挑默认扫描目录，可按需修改）
_COLLECTIONS = ('Movies', 'TV', 'TV Shows', 'Series', 'Anime', 'Adult',
                'New', 'Collection', 'Uncensored')

DEFAULTS = {
    # MetaTube 刮削服务端地址（本机运行）
    'metatube': 'http://127.0.0.1:8080',

    # 外网代理（Clash 等），用于字幕源等 Python 侧网络请求。
    # 'auto' = 自动探测本机 7897 / 7890 代理端口，开着就用，没开就直连；
    # 也可直接填 'http://127.0.0.1:7897'，或填 '' 强制直连。
    'proxy': 'auto',

    # MetaTube 服务端的缓存库路径（多个用 ';' 分隔）。
    # 用途：search 接口对部分番号（如 PPPE / HMN 特别企画系列）返回 404，
    # 但缓存库里存有 (provider, id) 映射，可反查精确 id 拿到元数据。
    # 留空 = 自动探测常见安装位置。
    'metatube_db': '',

    # CloudDrive2 的 HTTP 端口 —— 用于「射手」字幕通道按文件哈希匹配。
    # 该功能需要用 HTTP Range 从 115 读取视频的头/中/尾各 4KB（合计 16KB），
    # 不下载整片。若射手通道不可用，可设为空字符串（只保留迅雷通道）。
    # cd2_host 留空 = 自动用本机局域网 IP（换电脑不用改）。
    'cd2_host': '',
    'cd2_port': 19798,

    # 115 网盘在目标电脑上的挂载盘符。
    # 留空 = 每次启动自动识别（推荐，换电脑不用改）。
    # 一旦自动识别成功，会把结果写回本文件，下一次直接复用。
    'drive_letter': '',

    # 挂载根相对盘符的子目录。
    # CloudDrive2 挂载 115 账号根时通常是 '115'（即 Y:\\115\\美剧\\...）；
    # 若盘符本身就是账号根，则为空字符串。
    'mount_subdir': '115',

    # 自动识别开关：关掉后强制使用上面配置的盘符
    'auto_detect_drive': True,

    # 默认扫描的目录 —— 相对 115 挂载根，不含盘符。
    # 例：挂载根是 Y:\\115 时，'Movies\\New' = Y:\\115\\Movies\\New
    # 留空时由 setup.py 自动探测，或在 GUI「设置…」里填写
    'default_roots': [],

}

_cfg = dict(DEFAULTS)

if os.path.isfile(CONFIG_PATH):
    try:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            _cfg.update(json.load(f))
    except Exception:
        pass


def get(key, default=None):
    return _cfg.get(key, DEFAULTS.get(key, default))


def save(cfg=None):
    """把当前配置（或给定字典）写到 config.json，同时更新内存中的配置。"""
    global _cfg
    if cfg:
        _cfg.update(cfg)
    with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
        json.dump(_cfg, f, ensure_ascii=False, indent=2)
    return dict(_cfg)


# ---------------------------------------------------------------- 派生值

def metatube_url():
    return get('metatube')


def metatube_db_candidates():
    """MetaTube 服务端缓存库的候选路径。

    用途：MetaTube 的 /v1/movies/search 搜索接口对部分厂牌番号
    （PPPE / HMN 等「特别企画」系列）返回 404，但按精确 id
    /v1/movies/{provider}/{id} 却能正常取到。缓存库里存着
    (provider, id, number) 的映射，用它反查即可拿到精确 id。

    返回 [(路径, 是否存在), ...]，按优先级排序。
    """
    out = []

    def add(p):
        if not p:
            return
        p = os.path.abspath(p)
        if p not in [x[0] for x in out]:
            out.append((p, os.path.isfile(p)))

    # 1) 显式配置（可多个，用 ; 分隔）
    for p in (get('metatube_db') or '').split(';'):
        if p.strip():
            add(p.strip())

    # 2) 便携包自带的缓存库
    here = os.path.dirname(os.path.abspath(__file__))
    add(os.path.join(here, 'tools', 'config', 'metatube.db'))
    add(os.path.join(here, 'config', 'metatube.db'))

    # 3) 本机常见安装位置 / 环境变量 METATUBE_DB
    for p in (os.environ.get('METATUBE_DB', ''),
              r'C:\ProgramData\MetaTube\metatube.db',
              os.path.join(os.environ.get('USERPROFILE', ''),
                           '.metatube', 'metatube.db')):
        add(p)

    return out


def cd2_proxy_base():
    """CloudDrive2 static 代理基址（用于 Range 读取 115 上的文件）。

    cd2_host 没填时自动用本机局域网 IP —— 这样整个文件夹换电脑不用改配置。
    """
    host = (get('cd2_host') or '').strip()
    port = get('cd2_port')
    if not host:
        host = local_ip()
    if not host or not port:
        return None
    return f'http://{host}:{port}/static/http://{host}:{port}/False/'


def local_ip():
    """本机在局域网中的 IP（用于给用户填 CloudDrive2 地址）。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('223.5.5.5', 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return '127.0.0.1'


# ---------------------------------------------------------------- 网络代理

def _port_alive(port, host='127.0.0.1'):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.25)
    try:
        return s.connect_ex((host, port)) == 0
    finally:
        s.close()


def proxy_url():
    """返回当前可用的外网代理地址；无代理返回 None。

    'auto' 时按常见端口探测（Clash Verge 默认 7897，Clash 默认 7890）。
    探活失败即返回 None，不会让请求卡在失效代理上。
    """
    p = (get('proxy') or '').strip()
    if not p:
        return None
    if p.lower() == 'auto':
        for port in (7897, 7890, 10809):
            if _port_alive(port):
                return f'http://127.0.0.1:{port}'
        return None
    if '://' not in p:
        p = 'http://' + p
    return p


def is_local_url(url):
    """内网/本机地址直连，不走代理（如 CloudDrive2 static 代理、MetaTube 本机 API）。"""
    import urllib.parse
    try:
        host = (urllib.parse.urlparse(url).hostname or '').lower()
    except Exception:
        return False
    if host in ('localhost', '127.0.0.1', '::1'):
        return True
    parts = host.split('.')
    if len(parts) == 4 and all(x.isdigit() for x in parts):
        a, b = int(parts[0]), int(parts[1])
        if a == 10 or a == 127 or (a == 192 and b == 168) or (a == 172 and 16 <= b <= 31):
            return True
    return False


_opener_proxy = None
_opener_direct = None


def urlopen(url, data=None, headers=None, timeout=45):
    """统一 HTTP 请求：外网走代理，内网直连。

    返回 response 对象，用法与 urllib.request.urlopen 一致。
    """
    global _opener_proxy, _opener_direct
    import urllib.request
    if is_local_url(url):
        if _opener_direct is None:
            _opener_direct = urllib.request.build_opener(
                urllib.request.ProxyHandler({}))
        opener = _opener_direct
    else:
        px = proxy_url()
        if px:
            if _opener_proxy is None or getattr(_opener_proxy, '_proxy', None) != px:
                h = urllib.request.ProxyHandler({'http': px, 'https': px})
                h._proxy = px
                _opener_proxy = urllib.request.build_opener(h)
            opener = _opener_proxy
        else:
            if _opener_direct is None:
                _opener_direct = urllib.request.build_opener(
                    urllib.request.ProxyHandler({}))
            opener = _opener_direct
    req = urllib.request.Request(url, data=data, headers=headers or {})
    return opener.open(req, timeout=timeout)


# ---------------------------------------------------------------- 盘符识别

def list_drives():
    """列出本机可用盘符（Windows）。"""
    out = []
    if os.name != 'nt':
        return out
    try:
        import ctypes
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        for i in range(26):
            if bitmask & (1 << i):
                letter = chr(65 + i) + ':'
                if os.path.isdir(letter + '\\'):
                    out.append(letter)
    except Exception:
        pass
    return out


def _subdirs(path):
    """列出目录下的子目录名（失败返回空表）。"""
    try:
        return [e for e in os.listdir(path)
                if os.path.isdir(os.path.join(path, e))]
    except OSError:
        return []


def _volume_label(letter):
    """取盘符的卷标（CloudDrive2 挂载 115 时卷标就是账号名 '115'）。"""
    try:
        import ctypes
        import ctypes.wintypes as wt
        buf = ctypes.create_unicode_buffer(261)
        fs = ctypes.create_unicode_buffer(261)
        ser = ctypes.c_ulong()
        maxc = ctypes.c_ulong()
        flags = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            wt.LPCWSTR(letter + '\\'), buf, 261, ctypes.byref(ser),
            ctypes.byref(maxc), ctypes.byref(flags), fs, 261)
        return buf.value if ok else ''
    except Exception:
        return ''


def mount_candidates():
    """列出所有可能的 115 挂载点。

    返回 [(盘符, 挂载根子目录, 绝对路径, 得分), ...]，得分越高越可信。
    识别特征（按可靠度）：
      1) 盘符卷标就是 '115'          —— CloudDrive2 用账号名做卷标，最强信号
      2) 盘符下有 '115' / '115media' 等目录
      3) 盘符本身就是 115 账号根
    目录名 '115' 的权重高于 '115media'，避免误认本地同名文件夹。
    """
    cands = []
    for letter in list_drives():
        root = letter + '\\'
        subs = _subdirs(root)
        label = _volume_label(letter)
        label_hit = 0
        if label.strip() == '115':
            label_hit = 50
        elif '115' in label:
            label_hit = 30

        # A) 盘符下的 115 目录
        for name in _MOUNT_NAMES:
            if name not in subs:
                continue
            p = os.path.join(root, name)
            inner = _subdirs(p)
            score = label_hit
            score += 12 if name == '115' else (10 if '网盘' in name else 2)
            if any(d in _MEDIA_DIRS for d in inner):
                score += 10
            if any(d in _ACCT_DIRS for d in inner):
                score += 4
            if any(d in _COLLECTIONS for d in inner):
                score += 2
            cands.append((letter, name, p, score))

        # B) 盘符本身就是 115 账号根
        score = label_hit + (5 if any(d in _MEDIA_DIRS for d in subs) else 1)
        if any(d in _ACCT_DIRS for d in subs):
            score += 2
        cands.append((letter, '', root, score))
    return cands


_mount_cache = None


def _resolve_mount(force=False):
    """解析出当前 115 挂载点，返回 (盘符, 挂载根子目录, 挂载根绝对路径)。"""
    global _mount_cache
    if _mount_cache and not force:
        return _mount_cache

    letter = (get('drive_letter') or '').strip()
    sub = (get('mount_subdir') or '').strip('\\/')

    # 1) 已配置且当前确实存在 -> 直接用（最快的路径）
    if letter:
        p = os.path.join(letter + '\\', sub) if sub else (letter + '\\')
        if os.path.isdir(p):
            _mount_cache = (letter, sub, p)
            return _mount_cache

    # 2) 自动识别
    if get('auto_detect_drive', True):
        cands = mount_candidates()
        if cands:
            cands.sort(key=lambda c: -c[3])
            letter, sub, p, _score = cands[0]
            _mount_cache = (letter, sub, p)
            return _mount_cache

    # 3) 兜底：按配置拼一个（可能还没挂载）
    p = os.path.join(letter + '\\', sub) if letter else ''
    _mount_cache = (letter, sub, p)
    return _mount_cache


def refresh_mount(persist=True):
    """强制重新识别挂载点，并把结果写回 config.json（下次启动直接复用）。"""
    global _mount_cache
    _mount_cache = None
    letter, sub, p = _resolve_mount(force=True)
    if persist and letter:
        if letter != get('drive_letter') or sub != get('mount_subdir'):
            save({'drive_letter': letter, 'mount_subdir': sub})
    return letter, sub, p


def mount_root():
    """115 挂载根的绝对路径（自动识别）。"""
    return _resolve_mount()[2]


def drive_letter():
    """当前识别到的 115 挂载盘符。"""
    return _resolve_mount()[0]


def resolve(rel):
    """把配置里的目录解析成绝对路径。

    支持三种写法：
      * 绝对路径      'Y:\\115\\美剧\\x'   -> 原样返回
      * 相对挂载根    '美剧\\x'             -> <挂载根>\\美剧\\x
      * 相对盘符      '115\\美剧\\x'        -> <盘符>\\115\\美剧\\x
    """
    rel = (rel or '').strip().strip('"').replace('/', '\\')
    if not rel:
        return ''
    if len(rel) > 1 and rel[1] == ':':
        return rel
    letter, sub, _p = _resolve_mount()
    if not letter:
        return ''
    base = letter.rstrip('\\') + '\\'
    if sub:
        if rel.lower().startswith(sub.lower() + '\\'):
            return base + rel
        return base + sub + '\\' + rel
    return base + rel


def drive_root(sub=''):
    """拼出 115 挂载目录路径（兼容旧调用方式）。"""
    return resolve(sub)


def default_scan_roots():
    """界面默认填的扫描目录列表（绝对路径）。

    已存在的目录排在前面；都不存在时按配置顺序全部返回。
    """
    out = []
    for sub in (get('default_roots') or []):
        p = resolve(sub)
        if p and p not in out:
            out.append(p)
    exists = [p for p in out if os.path.isdir(p)]
    missing = [p for p in out if not os.path.isdir(p)]
    return exists + missing


def detect_collections():
    """在挂载根下自动找出影视集合目录（相对挂载根的路径列表）。"""
    letter, sub, root = _resolve_mount()
    if not root or not os.path.isdir(root):
        return []
    out = []
    for media in _subdirs(root):
        if media not in _MEDIA_DIRS:
            continue
        inner = os.path.join(root, media)
        found = [c for c in _subdirs(inner) if c in _COLLECTIONS]
        if found:
            for c in found:
                out.append(os.path.join(media, c))
        else:
            out.append(media)
    return out


def cloud_path(folder):
    """本地挂载路径 -> 115 云端路径（/115/... 形式）。

    与盘符无关：先算出相对挂载根的部分，再补上 /115 前缀。
    """
    if not folder:
        return None
    folder = os.path.normpath(folder)
    letter, sub, root = _resolve_mount()
    if root:
        try:
            rel = os.path.relpath(folder, root)
        except ValueError:
            rel = None
        if rel and not rel.startswith('..'):
            rel = rel.replace('\\', '/')
            # CloudDrive2 的虚拟根下第一层是账号目录（通常叫 115），
            # 因此云端路径统一带上这一层。
            prefix = '/115' if sub in ('', '115') else '/' + sub.replace('\\', '/')
            return prefix + '/' + rel
    # 兜底：直接找 '/115/'
    p = folder.replace('\\', '/')
    idx = p.find('/115/')
    if idx < 0:
        return None
    return p[idx:]



