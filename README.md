# Priestess

Priestess（赛博女鬼）是一个在 Windows 主机上运行的 AI 角色。电脑和手机浏览器可以共享同一段私人对话，管理设备也能指定角色在哪台终端登场。

## 项目状态

| 阶段 | 状态 | 功能 |
| --- | --- | --- |
| 第一阶段 · 网页双屏 | 已交付 | 设备配对、DeepSeek 文字对话、SSE 同步、定向登场与隐藏 |
| 阶段一加固 · M1.5 | 功能验收通过，开机自启待实测 | 24 项自动化回归、数据库 v7、事件保留、管理恢复、每日备份与限额 |
| 第二阶段 · 社交接入 | 规划完成 | QQ 私聊、个人微信 ClawBot、账号绑定、跨端续聊与设备指令 |
| 第三阶段 · Android 语音 | 规划中 | 手机 App、录音转写、语音播报、本地唤醒 |
| 第四阶段 · DSH 养鱼玩法 | 规划中 | 长期记忆、人格成长、心情、日记与主动搭话 |

## 在 Windows 上启动

需要 Python 3.11+ 和 Node.js 24。从仓库根目录用 PowerShell 运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r server/requirements.txt
npm.cmd --prefix web ci
npm.cmd --prefix web run build
if (-not (Test-Path config.toml)) { Copy-Item config.example.toml config.toml }
.\start.ps1
```

打开 [角色页](http://127.0.0.1:8000/) 或 [健康检查](http://127.0.0.1:8000/healthz)。默认配置只监听本机，并使用固定回复，适合先走通配对和双屏流程。首次启动会创建 SQLite 数据库并应用迁移。后台服务用下方的停止命令退出。

用 `start.ps1 -Config 路径` 可启动独立配置。数据库相对路径以配置文件所在目录为基准。

## 配对电脑和手机

1. **配置局域网访问。** 在 `config.toml` 中把 `server.host` 改成 Windows 主机的 Wi-Fi IPv4 地址并重启。电脑和手机接入同一局域网，打开 `http://主机IP:8000/`，端口前用冒号。如果只有电脑能访问，检查 Windows 专用网络入站规则和路由器客户端隔离设置。
2. **初始化管理设备。** 数据库还没有用户时，在电脑角色页输入设备名称和主机启动日志里的 `Priestess setup code`。请保留至少一个设备的有效配对会话，以便恢复管理权限。
3. **配对手机。** 在电脑的「设备管理」生成五分钟有效的一次性配对码，手机输入配对码和设备名。手机显示「实时同步已连接」后，两端即可看到同一会话。
4. **定向登场。** 在电脑的设备列表中对手机点「登场」或「隐藏」。管理端会显示执行结果，动作超过 15 秒后失效。

也可使用 Android 模拟器测试网页。服务在本机地址监听时，运行 `adb -s emulator-5554 reverse tcp:8000 tcp:8000`，再用模拟器打开 `http://127.0.0.1:8000/`。设备编号以 `adb devices` 为准。

## 启用 DeepSeek

将本地 `config.toml` 的 `[model]` 中的 `provider` 改为 `"deepseek"`，模型使用 `deepseek-flash`。在启动服务的 PowerShell 环境中提供 `DEEPSEEK_API_KEY`，再启动或重启主机服务。密钥保存在主机环境变量中。

角色设定见 [Priestess v1 人格卡](server/personas/priestess-v1.md)。模型、近期对话窗口、输入字符预算和输出 token 上限见 [配置示例](config.example.toml)。回复失败时，在原消息上点「重试回复」。如果提交时断网，原标签可用「重试发送」沿用原消息 ID。

## 备份与恢复

服务按 Windows 主机本地日期自动生成 SQLite 一致性备份，启动时执行，常驻时每小时检查一次。同一天重启会沿用当日备份，保留最近七份。默认目录为数据库同级的 `backups`，可以通过 `backup.directory` 自定义。相对路径以配置文件位置为基准。

