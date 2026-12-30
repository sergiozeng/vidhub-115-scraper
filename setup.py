#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
setup.py —— 便携版一键安装/配置

做四件事：
  1. 检测可用的 Python（必须带 tkinter）
  2. 缺 Pillow 就装上
  3. 自动识别本机 CloudDrive2 的 115 挂载点（盘符随机器变，无需手填）
  4. 生成 config.json，并可注册 MetaTube 服务端为开机自启

用法：
    python setup.py              # 交互式
    python setup.py --auto       # 全自动（尽量猜，猜不到用默认值）
    python setup.py --port 8080  # 指定 MetaTube 端口
"""
import argparse
import json
import os
import socket
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config as CFG  # noqa: E402


def log(m):
    print(m, flush=True)


def has_tkinter():
    try:
        import tkinter  # noqa: F401
        return True
    except ImportError:
        return False


def has_pillow():
    try:
        from PIL import Image  # noqa: F401
        return True
    except ImportError:
        return False


def install_pillow():
    log('  正在安装 Pillow …')
    try:
        subprocess.check_call([sys.executable, '-m', 'pip', 'install', 'Pillow',
                               '--quiet'])
        return True
    except Exception as e:
        log(f'  安装失败: {e}')
        return False


def detect_drives():
    """找出所有可用盘符（Windows）。"""
    return CFG.list_drives()


def detect_subdirs(drive):
    """探测 115 挂载点下的影视集合目录（返回相对挂载根的路径列表）。"""
    return CFG.detect_collections()


def detect_115_drive():
    """自动识别 115 挂载盘符，返回 (盘符, 挂载根子目录, 挂载根绝对路径)。

    识别逻辑集中在 config.py，这里只是转发。
    """
    return CFG.refresh_mount(persist=False)


def detect_cd2_port():
    """探测本机 CloudDrive2 的 WebDAV/HTTP 端口（默认 19798）。"""
    import urllib.request
    for port in (19798, 19799, 8080, 8090):
        for host in ('127.0.0.1',):
            try:
                req = urllib.request.Request(
                    f'http://{host}:{port}/', method='HEAD')
                urllib.request.urlopen(req, timeout=3)
                return port
            except Exception:
                continue
    return None


def local_ip():
    return CFG.local_ip()


def main():
    ap = argparse.ArgumentParser(description='VidHub 刮削助手 便携版安装')
    ap.add_argument('--auto', action='store_true', help='全自动，尽量自动探测')
    ap.add_argument('--port', type=int, default=8080, help='MetaTube 服务端端口')
    ap.add_argument('--no-service', action='store_true', help='不注册开机自启')
    ap.add_argument('--no-metatube', action='store_true', help='不打包/不启动 MetaTube')
    args = ap.parse_args()

    log('=' * 62)
    log('  VidHub 刮削助手 —— 便携版安装')
    log('=' * 62)

    # ---- 1. Python 检查
    log('\n[1/5] 检查运行环境')
    log(f'  Python: {sys.version.split()[0]}  ({sys.executable})')
    if not has_tkinter():
        log('  ✗ 当前 Python 不带 tkinter，无法运行图形界面！')
        log('')
        log('    请安装带 tkinter 的 Python：')
        log('      • 官网 https://www.python.org/downloads/ 安装时勾选 "tcl/tk"')
        log('      • 或安装后用该 Python 重新运行本脚本')
        log('')
        log('    （Windows 官方安装包默认自带 tkinter，')
        log('      只有部分精简/免安装版才会缺）')
        return 2
    log('  ✓ tkinter 可用')

    if not has_pillow():
        log('  Pillow 缺失（封面预览需要），正在安装…')
        if install_pillow():
            log('  ✓ Pillow 已安装')
        else:
            log('  ✗ Pillow 安装失败 —— 封面预览将不可用，其余功能正常')

    # ---- 2. 115 挂载点（自动识别，无需手填盘符）
    log('\n[2/5] 自动识别 115 挂载点')
    drive, mount_sub, mount_root = CFG.refresh_mount(persist=False)
    if drive and mount_root and os.path.isdir(mount_root):
        log(f'  ✓ 识别到 115 挂载点: {mount_root}')
        if mount_sub:
            log(f'    盘符 {drive}，账号根位于 \\{mount_sub}')
        else:
            log(f'    盘符 {drive} 本身就是 115 账号根')
        log('    （换电脑时盘符不同也没关系，会自动重新识别）')
    else:
        log('  ! 暂时没检测到 115 挂载点')
        log('    请确认 CloudDrive2 已启动并挂载了 115 网盘；')
        log('    挂载好之后重新运行本脚本，或直接启动助手（会自动再检测一次）。')
        log('    本程序不需要手工填写盘符。')

    # ---- 3. CloudDrive2 端口
    log('\n[3/5] 检测 CloudDrive2 服务端口')
    cd2_port = detect_cd2_port()
    if cd2_port:
        log(f'  ✓ CloudDrive2 端口: {cd2_port}')
    else:
        cd2_port = int(CFG.get('cd2_port') or 19798)
        log(f'  ! 未检测到，使用默认: {cd2_port}')
        log('    （射手字幕通道需要它；若不涉及可在设置里清空 cd2_host）')

    ip = local_ip()
    log(f'  本机局域网 IP: {ip}')

    # ---- 4. 写配置
    log('\n[4/5] 生成配置文件')
    detected = CFG.detect_collections()
    existing_roots = [r for r in (CFG.get('default_roots') or []) if r]
    if existing_roots:
        log('  沿用已有配置的扫描目录:')
        for rel in existing_roots:
            log(f'      {rel}   (→ {CFG.resolve(rel)})')
        subdirs = existing_roots
    elif detected:
        log('  自动探测到的影视目录（相对 115 挂载根）:')
        for rel in detected:
            log(f'      {rel}   (→ {CFG.resolve(rel)})')
        subdirs = detected
    else:
        log('  ! 未自动探测到影视分类，使用内置默认值')
        subdirs = list(CFG.DEFAULTS['default_roots'])

    cfg = {
        'metatube': f'http://127.0.0.1:{args.port}',
        'cd2_host': ip,
        'cd2_port': cd2_port,
        'drive_letter': drive,
        'mount_subdir': mount_sub,
        'auto_detect_drive': True,
        'default_roots': subdirs,
    }
    CFG.save(cfg)
    log(f'  ✓ 已写入 {CFG.CONFIG_PATH}')
    for k, v in cfg.items():
        log(f'      {k}: {v}')

    # ---- 5. MetaTube 服务端
    log('\n[5/5] MetaTube 刮削服务端')
    exe = os.path.join(HERE, 'tools', 'metatube-server-windows-amd64.exe')
    db_dir = os.path.join(HERE, 'tools', 'config')
    if args.no_metatube or not os.path.isfile(exe):
        log('  - 跳过（未包含服务端或用户指定跳过）')
        log('    请自行部署 MetaTube 服务端，或用「设置」改 metatube 地址')
        return 0

    os.makedirs(db_dir, exist_ok=True)
    db = os.path.join(db_dir, 'metatube.db')
    if not os.path.isfile(db):
        log('  ! 未找到缓存库 metatube.db（首次运行会自动建）')
    else:
        log(f'  ✓ 缓存库: {db}')

    if os.name == 'nt' and not args.no_service:
        log('  正在注册开机自启（计划任务 VidHubServer）…')
        ps = f'''
$exe = "{exe}"
$bat = "{os.path.join(HERE, 'tools', 'start_metatube.bat')}"
$tn  = "VidHubServer"
$me  = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$old = Get-ScheduledTask -TaskName $tn -ErrorAction SilentlyContinue
if ($old) {{ Unregister-ScheduledTask -TaskName $tn -Confirm:$false }}
$pyw = "{sys.executable.replace('python.exe', 'pythonw.exe')}"
$launcher = "{os.path.join(HERE, 'tools', 'start_metatube.pyw')}"
$action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$launcher`" {args.port}"
$t1 = New-ScheduledTaskTrigger -AtLogOn
$t1.Delay = "PT1M"
$t2 = New-ScheduledTaskTrigger -AtStartup
$t2.Delay = "PT2M"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Highest
Register-ScheduledTask -TaskName $tn -Action $action -Trigger @($t1,$t2) -Settings $settings -Principal $principal -Description "MetaTube 刮削服务端" -Force | Out-Null
Start-ScheduledTask -TaskName $tn
Write-Output "OK"
'''
        ps_path = os.path.join(HERE, 'tools', '_register.ps1')
        with open(ps_path, 'w', encoding='utf-8-sig') as f:
            f.write(ps)
        try:
            r = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy',
                                'Bypass', '-File', ps_path],
                               capture_output=True, text=True, timeout=120)
            if 'OK' in (r.stdout or ''):
                log('  ✓ 计划任务 VidHubServer 已注册并启动')
            else:
                log(f'  ! 注册未完全成功: {(r.stdout or r.stderr or "").strip()[:120]}')
                log('    可手动运行 tools\\start_metatube.bat')
        except Exception as e:
            log(f'  ! 注册失败: {e}')
            log('    可手动运行 tools\\start_metatube.bat')
        finally:
            try:
                os.remove(ps_path)
            except OSError:
                pass

    log('\n' + '=' * 62)
    log('  安装完成！')
    log('')
    log('  下一步：')
    log('    1. 双击「启动VidHub刮削助手.bat」')
    log('    2. 若地址不对，点界面右上角「设置…」修改')
    log('       （MetaTube 地址 / CloudDrive2 主机）')
    log('       115 盘符不用填 —— 程序会自动识别')
    log('    3. 扫描目录 -> 搜索刮削 -> 预览确认 -> 保存到 115')
    log('')
    log('  前提：目标电脑上 CloudDrive2 已挂载 115 网盘')
    log('  （盘符是 Y: 还是 Z: 都无所谓，会自动识别）')
    log('=' * 62)
    return 0


if __name__ == '__main__':
    sys.exit(main())
