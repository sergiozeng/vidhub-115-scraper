# -*- coding: utf-8 -*-
"""
vidhub_newscan.py —— 115「今日新增」影片自动批量刮削（防封号版）

工作流程
--------
    115 新增影片
      -> 检测（按目录 mtime 找出最近 N 天新增）    ← 只读元数据，极低成本
      -> 刮削（MetaTube 精确 id 兜底）            ← 走外网，完全不碰 115
      -> 下载图片                                ← 走外网，完全不碰 115
      -> 搜字幕（迅雷通道）                        ← 走外网；射手通道才读 115 16KB
      -> 写入 NFO + 海报 + 背景图 + 字幕           ← 唯一消耗 115 配额的步骤

防封号设计（核心）
------------------
把每一步按「是否消耗 115 配额」分成两类，是这个工具的关键：

  A. 不碰 115 的（可以放开跑）
     - MetaTube 刮削      → 本机 8080 服务，它自己出网
     - 图片下载           → 本机 8080 服务
     - 迅雷字幕搜索/下载  → api-shoulei-ssl.xunlei.com
     ⇒ 刮削 100 部对 115 的消耗是 **0**

  B. 碰 115 的（必须严格限速）
     - 写入 NFO/图片/字幕 → **上传流量**（每部约 5.3MB）
     - 射手字幕通道       → Range 读 16KB（每部 4 次请求，不下整片）
     - 目录列举/stat      → listdir 数百项仅 0.05 秒，stat 数百个 1.5 秒

所以真正的风控点只有一个：**写 115 的频率**。本工具的默认策略是

    每部间隔 8 秒 · 单轮最多写 15 个目录 · 单轮上传上限 200MB

熔断：任何一步出现 770004（115 访问上限）或 403 → 立即中止本轮，
不再发任何请求；已完成的结果落盘保留，下次运行自动跳过（幂等）。

用法
----
    python vidhub_newscan.py                          # 预览（默认，不写任何东西）
    python vidhub_newscan.py --apply                  # 实际执行
    python vidhub_newscan.py --apply --days 3         # 最近 3 天
    python vidhub_newscan.py --apply --no-subtitle    # 跳过字幕（零读流量）
    python vidhub_newscan.py --apply --root "Movies\\New" --root "Movies\\Series"
    python vidhub_newscan.py --apply --limit 5 --interval 15   # 更保守
"""
import argparse
import datetime
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as CFG          # noqa: E402
import vidhub_lib as L        # noqa: E402

try:
    import vidhub_subtitle as S
except Exception:
    S = None

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(HERE, 'newscan.log')


def log(msg):
    line = f'{time.strftime("%H:%M:%S")} {msg}'
    print(line, flush=True)
    try:
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} {msg}\n')
    except OSError:
        pass


# ---------------------------------------------------------------- 新增检测

def find_new_dirs(root, since_ts):
    """找出 root 下 mtime >= since_ts 的子目录。

    为什么必须逐个 stat：
    CloudDrive2 挂载点上，**新建子目录不会更新父目录的 mtime**
    （实测：往 Y:\\115\\美剧 下建目录后，父目录 mtime 仍是旧值），
    所以只能逐个 stat 子目录的 mtime。

    成本实测：listdir 数百项 0.05 秒（一次云端调用），
              stat 数百个目录 1.52 秒 —— 完全可接受。

    返回 [(目录路径, mtime 时间戳), ...]，按时间倒序（新的在前）。
    """
    out = []
    try:
        entries = os.listdir(root)
    except OSError as e:
        log(f'  读取目录失败 {root}: {type(e).__name__}')
        return out
    for name in entries:
        p = os.path.join(root, name)
        try:
            if not os.path.isdir(p):
                continue
            st = os.stat(p)
        except OSError:
            continue
        if st.st_mtime >= since_ts:
            out.append((p, st.st_mtime))
    out.sort(key=lambda x: x[1], reverse=True)
    return out


def scan_folder(folder):
    """扫描单个影片目录，返回 (视频名, 状态)。

    状态：
      'ok'        有视频，可处理
      'uploading' 视频还是 0 字节 —— 115 侧还在上传，等传完再来
      'no_video'  没有视频文件
    """
    try:
        entries = os.listdir(folder)
    except OSError:
        return None, 'no_video'
    for f in sorted(entries):
        if f.lower().endswith(L.VIDEO_EXTS):
            try:
                size = os.path.getsize(os.path.join(folder, f))
            except OSError:
                size = -1
            if size == 0:
                return f, 'uploading'
            return f, 'ok'
    return None, 'no_video'


