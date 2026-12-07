# FlClash 本机流量记录台

**最简单的用法是双击 `FlClashTrafficRecorder.exe`。** 程序会在右下角托盘常驻，启动时没有黑色控制台窗口。看板就绪后，默认浏览器会自动打开。日常使用无需打开 PowerShell。

## 第一次使用

1. 在装有 **Python 3.13** 和 **.NET Framework 4.8** 的 64 位 Windows 上，从 GitHub Releases 下载 `FlClashTrafficRecorder-win64.zip`（或克隆仓库后运行 `.\build.ps1` 构建），完整解压到自己有写权限的文件夹。保留 EXE 旁边的脚本和页面。在源码目录也可以直接使用同名 EXE。
2. 双击 EXE，打开本机看板 `http://127.0.0.1:19090`。如果显示「等待外部控制器」，在 FlClash v0.9.1 的 **工具 → 基本配置 → 外部控制器（External Controller）** 中启用控制器，记录器会自动重连。
3. 关闭网页仍会继续采集。双击托盘图标或再次双击同一目录的 EXE，可以重新打开看板。图标可能位于任务栏的「显示隐藏的图标」中。

右键托盘图标可查看连接状态和活跃连接数，每 5 秒刷新一次。「开机自启动」勾选后在当前用户登录时静默启动，取消勾选即关闭。「创建桌面快捷方式」可将入口放到桌面。移动便携目录后，请在新位置重新设置自启和快捷方式。

默认每 2 秒采样，数据保存在 EXE 旁的 `data\traffic.db`。「打开数据与日志目录」可以查看数据库及异常时生成的 `launcher.log`。日志达到 256 KiB 后轮转，保留上一份 `launcher.log.1`。「重启采集器」会先结束本次采集，再启动新的采集进程。「退出」会停止采集并移除托盘图标。

要更换看板端口，先从托盘退出，再在 EXE 旁新建 UTF-8 文本文件 `launcher.port`，只写一行十进制端口号（例如 `19100`），然后重新双击。删除该文件可恢复 `19090`。看板只监听 `127.0.0.1`，状态探测直连本机。

记录器以只读方式优先解析 `%APPDATA%\com.follow\clash\shared_preferences.json` 中 FlClash 实时写入的 `patchClashConfig`（`external-controller` 和 `secret`），缺少的配置项从同目录的 `config.yaml` 读取。认证仅用于直连控制器的 Bearer 请求头。

控制器地址为空时，记录器保持运行并显示开启路径。连接失败时自动重试，每连续失败 3 次会在下一轮重读配置。`auth_error` 表示控制器拒绝了凭据，`error` 可从页面或终端查看配置、响应格式或数据库错误提示。

## 查看与导出

选择时间范围，或打开「仅看代理流量」排除最终出站为 `DIRECT` 的记录。关键词按字面子串匹配域名、IP、进程、路径、节点和规则。点击进程或节点可查看其目标，再点击目标可查看具体连接，点击筛选标签的 × 返回。页面每 5 秒自动刷新，可随时关闭。

排行显示前 50 项，最近去处显示最近 50 条。页面的「导出 CSV」导出当前维度及筛选下的全部结果。命令行的 `--limit` 同时限制显示和导出的行数。CSV 使用带 BOM 的 UTF-8 和原始字节数。

## 命令行与报表

在项目目录可运行下列命令，按 `Ctrl+C` 结束命令行采集。源码附带的 `start.ps1` 也接受 `-Port`、`-Interval`、`-Database`、`-Config` 和 `-NoWeb`。相对路径以命令的工作目录为准。

```powershell
.\start.ps1 -OpenBrowser
python recorder.py
python recorder.py --no-web --interval 1 --db .\data\office.db
python recorder.py --port 19100 --api-url http://127.0.0.1:9090
```

可用 `--config` 指定配置文件，`--api-url` 和 `--secret` 分别覆盖对应值。需要手工输入凭据时使用 `python recorder.py --secret`，按提示隐藏输入。显式形式 `--secret VALUE` 会让输入值出现在操作系统命令行中。

```powershell
python report.py --range 24h --by host --proxy-only --limit 20 --export report.csv
python report.py --range 7d --by host --process msedge.exe
python report.py --range 30d --by dest_ip --outbound '东京' --q example
python report.py --range all --by connections --host docs.example
```

