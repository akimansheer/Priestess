# 《DSH 接入对比与迭代评估》分析意见

分析对象：[DSH 接入对比与迭代评估.md](DSH接入对比与迭代评估.md)（2026-11-21，未提交）。
参照材料：[DSH 接入方案.md](DSH接入方案.md)、[DSH 终端接入方案.md](DSH终端接入方案.md)、[实现方案.md](实现方案.md)、[第一阶段加固切片.md](第一阶段加固切片.md)、[第二阶段开发切片.md](第二阶段开发切片.md)、`server/` 现有代码。
核查方式：读代码 + 在本机用 `.venv` 实测两个行为 + 复核文档里的外部链接与数字。

## 一、总体判断

结论方向成立：**现阶段不接入 DSH，先做 M1.5 与 M2**。文档把两条路线（生成器 / 终端）拆开取舍、给出分阶段门槛和「通过才继续」的交付条件，这个结构比原来的单份方案更适合执行。

但文档有两类问题：

1. **与同仓库其他文档互相矛盾**，M5 和「大脑端口」在两份方案里结论相反，主计划里根本没有 M5；
2. **把 DSH 接入的成本估低了**，原因是它按「加一个 provider 类」来估，而实际要动的是数据库约束、鉴权入口、任务状态机和单条消息查询——这些在现有代码里都有具体位置。

下面逐条给出依据。

## 二、文档说对的部分（已核对代码或官方材料）

| 文档判断 | 核查结果 |
| --- | --- |
| `server/app.py` 已接受 `Callable[[ReplyInput], str]`，由任务处理器调用 | 属实。`server/app.py:18`、`server/replies.py:96`，`ReplyInput` 见 `:19` |
| `server/__main__.py` 已按配置切换固定回复和 DeepSeek | 属实，`server/__main__.py:22-37` |
| Cordis 插件是 Node 进程内插件，不能当 Python 库导入 | 属实，官方与社区文档一致：插件按 `cordis.patch.yml` 的 row 装配，运行在宿主 Node 进程内 |
| 插件可以注册用户命令，命令结果直接给 UI、不经过模型 | 属实，官方 `CommandDefinition.handler` / `CommandResult` 语义如此 |
| SDK 有自己的持久会话与续接行为，不能据此推断跨进程恰好一次 | 属实，且比文档写的更强：SDK 服务端 README 原文有「Timeout is not rollback; clients must not retry automatically」，即官方明确不承诺重试安全 |
| 添加空的 `provider = dsh` 会让部署配置出现无法使用的选项 | 判断正确（用 argparse 报错或运行时异常都不如不给这个选项干净） |

## 三、需要修正的地方

### 1. M5 与「大脑端口」在三份文档里各说一套

| 位置 | 说法 |
| --- | --- |
| [DSH接入方案.md:44](DSH接入方案.md) | **M1.5 增加大脑端口**：`provider = fixed \| deepseek \| dsh`，`dsh` 先留空实现，成本约半天 |
| [DSH接入对比与迭代评估.md:21](DSH接入对比与迭代评估.md) | **不要**加空 `provider = dsh`，等有实际生成器再扩展 |
| [实现方案.md](实现方案.md) 的实施任务表 | 只有 M0–M4，**没有 M5** |
| [进度记录.md:9](进度记录.md) | 已记录「M5 评估 DSH 大脑」 |

评估文档明确推翻了方案文档的建议 1，但方案文档和切片没有同步修改，M5 也没进主计划表。这会直接导致两种执行偏差：按方案文档做的人会在 M1.5 加一个空分支；按主计划排期的人会认为 M5 不存在。

**建议**：改 `DSH接入方案.md` 的建议 1（把「加空 dsh 实现」改成「把 `generate` 定为端口，不加配置项」），并在 `实现方案.md` 的实施任务表补一行 M5（标注「可选，不阻塞」）。

### 2. `messages.source` 的枚举约束成本被低估