def is_scraped(folder):
    """是否已刮削过（有 NFO 且有海报）。"""
    try:
        entries = os.listdir(folder)
    except OSError:
        return True
    has_nfo = False
    has_pic = False
    for f in entries:
        try:
            p = os.path.join(folder, f)
            if f.lower().endswith('.nfo') and os.path.getsize(p) > 1200:
                has_nfo = True
            elif f.lower().endswith(('.jpg', '.jpeg', '.png')):
                has_pic = True
        except OSError:
            pass
    return has_nfo and has_pic


# ---------------------------------------------------------------- 防封号

class Guard:
    """115 访问的限速与熔断器。"""

    def __init__(self, interval=8.0, max_writes=15, upload_mb=200):
        self.interval = max(0.0, float(interval))
        self.max_writes = int(max_writes)
        self.upload_mb = float(upload_mb)
        self.writes = 0
        self.uploaded = 0
        self.last_write = 0.0
        self.aborted = False
        self.reason = ''

    def check_error(self, err):
        """遇到风控信号立即熔断。返回 True 表示应中止。"""
        s = str(err or '')
        if '770004' in s:
            self.abort('115 访问上限（770004）')
            return True
        if '403' in s and ('Forbidden' in s or '限' in s):
            self.abort('403 Forbidden（账号被限）')
            return True
        return False

    def abort(self, reason):
        if not self.aborted:
            self.aborted = True
            self.reason = reason

    def can_write(self, size_bytes):
        if self.aborted:
            return False
        if self.max_writes and self.writes >= self.max_writes:
            self.abort(f'已达单轮写入上限（{self.max_writes} 个目录）')
            return False
        if self.upload_mb and self.uploaded >= self.upload_mb * 1024 * 1024:
            self.abort(f'已达单轮上传量上限（{self.upload_mb:.0f}MB）')
            return False
        return True

    def wait(self):
        """写 115 之前：等待到安全间隔。"""
        if not self.interval:
            return
        gap = time.time() - self.last_write
        if gap < self.interval:
            log(f'    (节流等待 {self.interval - gap:.1f}s)')
            time.sleep(self.interval - gap)

    def wrote(self, size_bytes):
        self.writes += 1
        self.uploaded += int(size_bytes or 0)
        self.last_write = time.time()

    def status(self):
        return (f'写 {self.writes}/{self.max_writes} 目录, '
                f'上传 {self.uploaded/1024/1024:.1f}/{self.upload_mb:.0f}MB')


# ---------------------------------------------------------------- 单部处理

def scrape_one(folder, video, guard, do_write=False, want_sub=True):
    """处理单个影片目录。返回 (状态, 说明)。"""
    stem = os.path.splitext(video)[0]
    cands = L.number_candidates(folder, video)

    # 1) 刮削：精确 id 兜底优先（0.1~0.4 秒，命中率高），
    #    失败才退回 search（search 慢：FANZA 未收录时会等到超时）。
    info = None
    for c in cands:
        info = L._scrape_by_exact_id(c)
        if info:
            break
    if not info:
        for c in cands:
            info, err = L.scrape_detail(c, provider_first=True,
                                        allow_fallback=False)
            if info:
                break
            if guard.check_error(err):
                return ('abort', str(err))
            # search 连一次都不行就别再试下一个候选了（每次要等 20 秒超时）
            break

    if not info:
        return ('notfound', f'候选 {cands[:2]}')

    info = L.enrich(info)
    number = info.get('number') or '?'

    if not do_write:
        return ('dry', f'{number} | {str(info.get("title"))[:42]}')

    # 2) 图片（走外网）
    try:
        poster, fanart = L.fetch_images(info.get('provider'), info.get('id'))
    except Exception as e:
        return ('error', f'图片下载失败 {type(e).__name__}')

    nfo = L.build_nfo(info, stem)

    # 3) 字幕（外网；射手通道才读 115 16KB）
    #    vidhub_subtitle.process 自己负责下载并写入 115 挂载目录。
    if want_sub and S is not None:
        try:
            st, target, extra = S.process(folder, apply=do_write,
                                          use_shooter=False)
            if st == 'ok':
                log(f'    字幕已保存: {os.path.basename(target or "")}')
            elif st == 'notfound':
                log('    未搜到字幕')
            elif st == 'already':
                log('    已有字幕，跳过')
        except Exception as e:
            log(f'    字幕处理异常: {type(e).__name__}')

    payload = (len(nfo.encode('utf-8')) + len(poster or b'') +
               2 * len(fanart or b''))

    # 4) 写入 115 —— 唯一消耗 115 配额的步骤
    if not guard.can_write(payload):
        return ('abort', guard.reason)

    guard.wait()
    try:
        files, errs = L.write_to_folder(folder, video, nfo, poster,
                                        fanart)
        guard.wrote(payload)
    except Exception as e:
        return ('error', f'{type(e).__name__}: {e}')

    detail = f'{number} | {str(info.get("title"))[:36]}'
    if errs:
        detail += f'  (写 {len(files)} 错 {len(errs)})'
    else:
        detail += f'  (写 {len(files)})'
    return ('ok', detail)