SQLite 备份接口可以在运行中生成一致的副本。按需替换数据库源路径，使用新的备份文件名：

```powershell
.\.venv\Scripts\python.exe -c "import sqlite3; from pathlib import Path; src=sqlite3.connect(Path('data/priestess.sqlite3').resolve().as_uri()+'?mode=ro', uri=True); dest=sqlite3.connect(Path.home()/'priestess-backup.sqlite3'); src.backup(dest); dest.close(); src.close()"
```

恢复时先停止服务，把备份复制到新路径并修改 `database.path`，再启动服务。备份含对话和设备记录，保存在私有位置。使用原访问地址时，浏览器可沿用仍然有效的配对会话。DeepSeek 密钥需从主机环境提供。

## 恢复管理设备

管理员浏览器凭据丢失后，先停止服务，再选一台仍可访问对话的已配对设备。执行命令后检查显示的数据库路径，并输入目标设备名称确认：

```powershell
.\.venv\Scripts\python.exe -m server --reset-admin "备用电脑"
```

重启后在该设备上刷新页面即可管理设备。若使用了独立配置，将配置路径作为位置参数传给命令。已撤销设备、名称不存在或不唯一均会报错。该流程需要至少一台仍持有配对凭据的终端。

## Windows 开机自启与停止

首次初始化后，可在「任务计划程序」创建任务。使用拥有项目、数据库和用户级 `DEEPSEEK_API_KEY` 的 Windows 账号。希望登录前启动时，选择「不管用户是否登录都要运行」，添加「启动时」触发器，并按 Windows 提示授权。若 Wi-Fi 建立较慢，可给启动触发器加延迟。建议为局域网主机保留固定 IPv4，以便配对 Cookie 继续对应原地址。[Microsoft 启动触发器说明](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/schtasks-create)

操作设置为启动 PowerShell。程序填写已安装的 `powershell.exe` 或 `pwsh.exe` 的完整路径，参数填入 `-NoProfile -File "E:\qqqq\Priestess\start.ps1"`，起始位置填项目目录，按实际路径调整。取消默认运行时限，并在任务已运行时选择不启动新实例。保存后先点「运行」，用健康检查验证。

从项目目录请求优雅停止。使用独立配置时传入同一配置路径，等待健康检查不再响应后再恢复或重启。

```powershell
.\.venv\Scripts\python.exe -m server --stop
```

若首次更新时旧服务还在运行，它尚不识别停止命令，可先回原控制台用 Ctrl+C 退出。

## 限额与状态

`config.toml` 的 `[limits]` 可配置每设备每分钟提交量和每会话用户消息数上限，默认分别为 30 和 5,000。令牌随时间补充，超限返回 HTTP 429 并注明何时可重试。会话封顶后已保存的历史仍可读取，原消息重试沿用原 ID。

`/healthz` 的 `job_backlog` 包含等待和运行中的任务，`last_event_id` 包含已裁剪事件的最高水位。运行日志可按消息 ID 查找状态、尝试次数和模型耗时。

## 渠道绑定开发状态

管理设备可在「渠道绑定」生成对应渠道的一次性绑定码、刷新绑定列表并解绑。M2-01 通过进程内测试适配器验收，真实 QQ 和微信接入仍在后续切片。当前网页生成的绑定码无法直接在尚未接入的社交账号上兑换。

M2-02 提供本机模拟渠道。用独立配置设置 `server.host = "127.0.0.1"`、`[webhook]` 下的 `enabled = true` 和 `bot_account_id = "local-test"`，在启动进程环境中设置至少 32 字节的 `PRIESTESS_WEBHOOK_SECRET`。用管理页的「测试渠道」绑定码发送签名事件。验收实例应使用单独的数据库和端口。

