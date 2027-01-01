# 更新日志

## 1.0.1 — 2027-01-01

- **修复禁用插件后独立平台仍继续后台轮询**：
  - 在 `McBridge.terminate()` 中通过 `platform_manager.terminate_platform()` 自动停止所有运行中的 `minecraft_numen` 独立平台实例（保留配置文件中的 `enable` 开关不变），禁用插件后立刻停止 MCP 轮询、定时唤醒与 8766 公屏监听；
  - 在 `McBridge.initialize()` 中补充热重载 / 重新启用插件时的恢复逻辑（覆盖 `run_mode = auto` 与 `adapter`），重新启用插件后自动拉起配置中原本启用的 `minecraft_numen` 平台实例。

## 1.0.0 — 2027-01-01

- **独立平台适配器 `minecraft_numen` 与双模式协同**：
  - 新增 `core/` 共享无状态内核与 `adapter/` 原生平台适配器（`MinecraftNumenAdapter` / `MinecraftNumenEvent`），支持 `run_mode`（`auto` / `bridge` / `adapter`）防端口与 MCP 抢占冲突；
  - 切换 `run_mode = adapter` 时自动按借壳配置新建并启用 `minecraft_numen` 消息平台，25 项共享配置支持借壳面板与独立平台双向自动同步并热重载；修复 AstrBot 冷启动期间重复加载适配器的隐患。
- **多整合包 / 同名存档防串台（世界标签）**：
  - `pc/mc-chat.ps1` 自动识别整合包/版本目录名与 `latest.log` 中的单人存档/服务器地址并实时上报 `world_update`；
  - 注入消息（含定时唤醒）自动附带 `[MC·整合包 / 存档]` 标签、切档首条附带 `【世界切换】` 分界提示，并在 system prompt 注入【当前 Minecraft 世界】说明。
- **安全与可靠性加固**：
  - 公屏监听恢复可选 `chat_listen_token` 鉴权（`X-Bridge-Token` / `Authorization: Bearer`，`hmac.compare_digest`），非回环地址未设 Token 时在日志与 WebUI 面板显示安全警告；
  - 加固 MCP HTTP >= 400 校验、SSE 多行 `data:` 与 JSON-RPC `id` 匹配、`isError` 显式识别、`asyncio.Lock` 连接保护、修改配置热重启轮询与工具重拉；
  - `/say` 回复发回游戏前自动去 Markdown、按 200 字优先按标点分段、间隔 0.3s 发出，Lua 回执改用 `OK:` / `ERR:` 结构化前缀；
  - 修正去重 key（`(sender_key, raw_text)`）、毫秒内 `message_id` 碰撞（`mc-<ms>-<seq>`）、唤醒词冻结与纯唤醒判定、异步磁盘 I/O（`asyncio.to_thread`）、非 dict JSON 校验与重复动态日志；
  - PC 脚本改用 `.NET FileStream + StreamReader` 轮询，解决游戏重启日志轮转卡死与报错静默吞掉问题；
  - WebUI 面板新增「测试 MCP」「测试 /say」「一键生成预填 `mc-chat.ps1`」「一键创建/同步独立平台」、防重入锁、未保存离开提醒与各配置项模式适用标识。
- **定时唤醒与文档完善**：
  - 定时唤醒（`wake_interval_seconds`）与吞回复（`wake_swallow_reply`）移除「实验性功能」标识；默认定时唤醒提示词更新为「定时唤醒：在mc里去找点事做，不要干杵着。……」；
  - 清理 0.6.0 拆分遗留的 126 处未使用导入与死代码，补齐 `tests/test_bridge.py` 自动化测试（33 项用例）；
  - 完善 `README.md`、`LICENSE`、`DISCLAIMER.md` 与 `metadata.yaml`（同步 `PLUGIN_VERSION = 1.0.0`，补全 Antigravity 协作贡献说明与跨平台记忆互通排障指南）。

## 0.6.2 — 2027-01-01

