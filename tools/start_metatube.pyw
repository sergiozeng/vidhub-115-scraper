# -*- coding: utf-8 -*-
"""
start_metatube.pyw —— MetaTube 服务端启动器（无窗口、带代理、脱离控制台）

由计划任务调用 pythonw.exe 执行，特点：
  1. 自动探测本机 Clash 混合端口（7897 / 7890），把 HTTP_PROXY/HTTPS_PROXY
     传给 MetaTube；实测 Go 版 MetaTube 认环境变量代理，全源搜索从 42~90s
     降到 1~2s，且 JavBus / JAV321 均可用。
  2. 用 DETACHED_PROCESS 启动 exe，完全脱离计划任务进程树，
     避免控制台/任务结束时收到 CTRL_C_EXIT (0xC000013A) 被杀掉。
  3. 启动前检查 8080 是否已在线，避免重复拉起多个实例。
"""
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
EXE = os.path.join(HERE, 'metatube-server-windows-amd64.exe')
PORT = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 8080
LOG = os.path.join(HERE, 'metatube.log')


def log(msg):
    try:
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(time.strftime('%Y-%m-%d %H:%M:%S ') + msg + '\n')
    except Exception:
        pass


def port_alive(port, host='127.0.0.1', timeout=0.3):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, port)) == 0
    finally:
        s.close()


def find_proxy():
    for port in (7897, 7890, 10809):
        if port_alive(port):
            return f'http://127.0.0.1:{port}'
    return None


def main():
    if port_alive(PORT):
        log(f'端口 {PORT} 已在监听，跳过重复启动')
        return 0

    env = os.environ.copy()
    px = find_proxy()
    if px:
        for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY'):
            env[k] = px
        env['NO_PROXY'] = '127.0.0.1,localhost,::1'
        log(f'使用代理 {px}')
    else:
        for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY'):
            env.pop(k, None)
        log('未检测到代理，直连启动')

    # 数据库候选位置：优先环境变量 METATUBE_DB，其次便携包内的 tools/config
    db_candidates = [
        os.environ.get('METATUBE_DB', ''),
        os.path.join(HERE, 'config', 'metatube.db'),
        os.path.join(HERE, '..', 'config', 'metatube.db'),
    ]
    db = next((p for p in db_candidates if p and os.path.isfile(p)), db_candidates[1])
    dsn = 'file:' + os.path.abspath(db).replace('\\', '/')
    cmd = [EXE, '-bind', '127.0.0.1', '-port', str(PORT),
           '-dsn', dsn, '-db-auto-migrate']

    flags = 0
    if os.name == 'nt':
        flags = (subprocess.DETACHED_PROCESS
                 | subprocess.CREATE_NEW_PROCESS_GROUP
                 | subprocess.CREATE_NO_WINDOW)
    p = subprocess.Popen(cmd, env=env, creationflags=flags,
                         stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         close_fds=True)
    log(f'已启动 MetaTube PID={p.pid}  dsn={dsn}')
    for _ in range(20):
        if port_alive(PORT):
            log(f'端口 {PORT} 就绪')
            return 0
        time.sleep(0.5)
    log(f'警告：等待 10s 后 {PORT} 仍未监听')
    return 1


if __name__ == '__main__':
    sys.exit(main())