向 `POST /api/channels/webhook/events` 提交 UTF-8 JSON，含 `channel="webhook"`、`bot_account_id`、`sender_ref`、`conversation_ref`、`external_message_id`、`text`、`is_private` 和 `is_self`。头 `X-Priestess-Timestamp` 为 Unix 秒；`X-Priestess-Signature` 为十六进制 HMAC-SHA256，对时间戳 ASCII、点号和原始请求字节拼接后计算。时间偏差上限为五分钟。成功时测试回执带回原会话和外部消息 ID。可运行 `python -m pytest -q tests/test_webhook.py` 复验。

M2-03 接通共享会话和持久投递。`/events` 的即时回执表示模拟渠道收到输入。用相同签名规则向 `POST /api/channels/webhook/receipts` 提交 `bot_account_id`、`sender_ref`、`conversation_ref` 和 `external_message_id`，查询处理状态。状态为 `sent` 时，本机模拟收件箱提供实际模型回复。网页发起的消息留在共享会话。

投递明确被平台限流或拒绝接收时，适配器可按指定时长退避后重试。发送超时或发送中进程中断时，投递进入「待确认投递」，由管理设备确认已发或未发并结案。这两项确认均不会自动再次发送。

## QQ 私聊验证

M2-04 的探针用于已有 NapCat 测试实例。将正向 OneBot WebSocket 和 WebUI 设为只监听回环地址，为 WebSocket 配置访问令牌。将令牌通过当前进程的 `PRIESTESS_ONEBOT_TOKEN` 提供，安装开发依赖后执行：

```powershell
.\.venv\Scripts\python.exe tools/qq_private_probe.py --url ws://127.0.0.1:3001
```

默认仅检查登录、在线状态、版本和错误令牌拒绝。要做真实收发，从另一个自有好友测试号发送唯一探测文本。启动探针时加上 `--sender <测试QQ号> --challenge "<本次探测文本>"`。匹配到该好友的私聊后，探针查询消息 ID 并只回一条固定测试回执。在发送端确认收到后，再断开或重启 NapCat，用新的探测文本复验。

确认 WebSocket 与 WebUI 的监听地址都是回环地址，再用同一网络的第二台设备尝试连接 Windows 主机的对应端口。发布记录及接口见 [NapCat 发布页](https://github.com/NapNeko/NapCatQQ/releases) 和 [OneBot API 兼容表](https://napcat.napneko.icu/develop/)。

NapCat 上游发布页目前没有资产。已有可信本地包可以继续用于自有账号验收。第三方归档列出了 Windows Node ZIP，下载链接已核对可达，二进制来源仍需独立确认。选择 QQ 官方机器人路线时，使用 QQ 开放平台创建测试机器人并验证单聊权限，再单列验收官方私聊；现有 OneBot 探针用于 OneBot 实例。[第三方归档资产](https://github.com/XingYunStar/NapCatQQ/releases/expanded_assets/v4.18.42) · [QQ 开放平台](https://q.qq.com/)

## 双屏验收复现

1. 用独立配置、空数据库和未占用端口启动。初始化电脑并配对手机。
2. 电脑告知角色一个临时称呼，在手机直接追问。两端都应实时看到正确回复。再由电脑指定手机登场和隐藏。
3. 拦截一条已被服务端接受的提交响应，刷新原标签并重试。两端应只看到一条输入和一条回复。
4. 手机离线时重启验收服务，并在电脑完成一轮对话。手机联网后应自动补齐记录。
5. 在线隐藏手机角色，确认已执行。关闭手机页面，发登场指令并等它过期。重开后角色应保持隐藏。
6. 用备份副本在原验收地址启动，两端应保留原身份和历史。

## 开发文档

### 运行后端回归测试

在仓库根目录安装开发依赖后运行 pytest。测试会自建临时数据库和占位页面，不需要先构建前端或启动局域网服务。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

- [实现方案](实现方案.md)
- [第一阶段开发切片](第一阶段开发切片.md)
- [第二阶段开发切片](第二阶段开发切片.md)
- [进度记录](进度记录.md)
- [验收记录](验收记录.md)