- 定时唤醒默认提示词改为：「定时唤醒：去做点什么，不要干杵着。若之前已有命令或目标，则继续遵循。」
- `wake_swallow_reply` 默认值改为关，并标注为【实验性功能】。
- 作者署名收为 `TheMountain233`（去掉共同作者 Hikari）；README / DISCLAIMER 补上 Gemini 的贡献（WebUI 面板与 logo 设计）。

## 0.6.1 — 2027-01-01

- 修复 0.6.0 拆分后事件钩子失效：`@filter` 装饰的钩子（`on_mc_llm_request`、`_forward_to_game`、`_friend_qq_to_mc`）必须放在入口模块 `main.py` 里——AstrBot 按 `handler_module_path` 在 `star_map` 里找插件，拆到子模块（`...inject`）后这些 handler 会查不到插件而被过滤掉，表现为游戏里的话又在 QQ 里回、现场提示词也没加上。现在钩子留在 `main.py`，实际逻辑仍在 `inject.py` 里，钩子只做转发。

## 0.6.0 — 2027-01-01

- 拆分 main.py：常量 → `constants.py`；MCP 连接/轮询/工具注册 → `mcp_client.py`（McpMixin）；公屏监听 → `chat_listener.py`（ChatListenerMixin）；注入/定时唤醒/回复说回游戏/现场提示 → `inject.py`（InjectMixin）；面板 API → `panel_api.py`（PanelApiMixin）。`main.py` 只留类本体、生命周期和配置读取小工具。行为不变。
- WebUI 桥接面板由 Gemini 重新设计（像素小图标、深浅色切换、状态卡片、字数统计等）；状态轮询在页面不可见（切标签 / 最小化 / 手机切后台）时暂停，回来立刻补一次再继续；面板右下角会显示「页面不可见，已暂停刷新」。
- 新 `logo.png` 由 Gemini 设计，后续缩成 256×256。

## 0.5.10 — 2026-12-27

- 新增 `wake_swallow_reply`（默认开，面板可改）：定时唤醒那一轮的回复是否吞掉。关掉后跟普通说话一样把回复说进游戏。
- 收紧吞回复：只有「纯定时唤醒」那一轮才吞；要是这一轮里混进了玩家的真话（被防抖并到一起），照常回复，不再把聊天回复一起吞掉。


## 0.5.9 — 2026-12-27

- 定时唤醒默认提示词改为：「定时唤醒：去做点什么。若之前已有命令或目标，则继续遵循。」
- 同步 `PLUGIN_VERSION` 常量与 `metadata.yaml`（此前停在 0.5.7，面板显示版本对不上）。
- README 按 0.5.9 现状更新（MC 群会话标实验性且默认关、定时唤醒、现场提示词、陪伴插件联动说明）。

## 0.5.8 — 2026-12-27

- `mc_group_enabled` 在配置说明与 WebUI 面板标注为【实验性功能】。

## 0.5.7 — 2026-12-27

- 新增 `wake_prompt`（面板可改，留空用内置默认）：定时唤醒注入的那条消息正文。

## 0.5.6 — 2026-12-27

- 强化 MC 群会话的【Minecraft 现场】默认提示：说明消息来自 MC 桥接（玩家名=游戏里的玩家，mc:server/系统行=游戏系统消息、定时唤醒），工具结果会回到这个窗口。
- 新增 `mc_scene_prompt`（可在面板编辑，留空用内置默认）：MC 群窗口每轮请求追加这段提示词。

## 0.5.5 — 2026-12-27

- `mc_group_enabled` 默认值改为关（仍可在面板/配置里打开）。
- 新增 `wake_interval_seconds`（默认 0）：大于 0 时每隔这么多秒注入一条「定时唤醒」消息，正常走一轮（能看、能用工具），但这一轮的回复会被吞掉，不进游戏公屏、也不回 QQ。

## 0.5.4 — 2026-12-27

- 回退 0.5.3：只设 `is_wake` 时，假群过不了陪伴插件那套群聊身份校验，消息没人接、直接没回话。恢复为 `is_wake` + `is_at_or_wake_command` 双开（必醒、必进回复管线）。

