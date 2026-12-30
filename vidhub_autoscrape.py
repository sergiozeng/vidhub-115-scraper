#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
vidhub_autoscrape.py  —  115 网盘新增影片自动刮削（MetaTube）

用途
----
解决"问题 2"：115 上新添加的电影没有元数据、VidHub 又只认 TMDB（成人片不在其上），
导致海报墙空白。本工具直接扫描 115 上的影视目录，用 MetaTube 服务器刮削，
把 NFO + 海报 + 背景图写回 115，让 VidHub 直接读取。

两种模式
--------
  scan   扫描指定根目录，对「有视频但缺 NFO/海报」的条目刮削并写入（默认）
  watch  持续监听目录变化，发现新影片立即刮削（可用于计划任务循环）

设计
----
- 幂等：已存在 NFO 且有海报的条目自动跳过，可安全重复运行。
- 断点：中断后重跑即可继续，无需状态文件。
- 不改动任何既有工作流：只新增 NFO/图片/字幕文件，不移动、不重命名视频。
- 番号推断：从目录名/文件名提取（如 JUR-870-LTX -> JUR-870），
  服务端已内置后缀剥离（uc/c/LTX/4K/HD 等都能正确归一化）。

用法
----
  python vidhub_autoscrape.py --root "Movies\\New" --dry-run
  python vidhub_autoscrape.py --root "Movies\\New"
  python vidhub_autoscrape.py --root "Movies\\New" --watch --interval 300

  说明：--root 支持相对 115 挂载根的路径（自动补挂载根与盘符），
        也支持绝对路径。
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from xml.dom import minidom

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as CFG  # noqa: E402

METATUBE     = CFG.metatube_url()
TIMEOUT      = 60
# 通用名（Kodi/Jellyfin/Infuse/Emby 习惯，也用于 NFO 内部引用）
POSTER_NAMES = ['poster.jpg', 'folder.jpg', 'cover.jpg']
FANART_NAMES = ['fanart.jpg', 'backdrop.jpg', 'landscape.jpg']
# VidHub 官方 NFO 规范：图片名必须带 [视频文件名]- 前缀
# https://zh.okaapps.com/blog/66d675424a84104810122f20
VIDHUB_POSTER_TPL = '{stem}-poster.jpg'
VIDHUB_BACKDROP_TPL = '{stem}-backdrop.jpg'
VIDHUB_FANART_TPL = '{stem}-fanart.jpg'
VIDEO_EXTS   = ('.mp4', '.mkv', '.avi', '.wmv', '.mov', '.flv', '.ts', '.m4v', '.rmvb')
SUB_EXTS     = ('.srt', '.ass', '.ssa', '.sub', '.vtt')
WORKERS      = 6
LOG_PATH     = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            'vidhub_autoscrape.log')   # 日志（UTF-8）

# 番号格式：字母前缀 + 数字，如 JUR-870 / SNOS525 / abf221
NUM_RE = re.compile(r'(?<![A-Za-z0-9])([A-Za-z]{2,6})[-_\s]?(\d{2,6})(?![0-9])')

# 常见资源站域名（含数字的域名会被误判成番号，如 hhd800.com / 4k688.com）
DOMAIN_RE = re.compile(
    r'(?i)(?:[a-z0-9-]+\.)+(?:com|net|top|xyz|tv|org|cc|me|info|io|co)\b')


