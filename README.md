# Priestess

Priestess（赛博女鬼）是一个在 Windows 主机上运行的 AI 角色。网页、Android App 和已绑定的 QQ 私聊可以共享会话。管理设备可以指定角色在哪台终端登场或隐藏。Android App 支持按住说话，由 Windows 主机在本地转写，回复以文字同步到会话。

## 项目状态

| 阶段 | 状态 | 功能 |
| --- | --- | --- |
| 第一阶段 · 网页双屏 | 已交付 | 设备配对、DeepSeek 文字对话、SSE 同步、定向登场与隐藏 |
| 阶段一加固 · M1.5 | 功能验收通过，开机自启待实测 | 24 项自动化回归、该阶段数据库版本 v7、事件保留、管理恢复、每日备份与限额 |
| 第二阶段 · 社交接入 | QQ 与网页验收通过 | QQ 私聊、账号绑定、跨端续聊与设备指令。微信挂起，后续评估 OCR |
| M4 · 人格与养鱼玩法 | 13 项切片已验收 | 人格版本、长期记忆、心情、日记与网页主动搭话。[验收记录](./验收记录.md) |
| M3 · Android 语音 | M3-06.3 已验收后台通知、锁屏 30 分钟与重启恢复 | Android 0.5 支持按住说话、自动播报、本地唤醒和后台提醒。小米锁屏未定位到可点按的唤醒通知，解锁后可重新唤醒。[M3 开发切片](./M3开发切片.md) |
| M6 · 视觉与体验 | Web 与 Android 分项已验收 | 已接入分层立绘、Android 主题、语音 HUD、图标和启动页。M6-04 双端验收待进行。[开发切片](./M6开发切片.md) · [验收记录](./验收记录.md) |
| M5 · DSH 生成器评估 | 可选候选 | 有明确复用收益后立项，独立于当前交付 |

当前数据库模式为 **v21**。v9 和 v18 的部署副本已验证可一次启动直迁至 v21，原会话可读取并继续对话。升级已有部署前先备份数据库并保留旧版构建，启动后用 `/healthz` 确认 `schema_version` 为 21。[迁移与回退验收记录](./验收记录.md)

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