文档 [第 25 行](DSH接入对比与迭代评估.md) 说：「若来源用数据库枚举约束，届时以显式迁移新增……已存消息不需要为预留来源而改写。」

前半句对，后半句会误导：**问题不在已存消息的取值，而在 SQLite 改不了已有列的 CHECK 约束**。M1.5 的 [第一阶段加固切片.md:24](第一阶段加固切片.md) 计划把 source 定为 `web`/`qq`/`wechat`/`webhook` 四值，没有 `dsh`。本机实测（SQLite 3.45.1）：

```
ALTER TABLE t ADD CONSTRAINT x CHECK (s IN ('web','qq'))   → OperationalError: near "CONSTRAINT": syntax error
ALTER TABLE t ADD COLUMN s2 TEXT NOT NULL DEFAULT 'web' CHECK (s2 IN ('web','qq'))  → OK
```

即给 `messages` 这个核心表加值必须走整表重建（建新表、搬数据、删旧表、改名、重建 `UNIQUE(conversation_id, sequence)`、`UNIQUE(conversation_id, client_message_id)`、`one_reply_per_message` 三个索引，以及自引用的 `reply_to_message_id`）。这已经不是「一条显式迁移」，而是 M5 前的一次高风险手术。

**建议**（二选一，成本都远低于事后重建）：
- 版本 6 直接写 `CHECK (source IN ('web','qq','wechat','webhook','dsh'))`，多一个值几乎零成本；
- 或者 source 不加 CHECK，改由应用层校验（文档后半句已经提到这条路，但没把两者的成本差说清楚）。

### 3. 租约到期会静默丢弃回复，M5 的「只产生一条回复」现在无法验收

文档 [第 40 行](DSH接入对比与迭代评估.md) 要求 M5 用「稳定的运行标识查询原结果，或把结果标记为未知」。方向对，但现有代码两条都不具备。本机实测（缩短租约到 1 秒，生成耗时 2 秒）：

```
claimed attempt 1
生成完成后调用 finish()：
job:     {'status': 'running', 'attempts': 1, 'lease_expires_at': ...}   ← 仍是 running
message: {'status': 'running'}                                            ← 仍是 running
replies persisted: 0        ← 已生成的回复被丢弃
reply.failed events: 0      ← 没有任何失败事件
reclaimed: 2                ← 只能等下次轮询重新跑一遍模型
```

原因在 `server/replies.py:73-79`：`finish` 要求 `attempts` 相等且 `lease_expires_at > unixepoch()`，任一不满足就 `if not changed: return`，既不落库也不发事件。后果是模型被重复调用、用户端状态停在「正在回复」、日志里也没有痕迹。

DeepSeek 直连靠 `lease_seconds = generate.timeout + 30`（`server/__main__.py:33`）把生成时间框住，所以现在没暴露。但：

- DSH 生成器要拉起或复用 Node 进程，冷启动就可能吃掉几十秒，`timeout + 30` 这个算法不成立；
- 更关键的是 `run_worker` 用 `asyncio.to_thread(process_next, ...)` 串行等待（`server/replies.py:109-121`），**没有看门狗**：一次卡死的生成会让整个任务队列停摆，租约过期也不会终止那个线程，只能重启进程。

所以文档说的「运行标识」不是 M5 才需要的锦上添花，而是接 DSH 之前必须先有的东西，且当前 `jobs` 表只有 `attempts` / `lease_expires_at`，**没有放运行标识和「结果未知」状态的字段**。

**建议**：在评估文档的「复用现有生成器接口」一节补一句：接入任何进程外生成器前，需要先给任务加「运行标识 + 显式未知态 + 单任务硬超时」三件套，并把它作为 M5 的前置而不是 M5 的内容。

### 4. 终端方案要的「独立凭据」，后端目前发不出来

