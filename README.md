# VidHub & 115 刮削助手

面向 **VidHub + 115 网盘**（通过 CloudDrive2 本地挂载）的可视化刮削与自动整理工具：检索元数据、海报、背景图与字幕，核对后写回 115 网盘目录，供 VidHub 直挂读取。

核心特点是**防 115 风控**：尽量把元数据查询、图片下载放到外网/本机 MetaTube 完成，仅保留必要的 115 写入动作，并支持节流间隔、单轮写入目录数/上传量上限、先预览后确认。

## 前置条件

1. **本地挂载 115 网盘**：运行 CloudDrive2 并挂载 115 账号（盘符自动识别，路径用相对挂载根配置，换机无需改设置）。
2. **自行准备 MetaTube 服务端**：本仓库**不含** MetaTube 可执行文件（体积大且涉及上游许可）。从 [官方 Release](https://github.com/metatube-community/metatube-server-releases/releases) 下载 Windows amd64 版，解压到 `tools\`，使目录中出现 `tools\metatube-server-windows-amd64.exe`。详见 [docs/MetaTube-Windows版使用说明.md](docs/MetaTube-Windows版使用说明.md)。
3. **Python 3.10+**（安装时勾选 `tcl/tk and IDLE` 与 `Add Python to PATH`）。封面预览需要 `Pillow`，`setup.py` 会自动检测并安装。

## 快速开始

```bat
REM 1. 首次运行：检测依赖、生成默认 config.json、注册 VidHubServer 计划任务
一键安装.bat

REM 2. 启动图形界面
启动VidHub刮削助手.bat

REM 3. 新增影片自动刮削（交互问答，默认先预览）
自动刮削新增影片.bat
```

`setup.py` 会自动检测 `tools\` 下的 MetaTube 可执行文件；检测到后注册名为 `VidHubServer` 的计划任务（登录时延迟 1 分钟、开机时延迟 2 分钟，带崩溃自动重启）。

## 目录结构

```
.
├── 一键安装.bat / setup.py        # 安装与计划任务注册
├── 启动VidHub刮削助手.bat         # GUI 启动器
├── 自动刮削新增影片.bat           # 新增影片批处理入口
├── vidhub_gui.py                 # Tkinter 图形界面
├── vidhub_newscan.py             # 新增影片检测与自动刮削
├── vidhub_autoscrape.py          # 自动刮削逻辑
├── vidhub_pipeline.py            # 刮削流程
├── vidhub_lib.py                 # 115 挂载目录读写封装
├── vidhub_subtitle.py            # 字幕搜索与写回
├── config.py                     # 配置读取与挂载盘符自动检测
├── tools/                        # start_metatube.bat / start_metatube.pyw（不含 exe）
└── docs/                         # 三份详细使用说明
```

## 文档

- [VidHub刮削助手-使用说明.md](docs/VidHub刮削助手-使用说明.md)：GUI 操作流程、目录配置、元数据/字幕写回规范
- [MetaTube-Windows版使用说明.md](docs/MetaTube-Windows版使用说明.md)：MetaTube 下载放置、计划任务启停、代理与排错
- [自动刮削使用说明.md](docs/自动刮削使用说明.md)：防风控策略、参数说明、命令行用法

## 隐私与配置

`.gitignore` 默认忽略 `config.json`、`*.log`、`tools/*.exe`、`tools/config/metatube.db` 等运行时文件，避免把本机 IP、挂载盘符或个人刮削缓存误提交。首次运行 `一键安装.bat` 会自动生成默认 `config.json`；如需提交默认配置模板，请手动执行 `git add -f config.json` 并先检查内容。

## 免责声明

本工具仅用于整理你本人持有或已获授权的媒体文件，遵守 115 网盘服务条款、目标站点规则及当地法律法规。作者不对滥用或第三方服务变更承担责任。

## 许可证

MIT，详见 [LICENSE](LICENSE)。MetaTube 服务端为独立上游项目，按其自身许可证分发。