默认配置只监听本机，使用固定文字回复，语音转写默认关闭。首次启动会创建 SQLite 数据库并应用迁移。可先用默认配置跑通配对与文字同步。[角色页](http://127.0.0.1:8000/) · [健康检查](http://127.0.0.1:8000/healthz)

用 `start.ps1 -Config 路径` 可启动独立配置。数据库相对路径以配置文件所在目录为基准。

### 启用本地语音转写

在 Windows x64 上使用 Python 3.11 环境，安装基础依赖后运行：

```powershell
.\.venv\Scripts\python.exe -m pip install -r server/requirements-asr.txt
```

下载 SenseVoiceSmall INT8，将 `model.int8.onnx` 和 `tokens.txt` 放在同一目录。配置路径相对于 TOML 文件目录，修改后重启。[官方模型说明与下载](https://k2-fsa.github.io/sherpa/onnx/sense-voice/pretrained.html)

```toml
[voice]
provider = "sherpa"
model_dir = "models/sensevoice"
threads = 4
timeout_seconds = 10
```

服务启动时加载模型。推理超时后会结束子进程，下一条录音重新加载。Android App 会把录音封装成单声道 16 kHz、16 位 PCM WAV。可将 `[model].provider` 保持为 `fixed`，用本地转写加固定文字回复验收语音输入。[M3 接口与验收](./M3开发切片.md)

## 配对电脑和手机

1. **检查连接。** 用 USB 调试可保留默认监听地址，按下节配置 ADB 转发。使用 Wi-Fi 时，让电脑和手机接入同一受信任的局域网。在 `config.toml` 中把 `server.host` 改成 Windows 主机的 Wi-Fi IPv4 地址并重启，先在手机浏览器打开 `http://主机IP:8000/healthz` 检查连通性。若只有电脑能访问，检查 Windows 专用网络入站规则和路由器客户端隔离设置。
2. **初始化管理设备。** 数据库还没有用户时，在电脑角色页填入设备名称和启动日志里的 `Priestess setup code`。保留至少一台已配对设备，以便恢复管理权限。
3. **配对手机。** 在电脑网页的「设备管理」生成五分钟有效的一次性配对码。在手机浏览器或 Android App 输入配对码和设备名称。App 还需要填写服务根地址，例如 `http://192.168.1.4:8000`。手机显示「实时同步已连接」后，两端即可看到同一会话。
4. **定向登场。** 在电脑网页的设备列表中，对目标设备点「登场」或「隐藏」。管理端会显示执行结果，动作超过 15 秒后失效。

## Android App 快速上手

在仓库根目录构建调试包。需要 JDK 17、Android SDK Platform 35 和 ADB。

```powershell
.\android\gradlew.bat -p android :app:assembleDebug :app:lintDebug
adb devices -l
$deviceSerial = "替换为 adb devices 显示的设备序列号"
adb -s $deviceSerial install -r android/app/build/outputs/apk/debug/app-debug.apk
adb -s $deviceSerial reverse tcp:8000 tcp:8000
```

USB 转发后，手机 App 的服务地址填 `http://127.0.0.1:8000`，再从电脑网页生成配对码。测试结束后可用 `adb -s $deviceSerial reverse --remove tcp:8000` 清除转发。

启用本地转写后，允许 App 使用麦克风，按住「按住说话」录音，松开发送，上滑取消。录音达到 30 秒时停止采集。连接中断时可点「重试语音」，App 会复用原录音 ID 或继续查询已确认的任务。录音暂存在 App 当前进程内。处理完成后，App 和网页均可查看转写与文字回复。[Android 构建与测试](./android/README.md) · [本地转写配置](#启用本地语音转写)

服务端开启 `[tts].provider = "fixed"` 后，发起语音的手机在前台会自动播报固定测试音。可点「停止播报」或在 1 小时有效期内点「重播语音」。[Android 播报与验收](./android/README.md#m3-053-语音回复播放)

小米真机已使用 USB 转发验证配对、SSE 重连、定向动作、录音取消、权限拒绝与补传去重。语音测试由手机麦克风采集合成样本，后端全量回归 125 项通过。真机 Wi-Fi 和真人语料仍待联调。[验收记录](./验收记录.md)

## 合成音色与后续选型

`[tts].provider` 目前有 `disabled` 和 `fixed` 两个取值，`fixed` 生成固定测试音，供 M3-05 验证合成任务、定向交付和端到端播报。真实引擎尚未接入，选型结论如下。

云端候选按 token 计费比按字符计费更省。`qwen-audio-3.1-tts-flash` 的定价为输入 1.5 元、输出 12 元/百万 token，输出约等于音频秒数 × 12.5。按每条 60 汉字、约 15 秒音频估算，单条约 0.0024 元，每月 3,000 条约 7.2 元，比按字符计费的 `qwen3-tts-flash` 低约 76%。两者不是同一模型，音色不能直接沿用。

本地方案取决于目标机是否有独显。有 GPU 时可试 `Qwen3-TTS-12Hz-0.6B`；纯 CPU 主机可试 `Kokoro-82M`，其 RTF 约 0.27，但中文 G2P 存在数字长串重复朗读的已知问题，需用数字、日期、金额和专名重点复验。转写侧不受影响，`sherpa` 使用 `provider="cpu"` 的 INT8 模型，不依赖显卡。

调用任何按量计费的接口前，先核对余额与额度并取得确认。浏览器的「免费额度」页可查看语音模型的剩余额度与到期时间，额度用尽后会直接转为按量计费。[选型修正](./免费额度补充后的TTS选型修正.md) · [无 GPU 评估](./无GPU部署语音方案评估.md) · [调用纪律](./百炼欠费归因与调用纪律.md)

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

若需要回退程序版本，使用部署前程序与当时的备份一起启动，再核对 `/healthz` 的模式版本和原会话。备份恢复点是备份生成时刻，保留已升级库以便核对该时刻之后的数据。

## 恢复管理设备

管理员浏览器凭据丢失后，先停止服务，再选一台仍可访问对话的已配对设备。将该设备的名称传给恢复命令：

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

管理设备可在「渠道绑定」生成对应渠道的一次性绑定码、刷新绑定列表并解绑。M2-01 通过进程内测试适配器验收，QQ 业务适配见后续切片，微信接入已挂起。当前网页生成的绑定码无法直接在尚未接入的社交账号上兑换。

M2-02 提供本机模拟渠道。用独立配置设置 `server.host = "127.0.0.1"`、`[webhook]` 下的 `enabled = true` 和 `bot_account_id = "local-test"`，在启动进程环境中设置至少 32 字节的 `PRIESTESS_WEBHOOK_SECRET`。用管理页的「测试渠道」绑定码发送签名事件。验收实例应使用单独的数据库和端口。

向 `POST /api/channels/webhook/events` 提交 UTF-8 JSON，含 `channel="webhook"`、`bot_account_id`、`sender_ref`、`conversation_ref`、`external_message_id`、`text`、`is_private` 和 `is_self`。头 `X-Priestess-Timestamp` 为 Unix 秒；`X-Priestess-Signature` 为十六进制 HMAC-SHA256，对时间戳 ASCII、点号和原始请求字节拼接后计算。时间偏差上限为五分钟。成功时测试回执带回原会话和外部消息 ID。可运行 `python -m pytest -q tests/test_webhook.py` 复验。

M2-03 接通共享会话和持久投递。`/events` 的即时回执表示模拟渠道收到输入。用相同签名规则向 `POST /api/channels/webhook/receipts` 提交 `bot_account_id`、`sender_ref`、`conversation_ref` 和 `external_message_id`，查询处理状态。状态为 `sent` 时，本机模拟收件箱提供实际模型回复。网页发起的消息留在共享会话。

投递明确被平台限流或拒绝接收时，适配器可按指定时长退避后重试。发送超时或发送中进程中断时，投递进入「待确认投递」，由管理设备确认已发或未发并结案。这两项确认均不会自动再次发送。

## QQ 私聊验证

M2-04 已用 NeroNet 1.6.0 和 Windows x64 QQ 9.9.37.54395 实测好友私聊。登录专用测试 QQ 后启动 NeroNet，将正向 OneBot WebSocket 和 WebUI 设为只监听回环地址。通过当前进程的 `PRIESTESS_ONEBOT_TOKEN` 提供 WebSocket 令牌，安装开发依赖后执行：

```powershell
.\.venv\Scripts\python.exe tools/qq_private_probe.py --url ws://127.0.0.1:3001
```

默认检查登录、在线状态、版本和错误令牌拒绝。验收收发时加上 `--sender <测试QQ号> --challenge "<本次探测文本>"`。从指定的自有好友测试号发送该文本，确认只收到一条固定回执。NeroNet 需要允许探针调用 `get_version_info`、`get_msg` 和 `send_private_msg`，动作配置修改后需要重启 NeroNet。参考 [NeroNet 部署文档](https://github.com/RinkaSK/NeroNet/blob/main/docs/DEPLOY.md)。

M2-04 验收通过。已验证真实好友私聊收发、QQ 重启后自动恢复，以及同一局域网第二台设备可访问 Priestess、无法连接 NeroNet 网关。

## QQ 业务接入

先让 NeroNet 登录专用 QQ，确认回环正向 WebSocket 已就绪。在 `config.toml` 中设置 `[qq]` 的 `enabled = true`、`bot_account_id` 为机器人 QQ 号字符串，并保留本机 `url`。从 NeroNet 的 OneBot 配置取得访问令牌，通过启动进程的 `PRIESTESS_ONEBOT_TOKEN` 提供。安装更新后的服务端依赖，再重启 Priestess。`/healthz` 中 `qq: online` 表示适配器已验证登录账号和在线状态。

管理端生成 QQ 渠道绑定码，从自有好友测试号发送 `/绑定 <绑定码>`。发送普通文字，核对网页共享会话和 QQ 的原路回复。可用 `/出现 <设备名>` 和 `/隐藏 <设备名>` 请求定向设备控制，受理回执会带动作编号。断开 OneBot 后适配器会退避重连，聊天回复由现有投递队列管理。绑定和指令的即时回执只尝试一次，发送结果不确定时不自动重发。

停用时将 `[qq].enabled` 改为 `false` 并重启 Priestess。要撤销某个发信账号，在管理网页的「渠道绑定」中解绑，再通过新绑定码重新授权。NeroNet 掉线时先确认专用 QQ 登录及 OneBot 端口，Priestess 会自动尝试重连。更换 OneBot 令牌后，在启动环境更新 `PRIESTESS_ONEBOT_TOKEN` 并重启 Priestess。

M2-09 已以 DeepSeek 和两个独立配对的 Edge 端复验 QQ 跨端续聊、定向登场和隐藏，以及 Priestess 重启后使用原绑定收发。复现与结果见 [验收记录](验收记录.md)。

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
- [第一阶段加固切片](第一阶段加固切片.md)
- [第二阶段开发切片](第二阶段开发切片.md)
- [M3 Android 语音切片](M3开发切片.md)
- [Android 构建与验收](android/README.md)
- [M4 评审记录](M4评审记录.md)
- [语音合成方案综合评审结论](M3语音合成方案综合评审结论.md)
- [语音合成方案重新评估](语音合成方案重新评估.md)
- [免费额度补充后的 TTS 选型修正](免费额度补充后的TTS选型修正.md)
- [无 GPU 部署语音方案评估](无GPU部署语音方案评估.md)
- [百炼语音免费额度盘点](百炼语音免费额度盘点.md)
- [百炼欠费归因与调用纪律](百炼欠费归因与调用纪律.md)
- [DSH 接入对比与迭代评估](DSH接入对比与迭代评估.md)
- [DSH 接入对比与迭代评估-分析](DSH接入对比与迭代评估-分析.md)
- [DSH 终端接入方案](DSH终端接入方案.md)
- [DSH 接入方案](DSH接入方案.md)
- [DSH 接入评审记录](DSH接入评审记录.md)
- [进度记录](进度记录.md)
- [验收记录](验收记录.md)