文档 [第 27 行](DSH接入对比与迭代评估.md) 说：「使用短时一次性绑定码换取独立、可撤销的凭据……插件通过受支持的 Priestess API 访问，不共享数据库路径或网页 Cookie。」这个安全边界是对的，但现有实现做不到：

- `server/devices.py:27-37` 的 `require_device` **只从 Cookie 读凭据**，没有任何 `Authorization` / header 认证路径；
- `server/devices.py:108-120` 的 `/devices/pair` 只 `set_cookie` 并返回 `{id, name, is_admin}`，**响应体里没有凭据本身**。也就是说，一个非浏览器客户端拿不到自己的凭据，只能去解析 `Set-Cookie` 头；
- `Cookie` 设的是 `samesite="strict"`、`httponly`，这套语义是为同源网页设计的，对插件进程没有意义。

**建议**：终端方案的 01 之前补一步「后端新增 header 凭据认证 + 配对接口可选返回一次性凭据」，并说明这属于对第一阶段接口的扩展而非重写。

### 5. 「按消息查询等待最终回复」没有对应接口

[DSH终端接入方案.md:26](DSH终端接入方案.md)（步骤 02）写「首版可按消息查询等待最终回复」，评估文档把它当作既定事实沿用，但现有端点里没有单条消息查询：

- `POST /api/messages` 返回 `202` + `message_id` + `status`（`server/messages.py:70-99`）；
- 能查到状态的只有 `GET /api/conversations/{id}/history`（返回整段历史，`server/messages.py:42`）和 `GET /api/actions/{action_id}`（只管设备动作，`server/actions.py:49`）。

终端要么轮询整个 history，要么订阅 `GET /api/events`。**建议**：明确二选一写进方案——要么新增 `GET /api/messages/{id}`（成本低，推荐），要么规定终端走 SSE 并用 `message_id` 过滤。现在这句话留了实现歧义。

### 6. DSH 终端到底算「设备」还是「渠道」，文档没答

文档第 23–27 行把终端接入和 M2 的渠道契约放在一起谈，但两者机制不同：

| | M2 渠道（QQ/微信） | DSH 终端 |
| --- | --- | --- |
| 绑定的东西 | 平台发送者 → 内部用户（`channel_bindings`） | 一个客户端 → 一台「设备」 |
| 权限模型 | 按渠道实例 + 已绑定发送者 | 现有 `devices` 表，管理端才有设备控制权 |
| 设备指令 | 需要额外解析 `/出现` | 直接调 `POST /api/devices/{id}/actions` |

而且 `server/actions.py:21` 只认 `is_admin`，非管理设备一律 403。DSH 终端若按普通设备配对上，**无法执行任何设备指令**；文档说的「设备控制作为独立权限」需要新的授权位，而现有 schema 里只有 `devices.is_admin` 一个布尔。

**建议**：在文档里明确一句「DSH 终端按设备接入，但需要独立的控制权限位（不是 is_admin）」，否则 03 的验收目标（「只有指定设备出现」）无从落地。

## 四、外部事实复核

| 文档内容 | 复核结果 |
| --- | --- |
| 引用 `deepseek-harness.github.io/deepseek-harness/en/reference/` | **该地址当前返回 HTTP 404**，无法按原链接复核；同站的 `/reference/architecture.md` 同样 404。建议改引具体子系统页或仓库 README |
| 引用 `packages/sdk/server/README.md` | 可访问（231 行），文中对 SDK 会话、重试、超时的描述与该 README 一致 |
| 本机安装版本 `0.2.2-rc.5` | **本机无法复核**。`dsh` 不在 PATH；`~/.dsh/profiles/node_modules` 为空目录；仅有的版本痕迹是桌面壳日志里的 `"version":"2.0.24-next"`（Electron 外壳，不是核心包版本）。建议记录复核命令（如 `dsh --version` 或桌面「关于」），因为 M5 01 的验收第一条就是「版本与插件清单可复现」 |
| awesome-dsh-plugins「36,924 条 / 22,269 作者 / 35,557 个 Cordis 插件」 | 与仓库当前 README **不一致**：现为 32,321 条 / 19,501 作者 / 31,102 个 Cordis 插件。可能是不同时间的快照，但文档没写截止日期，无法判断是哪天的数字；建议补「截至某日」 |
| 「官方市场尚未上线」 | 与 README 的「no first-party marketplace」一致 |