def _ask(prompt, default):
    """交互提问，空输入用默认值。"""
    try:
        v = input(f'{prompt} [{default}]: ').strip()
    except (EOFError, KeyboardInterrupt):
        return default
    return v or default


def _interactive_setup(args):
    """交互模式：让用户选参数，并逐部确认。"""
    print()
    print('  ' + '=' * 60)
    print('   115 新增影片自动刮削 —— 交互模式')
    print('  ' + '=' * 60)
    print()
    print('  直接回车即采用默认值；随后会先预览清单，再问一次是否写入。')
    print()
    d = _ask('检测最近几天的新增（1=今天）', str(args.days))
    try:
        args.days = float(d)
    except ValueError:
        pass
    n = _ask('最多处理几部', str(args.limit))
    try:
        args.limit = int(n)
    except ValueError:
        pass
    i = _ask('每部之间间隔几秒（写 115 的节流，越大越安全）',
             str(int(args.interval)))
    try:
        args.interval = float(i)
    except ValueError:
        pass
    m = _ask('单轮最多写几个 115 目录（0=不限）', str(args.max_writes))
    try:
        args.max_writes = int(m)
    except ValueError:
        pass
    mb = _ask('单轮上传量上限 MB（0=不限）', str(int(args.upload_mb)))
    try:
        args.upload_mb = float(mb)
    except ValueError:
        pass
    args.no_subtitle = _ask('跳过字幕吗？（y=跳过，省掉 115 读流量）',
                             'n').lower().startswith('y')
    w = _ask('现在执行写入吗？（y=写入，n=只预览）',
             'y').lower().startswith('y')
    args.apply = w
    args.interactive_confirm = True
    return args


def _confirm_before_write(args, roots, since):
    """交互模式：先预览一遍，把要写的清单给用户看，再一次确认。

    预览只走「刮削 + 下载图片」这些外网动作，不写 115。
    """
    log('')
    log('【第一步】预览将要处理的影片（不写任何东西）…')
    preview = []
    for root in roots:
        new_dirs = find_new_dirs(root, since)
        for folder, mt in new_dirs:
            if not args.force and is_scraped(folder):
                continue
            video, state = scan_folder(folder)
            if state != 'ok':
                continue
            info = None
            for c in L.number_candidates(folder, video):
                info = L._scrape_by_exact_id(c)
                if info:
                    break
            if not info:
                preview.append((folder, video, mt, None))
                continue
            try:
                poster, fanart = L.fetch_images(info.get('provider'),
                                                info.get('id'))
            except Exception:
                poster = fanart = None
            mb = ((len(info.get('title') or '') * 2) +
                  (len(poster or b'') + 2 * len(fanart or b'')) / 1048576)
            preview.append((folder, video, mt, (info, mb)))

    log('')
    log('  即将处理的影片:')
    total_mb = 0.0
    for folder, video, mt, r in preview:
        t = datetime.datetime.fromtimestamp(mt).strftime('%m-%d %H:%M')
        if r:
            info, mb = r
            total_mb += mb
            log(f'    {t}  {os.path.basename(folder)[:38]:40s} '
                f'{info.get("number")} | {str(info.get("title"))[:30]}'
                f'  ({mb:.1f}MB)')
        else:
            log(f'    {t}  {os.path.basename(folder)[:38]:40s} '
                f'（刮削不到，会跳过）')
    log('')
    log(f'  合计 {len(preview)} 部，预计上传 {total_mb:.0f}MB，'
        f'115 侧写入约 {len(preview)} 个目录')
    log('')
    ans = _ask('确认执行吗？（y=执行 / n=取消）', 'n')
    return ans.lower().startswith('y')