def number_candidates(folder, video):
    """生成候选番号查询词（按可信度排序）。

    重要：MetaTube 服务端已内置后缀剥离与番号归一化
    （-UC/-C/-LTX/-4K/HD 等，以及 300MIUM-1282 / MKBD-S50 / 011615_011 这类写法），
    因此这里**优先把文件名/目录名原样交给服务端**，比本地正则更可靠。
    本地正则仅作兜底，用于服务端不认原名但认规范化形式的情况。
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
    # 2) 目录名去掉同样后缀
    add(re.sub(r'(?i)[-_.](?:c|uc|ch|hd|4k|ai|uncensored|fhd|1080|2160)$', '', base).strip('-_. '))
    # 3) 目录名原样
    add(base)
    # 4) 本地正则提取的规范化形式
    add(find_number(stem) or find_number(base))
    # 5) 素人编号：目录名常带厂牌前缀（1pondo-011615_011），拼起来更易被识别
    m = re.search(r'(?i)(1pondo|10musume|carib(?:beancom)?|mura(?:mura)?|paco(?:paco)?|heyzo|kin8|arab|xxxx|milano)[-_](.+)$', base)
    if m:
        add(f'{m.group(1)}-{m.group(2)}')
    return cands


def find_number(text):
    """从文本里提取番号，返回规范化形式。

    覆盖两大类：
    A) 常规厂牌番号      JUR-870 / SNOS525 / abf221
    B) 素人/无码厂牌编号   011615_011 / 032815_210 / 011814-525
       （日期_序号 或 日期-序号 形式）

    策略：剔除资源站域名（hhd800.com 会被误判成番号 HHD-800），
    优先带连字符的匹配，同类中取位置靠后者（站点域名@番号 的命名习惯）。
    """
    if not text:
        return None
    cleaned = re.sub(r'[@\-_]{2,}', ' ', DOMAIN_RE.sub(' ', text))

    # B) 素人编号：6位日期 + 分隔符 + 2~3位序号
    m = re.search(r'(?<!\d)(\d{6})[_\-](\d{2,3})(?!\d)', cleaned)
    if m:
        return f'{m.group(1)}_{m.group(2)}'

    hits = []
    # A) 常规番号：带连字符的形式更可信（JUR-870 优于宽松匹配出的 JUR870）
    for pat, dashed in ((r'(?<![A-Za-z0-9])([A-Za-z]{2,6})-(\d{2,6})(?![0-9])', True),
                        (r'(?<![A-Za-z0-9])([A-Za-z]{2,6})(\d{3,6})(?![0-9])', False)):
        for m in re.finditer(pat, cleaned):
            hits.append((m.start(), dashed, f'{m.group(1)}-{m.group(2)}'))

    # C) 紧凑写法：日期+厂牌+数字 紧挨在一起，如 0807abp623FHD -> ABP-623
    for m in re.finditer(r'(?i)(?<!\d)(\d{3,4})([a-z]{2,6})(\d{3,4})(?!\d)', cleaned):
        hits.append((m.start(), True, f'{m.group(2).upper()}-{m.group(3)}'))

    if not hits:
        return None
    # 优先带连字符的常规番号，其次素人编号（形如 011615_011）
    dashed = [h for h in hits if h[1]]
    if dashed:
        return max(dashed, key=lambda h: h[0])[2]
    return max(hits, key=lambda h: h[0])[2]


def log(m):
    """同时输出到 stdout 与日志文件（UTF-8，避免调用方编码问题）。"""
    print(m, flush=True)
    if LOG_PATH:
        try:
            with open(LOG_PATH, 'a', encoding='utf-8') as f:
                f.write(time.strftime('%Y-%m-%d %H:%M:%S') + '  ' + m + '\n')
        except OSError:
            pass


# ---------------------------------------------------------------- MetaTube

def api_get(path, **params):
    url = METATUBE + path
    if params:
        url += '?' + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        obj = json.load(r)
    return obj.get('data') if isinstance(obj, dict) and 'data' in obj else obj


def api_bytes(path, **params):
    url = METATUBE + path
    if params:
        url += '?' + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
        return r.read()


def scrape(number):
    """按番号刮削。

    两段式策略（性能关键）：
      1) 先指定 provider=FANZA —— 日式厂牌番号（JUR-870 / START-636 / ABP-664 ...）
         命中率最高，且**只需 ~2 秒**；
      2) FANZA 未命中时才走全量搜索（会并发探测 JavBus 等源，约 40 秒），
         用于覆盖素人厂牌（300MIUM / MKBD-S50 / 1pondo-...）等 FANZA 没有的条目。

    背景：不指定 provider 时服务端会并发查所有源，其中 JavBus/JavLibrary
    在国内直连必然 30s 超时，拖垮整个请求（实测 42.7s vs 指定 FANZA 的 1.7s）。
    """
    # 第 1 段：FANZA 优先
    try:
        res = api_get('/v1/movies/search', q=number, provider='FANZA',
                      fallback='true')
        if res:
            for r in res:
                if (r.get('number') or '').upper() == number.upper():
                    return r
            return res[0]
    except Exception:
        pass

    # 第 2 段：全量兜底（慢，仅在 FANZA 未命中时走）
    try:
        res = api_get('/v1/movies/search', q=number, fallback='true')
    except Exception:
        return None
    if not res:
        return None
    for r in res:
        if (r.get('number') or '').upper() == number.upper():
            return r
    return res[0]


def enrich(info):
    """搜索结果字段较少，补一次详情以获得 genres/maker/runtime 等"""
    provider, mid = info.get('provider'), info.get('id')
    if not provider or not mid:
        return info
    try:
        d = api_get(f'/v1/movies/{urllib.parse.quote(provider)}/{urllib.parse.quote(mid)}')
        return d or info
    except Exception:
        return info


def fetch_images(provider, mid, retries=2):
    """并行下载海报与背景图；失败自动重试（并发时偶发超时）。"""
    def get(kind):
        last = None
        for attempt in range(retries + 1):
            try:
                return api_bytes(f'/v1/images/{kind}/{provider}/{mid}',
                                 ratio='-1', pos='-1', auto='False', quality='100')
            except Exception as e:
                last = e
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
        raise last

    with ThreadPoolExecutor(max_workers=2) as ex:
        fp = ex.submit(get, 'primary')
        ff = ex.submit(get, 'backdrop')
        try:
            p = fp.result()
        except Exception:
            p = None
        try:
            f = ff.result()
        except Exception:
            f = None
    return p, f


# ---------------------------------------------------------------- NFO

def clean(s):
    return re.sub(r'[\x00-\x08\x0B\x0C\x0E-\x1F]', '', str(s or ''))


def build_nfo(info, stem=None):
    """生成 NFO XML。

    `stem` 传入时，<poster>/<fanart> 引用指向 VidHub 前缀名文件
    （如 `JUR-870-poster.jpg`），不传则退回通用名。
    """
    nfo = ET.Element('movie')

    def add(tag, text, **attrs):
        if text in (None, ''):
            return
        el = ET.SubElement(nfo, tag)
        for k, v in attrs.items():
            el.set(k, str(v))
        el.text = clean(text)

    title = info.get('title') or ''
    number = info.get('number') or ''
    add('title', title)
    add('originaltitle', title)
    add('sorttitle', title)
    add('number', number)
    add('plot', info.get('summary') or '')
    add('outline', info.get('series') or '')
    add('year', (info.get('release_date') or '')[:4])
    if info.get('release_date'):
        add('premiered', info['release_date'][:10])
        add('releasedate', info['release_date'][:10])
    if info.get('runtime'):
        add('runtime', info['runtime'])
    add('rating', info.get('score') or '')
    add('mpaa', 'JP-18+')
    add('lockdata', 'false')
    add('dateadded', time.strftime('%Y-%m-%d %H:%M:%S'))
    if info.get('director'):
        d = ET.SubElement(nfo, 'director'); d.text = clean(info['director'])
    for st in dict.fromkeys(filter(None, [info.get('maker'), info.get('label')])):
        s = ET.SubElement(nfo, 'studio'); s.text = clean(st)
    for g in (info.get('genres') or []):
        add('genre', g)
    for a in (info.get('actors') or []):
        act = ET.SubElement(nfo, 'actor')
        n = ET.SubElement(act, 'name'); n.text = clean(a)
        t = ET.SubElement(act, 'type'); t.text = 'Actor'
    if number and info.get('provider'):
        mtid = f"{info['provider']}:{info.get('id','')}"
        add('metatubeid', mtid)
        u = ET.SubElement(nfo, 'uniqueid'); u.set('type', 'metatube'); u.text = mtid
    # 图片引用：指向 VidHub 前缀名文件（不再依赖通用名副本）
    if stem:
        poster_ref = VIDHUB_POSTER_TPL.format(stem=stem)
        fanart_ref = VIDHUB_FANART_TPL.format(stem=stem)
    else:
        poster_ref = POSTER_NAMES[0]
        fanart_ref = FANART_NAMES[0]

    t = ET.SubElement(nfo, 'thumb'); t.set('aspect', 'poster'); t.text = poster_ref
    t = ET.SubElement(nfo, 'thumb'); t.set('aspect', 'landscape'); t.text = fanart_ref
    art = ET.SubElement(nfo, 'art')
    e = ET.SubElement(art, 'poster'); e.text = poster_ref
    e = ET.SubElement(art, 'fanart'); e.text = fanart_ref

    raw = ET.tostring(nfo, encoding='utf-8')
    pretty = minidom.parseString(raw).toprettyxml(indent='  ', encoding='utf-8')
    return pretty.decode('utf-8').replace(
        '<?xml version="1.0" encoding="utf-8"?>',
        '<?xml version="1.0" encoding="utf-8" standalone="yes"?>')


# ---------------------------------------------------------------- 扫描

def discover(root):
    """遍历根目录，找出「含视频但缺 NFO/海报」的条目

    兼容两种布局：
      A) 目录/影片.mp4            （视频直接放在目录里）
      B) 目录/影片名/影片名.mp4   （视频再嵌一层同名目录，常见整理形态）
    """
    targets = []
    try:
        entries = sorted(os.listdir(root))
    except OSError as e:
        log(f'  读取目录失败 {root}: {e}')
        return targets

    for name in entries:
        if name.startswith('.') or name.startswith('@'):
            continue
        d = os.path.join(root, name)
        if not os.path.isdir(d):
            continue
        try:
            files = os.listdir(d)
        except OSError:
            continue

        videos = [f for f in files if f.lower().endswith(VIDEO_EXTS)]
        if videos:
            targets.append((d, videos[0]))
            continue

        # 布局 B：子目录里再找
        for sub in files:
            sd = os.path.join(d, sub)
            if not os.path.isdir(sd):
                continue
            try:
                subfiles = os.listdir(sd)
            except OSError:
                continue
            sv = [f for f in subfiles if f.lower().endswith(VIDEO_EXTS)]
            if sv:
                targets.append((sd, sv[0]))
                break
    return targets


def needs_work(folder, video):
    """判断是否需要刮削（幂等）

    同时识别两套图片命名：
      通用名   poster.jpg / folder.jpg / cover.jpg
      前缀名   [视频名]-poster.jpg  （VidHub 官方规范）
    只要任一存在即视为已完成，避免重复写 115。
    """
    stem = os.path.splitext(video)[0]
    nfo = os.path.join(folder, stem + '.nfo')
    if not (os.path.isfile(nfo) and os.path.getsize(nfo) > 0):
        return True
    candidates = list(POSTER_NAMES) + [VIDHUB_POSTER_TPL.format(stem=stem)]
    return not any(os.path.isfile(os.path.join(folder, n)) and
                   os.path.getsize(os.path.join(folder, n)) > 0 for n in candidates)


def process(folder, video, dry_run=False, force=False):
    """刮削并写入单个条目"""
    stem = os.path.splitext(video)[0]
    if not force and not needs_work(folder, video):
        return ('already', None, None)

    info = None
    used = None
    cands = number_candidates(folder, video)
    for cand in cands:
        info = scrape(cand)
        if info:
            used = cand
            break
    if not info:
        # 连规范化形式都提不出来 → 判定为无番号
        if not (find_number(stem) or find_number(os.path.basename(folder))):
            return ('nonum', None, None)
        return ('notfound', cands[0] if cands else None, None)
    info = enrich(info)

    poster, fanart = fetch_images(info.get('provider'), info.get('id'))
    if not poster:
        return ('noimage', used, info)

    nfo = build_nfo(info, stem)
    if dry_run:
        return ('dry', used, info)

    try:
        # 只写入 115 挂载目录（视频所在目录），不写任何本地副本
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, stem + '.nfo'), 'w', encoding='utf-8') as f:
            f.write(nfo)
        # 图片只写 VidHub 官方规范的前缀名（2026-12-22 精简）：
        #   [视频名]-poster.jpg / -backdrop.jpg / -fanart.jpg
        # 不再写通用名副本 —— NFO 内的 <poster>/<fanart> 引用已改为指向
        # 这些前缀名文件（build_nfo 传入 stem），因此不会断链。
        poster_targets = [os.path.join(folder, VIDHUB_POSTER_TPL.format(stem=stem))]
        fanart_targets = [os.path.join(folder, VIDHUB_FANART_TPL.format(stem=stem)),
                          os.path.join(folder, VIDHUB_BACKDROP_TPL.format(stem=stem))]
        for t in poster_targets:
            with open(t, 'wb') as f:
                f.write(poster)
        if fanart:
            for t in fanart_targets:
                with open(t, 'wb') as f:
                    f.write(fanart)
    except OSError as e:
        return ('error', used, str(e))
    return ('ok', used, info)


def run_scan(roots, dry_run=False, force=False, limit=None):
    stats = {'ok': 0, 'already': 0, 'notfound': 0, 'noimage': 0,
             'nonum': 0, 'error': 0, 'total': 0}
    for root in roots:
        log(f'扫描: {root}')
        targets = discover(root)
        stats['total'] += len(targets)
        # 幂等过滤：已有 NFO 且有海报的条目跳过（干跑时同样跳过，
        # 否则会把全部条目都列出来，掩盖真正需要处理的）
        todo = [(d, v) for d, v in targets
                if force or needs_work(d, v)]
        log(f'  发现 {len(targets)} 个影片条目，待处理 {len(todo)}')
        if not todo:
            continue
        # 限速保护：每轮最多处理 limit 个条目，避免一次性产生大量写请求
        if limit and len(todo) > limit:
            log(f'  限速：本轮只处理前 {limit} 个，其余留待下次')
            todo = todo[:limit]

        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            for (status, number, info) in ex.map(
                    lambda t: process(t[0], t[1], dry_run, force), todo):
                stats[status] = stats.get(status, 0) + 1
                if status in ('ok', 'dry') and stats[status] <= 8:
                    log(f'    {status.upper():6} {number}  '
                        f'{(info or {}).get("title","")[:40]}')
                elif status in ('notfound', 'noimage') and stats[status] <= 5:
                    log(f'    {status.upper():6} {number}')
                elif status == 'error' and stats[status] <= 5:
                    log(f'    {status.upper():6} {number}  {info}')
                # 115 访问频率保护：命中 770004（访问上限）立即中止本轮，
                # 避免继续触发账号风控。已处理项已落盘，下次运行会自动跳过。
                if status == 'error' and info and '770004' in str(info):
                    log('!! 检测到 115 访问上限（770004），本轮立即中止。')
                    log('   稍后再运行，已完成部分不会重复处理。')
                    stats['error'] = stats.get('error', 0)
                    stats['ratelimited'] = 1
                    return stats
    return stats


def main():
    ap = argparse.ArgumentParser(description='115 新增影片自动刮削（MetaTube）')
    ap.add_argument('--root', action='append', required=True,
                    help='要扫描的 115 目录，可多次指定')
    ap.add_argument('--dry-run', action='store_true', help='只刮削不写入')
    ap.add_argument('--force', action='store_true', help='强制重刮（默认跳过已有）')
    ap.add_argument('--watch', action='store_true', help='持续监听')
    ap.add_argument('--interval', type=int, default=300, help='监听间隔秒')
    ap.add_argument('--once', action='store_true', help='只跑一轮就退出')
    ap.add_argument('--limit', type=int, default=None,
                    help='每轮最多处理多少个条目（限速保护，默认不限）')
    args = ap.parse_args()

    roots = [os.path.normpath(r) for r in args.root]
    # 相对路径按 115 挂载根解析（与盘符无关）
    try:
        import config as CFG
        roots = [CFG.resolve(r) or r for r in roots]
    except Exception:
        pass

    while True:
        log(f'=== 扫描开始 {time.strftime("%Y-%m-%d %H:%M:%S")} ===')
        st = run_scan(roots, args.dry_run, args.force, args.limit)
        log(f'=== 结果: 新刮削 {st["ok"]} / 已存在 {st["already"]} / '
            f'无结果 {st["notfound"]} / 无图 {st["noimage"]} / '
            f'无番号 {st["nonum"]} / 错误 {st["error"]} (共 {st["total"]}) ===')
        if st.get('ratelimited'):
            log('!! 本轮因 115 访问上限中止，等待下次运行。')
        if not args.watch or args.once:
            break
        time.sleep(args.interval)
    return 0


if __name__ == '__main__':
    sys.exit(main())
