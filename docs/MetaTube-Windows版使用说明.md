# MetaTube 服务端（Windows 版）使用说明

> 用途：为 115 网盘上的影片提供 NFO 与海报/背景图数据，供 VidHub 等播放器读取。

---

## 一、它是什么

MetaTube 是一个刮削服务端，通过抓取 AV 厂牌官网（DMM/FANZA 等）获取影片的
标题、简介、类型、演员、评分与图片，并封装成 REST API。

**关键点**：它不播放视频、不管理文件，只提供元数据 API。Emby 的 `MetaTube.dll`
插件就是它的客户端之一。

---

## 二、安装位置

本仓库出于体积与许可考虑**不包含 MetaTube 可执行文件**，请从官方发布页下载
Windows amd64 版并解压到 `tools\` 目录：

```
tools\
├── metatube-server-windows-amd64.exe   主程序（需自行下载）
├── start_metatube.bat                  前台启动脚本（含代理探测）
├── start_metatube.pyw                  后台启动脚本（供计划任务调用）
└── config\
    └── metatube.db                     元数据缓存库（首次运行自动创建）
```

官方发布页：<https://github.com/metatube-community/metatube-server-releases/releases>

也可以把已有的 `metatube.db` 放到 `tools\config\` 复用缓存，命中缓存时无需重新联网抓取。

---

## 三、如何启动 / 停止

### 方式 A：计划任务（推荐，由 `setup.py` / `一键安装.bat` 自动注册）

任务名：**`VidHubServer`**

```powershell
# 启动
Start-ScheduledTask -TaskName 'VidHubServer'

# 停止
Stop-ScheduledTask -TaskName 'VidHubServer'

# 查看状态
Get-ScheduledTask -TaskName 'VidHubServer' | Select-Object TaskName, State
```

`setup.py` 注册的计划任务以 `pythonw.exe tools\start_metatube.pyw` 启动，
登录时延迟 1 分钟、开机时延迟 2 分钟，并带崩溃自动重启。

### 方式 B：手动运行

```cmd
cd /d "%~dp0tools"
start_metatube.bat 8080
```

或直接指定参数：

```powershell
& ".\tools\metatube-server-windows-amd64.exe" `
  -bind 127.0.0.1 -port 8080 `
  -dsn "file:./tools/config/metatube.db" `
  -db-auto-migrate
```

---

## 四、命令行参数

```
-bind string          监听地址（默认所有网卡）
-port string          端口（默认 8080）
-dsn string           数据库 DSN
-db-auto-migrate      自动迁移数据库结构
-token string         访问令牌（不需要时留空）
-request-timeout      单请求超时（默认 1m）
-version              显示版本
```

---

## 五、代理配置（最需要注意的一点）

### 问题

MetaTube 会**并发**查询多个 AV 数据源。其中：

| 源 | 直连 | 走 Clash 代理 |
|---|---|---|
| JavBus | ❌ 30s 超时 | ✅ 1.5s |
| JavLibrary | ❌ 30s 超时 | ⚠️ 403（被拒但快速返回） |
| DMM/FANZA | ✅ 3.5s | ✅ 1.1s |
| MGStage | 403 | ✅ 200 |
| AVBASE | 403 | 403 |

一个源卡 30 秒，整个 `/v1/movies/search` 就被拖成 42 秒以上。

### 环境变量代理

启动 MetaTube 时注入 `HTTP_PROXY=http://127.0.0.1:7897` 可显著加速全源搜索：
实测全源搜索从 42~90 秒降到 1~2 秒。

`tools\start_metatube.pyw` 与 `tools\start_metatube.bat` 都已内置代理探测：
自动探测本机 Clash 混合端口（7897 / 7890 / 10809），活着才注入代理，没开就直连；
同时用 `DETACHED_PROCESS` 启动 exe，避免计划任务结束时连带终止服务。

字幕源（迅雷 Thunder / 射手 Shooter）同样在 `config.py` 里统一走代理：
`proxy: 'auto'` 自动探测，`CFG.urlopen()` 对外网走代理、对 CloudDrive2 内网地址直连。

### 两段式策略

即便代理可用，FANZA 优先仍能让常见厂牌更快返回：

1. 先 `provider=FANZA`（~1 秒，覆盖日式厂牌：JUR/START/ABP/SNOS/MIDE...）
2. FANZA 未命中才走全量兜底，并辅以缓存库精确 id 反查

---

## 六、API 用法

### 搜索（按番号）

```
GET http://127.0.0.1:8080/v1/movies/search?q=JUR-870&provider=FANZA&fallback=true
```

服务端会自动剥离后缀，所以 `JUR-870-LTX`、`JUR-870-UC`、`START-636` 都能正确归一化。

返回：

```json
{"data":[{"id":"jur870","number":"JUR-870","title":"...","summary":"...",
          "provider":"FANZA","director":"...","actors":["..."],
          "maker":"...","label":"...","genres":["..."],
          "score":0,"runtime":140,"release_date":"2026-12-08T00:00:00Z",
          "thumb_url":"https://pics.dmm.co.jp/..."}]}
```

### 详情（按 provider + id）

```
GET http://127.0.0.1:8080/v1/movies/FANZA/jur870
```

### 图片

```
GET http://127.0.0.1:8080/v1/images/primary/FANZA/jur870?quality=100    → 竖版海报
GET http://127.0.0.1:8080/v1/images/backdrop/FANZA/jur870?quality=100   → 横版背景
GET http://127.0.0.1:8080/v1/images/thumb/FANZA/jur870?quality=100      → 缩略图
```

可用参数：`ratio`（裁剪比例）、`pos`（位置）、`auto`、`quality`（质量）。

### 其他

```
GET /v1/providers          已启用的 provider 列表
GET /v1/db/version         数据库版本
GET /v1/actors/search      演员搜索
```

---

## 七、与整套流程的关系

```
115 网盘新片
    │
    ├─ vidhub_pipeline.py
    │    ├─ vidhub_autoscrape.py  → 调本服务端拿 NFO + 海报 → 写入 115
    │    └─ vidhub_subtitle.py    → 调美亚字幕 API 拿字幕   → 写入 115
    │
    └─→ 115 上的目录变成：
            [视频名].mp4
            [视频名].nfo          ← 元数据
            [视频名]-poster.jpg  ← VidHub 规范
            [视频名]-backdrop.jpg
            [视频名]-fanart.jpg
            [视频名].zh-CN.srt   ← 中文字幕
```

然后 VidHub 直挂 115 即可显示海报墙。

---

## 八、故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `连接被拒绝` | 服务没运行 | `Start-ScheduledTask -TaskName 'VidHubServer'` |
| `操作超时`（search） | 全量搜索卡在 JavBus | 配置代理；或只用 `provider=FANZA` |
| 端口 8080 被占 | 已有其他 MetaTube 实例 | 停掉旧实例，或换 `-port` |
| 刮削结果为空 | 番号不在数据源 | 走兜底全量搜索，或用 MetaTube 网页端手动查 |
| 开机后没起来 | 计划任务延迟且需交互登录 | 手动 `Start-ScheduledTask` 触发 |

### 快速自检

```powershell
Get-NetTCPConnection -LocalPort 8080 -State Listen | Select-Object LocalAddress, LocalPort
Measure-Command { Invoke-RestMethod "http://127.0.0.1:8080/v1/movies/search?q=JUR-870&provider=FANZA&fallback=true" -TimeoutSec 20 }
```
