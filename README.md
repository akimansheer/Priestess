# Priestess

Priestess（赛博女鬼）是一个在 Windows 主机上运行的 AI 角色。电脑和手机浏览器可以共享同一段私人对话，管理设备也能指定角色在哪台终端登场。

## 项目状态

| 阶段 | 状态 | 功能 |
| --- | --- | --- |
| 第一阶段 · 网页双屏 | 已交付 | 设备配对、DeepSeek 文字对话、SSE 同步、定向登场与隐藏 |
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

打开 [角色页](http://127.0.0.1:8000/) 或 [健康检查](http://127.0.0.1:8000/healthz)。默认配置只监听本机，并使用固定回复，适合先走通配对和双屏流程。首次启动会创建 SQLite 数据库并应用迁移。用 Ctrl+C 停止服务。

用 `start.ps1 -Config 路径` 可启动独立配置。数据库相对路径以配置文件所在目录为基准。

## 配对电脑和手机

1. **配置局域网访问。** 在 `config.toml` 中把 `server.host` 改成 Windows 主机的 Wi-Fi IPv4 地址并重启。电脑和手机接入同一局域网，打开 `http://主机IP:8000/`，端口前用冒号。如果只有电脑能访问，检查 Windows 专用网络入站规则和路由器客户端隔离设置。
2. **初始化管理设备。** 数据库还没有用户时，在电脑角色页输入设备名称和主机启动日志里的 `Priestess setup code`。请保留管理浏览器的会话，当前版本尚未提供管理设备恢复流程。
3. **配对手机。** 在电脑的「设备管理」生成五分钟有效的一次性配对码，手机输入配对码和设备名。手机显示「实时同步已连接」后，两端即可看到同一会话。
4. **定向登场。** 在电脑的设备列表中对手机点「登场」或「隐藏」。管理端会显示执行结果，动作超过 15 秒后失效。

也可使用 Android 模拟器测试网页。服务在本机地址监听时，运行 `adb -s emulator-5554 reverse tcp:8000 tcp:8000`，再用模拟器打开 `http://127.0.0.1:8000/`。设备编号以 `adb devices` 为准。

## 启用 DeepSeek

将本地 `config.toml` 的 `[model]` 中的 `provider` 改为 `"deepseek"`，模型使用 `deepseek-flash`。在启动服务的 PowerShell 环境中提供 `DEEPSEEK_API_KEY`，再启动或重启主机服务。密钥保存在主机环境变量中。

角色设定见 [Priestess v1 人格卡](server/personas/priestess-v1.md)。模型、近期对话窗口、输入字符预算和输出 token 上限见 [配置示例](config.example.toml)。回复失败时，在原消息上点「重试回复」。如果提交时断网，原标签可用「重试发送」沿用原消息 ID。

## 备份与恢复

SQLite 备份接口可以在运行中生成一致的副本。按需替换数据库源路径，使用新的备份文件名：

```powershell
.\.venv\Scripts\python.exe -c "import sqlite3; from pathlib import Path; src=sqlite3.connect(Path('data/priestess.sqlite3').resolve().as_uri()+'?mode=ro', uri=True); dest=sqlite3.connect(Path.home()/'priestess-backup.sqlite3'); src.backup(dest); dest.close(); src.close()"
```

恢复时先停止服务，把备份复制到新路径并修改 `database.path`，再启动服务。备份含对话和设备记录，保存在私有位置。使用原访问地址时，浏览器可沿用仍然有效的配对会话。DeepSeek 密钥需从主机环境提供。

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
