# FlClash Traffic Recorder（FlClash 本机流量记录台）

[![Release](https://img.shields.io/github/v/release/wymdxiao/flclash-traffic-recorder?label=Release)](https://github.com/wymdxiao/flclash-traffic-recorder/releases/latest)
[![Build](https://img.shields.io/github/actions/workflow/status/wymdxiao/flclash-traffic-recorder/ci-release.yml?branch=main&label=Windows%20CI)](https://github.com/wymdxiao/flclash-traffic-recorder/actions)
[![Platform](https://img.shields.io/badge/Platform-Windows%20x64-0078D6)](#快速开始)
[![Python](https://img.shields.io/badge/Python-3.10%2B%20%E6%A0%87%E5%87%86%E5%BA%93-3776AB)](#快速开始)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

专为 Windows 端 **FlClash（Mihomo / Clash Meta 内核）** 打造的轻量级本地流量记录与去处分析工具。

FlClash 内置的「实时连接」页面只展示当前活跃连接，软件关闭或连接结束后历史记录就会消失，很难回答**「今天流量到底被哪个软件偷跑了」「都访问了哪些域名」「走了哪个节点、命中了哪条规则」**。本项目以极低资源占用在后台持续采集 Mihomo `/connections` 快照，按分钟桶和连接轨迹持久化写入本地 SQLite，并提供离线网页看板、右下角系统托盘与命令行查账工具。

---

## 核心特性

- **双击即用，无黑框常驻**：自带原生 Windows 托盘启动器 `FlClashTrafficRecorder.exe`（仅 ~400 KB），零第三方 Python 依赖，不弹黑色控制台窗口，支持右键一键开关**开机自启动**和**创建桌面快捷方式**。
- **自动识别 FlClash 配置**：只读解析 `%APPDATA%\com.follow\clash\shared_preferences.json`（热生效配置）与 `config.yaml`，自动读取 `external-controller` 与 `secret`，无需手动拷贝密钥，也不修改 FlClash 任何文件。
- **精准增量计量与去重**：按连接 ID 独立维护上传/下载高水位检查点，跨轮询与跨重启不重复记账；分钟桶聚合表 + 单连接轨迹表在同一笔 SQLite WAL 事务中原子提交。
- **多维度排行与交互下钻**：本地离线网页看板（无需外网 CDN）支持 `1h / 24h / 7d / 30d / 全部` 时间筛选、一键过滤 `DIRECT`（仅看代理流量）、关键词搜索、按小时/按天趋势图，以及**目标域名 / IP / 应用进程 / 出站节点 / 命中规则 / 最近连接**排行；点击进程或节点可层层下钻查看具体去处。
- **报表导出与 CLI 查询**：网页一键导出当前筛选结果（UTF-8 BOM CSV，带表格防公式注入保护），另附 `report.py` 命令行查账脚本与本地只读 JSON API。
- **隐私与本机安全**：所有采集、存储与看板均在本地完成，Web 服务与状态探测仅绑定 `127.0.0.1` 并显式绕过系统代理，凭据严禁写入日志、数据库或接口响应。

---

## 快速开始

### 环境要求
- Windows 10 / 11（64 位，内置 .NET Framework 4.8）
- 已安装 **Python 3.10+**（推荐 Python 3.13）
- 已安装 **FlClash**（已在 v0.9.1 实机验证）

### 三步上手
1. **下载解压**：前往 [GitHub Releases](https://github.com/wymdxiao/flclash-traffic-recorder/releases/latest) 下载 `FlClashTrafficRecorder-win64.zip`，完整解压到有写权限的文件夹（保持 EXE 与旁边的 `.py` / `.html` 文件在同一目录）。
2. **开启 FlClash 外部控制器**：打开 FlClash，进入 **工具 → 基本配置 → 入站 → 外部控制器（External Controller）**，将开关打开（内核会自动监听 `127.0.0.1:9090`，无需重启 FlClash）。
3. **双击启动**：双击目录中的 `FlClashTrafficRecorder.exe`（若 Windows SmartScreen 提示未知发布者，点击「更多信息 → 仍要运行」）。程序会常驻右下角托盘，并自动在浏览器打开本机看板 `http://127.0.0.1:19090`。

> 关掉浏览器标签页不会中断记录；随时双击托盘图标或再次双击 EXE 即可重新打开看板。

---

## 托盘菜单与常用设置

右键点击右下角托盘图标（如被折叠，点任务栏「显示隐藏的图标」即可看到）：

- **打开流量看板**：打开 `http://127.0.0.1:19090`（双击图标同等效果）。
- **实时连接状态**：每 5 秒异步刷新一次，展示已连接状态与当前活跃连接数。
- **开机自启动**：勾选即写入当前用户登录自启（带 `--silent` 静默驻留托盘、不弹浏览器），取消勾选即移除，无需管理员权限。
- **创建桌面快捷方式**：一键在桌面生成快捷方式（移动目录后请重新勾选自启并重建快捷方式）。
- **打开数据与日志目录**：快速打开 `data\` 目录查看 `traffic.db` 与故障日志 `launcher.log`（满 256 KiB 自动轮转）。
- **重启采集器 / 退出**：优雅停止后台 Python 采集进程，不留残留进程。

**修改看板端口**：先从托盘退出，在 EXE 同目录新建 UTF-8 文本文件 `launcher.port`，写入一行端口号（如 `19100`）后重新双击即可；删除该文件恢复默认 `19090`。

---

## 页面查看、命令行与本地 API

### 网页看板
- 支持按时间范围、**仅看代理流量**（排除最终出站为 `DIRECT`）及关键词（按字面子串匹配域名、IP、进程、路径、节点、规则）组合筛选。
- 点击任意**进程**或**出站节点**可下钻查看它的目标域名/IP，再点击目标可直达具体连接明细，点筛选标签上的 `×` 返回上级。
- 页面每 5 秒自动刷新（可手动暂停），「导出 CSV」会导出当前维度及筛选下的全部记录。

### 命令行工具（可选）
源码目录下也可直接通过 PowerShell 或 Python 运行采集与查账：

```powershell
# 命令行前台启动（Ctrl+C 结束）
.\start.ps1 -OpenBrowser
python recorder.py --no-web --interval 1 --db .\data\office.db
python recorder.py --port 19100 --api-url http://127.0.0.1:9090

# 命令行统计与导出 CSV
python report.py --range 24h --by host --proxy-only --limit 20 --export report.csv
python report.py --range 7d --by host --process msedge.exe
python report.py --range 30d --by dest_ip --outbound '东京' --q example
python report.py --range all --by connections --host docs.example
```

- `--by` 支持 `host`、`dest_ip`、`process`、`outbound`、`rule`、`connections`、`minute`。
- `--config`、`--api-url`、`--secret` 可分别覆盖自动探测的配置；不带参数传入 `--secret` 时会以隐藏方式提示输入。
- 本地只读 HTTP API 提供 `/api/status`、`/api/summary`、`/api/ranking`、`/api/trend`、`/api/connections`、`/api/dashboard` 和 `/api/export.csv`（通用查询参数：`range`、`proxy_only`、`q`、`process`、`outbound`、`host`）。

---

## 数据结构与计量口径

默认每 2 秒采样一次，数据保存在同目录 `data\traffic.db`（SQLite WAL 模式）：

| SQLite 表 | 唯一键与记录内容 |
| :--- | :--- |
| `traffic_minute` | `minute_ts` + 目标、端口、进程及路径、规则及载荷、最终出站、完整链路、网络类型、直连标记；同维度使用 `UPSERT` 累加上传、下载与 `hits`（首次发现的连接数）。 |
| `connection_events` | 以 `conn_id` 为主键，记录 `first_seen`、`last_seen`、最近观测去处及全程累计字节，同时作为跨重启恢复计量的高水位检查点。 |

- **时间与桶对齐**：采样时间使用 Unix 秒，分钟/小时/日桶按 UTC 对齐；按天趋势显示 UTC 日期，其余时间标签使用本地时间。
- **字段回退规则**：域名缺失时回退为目标 IP；进程名缺失时取 Windows 路径文件名，仍缺失记为 `unknown`；`chains[0]` 为最终出站，完整链路按「策略组 → 节点」展示。
- **快照口径边界**：两次采样之间产生并立即关闭的短连接、最后一次采样到关闭之间的尾量，以及绕过 Mihomo 内核的流量无法从 `/connections` 快照还原（参考 [Mihomo 连接 API](https://wiki.metacubex.one/api/#connections)）。

---

## 社区实现参考

| 项目 | 与本工具的关系 |
| :--- | :--- |
| [clash-traffic-monitor](https://github.com/zhf883680/clash-traffic-monitor) | Go 服务通过连接快照、分钟桶和 SQLite 实现多维度统计与下钻；本工具沿用分钟聚合思路，纯 Python 标准库零依赖实现。 |
| [mihomo-traffic-ledger](https://github.com/severin-ye/mihomo-traffic-ledger) | Windows 本地优先的进程与代理流量账本；本工具沿用进程归因方式，针对 FlClash 热配置与本地 HTTP 控制器做了专门适配。 |
| [clash-master](https://github.com/dongdongmao/clash-master) | 基于 WebSocket、Node.js 和 Next.js 的多后端可视化面板；本工具聚焦单台 Windows 桌面场景，采用内嵌脚本与 SVG 实现离线轻量看板。 |

---

## 离线构建与开发测试

本项目不依赖任何第三方构建工具，使用 Python 标准库生成多尺寸 `app.ico`，再调用 Windows 自带的 64 位 `.NET Framework` C# 编译器（`csc.exe`）打包原生托盘启动器：

```powershell
# 退出正在运行的托盘程序后执行
.\build.ps1
python -B -m unittest discover -s tests -v
.\FlClashTrafficRecorder.exe --self-check
```

- 构建会在项目根目录与 `dist\FlClashTrafficRecorder\` 生成可执行文件，并在 `dist\FlClashTrafficRecorder-win64.zip` 输出便携发布包。
- 若旧发布目录中已有数据库或自定义文件，`build.ps1` 会自动将其备份到 `dist\FlClashTrafficRecorder-backup-*`。
- `--self-check` 退出码：`0` 通过、`2` 参数或端口无效、`3` 缺少运行文件、`4` 未找到 Python。

## License

[MIT](LICENSE)
