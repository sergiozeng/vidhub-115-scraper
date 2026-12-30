#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
vidhub_pipeline.py —— 115 新增影片的一站式处理（元数据 + 字幕）

背景
----
iPad 版 VidHub 直挂 115 后，媒体库靠「本地 NFO + 本地图片」刮削。
新片进入 115 后，需要自动补齐三样东西：

  1. NFO   —— 标题/简介/类型/演员      来源：MetaTube 服务端（/v1/movies/...）
  2. 图片  —— poster / backdrop / fanart  来源：MetaTube 服务端（/v1/images/...）
  3. 字幕  —— 中文字幕                来源：美亚字幕（迅雷 / 射手）公开 API

字幕为什么必须独立处理
----------------------
MetaTube 没有字幕接口（/v1/subtitles 返回 404）。
Emby 上的 Emby.MeiamSub.Shooter / Emby.MeiamSub.Thunder 插件，本质上只是调用
两个公开网页 API，本工具复刻其协议，**完全脱离 Emby**：

  Thunder : GET  https://api-shoulei-ssl.xunlei.com/oracle/subtitle?&name=<文件名>
            纯文件名匹配，零文件读取 —— 对 115 最友好
  Shooter : POST https://www.shooter.cn/api/subapi.php
            需要 MD5 抽样哈希，但只读头/1/3/2/3/尾 各 4KB，
            用 HTTP Range 从 115 取 16KB 即可算出，不下载整片

风控保护（115 账号级 770004 教训）
----------------------------------
770004 限制的是**API 调用频次**（账号级，所有客户端共享），
不是数据量 —— 连云端改名都计入配额。因此：
- 每轮处理量上限（--limit）
- 每个条目之间间隔（ITEM_PAUSE）
-  Thunder 通道优先（不碰 115 任何文件）
-  Shooter 通道需读 115 -> 走 Range，只取 16KB
- 遇 770004 立即中止本轮，已完成部分不重复处理

用法
----
    python vidhub_pipeline.py --root "Movies\\New" --dry-run
    python vidhub_pipeline.py --root "Movies\\New" --apply
    python vidhub_pipeline.py --root "Movies\\New" --apply --limit 20

    说明：--root 支持相对 115 挂载根的路径（自动补挂载根与盘符），
          也支持绝对路径。
"""
import argparse
import importlib.util
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    """按文件路径加载同目录下的模块（避免包导入问题）。"""
    path = os.path.join(_HERE, name)
    spec = importlib.util.spec_from_file_location(name[:-3], path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


scrape = _load('vidhub_autoscrape.py')
subs = _load('vidhub_subtitle.py')

ITEM_PAUSE = 2.0


def log(m):
    print(m, flush=True)


def ensure_metatube():
    """检查 MetaTube 服务端是否在线。"""
    try:
        scrape.api_get('/v1/movies/search', q='JUR-870', fallback='true')
        return True
    except Exception as e:
        log(f'  MetaTube 服务端不可达: {type(e).__name__}')
        return False


def find_video(folder):
    try:
        entries = os.listdir(folder)
    except OSError:
        return None, None
    vids = [f for f in entries if f.lower().endswith(scrape.VIDEO_EXTS)]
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
        sv = [f for f in sf if f.lower().endswith(scrape.VIDEO_EXTS)]
        if sv:
            sv.sort(key=lambda f: (len(f), f))
            return sv[0], sd
    return None, None


def main():
    ap = argparse.ArgumentParser(
        description='115 新片自动补齐 NFO + 图片 + 字幕')
    ap.add_argument('--root', action='append', required=True,
                    help='115 目录，可重复指定')
    ap.add_argument('--apply', action='store_true', help='实际写入（默认试运行）')
    ap.add_argument('--limit', type=int, default=0,
                    help='本轮最多处理多少个条目（0=不限）')
    ap.add_argument('--no-shooter', action='store_true',
                    help='字幕只用迅雷通道（更快，不读 115 文件）')
    ap.add_argument('--meta-only', action='store_true', help='只处理元数据，不搜字幕')
    ap.add_argument('--sub-only', action='store_true', help='只处理字幕，不刮削元数据')
    args = ap.parse_args()

    apply = args.apply
    log(f'=== 115 新片处理 {time.strftime("%Y-%m-%d %H:%M:%S")} '
        f'(模式: {"写入" if apply else "试运行"}) ===')

    if not args.sub_only and not ensure_metatube():
        log('  跳过元数据处理（MetaTube 服务端不在线）')

    targets = []
    for root in args.root:
        # 相对路径按 115 挂载根解析（与盘符无关）
        try:
            import config as CFG
            root = CFG.resolve(root) or root
        except Exception:
            pass
        if not os.path.isdir(root):
            log(f'  跳过（不存在）: {root}')
            continue
        for name in sorted(os.listdir(root)):
            d = os.path.join(root, name)
            if os.path.isdir(d):
                targets.append(d)
    log(f'  扫描到 {len(targets)} 个影片目录')

    stat = {'meta_ok': 0, 'meta_skip': 0, 'meta_miss': 0,
            'sub_ok': 0, 'sub_skip': 0, 'sub_miss': 0, 'error': 0}
    t0 = time.time()
    processed = 0

    for d in targets:
        if args.limit and processed >= args.limit:
            log(f'  达到 --limit {args.limit}，本轮停止')
            break
        video, vdir = find_video(d)
        if not video:
            continue
        processed += 1
        base = os.path.basename(d)[:38]
        touched = False

        # ---- 1) 元数据 (NFO + 图片)
        if not args.sub_only:
            try:
                st, _t, _e = scrape.process(d, video, dry_run=not apply,
                                            force=False)
            except Exception as e:
                st = 'error'
                log(f'  [ERR ] {base:40} {type(e).__name__}: {e}')
            if st in ('ok', 'dry'):
                stat['meta_ok'] += 1
                touched = True
                log(f'  [META] {base:40} {"已写入" if apply else "将写入"}'
                    f' NFO + 海报')
            elif st == 'already':
                stat['meta_skip'] += 1
            elif st == 'error':
                stat['error'] += 1
                log(f'  [ERR ] {base:40} 元数据写入失败')
                continue

        # ---- 2) 字幕
        if not args.meta_only:
            try:
                st, target, extra = subs.process(
                    d, apply=apply, use_shooter=not args.no_shooter)
            except Exception as e:
                st = 'error'
                extra = f'{type(e).__name__}: {e}'
                log(f'  [ERR ] {base:40} 字幕: {extra}')
            if st in ('ok', 'dry'):
                stat['sub_ok'] += 1
                touched = True
                log(f'  [SUB ] {base:40} {extra}')
            elif st == 'already':
                stat['sub_skip'] += 1
            elif st == 'notfound':
                stat['sub_miss'] += 1
            elif st == 'error':
                stat['error'] += 1
                log(f'  [ERR ] {base:40} 字幕失败')

        if touched:
            time.sleep(ITEM_PAUSE)

    dt = time.time() - t0
    log('=' * 60)
    log(f'元数据: 新增 {stat["meta_ok"]} / 已存在 {stat["meta_skip"]} / '
        f'未刮到 {stat["meta_miss"]}')
    log(f'字幕  : 新增 {stat["sub_ok"]} / 已存在 {stat["sub_skip"]} / '
        f'未搜到 {stat["sub_miss"]}')
    log(f'错误  : {stat["error"]}   处理条目 {processed}   用时 {dt:.0f}s')
    return 0


if __name__ == '__main__':
    sys.exit(main())
