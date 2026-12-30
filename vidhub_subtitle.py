# -*- coding: utf-8 -*-
"""
vidhub_subtitle.py —— 脱离 Emby 的独立字幕搜索与写入工具

背景
----
Emby 上的「射手(Shooter)」与「迅雷(Thunder)」字幕插件（Emby.MeiamSub.*）
本质上只是调用两个公开网页 API。本工具复刻其协议，**不需要 Emby 即可工作**：

  Thunder : GET  https://api-shoulei-ssl.xunlei.com/oracle/subtitle?&name=<文件名>
            只需文件名即可搜索 —— 对 115 上的影片最友好（零文件读取）

  Shooter : POST https://www.shooter.cn/api/subapi.php
            需要 filehash（MD5 抽样），但**只需读文件头/中/尾各 4KB**，
            可通过 HTTP Range 请求从 115 取 16KB 算出，**不下载整部视频**

两者都是成人向（AV）字幕的主要来源，正是普通播放器/普通字幕站覆盖不到的部分。

字幕写入位置
------------
与视频文件**同一目录**，文件名 `[视频名].zh-CN.srt`（VidHub 自动加载外挂字幕）。

用法
----
    python vidhub_subtitle.py --root "Movies\\New" --dry-run
    python vidhub_subtitle.py --root "Movies\\New" --apply
    python vidhub_subtitle.py --name "300MIUM-1282.mp4" --probe   # 只探测单个

    说明：--root 可以写相对 115 挂载根的路径（如 Movies\\New，程序自动补挂载根），
          也可以写绝对路径（如 Y:\\115\\Movies\\New）。盘符随机器变，用相对路径最省事。
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------- 配置

THUNDER_API = 'https://api-shoulei-ssl.xunlei.com/oracle/subtitle'
SHOOTER_API = 'https://www.shooter.cn/api/subapi.php'

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as CFG  # noqa: E402

# 115 挂载点（CloudDrive2 的 static 代理，只读，用于算 Shooter 哈希）
CD2_PROXY = CFG.cd2_proxy_base() or ''

VIDEO_EXTS = ('.mp4', '.mkv', '.avi', '.wmv', '.mov', '.flv', '.ts', '.m4v', '.rmvb')
SUB_EXTS = ('.srt', '.ass', '.ssa', '.sub', '.vtt')
TIMEOUT = 45
OP_PAUSE = 1.2          # 每个条目之间的间隔，避免请求过快
DOWNLOAD_PAUSE = 2.0    # 每个字幕下载之间的间隔


def log(m):
    print(m, flush=True)


# ---------------------------------------------------------------- Thunder

def thunder_search(filename):
    """按文件名搜索字幕（迅雷/美亚 Thunder 通道）。

    返回候选列表，每项：{name, ext, langs, url, cid, score}
    """
    url = THUNDER_API + '?&name=' + urllib.parse.quote(filename)
    try:
        raw = CFG.urlopen(url, headers={
            'User-Agent': 'Thunder', 'Accept': '*/*'}, timeout=TIMEOUT).read()
    except Exception as e:
        log(f'      Thunder 请求失败: {type(e).__name__}')
        return []
    try:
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
            'channel': 'thunder',
        })
    return out


# ---------------------------------------------------------------- Shooter

def _cd2_range(url_path, offset, size):
    """通过 CloudDrive2 static 代理用 Range 读取指定字节区间。"""
    u = CD2_PROXY + urllib.parse.quote(url_path, safe='')
    return CFG.urlopen(u, headers={
        'Range': f'bytes={offset}-{offset + size - 1}'}, timeout=90).read()


def _cd2_length(url_path):
    """取文件长度。

    CD2 的 static 代理对 HEAD 请求可能返回 404（它按 GET 处理），
    因此改用 Range 请求读取 1 字节，从 Content-Range 里取总长度。
    """
    u = CD2_PROXY + urllib.parse.quote(url_path, safe='')
    r = CFG.urlopen(u, headers={'Range': 'bytes=0-0'}, timeout=60)
    cr = r.headers.get('Content-Range', '')
    # 形如 "bytes 0-0/6303290711"
    if '/' in cr:
        tail = cr.rsplit('/', 1)[-1].strip()
        if tail.isdigit():
            return int(tail)
    cl = r.headers.get('Content-Length', '')
    return int(cl) if cl.isdigit() else 0


def _cd2_resolve(folder_cloud, video):
    """在云端定位视频的真实文件名。

    本地挂载显示的文件名可能与云端略有差异（尾随空格、全角字符等），
    直接拼接会 404。这里做一次容错尝试：
      1) 原名
      2) 去尾随空格
      3) 大小写不敏感匹配（逐个试探代价太高 -> 只试原名与去空格）
    """
    cands = [video, video.rstrip()]
    for c in cands:
        path = f'{folder_cloud}/{c}'
        try:
            L = _cd2_length(path)
            if L > 0:
                return path, L
        except Exception:
            continue
    return None, 0


def shooter_hash(cloud_path, length=None):
    """计算射手所需的 filehash（MD5 抽样：头/1/3/2/3/尾 各 4KB）。

    只读取 16KB，不下载整片。
    """
    try:
        length = length if length else _cd2_length(cloud_path)
    except Exception as e:
        log(f'      取长度失败: {type(e).__name__}')
        return None
    if length < 8192:
        return None
    offsets = [4096, length // 3, length // 3 * 2, length - 8192]
    parts = []
    for off in offsets:
        try:
            buf = _cd2_range(cloud_path, off, 4096)
        except Exception as e:
            log(f'      Range 读取失败 @{off}: {type(e).__name__}')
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
    try:
        raw = CFG.urlopen(SHOOTER_API, data=data, headers={
            'User-Agent': 'Shooter', 'Accept': '*/*'}, timeout=TIMEOUT).read()
    except Exception as e:
        log(f'      Shooter 请求失败: {type(e).__name__}')
        return []
    try:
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
                'cid': None,
                'score': 0,
                'fp': 0,
                'channel': 'shooter',
            })
    return out


# ---------------------------------------------------------------- 匹配打分

def score_candidate(cand, video_stem, folder_name):
    """按文件名与视频番号的吻合度打分，分高者优先。"""
    name = cand['name']
    low = name.lower()
    s = 0
    # 提取字幕名里的番号
    m = re.search(r'([A-Za-z]{2,6})[-_ ]?(\d{2,6})', name)
    num = f'{m.group(1)}-{m.group(2)}' if m else ''
    # 与视频 stem 中的番号比较
    vm = re.search(r'([A-Za-z]{2,6})[-_ ]?(\d{2,6})', video_stem)
    vnum = f'{vm.group(1)}-{vm.group(2)}' if vm else ''
    if num and vnum and num.upper() == vnum.upper():
        s += 100
    elif num and num.upper() in video_stem.upper():
        s += 60
    # 语言偏好
    langs = ' '.join(cand.get('langs') or [])
    if '简体' in langs or 'zh' in langs.lower() or 'chi' in langs.lower():
        s += 25
    if '繁体' in langs:
        s += 5
    # 文件名带番号的更可信
    if num:
        s += 10
    # 优先原始文件名匹配（迅雷的 name 常与视频名一致）
    if low.replace(' ', '') in video_stem.lower().replace(' ', ''):
        s += 40
    if cand.get('fp'):
        s += min(30, cand['fp'])
    return s


# ---------------------------------------------------------------- 写字幕

def download_and_write(cand, folder, video_stem, apply=False):
    """下载候选字幕并按 VidHub 惯例命名写入 115 挂载目录（视频同目录）。

    不写任何本地副本。
    """
    ext = cand['ext']
    if ext not in SUB_EXTS:
        ext = '.srt'
    # VidHub 外挂字幕惯例：与视频同名 + 语言标记
    target = os.path.join(folder, f'{video_stem}.zh-CN{ext}')
    if os.path.isfile(target) and os.path.getsize(target) > 0:
        return ('exists', target, 0)
    try:
        data = CFG.urlopen(cand['url'], headers={'User-Agent': 'Thunder'},
                           timeout=90).read()
    except Exception as e:
        return ('dlfail', cand['name'], f'{type(e).__name__}')
    if not data:
        return ('dlfail', cand['name'], '空内容')
    if not apply:
        return ('dry', target, len(data))
    try:
        with open(target, 'wb') as f:
            f.write(data)
    except OSError as e:
        return ('wfail', target, str(e))
    return ('ok', target, len(data))


# ---------------------------------------------------------------- 主流程

def cloud_path_for(folder):
    """把本地挂载路径转成 115 云端路径（/115/... 形式）。

    与盘符无关：先算出相对 115 挂载根的部分，再补 /115 前缀。
    """
    try:
        import config as CFG
        cp = CFG.cloud_path(folder)
        if cp:
            return cp
    except Exception:
        pass
    p = folder.replace('\\', '/')
    # Y:\115\美剧\x  ->  /115/美剧/x
    idx = p.find('/115/')
    if idx < 0:
        return None
    return p[idx:]


def find_video(folder):
    try:
        entries = os.listdir(folder)
    except OSError:
        return None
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


def has_subtitle(folder, video):
    """该条目是否已有字幕（避免重复下载）。"""
    stem = os.path.splitext(video)[0]
    try:
        files = os.listdir(folder)
    except OSError:
        return False
    for f in files:
        if not f.lower().endswith(SUB_EXTS):
            continue
        fl = f.lower()
        if fl.startswith(stem.lower()):
            return True
    return False


def process(folder, apply=False, use_shooter=True):
    video, vdir = find_video(folder)
    if not video:
        return ('novideo', None, None)
    stem = os.path.splitext(video)[0]
    if has_subtitle(vdir, video):
        return ('already', None, None)

    cands = thunder_search(video)
    if use_shooter:
        cp = cloud_path_for(vdir)
        if cp:
            cpath, length = _cd2_resolve(cp, video)
            if cpath:
                fh = shooter_hash(cpath, length)
                if fh:
                    cands += shooter_search(fh, video)

    if not cands:
        return ('notfound', None, None)

    scored = sorted(
        ((score_candidate(c, stem, os.path.basename(folder)), c) for c in cands),
        key=lambda t: -t[0])

    for sc, c in scored[:3]:
        st, target, extra = download_and_write(c, vdir, stem, apply)
        if st in ('ok', 'dry', 'exists', 'skip'):
            return (st, target, f'{c["channel"]}/{c["name"]} 分{sc}')
        if st == 'dlfail':
            continue
    return ('failed', None, f'{len(cands)} 个候选均失败')


def main():
    ap = argparse.ArgumentParser(description='独立字幕搜索（射手/迅雷），脱离 Emby')
    ap.add_argument('--root', action='append', help='115 目录，可重复指定')
    ap.add_argument('--apply', action='store_true', help='实际写入（默认仅试运行）')
    ap.add_argument('--no-shooter', action='store_true', help='只用迅雷通道（更快）')
    ap.add_argument('--probe', help='只探测单个文件名（不扫描目录）')
    ap.add_argument('--limit', type=int, default=0, help='本轮最多处理多少个条目')
    args = ap.parse_args()

    if args.probe:
        log(f'=== 探测: {args.probe} ===')
        for c in thunder_search(args.probe):
            log(f'  [{c["channel"]}] {c["name"][:44]:46} langs={c["langs"]} '
                f'url={c["url"][:56]}')
        return 0

    roots = args.root or []
    if not roots:
        ap.error('需要 --root')

    targets = []
    for root in roots:
        # 相对路径按 115 挂载根解析（与盘符无关）
        try:
            import config as CFG
            root = CFG.resolve(root) or root
        except Exception:
            pass
        if not os.path.isdir(root):
            log(f'跳过（不存在）: {root}')
            continue
        for name in sorted(os.listdir(root)):
            d = os.path.join(root, name)
            if os.path.isdir(d):
                targets.append(d)

    log(f'扫描目录: {len(targets)}   模式: {"写入" if args.apply else "试运行"}')
    stats = {'ok': 0, 'already': 0, 'notfound': 0, 'failed': 0,
             'novideo': 0, 'dry': 0}
    t0 = time.time()
    for i, d in enumerate(targets, 1):
        if args.limit and stats['ok'] + stats['dry'] >= args.limit:
            log(f'  达到 --limit {args.limit}，停止')
            break
        st, target, extra = process(d, apply=args.apply,
                                    use_shooter=not args.no_shooter)
        stats[st] = stats.get(st, 0) + 1
        if st in ('ok', 'dry'):
            log(f'  [{st.upper():4}] {os.path.basename(d)[:36]:38} {extra}')
        elif st == 'notfound' and stats[st] <= 6:
            log(f'  [NONE ] {os.path.basename(d)[:36]:38} 未搜到字幕')
        elif st == 'failed':
            log(f'  [FAIL ] {os.path.basename(d)[:36]:38} {extra}')
        time.sleep(OP_PAUSE)

    dt = time.time() - t0
    log('=' * 58)
    log(f'写入 {stats["ok"]} / 试运行 {stats["dry"]} / 已有 {stats["already"]} / '
        f'未搜到 {stats["notfound"]} / 失败 {stats["failed"]}  用时 {dt:.0f}s')
    return 0


if __name__ == '__main__':
    sys.exit(main())