## 0.5.3 — 2026-12-27

- MC 群会话注入只设 `is_wake=True`，不再设 `is_at_or_wake_command=True`：每条游戏里的话仍会唤醒进入管线，但不再冒充被 @，群聊防抖与 laya 判断照常走。

## 0.5.2 — 2026-12-27

- 新增 `on_llm_request` 钩子：MC 群窗口的请求自动往 system prompt 追加「Minecraft 现场」提示，说明人就在游戏里、公屏/私聊的话就是这个窗口，并鼓励直接用 `numen_look` / `numen_lua` 真正动手，而不是只口头描述。

## 0.5.1 — 2026-12-27

- 修复重复注入：同一句话在 8 秒内被公屏监听和 Numen `<query>` 轮询各送一次时只算一条，另一条记 `dup` 拦下。
- 丢弃 Numen 的转述行（形如 `你 → Hikari：…`），不再当成系统消息 `mc:server` 再进一次群。

## 0.5.0 — 2026-12-27

- 新增 **MC 群会话**（`mc_group_enabled`，默认开；`mc_group_id`，默认 `mc`）：游戏里的话单独进一个群窗口（`<平台>:GroupMessage:<mc_group_id>`），不再混进 QQ 私聊。
  - 每条带发言人身份：主人=主人 QQ，`friend_bindings` 里的好友=其 QQ，认不出的用 `mc:<名字>`，系统行用 `mc:server`。
  - 群会话模式下公屏每条实时进群，不攒批；`public_flush_seconds` 只对旧的旁观缓冲模式有意义。
  - 群聊唤醒门槛对游戏来的话直接放行（`is_at_or_wake_command`，当成被点名），每次必醒；醒了回不回仍按语境判断。
  - `_forward_to_game` 照旧只看 `mc-` 前缀，群会话里主人的话、旁观的别人、Numen 的 `<query>` 回复都 `/say` 回去；QQ 私聊的回复不再被念进游戏（0.4.4 起）。
  - 关掉 `mc_group_enabled` 退回旧行为（假私聊 + 旁观攒批）。

## 0.4.6 — 2026-12-27

- `mc-chat.ps1` 退回 0.4.3 原逻辑（只认 `[CHAT]` 行、`$Url` 原样），只保留编码修复（ps1 UTF-8 BOM + 控制台 UTF-8、bat `chcp 65001`、vbs UTF-16LE）。

## 0.4.5 — 2026-12-27

- 去掉 `/mc/chat` 的令牌校验（`chat_listen_token` 整个移除，面板/脚本 `$Token` 也删）：太麻烦；`chat_listen_host` 默认仍是 `127.0.0.1`，只有本机脚本连得上，需要跨机器时再改 `0.0.0.0` 并自行加防火墙。
- 修 PowerShell 中文乱码：`mc-chat.ps1` 改存带 BOM 的 UTF-8 并设控制台 UTF-8 输出，`双击启动.bat` 加 `chcp 65001`，`双击启动-隐藏.vbs` 改 UTF-16LE（BOM）。

## 0.4.4 — 2026-12-27

- 安全：`/mc/chat` 公屏监听加令牌校验（请求头 `X-Bridge-Token` 或 `Authorization: Bearer`，不对一律 401），`chat_listen_host` 默认从 `0.0.0.0` 改为 `127.0.0.1`；`chat_listen_token` 留空会在启动时自动生成并写回配置。PC 端 `mc-chat.ps1` 同步加 `$Token`。
- 收口：工具返回的图片改存 `data/plugin_data/astrbot_plugin_mc_numen_bridge/images/`，顺手清掉超过 24 小时或第 200 张之后的旧图。
- logo 换成 256×256。

## 0.4.3 — 2026-12-26

- 好友互通改成单向单面：QQ 好友私聊不再自动 `/say` 念到公屏，只在 QQ 里当对话接；公屏里对照表玩家说的话也不再自动私聊转发回他。
- 去掉对照表好友私聊的重复注入（同一句不再被处理两遍）；README / 配置说明 / 面板文案同步改为「好友私聊接入（单向）」。