另注：社区反馈（搜索结果，未独立验证）称 0.2.2-rc.5 桌面版存在「自动更新后内部可选包仍停在旧版本、启动即崩」的问题。这与文档的风险条目「DSH 处于开发预览，接口和清单会变」方向一致，可以作为 M5 01 必须先锁版本再谈性能的旁证，但不宜作为结论依据。

## 五、结论该不该改

**结论不用改，但理由可以更强。**

文档给「先做 M1.5 和 M2」的第一个理由是「最划算」。更硬的依据在代码里：两份 DSH 方案的每一条验收都建立在「去重、权限、SSE 回归、迁移稳定」之上，而这些正是 M1.5 的内容，现在**一条都还没落地**——仓库里没有 `tests/`、没有 `conftest.py`，`server/requirements.txt` 里也没有 `pytest` 和 `httpx`（[第一阶段加固切片.md:9](第一阶段加固切片.md) 却要求「引入 pytest 和 httpx」），数据库仍是版本 5，事件没有裁剪，`/healthz` 只报 `schema_version`（`server/app.py:45-47`），没有文档要求的积压数和最后事件 ID。

也就是说：**现在接 DSH，连「重复请求只生成一次」这条验收都测不了**——没有自动化测试，也没有运行标识。顺序上的依赖是硬的，不只是性价比。

顺带一个小的执行缺口：M1.5 的 `requirements.txt` 没有随计划更新，`pytest`/`httpx` 缺位，这一步真开工时会卡在第一步。

## 六、建议的修改清单

按优先级排列，都落在文档层面，不改代码。

| 优先级 | 位置 | 动作 |
| --- | --- | --- |
| 高 | `DSH接入方案.md` 建议 1 | 删除「`dsh` 先留空实现」，与评估文档统一为「只固化端口，不加配置项」 |
| 高 | `实现方案.md` 实施任务表 | 补 M5 一行（可选、不阻塞、通过才切换默认生成器） |
| 高 | 评估文档第 25 行 | 把「届时以显式迁移新增」改成具体两种做法与成本，并提醒 SQLite 改 CHECK 需整表重建 |
| 高 | 评估文档「复用现有生成器接口」 | 补「运行标识 / 未知态 / 硬超时」三件套为接入前置，并指出 `jobs` 表缺字段 |
| 中 | 评估文档第 27 行 | 补「后端需新增 header 凭据认证，配对接口需可选返回凭据」 |
| 中 | `DSH终端接入方案.md` 步骤 02 | 明确等待回复的方式：新增单条消息查询接口，或规定走 SSE 过滤 |
| 中 | 评估文档第 23–27 行 | 明确 DSH 终端按「设备」接入，并需要独立于 `is_admin` 的控制权限位 |
| 低 | 全部外部引用 | 替换 404 链接；给生态数字加「截至某日」 |
| 低 | 本机版本说明 | 补上复核版本与插件清单的命令 |

## 七、方法与局限

- 代码结论来自通读 `server/` 全部 8 个模块与 `web/src`，并实测了租约丢弃与 SQLite CHECK 两处行为（脚本在本机临时目录运行，未触碰 `data/` 与 `config.toml`）。
- 未做：没有启动服务、没有跑 HTTP 层验证、没有安装 DSH 做任何原型。所有关于 DSH 行为的判断都来自官方 README 与文档站，未在本机复现。
- 本机没有可用的 `dsh` CLI，因此「0.2.2-rc.5 是否为本机实际版本」保持未确认。
