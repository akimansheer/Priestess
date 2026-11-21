# Priestess

赛博女鬼

第一阶段 01 提供 Windows 主机、角色占位页和 SQLite 初始化。

## Windows 启动

需要 Python 3.11+ 和 Node.js 24。从仓库根目录在 PowerShell 运行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r server/requirements.txt
npm.cmd --prefix web ci
npm.cmd --prefix web run build
Copy-Item config.example.toml config.toml
.\start.ps1
```

浏览器打开 http://127.0.0.1:8000/。页面显示「主机已连接」即可确认页面和同源 API 连通。直接访问 http://127.0.0.1:8000/healthz 可查看就绪状态与数据库版本。用 Ctrl+C 停止服务。

首次启动会创建数据库目录并应用迁移。可用 `-Config` 指定配置文件，数据库的相对路径以配置文件所在目录为基准。

## 初始化和配对设备

首次启动且尚无用户时，主机日志会显示 `Priestess setup code`。在电脑浏览器输入这个引导凭据和设备名称，创建用户及管理设备。管理页可生成五分钟内有效的一次性配对码，并撤销其他设备。

新设备在独立浏览器配置或模拟器中打开角色页，输入自己的设备名和配对码。刷新后浏览器会继续使用原设备身份。请保留管理设备的浏览器会话，当前版本尚未提供管理设备恢复流程。

## 保存消息

登录后，私人会话可以提交文字和查看历史。已配对的浏览器通过 SSE 同步消息和回复状态，断线重连后自动补齐。网页显示连接状态，也可点「刷新记录」手动恢复。回复失败时可点原消息的「重试回复」。提交结果未知时，原浏览器标签可在刷新后使用「重试发送」，继续沿用原消息 ID。

## 指定设备登场

在管理设备的「设备管理」里，找到已配对的目标终端并点「登场」或「隐藏」。目标页面收到指令后改变角色的可见状态。管理端显示「已提交」「已执行」或「已过期」。动作有效期为 15 秒，超过有效期才上线的设备会跳过该动作。

## 启用 DeepSeek

将 `config.example.toml` 的 `[model]` 段称复制到本地 `config.toml`，把 `provider` 改成 `"deepseek"`。在启动服务的 PowerShell 会话中设置 `DEEPSEEK_API_KEY`，再重启服务。密钥保留在主机环境变量中。没有配置时可继续使用默认的 `fixed` 提供方。

默认调用 `deepseek-flash`，使用 [Priestess v1 人格卡](server/personas/priestess-v1.md)、近期对话和从较早用户消息提取的简短摘要。`context_chars` 限制输入消息内容的字符总量，`max_tokens` 限制模型输出。鉴权或请求失败时，原消息仍保留，可从对应消息重试。[DeepSeek Chat Completions 文档](https://api-docs.deepseek.com/api/create-chat-completion/)

## 手机访问

将 `config.toml` 中的 `host` 改为主机的 Wi-Fi IPv4 地址并重启。手机接入同一 Wi-Fi，在浏览器打开 `http://主机IP:8000/`。如果本机可以访问而手机无法连接，检查 Windows 防火墙是否允许所用端口的专用网络入站，以及路由器是否隔离无线客户端。步骤 01 还没有终端配对，默认配置只监听本机。

Android 模拟器可通过 ADB 转发测试浏览器。服务启动后运行 `adb -s emulator-5554 reverse tcp:8000 tcp:8000`，再在模拟器浏览器打开 `http://127.0.0.1:8000/`。设备编号以 `adb devices` 为准。此路径验证移动浏览器和同源接口，实际手机的 Wi-Fi 路径需单独检查。

开发范围与验收清单见 [第一阶段开发切片](第一阶段开发切片.md)，实际结果见 [进度记录](进度记录.md) 和 [验收记录](验收记录.md)。
