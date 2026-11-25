# DSH 接入方案

> 状态：生成器路线候选评估。其中「M1.5 加空 `provider = dsh`」与「M3 直接换 sherpa-onnx」两条建议已被 [DSH 接入评审记录](DSH接入评审记录.md) 撤回，以该记录为准。

本文件评估 Priestess 与 DeepSeek Harness（DSH）的关系，作为[实现方案](实现方案.md)的补充材料，不改变第一阶段的交付结论。结论是：**不把运行时迁到 DSH**，采用「借鉴设计 + 局部换栈」的 L1 方案，并把「DSH 当大脑」单独列为可选的 M5 评估。

## 生态现状

DSH 是 DeepSeek 开源的 Agent 框架，本机安装版本为 `0.2.2-rc.5`。官方明确定位为开发预览，会有破坏性变更：例如 `.dsh-plugin` 清单格式在 2026-08-09 被直接删除，没有迁移路径。社区索引 [awesome-dsh-plugins](https://github.com/dshworks/awesome-dsh-plugins) 收录 36,924 条记录、22,269 个作者、17 个功能区，其中 35,557 个是 Cordis 插件；渠道类 842 个，通知与主动类 718 个。社区市场有 [dsh-market](https://dshbase.com/zh/plugins/dsh-market-2/)（约 2300+ 插件）和 dshmarket（500+），官方市场尚未上线。

插件形态是 **Cordis 进程内插件（Node）**，只有少数额外提供 HTTP 或 MCP 接口。它们能服务 DSH 内部的会话与界面，不能作为 Python 库被 Priestess 导入。因此「复用」只有三种含义：读实现借协议、借技术选型、或者把 DSH 放进运行时。

## 与四个阶段的对应

| 阶段 | 现有计划 | DSH 生态中已有的 | 采用方式 |
| --- | --- | --- | --- |
| M1 网页双屏 | Python + SQLite + SSE + 设备配对与登场 | 无对应能力 | 不动 |
| M1.5 加固 | 测试、版本 6、事件保留 | 无对应能力 | 不动 |
| M2 QQ | 自建 NapCat + OneBot 11 适配器 | [dsh-aurabot-qq](https://github.com/aureth-labs/dsh-aurabot-qq)（SnowLuma/OneBot v11）、[dsh-qq-plugin](https://github.com/xcisxc29/dsh-qq-plugin)（官方 QQ 机器人平台） | 借协议与重连/去重经验 |
| M2 微信 | 自建 ClawBot 适配器 | [dsh-channel-wechat](https://github.com/wangx-wx/dsh-channel-wechat)（iLink/ClawBot，扫码与审批卡）、[wechat-clawbot](https://github.com/Alphainfix/wechat-clawbot) | 借话术与路由验证结果 |
| M3 转写 | Windows 本地 SenseVoiceSmall（FunASR 服务） | 官方 `dsh-experimental-voice-input-bundle`：本地 SenseVoice + 托管 sherpa-onnx | 与 FunASR 同组实测后选型 |
| M3 合成 | 云端 Qwen3-TTS-Flash | [dsh-tts-service](https://dshplugin.online/plugins/loveandbeepbrother--dsh-tts-service)（Bailian qwen3-tts-flash）、[dsh-voice-call](https://dshbase.com/zh/plugins/dsh-voice-call/)（本地 CrispASR + Qwen3-TTS CustomVoice）、[dsh-voice-chat](https://github.com/maoyuching/dsh-voice-chat) | 增加本地候选，云端作兜底 |
| M4 养鱼 | 自研记忆、心情、日记、主动搭话 | [dsh-identity](https://github.com/Anarrogantcat/dsh-identity)（证据制 traits、记忆日记复盘、心情 v2、自主提议）、[feiyu-memory](https://github.com/blwy720/dsh-feiyu-memory)（分池记忆、关系网、跨会话）、[dsh-mnemon](https://github.com/omdsh-dev/dsh-mnemon)（三层记忆）、[dsh-selfwake](https://github.com/S3K926/dsh-selfwake)（间隔/安静/未回话/静默四道闸） | **借机制，不借代码** |
| M3 手机端 | 自研 Android App | [dsh-zen-remote](https://github.com/KyoMio/dsh-zen-remote)（PWA、配对码网关、Web Push） | 参考配对与重连交互 |

两处实现细节需要提前记录：

- Aurabot 走 **SnowLuma** 网关，不是 NapCat。若采用它的 OneBot 路线，网关要整体替换，不能与 NapCat 并存。
- `dsh-feiyu-memory` 存在多个同名实现（`blwy720`、`wudaoyu65-collab`、npm 上的 `feiyu-memory`），玩法相近但互不兼容，引用时要写明来源。

## 接入档位

| 档位 | 做法 | 代价 | 收益 | 结论 |
| --- | --- | --- | --- | --- |
| L0 借设计 | 只读插件实现，运行时不变 | 几乎为零 | 状态机、协议细节、交互降级 | 现在采用 |
| L1 引入独立组件 | M3 对照转写和 TTS 候选；M2 按先例补协议 | 取决于实测 | 可降低部分功能的运维与接入成本 | 按能力分别采用 |
| L2 DSH 当大脑 | 用 `dsh-headless` 或 `dsh-sdk-app` 跑人格与记忆插件，替换 `deepseek.py` | 中高：Node 常驻、会话双写、延迟、版本漂移 | M4 能力基本可复用 | 做成 M5 评估，不承诺交付 |
| L3 整体迁移 | 把 Priestess 重写成 DSH bundle | 高：M1 重写，放弃 Python 与已验收成果 | 全量生态，但配对与登场仍需自研 | 不做 |

L2 的前提是一个「大脑端口」：回复生成抽象成固定接口，DeepSeek 是默认实现，DSH 是可选实现。会话、SSE、设备动作都不感知生成器是谁。

## 建议的计划调整

以下调整在落实前仍以各切片为准，本文件只给出方向和理由。

1. **M1.5 验证生成器边界**：沿用现有 `generate` 入口，用测试生成器确认任务、回复和事件契约。实际提供方通过 M5 后再添加配置项。
2. **M2 增加渠道先例调研**：在写适配器前读 Aurabot、dsh-qq-plugin、dsh-channel-wechat 的重连、去重、审批卡与断线补发实现；仍自建适配器，因为它们绑定的是 DSH 会话而不是 Priestess 会话。
3. **M3 对照转写栈**：用同组录音对照 FunASR 与 `sherpa-onnx + SenseVoice ONNX`，按准确率、延迟、资源和部署成本选型；TTS 对照本地候选与云端 Qwen3-TTS-Flash。
4. **M4 采用已验证机制**：分池记忆与关系网、证据制 traits、四道闸（间隔/安静/未回话上限/静默时段）、日记与复盘。数据仍存 Priestess SQLite，不引入 DSH 会话作为真相源。
5. **M5 评估**：出现明确的可复用能力才启动。通过后作为可选生成器交付，调整默认值单独决策。

## M5 · DSH 大脑集成评估（切片）

**目标** — 验证 DSH 能否在不牺牲延迟、一致性和可维护性的前提下，替代直接调用 DeepSeek，并复用其人格与记忆插件。M5 是可选项，不阻塞第一到第四阶段。

**环境** — 独立 DSH profile、锁定版本、独立配置；密钥只从主机环境读取；使用 M5 专用测试数据库。

**前置** — 优先验证官方 Python SDK。运行标识、显式未知状态和可终止的硬超时先通过故障验证。线程等待超时不能终止实际生成，进程退出后也需区分未知结果与明确失败。子进程不得直接写主库。若 SDK 无法通过原运行标识取回结果，保留未知状态，由用户确认后处理，避免盲目重发。

### 01 锁定环境与人格载体

安装固定版本的 DSH，启用人物预设与记忆插件，确认能在无界面模式下启动并完成一轮问答。记录版本、插件清单、启动方式与资源占用。

**验收标准**

- 同一配置重复启动结果一致，版本与插件清单可复现。
- 无界面模式完成一轮问答，密钥与聊天正文不出现在日志中。
- 记录冷启动耗时与常驻内存，作为 M5 结论的数据。

### 02 实现大脑端口

在 Priestess 中增加 `dsh` 生成器：启动或复用 DSH 进程，把当前会话的近期消息转成一次请求，解析回复文本。超时、进程退出和协议错误都回落为「生成失败」，沿用现有重试入口。

**验收标准**

- 配置 `provider = dsh` 时，不需要修改会话、SSE 和设备动作代码。
- DSH 进程异常退出后自动重启或明确失败，原消息保留可重试。
- 生成超过配置上限时中断并记录失败，不产生半条回复。

### 03 对照测试

用同一段固定对话分别跑 DeepSeek 直连与 DSH，比较首段延迟、整段延迟、人格一致性和记忆召回。抽样评分避免只看平均延迟。

**验收标准**

- 记录两种实现的延迟分布与失败率，给出可接受的阈值。
- 人格输出抽样不出现明显的助手口吻或格式回归。
- 记忆召回至少覆盖一个跨会话事实，且能指出证据来源。

### 04 会话一致性

映射 DSH 会话与 Priestess 会话，验证同一 `client_message_id` 只产生一条回复，重启、断线和进程切换后不重复、不丢失。

**验收标准**

- 重复提交仅有一条 Priestess 回复。分别记录上游执行次数；未知结果场景须能查询原结果或阻止自动重发。
- 主机重启后，未完成的消息仍可继续生成，历史顺序不变。
- DSH 会话丢失时能降级为失败并提示重试，不静默吞消息。

### 05 结论与记录

汇总前三步数据，给出 go / no-go 判断与理由。

**验收标准**

- 结论包含版本、配置、复现步骤和已知限制，写入[验收记录](验收记录.md)。
- no-go 时说明放弃条件，M5 标记关闭，L1 继续生效。
- go 时列出切换默认生成器的前置条件与回滚方式。

## 边界与风险

- **运行时不依赖 DSH**：除 M5 通过并显式切换外，Priestess 不引入 Node 常驻进程。
- **单一真相源**：聊天历史、设备、动作仍只存 Priestess SQLite；DSH 会话只作为生成上下文。
- **社区插件隔离**：锁版本、限定 profile、只读访问，不把持有聊天历史的路径交给社区插件；插件供应链风险由使用者承担。
- **兼容性**：DSH 处于开发预览，接口和清单会变；升级必须重跑 M5 对照测试。
- **密钥**：DSH 与 Priestess 的密钥都只从主机环境读取，不写入配置仓库、数据库或日志。
