#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
VidHub 刮削助手 —— 图形界面

用途
----
把「115 网盘新片 -> 刮削 -> 写回 115」这条链路做成可视化操作：

  1. 选择 115 目录（CloudDrive2 挂载的网盘盘符由程序自动识别）
  2. 扫描出影片条目
  3. 点「搜索刮削」-> 逐条查 MetaTube 拿元数据 + 图片
  4. 右侧预览：封面 / 背景图 / 简介 / NFO 全文
  5. 确认无误 -> 点「保存到 115」，按 VidHub 规范命名写入
  6. 字幕同流程：搜索 -> 预览字幕内容 -> 确认后写入

命名规范（VidHub 官方）
    [视频名].nfo
    [视频名]-poster.jpg / [视频名]-backdrop.jpg / [视频名]-fanart.jpg
    [视频名].zh-CN.srt
同时保留通用名 poster.jpg / fanart.jpg / folder.jpg，
兼容 NFO 内部引用及其他播放器。

运行
----
    python vidhub_gui.py
"""
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as CFG  # noqa: E402
import vidhub_lib as L  # noqa: E402

# 运行日志：GUI 通常用 pythonw.exe 启动（没有控制台），
# 出错时什么都看不见，所以写一份日志到脚本同级目录。
LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        'vidhub_gui.log')


def log(msg):
    """写一条运行日志（失败也不影响主流程）。"""
    try:
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} {msg}\n')
    except Exception:
        pass
    try:
        print(msg, flush=True)
    except Exception:
        pass

try:
    from PIL import Image, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

APP_TITLE = 'VidHub 刮削助手 — 115 网盘元数据与字幕写入工具'
PREVIEW_W, PREVIEW_H = 190, 270      # 海报预览尺寸


# ================================================================ 数据模型

class Item:
    """一条影片的完整状态。"""

    def __init__(self, folder, video, vdir=None):
        self.folder = folder          # 条目根目录（界面上显示的）
        self.vdir = vdir or folder    # 视频真实所在目录（元数据写到这里）
        self.video = video
        self.stem = os.path.splitext(video)[0]

        self.number = None          # 识别到的番号
        self.info = None            # MetaTube 返回的原始数据
        self.nfo = None             # NFO 文本
        self.poster = None          # 海报 bytes
        self.fanart = None          # 背景图 bytes
        self.poster_photo = None    # tkinter PhotoImage
        self.fanart_photo = None

        self.sub_candidates = []    # 字幕候选 [(score, cand), ...]
        self.sub_selected = None    # 选中的字幕候选
        self.sub_bytes = None       # 下载到的字幕内容
        self.sub_text = None        # 字幕文本预览

        self.state = '待处理'       # 状态文本
        self.saved_meta = False     # 元数据是否已写入
        self.saved_sub = False      # 字幕是否已写入
        self.note = ''

    # ---- 展示辅助
    @property
    def title(self):
        if self.info:
            return (self.info.get('title') or self.info.get('number') or '').strip()
        return self.stem

    @property
    def display_name(self):
        return os.path.basename(self.folder) or self.stem

    def status_line(self):
        bits = [self.state]
        if self.number:
            bits.append(self.number)
        if self.saved_meta:
            bits.append('元数据已存')
        if self.saved_sub:
            bits.append('字幕已存')
        if self.note:
            bits.append(self.note)
        return '  ·  '.join(bits)


# ================================================================ 主窗口

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry('1280x820')
        self.minsize(1080, 680)

        self.items = []                       # 所有条目
        self.filtered = []                    # 当前过滤后的条目
        self.msgq = queue.Queue()             # 主线程消息队列
        self.busy = False
        self.cancel_flag = False              # 刮削/字幕任务的取消标记
        log(f'GUI 启动 | 挂载点={CFG.mount_root()!r} | '
            f'MetaTube={CFG.metatube_url()} | 日志={LOG_PATH}')

        self._build_style()
        self._build_widgets()
        self._poll_queue()

        self.protocol('WM_DELETE_WINDOW', self._on_close)

    # ---------------------------------------------------------- 样式
    def _build_style(self):
        st = ttk.Style()
        try:
            st.theme_use('vista')
        except Exception:
            try:
                st.theme_use('clam')
            except Exception:
                pass
        st.configure('Treeview', rowheight=26, font=('Microsoft YaHei UI', 9))
        st.configure('Treeview.Heading', font=('Microsoft YaHei UI', 9, 'bold'))
        st.configure('TLabel', font=('Microsoft YaHei UI', 9))
        st.configure('TButton', font=('Microsoft YaHei UI', 9))
        st.configure('Title.TLabel', font=('Microsoft YaHei UI', 14, 'bold'))

    # ---------------------------------------------------------- 布局
    def _build_widgets(self):
        top = ttk.Frame(self, padding=(10, 8))
        top.pack(side='top', fill='x')

        ttk.Label(top, text='115 目录：', style='Title.TLabel').pack(side='left')
        roots = CFG.default_scan_roots()
        self.var_root = tk.StringVar(value=roots[0] if roots else '')
        ent = ttk.Entry(top, textvariable=self.var_root, width=52)
        ent.pack(side='left', padx=6)
        ttk.Button(top, text='浏览…', command=self.on_browse).pack(side='left')
        ttk.Button(top, text='+ 多目录', command=self.on_add_root).pack(side='left', padx=4)

        ttk.Button(top, text='扫描', command=self.on_scan).pack(side='left', padx=(10, 0))
        ttk.Button(top, text='设置…', command=self.on_settings).pack(side='right')

        # 多目录列表（点"+ 多目录"添加，最多可填多个）
        self.extra_roots = []
        self.frame_roots = ttk.Frame(self, padding=(10, 0))
        self.frame_roots.pack(side='top', fill='x')

        # 操作条
        bar = ttk.Frame(self, padding=(10, 4))
        bar.pack(side='top', fill='x')
        self.btn_search = ttk.Button(bar, text='① 搜索刮削',
                                     command=self.on_search)
        self.btn_search.pack(side='left')
        self.btn_save = ttk.Button(bar, text='② 保存元数据到 115',
                                    command=self.on_save_meta)
        self.btn_save.pack(side='left', padx=6)
        self.btn_subs = ttk.Button(bar, text='③ 搜索字幕',
                                   command=self.on_search_subs)
        self.btn_subs.pack(side='left')
        self.btn_save_sub = ttk.Button(bar, text='④ 保存字幕到 115',
                                       command=self.on_save_sub)
        self.btn_save_sub.pack(side='left', padx=6)
        self.btn_cancel = ttk.Button(bar, text='⛔ 取消', command=self.on_cancel,
                                     state='disabled')
        self.btn_cancel.pack(side='left', padx=(14, 0))
        ttk.Label(bar, text='（刮削中若没反应，看底部状态栏的当前条目；'
                            '选中行后点①只刮选中项）',
                  font=('Microsoft YaHei UI', 8), foreground='#888').pack(
                      side='left', padx=(10, 0))

        ttk.Separator(self, orient='horizontal').pack(side='top', fill='x', pady=6)

        # 主体：左列表 + 右预览
        main = ttk.Frame(self, padding=(10, 0))
        main.pack(side='top', fill='both', expand=True)

        left = ttk.Frame(main)
        left.pack(side='left', fill='both', expand=True)

        filterbar = ttk.Frame(left)
        filterbar.pack(side='top', fill='x', pady=(0, 4))
        ttk.Label(filterbar, text='筛选：').pack(side='left')
        self.var_filter = tk.StringVar()
        cb = ttk.Combobox(filterbar, textvariable=self.var_filter,
                          values=['全部', '待处理', '未刮削', '已刮削', '未存', '已存'],
                          state='readonly', width=10)
        cb.pack(side='left')
        cb.bind('<<ComboboxSelected>>', lambda e: self.refresh_table())
        ttk.Label(filterbar, text='   进度：').pack(side='left')
        self.var_prog = tk.StringVar(value='—')
        ttk.Label(filterbar, textvariable=self.var_prog).pack(side='left')
        self.bar_prog = ttk.Progressbar(filterbar, length=180, mode='determinate')
        self.bar_prog.pack(side='left', padx=6)
        self.var_fallback = tk.BooleanVar(value=True)
        ttk.Checkbutton(filterbar, text='未命中时全源兜底(慢)',
                        variable=self.var_fallback).pack(side='left', padx=(10, 0))

        cols = ('name', 'number', 'title', 'status')
        self.tree = ttk.Treeview(left, columns=cols, show='headings',
                                 selectmode='extended')
        self.tree.heading('name', text='影片目录')
        self.tree.heading('number', text='番号')
        self.tree.heading('title', text='标题')
        self.tree.heading('status', text='状态')
        self.tree.column('name', width=190, stretch=False)
        self.tree.column('number', width=110, stretch=False)
        self.tree.column('title', width=380, stretch=True)
        self.tree.column('status', width=230, stretch=False)
        self.tree.pack(side='top', fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', self.on_select)
        self.tree.bind('<Double-1>', lambda e: self.on_search_current())

        # 右侧预览
        right = ttk.Frame(main, width=470)
        right.pack(side='right', fill='y', padx=(10, 0))
        right.pack_propagate(False)

        nb = ttk.Notebook(right)
        nb.pack(fill='both', expand=True)

        # -- 元数据页
        tab1 = ttk.Frame(nb, padding=8)
        nb.add(tab1, text='  影片信息  ')
        self.lbl_title = tk.Label(tab1, text='（未刮削）', wraplength=430,
                                  justify='left', anchor='w',
                                  font=('Microsoft YaHei UI', 10, 'bold'))
        self.lbl_title.pack(fill='x')
        self.lbl_sub = tk.Label(tab1, text='', wraplength=430, justify='left',
                                anchor='w', font=('Microsoft YaHei UI', 9),
                                bg='#f5f5f5')
        self.lbl_sub.pack(fill='x', pady=(6, 0))
        self.txt_meta = tk.Text(tab1, wrap='word', height=18,
                                font=('Consolas', 9))
        self.txt_meta.pack(fill='both', expand=True, pady=(8, 0))
        self.txt_meta.configure(state='disabled')

        # -- 封面页
        tab2 = ttk.Frame(nb, padding=8)
        nb.add(tab2, text='  封面预览  ')
        self.lbl_poster = tk.Label(tab2, text='（无）', bg='#222')
        self.lbl_poster.pack(side='left', padx=(0, 10))
        self.lbl_fanart = tk.Label(tab2, text='（无）', bg='#222')
        self.lbl_fanart.pack(side='left')
        self.txt_imgname = tk.Text(tab2, height=6, width=52,
                                   font=('Consolas', 8))
        self.txt_imgname.pack(fill='x', pady=(8, 0))
        self.txt_imgname.configure(state='disabled')

        # -- NFO 页
        tab3 = ttk.Frame(nb, padding=8)
        nb.add(tab3, text='  NFO 全文  ')
        self.txt_nfo = tk.Text(tab3, wrap='none', font=('Consolas', 9))
        self.txt_nfo.pack(fill='both', expand=True)
        self.txt_nfo.configure(state='disabled')

        # -- 字幕页
        tab4 = ttk.Frame(nb, padding=8)
        nb.add(tab4, text='  字幕  ')
        self.lst_subs = tk.Listbox(tab4, height=8, font=('Microsoft YaHei UI', 9))
        self.lst_subs.pack(fill='x')
        self.lst_subs.bind('<<ListboxSelect>>', self.on_sub_select)
        ttk.Label(tab4, text='字幕内容预览：').pack(anchor='w', pady=(6, 2))
        self.txt_sub = tk.Text(tab4, wrap='word', height=16, font=('Consolas', 9))
        self.txt_sub.pack(fill='both', expand=True)
        self.txt_sub.configure(state='disabled')

        # 底部状态栏
        mount = CFG.mount_root()
        self.var_status = tk.StringVar(
            value=f'就绪 · 115 挂载点：{mount}' if mount
            else '就绪 · 未检测到 115 挂载点（请确认 CloudDrive2 已挂载 115）')
        ttk.Label(self, textvariable=self.var_status, relief='sunken',
                  anchor='w').pack(side='bottom', fill='x')

    # ---------------------------------------------------------- 工具
    def _set_busy(self, busy, msg=''):
        self.busy = busy
        state = 'disabled' if busy else 'normal'
        for b in (self.btn_search, self.btn_save, self.btn_subs, self.btn_save_sub):
            b.configure(state=state)
        self.btn_cancel.configure(state='normal' if busy else 'disabled')
        if msg:
            self.var_status.set(msg)
            log(f'[状态] {msg}')

    def on_cancel(self):
        """请求中止当前后台任务（在下个条目开始前生效）。"""
        if not self.busy:
            return
        self.cancel_flag = True
        self.var_status.set('正在取消…（当前条目处理完就停）')
        log('[取消] 用户请求取消')

    def _poll_queue(self):
        """在主线程处理后台线程的消息。"""
        try:
            while True:
                kind, payload = self.msgq.get_nowait()
                if kind == 'progress':
                    done, total, text = payload
                    self.bar_prog['value'] = done
                    self.var_prog.set(f'{done}/{total}  {text}')
                    if text:
                        # 状态栏实时显示"正在刮削哪一部"，避免看着像没反应
                        self.var_status.set(f'正在刮削 {done}/{total} · {text}')
                elif kind == 'status':
                    self.var_status.set(payload)
                elif kind == 'refresh':
                    self.refresh_table()
                elif kind == 'meta_done':
                    idx, info, nfo, poster, fanart = payload
                    self._apply_meta(idx, info, nfo, poster, fanart)
                elif kind == 'sub_done':
                    idx, cands = payload
                    self._apply_subs(idx, cands)
                elif kind == 'sub_content':
                    idx, raw, text = payload
                    self._apply_sub_content(idx, raw, text)
                elif kind == 'saved':
                    idx, files, errs = payload
                    self._apply_saved(idx, files, errs)
                elif kind == 'error':
                    messagebox.showerror('出错了', payload)
                elif kind == 'done':
                    self._set_busy(False,
                                   '已取消' if self.cancel_flag else '完成')
        except queue.Empty:
            pass
        self.after(120, self._poll_queue)

    def _current_item(self):
        sel = self.tree.selection()
        if not sel:
            return None
        iid = sel[0]
        for it in self.filtered:
            if it.folder == iid:
                return it
        return None

    # ---------------------------------------------------------- 操作
    def on_browse(self):
        d = filedialog.askdirectory(
            initialdir=self.var_root.get() or CFG.mount_root() or 'C:\\')
        if d:
            self.var_root.set(d)

    def on_settings(self):
        """设置对话框：适配另一台电脑时改这里即可。"""
        dlg = tk.Toplevel(self)
        dlg.title('设置')
        dlg.transient(self)
        dlg.resizable(False, False)

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill='both', expand=True)

        ttk.Label(frm, text='MetaTube 服务端地址',
                  font=('Microsoft YaHei UI', 9)).grid(row=0, column=0, sticky='w')
        v_mt = tk.StringVar(value=CFG.get('metatube'))
        ttk.Entry(frm, textvariable=v_mt, width=34).grid(row=0, column=1, sticky='ew')

        ttk.Label(frm, text='CloudDrive2 主机地址',
                  font=('Microsoft YaHei UI', 9)).grid(row=1, column=0, sticky='w', pady=(8, 0))
        v_host = tk.StringVar(value=CFG.get('cd2_host'))
        ttk.Entry(frm, textvariable=v_host, width=34).grid(row=1, column=1, sticky='ew', pady=(8, 0))

        ttk.Label(frm, text='CloudDrive2 端口',
                  font=('Microsoft YaHei UI', 9)).grid(row=2, column=0, sticky='w', pady=(8, 0))
        v_port = tk.StringVar(value=str(CFG.get('cd2_port')))
        ttk.Entry(frm, textvariable=v_port, width=34).grid(row=2, column=1, sticky='ew', pady=(8, 0))

        ttk.Label(frm, text='115 挂载盘符',
                  font=('Microsoft YaHei UI', 9)).grid(row=3, column=0, sticky='w', pady=(8, 0))
        v_drv = tk.StringVar(value=CFG.drive_letter() or CFG.get('drive_letter'))
        e_drv = ttk.Entry(frm, textvariable=v_drv, width=22)
        e_drv.grid(row=3, column=1, sticky='w', pady=(8, 0))

        def auto_detect():
            letter, sub, root = CFG.refresh_mount()
            if letter and root and os.path.isdir(root):
                v_drv.set(letter)
                v_info.set(f'✓ 已识别：{root}')
            else:
                v_info.set('✗ 未找到 115 挂载点（请确认 CloudDrive2 已挂载）')
            return letter

        ttk.Button(frm, text='自动检测', width=10,
                   command=auto_detect).grid(row=3, column=2, sticky='w',
                                             padx=(6, 0), pady=(8, 0))

        v_info = tk.StringVar(value='')
        ttk.Label(frm, textvariable=v_info, font=('Microsoft YaHei UI', 8),
                  foreground='#666666').grid(row=4, column=1, sticky='w')
        auto_detect()

        ttk.Label(frm, text='默认扫描目录\n（相对 115 挂载根，每行一个）',
                  font=('Microsoft YaHei UI', 9)).grid(row=5, column=0, sticky='nw',
                                                        pady=(8, 0))
        v_dirs = tk.Text(frm, height=5, width=34)
        v_dirs.grid(row=5, column=1, sticky='ew', pady=(8, 0))
        v_dirs.insert('1.0', '\n'.join(CFG.get('default_roots') or []))

        ttk.Label(frm, text=f'配置文件: {CFG.CONFIG_PATH}',
                  font=('Microsoft YaHei UI', 8), foreground='#888').grid(
                      row=6, column=0, columnspan=2, sticky='w', pady=(10, 0))

        box = ttk.Frame(frm)
        box.grid(row=7, column=0, columnspan=2, sticky='e', pady=(12, 0))

        def save():
            dirs = [x.strip() for x in v_dirs.get('1.0', 'end').splitlines()
                    if x.strip()]
            CFG.save({
                'metatube': v_mt.get().strip(),
                'cd2_host': v_host.get().strip(),
                'cd2_port': int(v_port.get().strip() or 19798),
                'drive_letter': v_drv.get().strip(),
                'default_roots': dirs,
            })
            messagebox.showinfo('设置', '已保存。重启程序后生效。', parent=dlg)
            dlg.destroy()

        ttk.Button(box, text='取消', command=dlg.destroy).pack(side='right', padx=4)
        ttk.Button(box, text='保存', command=save).pack(side='right')
        dlg.grab_set()
        dlg.focus_set()

    def on_add_root(self):
        """添加一个额外的扫描目录（可添加多个）。"""
        d = filedialog.askdirectory(
            initialdir=self.var_root.get() or CFG.mount_root() or 'C:\\')
        if not d:
            return
        if d in self.extra_roots:
            return
        self.extra_roots.append(d)
        row = ttk.Frame(self.frame_roots)
        row.pack(side='top', fill='x', pady=1)
        ttk.Label(row, text='     ＋', font=('Microsoft YaHei UI', 9)).pack(side='left')
        ttk.Label(row, text=d, font=('Microsoft YaHei UI', 9),
                  foreground='#555555').pack(side='left')
        ttk.Button(row, text='移除', width=6,
                   command=lambda r=row, p=d: self._remove_root(r, p)).pack(
                       side='left', padx=6)

    def _remove_root(self, row, path):
        if path in self.extra_roots:
            self.extra_roots.remove(path)
        row.destroy()

    def _all_roots(self):
        roots = [self.var_root.get().strip()]
        roots += [r for r in self.extra_roots if r]
        return [r for r in roots if r]

    def on_scan(self):
        roots = self._all_roots()
        if not roots:
            messagebox.showwarning('提示', '请先填写 115 目录')
            return
        bad = [r for r in roots if not os.path.isdir(r)]
        if bad:
            messagebox.showerror('错误', '目录不存在：\n\n' + '\n'.join(bad) +
                                 '\n\n请确认 CloudDrive2 已挂载 115 网盘'
                                 f'（当前识别到的挂载点：{CFG.mount_root() or "未识别"}）。')
            return
        self.items = []
        for root in roots:
            for folder, video, vdir in L.scan_folders(root):
                self.items.append(Item(folder, video, vdir))
        self.refresh_table()
        if self.items:
            self.var_status.set(
                f'扫描完成：{len(self.items)} 个影片条目'
                f'（{len(roots)} 个目录）')
        else:
            self.var_status.set(f'扫描完成：未找到影片（{len(roots)} 个目录）')
            messagebox.showinfo(
                '未找到影片',
                '目录中没有找到视频文件：\n\n' + '\n'.join(roots) +
                '\n\n请确认路径正确，且目录下有 .mp4 / .mkv 等视频文件。')

    def refresh_table(self):
        """重建表格，并**保留当前选中项**（否则刮削完成后预览区会失联）。"""
        keep = set(self.tree.selection())
        self.tree.delete(*self.tree.get_children())
        f = self.var_filter.get()
        self.filtered = []
        restored = []
        for it in self.items:
            if f == '待处理' and it.state != '待处理':
                continue
            if f == '未刮削' and it.info is not None:
                continue
            if f == '已刮削' and it.info is None:
                continue
            if f == '未存' and it.saved_meta:
                continue
            if f == '已存' and not it.saved_meta:
                continue
            self.filtered.append(it)
            iid = it.folder
            self.tree.insert('', 'end', iid=iid,
                             values=(it.display_name, it.number or '',
                                     it.title[:52], it.status_line()))
            if iid in keep:
                restored.append(iid)
        if restored:
            try:
                self.tree.selection_set(restored)
            except tk.TclError:
                pass

    def on_select(self, _e=None):
        it = self._current_item()
        if not it:
            return
        self.lbl_title.configure(text=it.title or '（未刮削）')
        self.lbl_sub.configure(text=self._meta_summary(it))
        self._set_text(self.txt_meta, self._meta_summary(it))
        self._set_text(self.txt_nfo, it.nfo or '（尚未生成 NFO）')
        self._set_text(self.txt_imgname, self._img_names(it))
        self._show_images(it)
        self._refresh_sub_list(it)

    def _meta_summary(self, it):
        if not it.info:
            return '（尚未刮削）'
        i = it.info
        lines = [
            f'番号　　: {i.get("number") or it.number or "-"}',
            f'发行年份: {str(i.get("release_date") or "")[:4]}',
            f'时长　　: {i.get("runtime") or "-"} 分钟',
            f'评分　　: {i.get("score")}',
            f'厂商　　: {i.get("maker") or "-"} / {i.get("label") or "-"}',
            f'导演　　: {i.get("director") or "-"}',
            f'类型　　: {"、".join(i.get("genres") or []) or "-"}',
            f'演员　　: {"、".join(i.get("actors") or []) or "-"}',
            f'Data源 : {i.get("provider")} / {i.get("id")}',
            '',
            '简介：',
            (i.get('summary') or '-'),
        ]
        return '\n'.join(lines)

    def _img_names(self, it):
        s = it.stem
        return ('将要写入的文件名（VidHub 官方规范）：\n'
                f'  {s}.nfo\n'
                f'  {s}-poster.jpg\n'
                f'  {s}-backdrop.jpg\n'
                f'  {s}-fanart.jpg\n'
                f'  {s}.zh-CN.srt\n'
                '\nNFO 内的 <poster>/<fanart> 引用也指向这些前缀名文件，'
                '不会断链。\n（存量目录里的通用名副本不受影响，保留不动。）')

    @staticmethod
    def _set_text(widget, text):
        widget.configure(state='normal')
        widget.delete('1.0', 'end')
        widget.insert('1.0', text)
        widget.configure(state='disabled')

    # ---------------------------------------------------------- 预览图
    def _show_images(self, it):
        if not HAS_PIL:
            self.lbl_poster.configure(image='', text='（未安装 Pillow）')
            self.lbl_fanart.configure(image='', text='（未安装 Pillow）')
            return
        for attr, lbl, size in (('poster_photo', self.lbl_poster,
                                 (PREVIEW_W, PREVIEW_H)),
                                ('fanart_photo', self.lbl_fanart,
                                 (PREVIEW_W, PREVIEW_H))):
            photo = getattr(it, attr)
            if photo is None:
                lbl.configure(image='', text='（无）')
            else:
                lbl.configure(image=photo, text='')

    def _make_photo(self, data, size):
        if not data or not HAS_PIL:
            return None
        import io
        try:
            img = Image.open(io.BytesIO(data)).convert('RGB')
            img.thumbnail(size, Image.LANCZOS)
            return ImageTk.PhotoImage(img)
        except Exception:
            return None

    # ---------------------------------------------------------- 字幕列表
    def _refresh_sub_list(self, it):
        self.lst_subs.delete(0, 'end')
        for score, c in it.sub_candidates:
            langs = '、'.join(c.get('langs') or []) or '未知'
            self.lst_subs.insert('end', f'[{c["channel"]}] {c["name"][:34]}  '
                                        f'({langs}, {c["ext"]}, 分{score})')
        if it.sub_selected is not None:
            try:
                idx = [c for _, c in it.sub_candidates].index(it.sub_selected)
                self.lst_subs.selection_set(idx)
            except ValueError:
                pass
        self._set_text(self.txt_sub, it.sub_text or '（未选择字幕）')

    def on_sub_select(self, _e):
        it = self._current_item()
        if not it:
            return
        sel = self.lst_subs.curselection()
        if not sel:
            return
        it.sub_selected = it.sub_candidates[sel[0]][1]
        it.sub_text = None
        it.sub_bytes = None
        self._set_text(self.txt_sub, '（正在下载字幕以供预览…）')
        idx = self.items.index(it)
        cand = it.sub_selected

        def work():
            try:
                raw, text = L.download_subtitle(cand)
                self.msgq.put(('sub_content', (idx, raw, text)))
            except Exception as e:
                self.msgq.put(('sub_content', (idx, None, f'下载失败: {e}')))

        threading.Thread(target=work, daemon=True).start()

    def _apply_sub_content(self, idx, raw, text):
        it = self.items[idx]
        it.sub_bytes = raw
        it.sub_text = text
        if raw is None:
            self._set_text(self.txt_sub, text)
            return
        head = text[:4000]
        self._set_text(self.txt_sub, head + ('\n\n…（仅显示前 4000 字符）'
                                            if len(text) > 4000 else ''))
        self._sync_preview(it)

    # ---------------------------------------------------------- 刮削
    def on_search(self):
        """① 搜索刮削：表格里有选中就只刮选中的，没选中就刮全部。"""
        if self.busy:
            messagebox.showinfo('正在刮削', '上一次任务还在进行中…\n'
                                            '可点「⛔ 取消」停止后再试。')
            return
        sel = self.tree.selection()
        if sel:
            targets = [it for it in self.filtered if it.folder in sel]
        else:
            targets = list(self.items)
        if not targets:
            messagebox.showinfo('提示', '没有可处理的条目，请先扫描目录')
            return
        self._start_scrape(targets)

    def on_search_current(self, all_items=False):
        """双击表格某一行：只刮这一条。"""
        if self.busy:
            messagebox.showinfo('正在刮削', '上一次任务还在进行中…')
            return
        it = self._current_item()
        if not it:
            messagebox.showinfo('提示', '请先在左侧选择一个影片')
            return
        self._start_scrape([it])

    def _start_metatube(self):
        """尝试启动本机 MetaTube 服务端（找不到启动脚本则返回 False）。"""
        here = os.path.dirname(os.path.abspath(__file__))
        cands = [os.path.join(here, 'tools', 'start_metatube.bat')]
        for bat in cands:
            if not os.path.isfile(bat):
                continue
            try:
                subprocess.Popen(['cmd', '/c', bat], cwd=os.path.dirname(bat))
                log(f'已启动 MetaTube: {bat}')
                return True
            except Exception as e:
                log(f'启动 MetaTube 失败 ({bat}): {type(e).__name__}: {e}')
        return False

    def _start_scrape(self, targets):
        """刮削前的准备：探活 + 起后台线程。"""
        if not L.metatube_alive():
            ok = messagebox.askyesno(
                'MetaTube 服务不可用',
                '刮削服务（MetaTube）当前连不上。\n\n'
                '常见原因：服务没启动 / 刚被重启 / 端口 8080 被占用。\n'
                '此时刮削会全部失败，并显示「服务异常」而不是「未刮到」。\n\n'
                '要现在尝试启动 MetaTube 吗？')
            if not ok:
                return
            self._start_metatube()
            for _ in range(20):
                if L.metatube_alive():
                    break
                time.sleep(1)
            if not L.metatube_alive():
                messagebox.showerror('启动失败',
                                     'MetaTube 仍无法连接。\n'
                                     f'运行日志：{LOG_PATH}')
                return

        self.cancel_flag = False
        total = len(targets)
        self._set_busy(True, f'正在刮削 {total} 个条目…')
        allow_fb = bool(self.var_fallback.get())
        log(f'开始刮削 {total} 条（全源兜底={allow_fb}）')

        def worker():
            done = 0
            for it in targets:
                if self.cancel_flag:
                    self.msgq.put(('status', f'已取消（完成 {done}/{total}）'))
                    break
                idx = self.items.index(it)
                it.state = '搜索中'
                self.msgq.put(('progress', (done, total, it.display_name[:24])))
                self.msgq.put(('refresh', None))   # 立刻让表格显示「搜索中」
                try:
                    num = None
                    info = None
                    err = None
                    for cand in L.number_candidates(it.vdir, it.video):
                        info, err = L.scrape_detail(cand, allow_fallback=allow_fb,
                                                    fallback_timeout=25)
                        if info:
                            num = info.get('number') or cand
                            break
                        if err and not err.startswith('全源搜索超时'):
                            break          # 服务端异常，换候选号也没用
                    if err and not info and err.startswith('全源搜索超时'):
                        # 兜底超时 = 只是没查到，不算服务故障
                        it.state = '未刮到'
                        it.note = '兜底超时已跳过'
                    elif err and not info:
                        it.state = '服务异常'
                        it.note = err
                        done += 1
                        self.msgq.put(('progress', (done, total, '')))
                        self.msgq.put(('refresh', None))
                        self.msgq.put(('error', f'{it.display_name}\n{err}\n\n'
                                               '请确认 MetaTube 服务已启动（见日志：'
                                               f'\n{LOG_PATH}）'))
                        break             # 服务有问题，本轮先停
                    elif not info:
                        it.state = '未刮到'
                        it.note = 'MetaTube 无此番号'
                    if not info:
                        done += 1
                        self.msgq.put(('progress', (done, total, '')))
                        self.msgq.put(('refresh', None))
                        continue
                    it.number = num
                    info = L.enrich(info)
                    it.info = info
                    it.nfo = L.build_nfo(info, it.stem)
                    poster, fanart = L.fetch_images(info.get('provider'),
                                                    info.get('id'))
                    it.poster = poster
                    it.fanart = fanart
                    it.poster_photo = self._make_photo(poster, (PREVIEW_W, PREVIEW_H))
                    it.fanart_photo = self._make_photo(fanart, (PREVIEW_W, PREVIEW_H))
                    it.state = '已刮削'
                    it.note = ''
                    done += 1
                    self.msgq.put(('progress', (done, total, '')))
                    self.msgq.put(('meta_done', (idx, info, it.nfo, poster, fanart)))
                except Exception as e:
                    it.state = '错误'
                    it.note = f'{type(e).__name__}: {e}'
                    done += 1
                    self.msgq.put(('progress', (done, total, '')))
                    self.msgq.put(('refresh', None))
                    self.msgq.put(('error', f'{it.display_name}\n{e}\n\n'
                                           + traceback.format_exc()[-600:]))
                    log(f'刮削异常: {traceback.format_exc()[-800:]}')
                    break
            self.msgq.put(('refresh', None))
            self.msgq.put(('done', None))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_meta(self, idx, info, nfo, poster, fanart):
        it = self.items[idx]
        it.info = info
        it.nfo = nfo
        it.poster = poster
        it.fanart = fanart
        it.poster_photo = self._make_photo(poster, (PREVIEW_W, PREVIEW_H))
        it.fanart_photo = self._make_photo(fanart, (PREVIEW_W, PREVIEW_H))
        it.state = '已刮削'
        self.refresh_table()
        self._sync_preview(it)

    def _sync_preview(self, it):
        """如果预览区当前显示的就是这个条目，就刷新预览内容。"""
        cur = self._current_item()
        if cur is not it:
            return
        self.lbl_title.configure(text=it.title or '（未刮削）')
        self.lbl_sub.configure(text=self._meta_summary(it))
        self._set_text(self.txt_meta, self._meta_summary(it))
        self._set_text(self.txt_nfo, it.nfo or '（尚未生成 NFO）')
        self._show_images(it)
        self._refresh_sub_list(it)

    # ---------------------------------------------------------- 保存
    def on_save_meta(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo('提示', '请先选择要保存的条目')
            return
        targets = [it for it in self.filtered if it.folder in sel]
        targets = [it for it in targets if it.info and it.nfo]
        if not targets:
            messagebox.showinfo('提示', '所选条目还没有刮削结果\n'
                                        '请先点「① 搜索刮削」')
            return

        self._set_busy(True, f'正在写入 {len(targets)} 个条目…')
        total = len(targets)

        def worker():
            done = 0
            allerr = []
            for it in targets:
                idx = self.items.index(it)
                try:
                    files, errs = L.write_to_folder(it.vdir, it.video,
                                                    it.nfo, it.poster, it.fanart)
                except Exception as e:
                    files, errs = [], [f'{type(e).__name__}: {e}']
                done += 1
                self.msgq.put(('progress', (done, total, it.display_name[:24])))
                self.msgq.put(('saved', (idx, files, errs)))
                if errs:
                    allerr.extend(errs)
            self.msgq.put(('refresh', None))
            self.msgq.put(('done', None))
            if allerr:
                self.msgq.put(('error', '部分文件写入失败：\n' + '\n'.join(allerr[:10])))

        threading.Thread(target=worker, daemon=True).start()

    def on_search_subs(self):
        if self.busy:
            messagebox.showinfo('正在处理', '上一次任务还在进行中…\n'
                                            '可点「⛔ 取消」停止后再试。')
            return
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo('提示', '请先选择要搜索字幕的条目')
            return
        targets = [it for it in self.filtered if it.folder in sel]
        self.cancel_flag = False
        self._set_busy(True, f'正在搜索 {len(targets)} 个条目的字幕…')
        total = len(targets)

        def worker():
            done = 0
            for it in targets:
                if self.cancel_flag:
                    self.msgq.put(('status', f'已取消（完成 {done}/{total}）'))
                    break
                idx = self.items.index(it)
                try:
                    cands = L.search_subtitles(it.vdir, it.video)
                except Exception as e:
                    cands = []
                    self.msgq.put(('error', f'{it.display_name} 字幕搜索失败：{e}'))
                it.sub_candidates = cands
                it.sub_selected = cands[0][1] if cands else None
                it.sub_bytes = None
                it.sub_text = None
                done += 1
                self.msgq.put(('progress', (done, total, it.display_name[:24])))
                self.msgq.put(('sub_done', (idx, cands)))
                # 自动下载首选候选用于预览
                if cands:
                    try:
                        raw, text = L.download_subtitle(cands[0][1])
                        self.msgq.put(('sub_content', (idx, raw, text)))
                    except Exception:
                        pass
            self.msgq.put(('refresh', None))
            self.msgq.put(('done', None))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_subs(self, idx, cands):
        it = self.items[idx]
        it.sub_candidates = cands
        it.sub_selected = cands[0][1] if cands else None
        self.refresh_table()
        self._sync_preview(it)

    def on_save_sub(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo('提示', '请先选择要保存字幕的条目')
            return
        targets = []
        for it in self.filtered:
            if it.folder not in sel:
                continue
            if it.sub_bytes is None:
                continue
            targets.append(it)
        if not targets:
            messagebox.showinfo('提示', '所选条目还没有可用的字幕\n'
                                        '请先点「③ 搜索字幕」并选中一条预览')
            return

        self._set_busy(True, f'正在写入 {len(targets)} 个字幕…')
        total = len(targets)

        def worker():
            done = 0
            allerr = []
            for it in targets:
                idx = self.items.index(it)
                ext = (it.sub_selected or {}).get('ext', '.srt')
                try:
                    files, errs = L.write_to_folder(it.vdir, it.video, '', None,
                                                    None, it.sub_bytes, ext)
                except Exception as e:
                    files, errs = [], [f'{type(e).__name__}: {e}']
                done += 1
                self.msgq.put(('progress', (done, total, it.display_name[:24])))
                self.msgq.put(('saved', (idx, files, errs)))
                if errs:
                    allerr.extend(errs)
            self.msgq.put(('refresh', None))
            self.msgq.put(('done', None))
            if allerr:
                self.msgq.put(('error', '部分字幕写入失败：\n' + '\n'.join(allerr[:10])))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_saved(self, idx, files, errs):
        it = self.items[idx]
        if any(f.endswith('.nfo') for f in files):
            it.saved_meta = True
        if any('.zh-CN' in f or f.endswith(('.srt', '.ass', '.ssa')) for f in files):
            it.saved_sub = True
        if files and not errs:
            it.state = '已保存'
        elif errs:
            it.note = '写入有误: ' + errs[0][:40]
        self.refresh_table()

    # ---------------------------------------------------------- 关闭
    def _on_close(self):
        if self.busy:
            if not messagebox.askokcancel('退出', '还有任务在运行，确定要退出吗？'):
                return
        self.destroy()


# ================================================================ 入口

def main():
    app = App()
    app.mainloop()


if __name__ == '__main__':
    main()