`--by` 支持 `host`、`dest_ip`、`process`、`outbound`、`rule`、`connections` 和 `minute`。本地只读 API 提供 `/api/status`、`/api/summary`、`/api/ranking`、`/api/trend`、`/api/connections`、`/api/dashboard` 和 `/api/export.csv`。例如 `/api/trend?range=7d&unit=day&proxy_only=1`。通用筛选有 `range`（`1h/24h/7d/30d/all`）、`proxy_only`、`q`、`process`、`outbound` 和 `host`。CSV 默认导出分钟明细，可用 `by` 切换。

## 数据与计量口径

| SQLite 表 | 唯一键与记录内容 |
| --- | --- |
| `traffic_minute` | `minute_ts` 加目标、端口、进程及路径、规则及载荷、最终出站、完整链路、网络类型与直连标记。相同维度用 UPSERT 累加上传、下载和 `hits`（首次发现的连接数）。 |
| `connection_events` | 每个 `conn_id` 一行，保存 `first_seen`、`last_seen`、最近观测的去处及全程累计字节。其累计值也用作恢复采集的检查点。 |

- 采样时间使用 Unix 秒，分钟、小时、日桶按 UTC 对齐。时间筛选包含当前分钟，趋势按天时显示 UTC 日期，其余时间标签使用本地时间。独立目标统计时段内有字节或新连接的去重目标，忽略 `unknown`。连接数统计观测起止区间与筛选时段相交的 ID。最近去处显示该连接的全程累计量。
- 每个 ID 首次出现时计入当时的累计量，包括它在记录器启动前已产生的流量。后续按方向独立取历史最大值，只有超出已入账部分才计入本轮。若同一 ID 的计数真正归零，需等它超过旧值后才继续计量。分钟增量和连接检查点在同一笔 WAL 事务提交。
- 域名缺失时使用目标 IP，进程名缺失时取 Windows 路径的文件名，再缺失记为 `unknown`。`chains[0]` 给出最终出站，完整链路按策略组到节点的顺序展示。`REJECT` 与未知节点也会保留在「仅看代理流量」视图中。
- 每个增量归入发现它的分钟。两次采样之间出现又关闭的连接、最后一次观测至关闭间的尾量，以及绕过 Mihomo 的流量都无法从快照还原。[Mihomo 连接 API](https://wiki.metacubex.one/api/#connections)

## 社区实现参考

| 项目 | 与本工具的关系 |
| --- | --- |
| clash-traffic-monitor | Go 服务通过连接快照、分钟桶和 SQLite 实现维度统计与下钻。本工具采用相同的分钟聚合思路，每轮提交已观测增量。[项目说明](https://github.com/zhf883680/clash-traffic-monitor) |
| mihomo-traffic-ledger | Windows 版本通过命名管道采集进程、目标和代理链。本工具沿用进程归因方式，适配 FlClash 的本机 HTTP 控制器。[项目说明](https://github.com/severin-ye/mihomo-traffic-ledger) |
| clash-master | 使用 WebSocket、Node.js 和 Next.js 展示多后端流量。本工具面向单台 Windows，使用内嵌脚本和 SVG 提供离线筛选与趋势图。[项目说明](https://github.com/dongdongmao/clash-master) |

## 离线构建与开发测试

退出待替换的托盘程序后，在源码目录用 PowerShell 运行下列命令。构建使用 Python 标准库绘制多尺寸 ICO，再用 Windows 自带的 64 位 .NET Framework C# 编译器生成图形应用。

```powershell
.\build.ps1
python -B -m unittest discover -s tests -v
```

项目根目录和 `dist\FlClashTrafficRecorder\` 各有一份 EXE；分发时使用 `dist\FlClashTrafficRecorder-win64.zip`。压缩包仅含运行文件和本说明。若旧发布目录中已有数据库或自定义文件，构建会将该目录保存在 `dist\FlClashTrafficRecorder-backup-*`，控制台会显示具体位置。

启动器支持 `--silent` 登录静默启动，以及 `--self-check` 离线检查。自检核对运行文件、端口配置和 Python 路径，通过时退出码为 `0`，参数或端口无效为 `2`，缺少运行文件为 `3`，找不到 Python 为 `4`。测试在临时目录使用独立端口、配置和数据库。