## 0.4.2 — 2026-12-26

- QQ 好友私聊转进来时按好友本人身份（sender_id/sender_name）进对话，不再冒用主人账号，免得把他的话算到山山头上。

## 0.4.1 — 2026-12-26

- QQ 好友私聊转进公屏后，再把这条递进对话管线，让光能真的回他一句，而不是只机械复读。

## 0.4.0 — 2026-12-26

- 新增 **QQ 好友互通**（默认关）：`friend_bridge_enabled` + `friend_bindings` 对照表（一行一条 `QQ号 = MC 名`，最多 20 条，默认空）。
  - 公屏里对照表内的 MC 玩家说话 → 以「〔MC〕名字: 内容」私聊转给对应 QQ。
  - 对照表内的 QQ 发来私聊 → 用 `/say` 以「(MC 名) 内容」说进游戏，并停止这条消息走回复。
  - 20 秒回声窗口：刚由我转出去的话不会被当成新消息再转回来。
- 桥接面板增加互通开关和对照表输入框；状态面板显示是否启用与条数。
- 配置项默认值保持空，不含任何个人信息。

## 0.3.2 — 2026-12-26

- 公屏回声过滤：识别 `[名字] 内容` 形式的 `/say` 输出行，若名字等于 `self_mc_name` 直接丢弃，不再当旁观塞回来。

## 0.3.1 — 2026-12-26

- 新增配置 `say_mode`（默认 `command`）：回复优先用 Minecraft `/say` 发到服务器公屏，所有玩家可见；失败自动回退到 Numen `say`。设为 `tool` 则只用 Numen say（仅主人客户端可见）。
- 面板增加 `say_mode` 下拉；保存时校验取值只能是 command / tool。

## 0.3.0 — 2026-12-26

- 把 Numen MCP 的工具（Lua、Look、Skill、ApiSearch、Memory、TodoWrite 等）注册成 AstrBot LLM 工具，名字带 `numen_` 前缀；`companion` 参数自动填当前同伴，不用手传。
- 插件自用的 `get_events` / `say` 不重复注册。
- Look 等返回的图片会存到 `data/temp/numen_*` 并回路径。
- 断线重连后会重新注册工具；插件卸载时撤掉这些工具。

## 0.2.9 — 2026-12-26

- `metadata.yaml` 的 `repo` 填为 https://github.com/TheMountain233/astrbot_plugin_mc_numen_bridge；README 顶部补仓库链接。

## 0.2.8 — 2026-12-26

- 署名改为共同作者：`Hikari & TheMountain233（AI 生成）`（metadata.yaml 的 author、LICENSE 版权人、插件注册作者）。

## 0.2.7 — 2026-12-26

- 隐私修复：`_conf_schema.json` 里 `companion_name`、`owner_qq`、`bot_self_id`、`platform_id`、`self_mc_name` 的 default 原来带了维护者本人的值，现已全部清空；`main.py` 里的 DEFAULTS 同步清空并去掉写死的 `Hikari` 回退。
- `owner_mc_name` 的提示更正为"留空则一条都不认"。
- `companion_name` 未填时不再空着轮询 `get_events`，只记一条警告。
- README 默认值表、示例地址同步脱敏。

## 0.2.6 — 2026-12-26

- 发布准备：补 `LICENSE`（MIT）、`.gitignore`（忽略 `__pycache__`、`*.bak`、`mcp_server.json`、`*_config.json` 等含密钥或本机配置的文件）、`requirements.txt`（无额外依赖说明）。
- 清理 `metadata.yaml.bak`、`__pycache__`。

## 0.2.5 — 2026-12-26