def main():
    ap = argparse.ArgumentParser(
        description='115 今日新增影片自动批量刮削（防封号版）')
    ap.add_argument('--root', action='append', default=[],
                    help='115 目录（相对挂载根），可多次指定')
    ap.add_argument('--days', type=float, default=1.0,
                    help='检测最近几天新增（默认 1 = 今天）')
    ap.add_argument('--apply', action='store_true', help='实际写入')
    ap.add_argument('--limit', type=int, default=20, help='单轮最多处理数')
    ap.add_argument('--interval', type=float, default=8.0,
                    help='每部之间的间隔秒数（写 115 时节流）')
    ap.add_argument('--max-writes', type=int, default=15,
                    help='单轮最多写几个 115 目录（0=不限）')
    ap.add_argument('--upload-mb', type=float, default=200.0,
                    help='单轮上传量上限 MB（0=不限）')
    ap.add_argument('--no-subtitle', action='store_true', help='跳过字幕')
    ap.add_argument('--force', action='store_true',
                    help='已刮削过的也重新处理')
    ap.add_argument('--interactive', '-i', action='store_true',
                    help='交互模式：逐项确认后再写入')
    args = ap.parse_args()

    interactive = args.interactive
    if interactive:
        args = _interactive_setup(args)

    do_write = args.apply
    roots = args.root or CFG.get('default_roots') or []
    roots = [CFG.resolve(r) or r for r in roots]

    since = time.time() - args.days * 86400
    since_dt = datetime.datetime.fromtimestamp(since)

    # 交互模式：先预览 + 确认，再实写
    if interactive and getattr(args, 'interactive_confirm', False) and \
            args.apply:
        if not _confirm_before_write(args, roots, since):
            log('已取消。')
            return 0

    guard = Guard(interval=args.interval, max_writes=args.max_writes,
                  upload_mb=args.upload_mb)

    log('=' * 64)
    log(f'115 新增影片自动刮削   模式:'
        f'{"实写 115" if do_write else "预览（不写任何东西）"}')
    log(f'检测: 最近 {args.days:g} 天（自 {since_dt:%m-%d %H:%M}）')
    log(f'目录: {", ".join(roots)}')
    log(f'限速: 间隔 {args.interval:g}s / 最多 {args.limit} 部 / '
        f'写 {args.max_writes} 目录 / {args.upload_mb:.0f}MB')
    log('=' * 64)

    stats = {'ok': 0, 'dry': 0, 'notfound': 0, 'skip': 0, 'error': 0,
             'abort': 0, 'uploading': 0}

    for root in roots:
        log(f'\n扫描: {root}')
        if not os.path.isdir(root):
            log('  目录不存在 —— 115 挂载是否正常？')
            continue
        new_dirs = find_new_dirs(root, since)
        log(f'  最近 {args.days:g} 天新增 {len(new_dirs)} 个目录')

        todo = []
        for folder, mt in new_dirs:
            if len(todo) >= args.limit:
                break
            if not args.force and is_scraped(folder):
                stats['skip'] += 1
                continue
            video, state = scan_folder(folder)
            if state == 'uploading':
                stats['uploading'] += 1
                log(f'  [跳过] {os.path.basename(folder)[:44]}'
                    f'  —— 115 侧视频还没上传完')
                continue
            if state != 'ok':
                stats['skip'] += 1
                continue
            todo.append((folder, video, mt))

        log(f'  待处理 {len(todo)} 部'
            f'（已刮削跳过 {stats["skip"]}，上传中 {stats["uploading"]}）')

        for folder, video, mt in todo:
            ts = datetime.datetime.fromtimestamp(mt).strftime('%m-%d %H:%M')
            log(f'  [{ts}] {os.path.basename(folder)[:44]}')
            try:
                status, detail = scrape_one(
                    folder, video, guard, do_write=do_write,
                    want_sub=not args.no_subtitle)
            except Exception as e:
                status, detail = 'error', f'{type(e).__name__}: {e}'

            stats[status] = stats.get(status, 0) + 1
            tag = {'ok': 'OK  ', 'dry': 'DRY ', 'notfound': 'MISS',
                   'skip': 'SKIP', 'error': 'ERR ', 'abort': 'STOP'}[status]
            log(f'    {tag} {detail}   [{guard.status()}]')

            if status == 'abort':
                log(f'!! 中止：{detail}')
                break

    log('')
    log('=' * 64)
    log(f'完成: 成功 {stats["ok"]} / 预览 {stats["dry"]} / '
        f'未刮到 {stats["notfound"]} / 跳过 {stats["skip"]} / '
        f'上传中 {stats["uploading"]} / 错误 {stats["error"]} / '
        f'中止 {stats["abort"]}')
    log(f'115 侧消耗: {guard.status()}')
    if guard.aborted:
        log(f'!! 熔断: {guard.reason}')
    log(f'日志: {LOG_PATH}')
    log('=' * 64)
    return 0


if __name__ == '__main__':
    sys.exit(main())