- 插件包名从 `astrbot_plugin_mc_bridge` 改为 `astrbot_plugin_mc_numen_bridge`（目录名、metadata.yaml 的 `name`、面板接口前缀一并改；display_name 保持「MC星灵桥-Numen」）。
- 配置文件迁移：`data/config/astrbot_plugin_mc_numen_bridge_config.json`（从旧名复制而来）。
- README 同步新路径、新接口地址，并更正 `<query>` 留空时的行为说明（留空一律不认）。

## 0.2.4 — 2026-12-26

- 修复面板读不到数据（Failed to fetch）：面板改为通过 AstrBot 页面桥（`/api/plugin/page/bridge-sdk.js`）请求，不再直接 fetch；桥不可用时退回 `/api/plug/...`。
- 面板从只读改为可编辑：可直接改全部配置项并「保存并应用」。
- 新增接口：`GET/POST /api/plug/astrbot_plugin_mc_numen_bridge/page/config`；原 status/buffer 改到 `page/` 前缀下。
- 保存时做校验（整数范围、字符串长度）；公屏端口/开关改动会立即重启监听；MCP 地址/令牌改动会自动重连；令牌不回显，留空表示不改，填 `__CLEAR__` 清除。

## 0.2.3 — 2026-12-26

- 新增 WebUI 面板（`pages/桥接面板/index.html`）：在 AstrBot 插件详情里即可打开，看 MCP 连接、公屏监听端口、缓冲、最近动态，5 秒自动刷新。
- 新增面板 API：`GET /api/plug/astrbot_plugin_mc_numen_bridge/status`、`GET /api/plug/astrbot_plugin_mc_numen_bridge/buffer`（只读）。
- 插件内部保留 30 条最近动态，供面板查看。

## 0.2.2 — 2026-12-26

- 安全收紧：`owner_mc_name` 留空时不再"谁说的都算主人"，改为一条 `<query>` 也不认（并记一条警告日志）。要用就先在配置里填上自己的 MC 名。

## 0.2.1 — 2026-12-26

- 修复：MCP `<query>` 之前不核对发言人，任何人直接对同伴说话都可能被当成主人。现在按 `from="player@… (名字)"` 核对 `owner_mc_name`，对不上的丢弃并记日志；自己说的（`self_mc_name`）也跳过。
- `owner_mc_name` 留空时退化为不筛选（建议填上）。

## 0.2.0 — 2026-12-26

- 整理为可发布版本：补全 `metadata.yaml`、`_conf_schema.json`、`README.md`、`CHANGELOG.md`、`DISCLAIMER.md`。
- 配置全部迁移到 AstrBot 插件配置（WebUI 可改），不再读取 `plugin_data/` 下手写的 `config.json`。
  - 新增配置项：`mcp_server_name`、`mcp_url`、`mcp_auth_token`、`companion_name`、`owner_qq`、`bot_self_id`、`platform_id`、`poll_wait_seconds`、`backoff_seconds`、`chat_listen_host`、`owner_mc_name`、`self_mc_name`、`max_buffer`、`public_flush_seconds`。
  - `data/mcp_server.json` 仍作为默认来源；填了 `mcp_url` / `mcp_auth_token` 时优先用配置项。
- 公屏监听：
  - 支持整行推送 `{"line": "..."}`，同时兼容旧的 `name`/`text` 格式。
  - 会自动丢掉 `Hikari: ...` 形式里自己的发言（之前会把公屏上自己的话当系统消息捡回来）。
  - 支持按 `public_flush_seconds` 周期性投递公屏旁观内容（0 关闭）。
- 数据目录改为通过 `get_astrbot_data_path()` 读取，便于在不同环境下部署。
- 附带 PC 端公屏脚本 `pc/mc-chat.ps1` 与两个双击启动器（bat / vbs）。
- 标注 AI 生成声明与免责声明。

## 0.1.0 — 2026-12-25

- 初版：后台长轮询 Numen MCP `get_events`，把主人的话注入私聊消息管线，回复用 `say` 说回游戏。
- 可选开放 8766 端口收 PC 端脚本 POST 的公屏行。
- 带 `mc-` 前缀的消息可被「我会牢牢记住你」识别为 `minecraft` 来源。
