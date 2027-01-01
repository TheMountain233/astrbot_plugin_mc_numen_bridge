# MC星灵桥-Numen

仓库：https://github.com/TheMountain233/astrbot_plugin_mc_numen_bridge

把 Minecraft 里的对话接进 AstrBot 回复管线。配合 [Numen（言出法随）](https://github.com/Dwinovo/minecraft-numen) 模组的 MCP 服务器使用：游戏里对同伴说的话会进入 AstrBot，走正常的回复流程；回复再由 Numen 的 `say` 说回游戏。

此外还有一个可选的**公屏监听**：PC 端脚本读取 Minecraft 日志里的 `[CHAT]` 行，POST 给插件，用来收集公共频道的发言与非玩家消息（进服、退出、死亡、成就、服务器公告等）。

> **AI 生成声明**：本插件代码、文档与脚本由 AI（DeepSeek）生成，WebUI 面板与 logo 由 Gemini 设计，并经使用者实际测试与调整。请阅读 [DISCLAIMER.md](DISCLAIMER.md) 后再使用、修改或分发。

---

## 许可证

MIT © TheMountain233，见 [LICENSE](LICENSE)。`mcp_server.json`、`*_config.json` 里有令牌和本机设置，已在 `.gitignore` 里排除，不要提交。

---

## 文件结构

| 文件 | 内容 |
| --- | --- |
| `main.py` | 插件类本体、生命周期（启动/停止）、双模式协同（`run_mode`）、`@filter` 事件钩子（必须留在入口模块，AstrBot 按 handler 所在模块路径找插件） |
| `constants.py` | 默认配置、提示词、正则、面板字段表 |
| `core/` | 两种模式复用的无状态内核：`chat_parser.py`（日志/`<query>`解析）、`dedup.py`（8 秒去重与 `mc-<ms>-<seq>` 生成）、`say_service.py`（清洗/分段/Lua `/say` 回执解析）、`utils.py`（鉴权/回环判断/跨平台无冒号 ID 清洗/好友表解析） |
| `adapter/` | 可选独立平台适配器：`mc_adapter.py`（`@register_platform_adapter("minecraft_numen")`）与 `mc_event.py`（原生事件发送与唤醒吞回复） |
| `mcp_client.py` | `McpMixin`：Numen MCP 连接、长轮询、`numen_*` 工具注册 |
| `chat_listener.py` | `ChatListenerMixin`：公屏监听 HTTP 入口与旁观缓冲投递 |
| `inject.py` | `InjectMixin`：消息注入、定时唤醒、回复说回游戏、现场提示词 |
| `panel_api.py` | `PanelApiMixin`：WebUI 桥接面板的状态 / 配置 / 诊断 / 脚本生成 API |
| `pages/桥接面板/index.html` | WebUI 面板页面 |
| `pc/` | 公屏监听用的 PowerShell 脚本与启动器 |

## 两种运行模式（按需二选一）

插件内置双模式，通过 `run_mode`（默认 `auto`）自动防端口（8766）与 MCP `get_events` 抢占冲突：

| 模式 | 适用人群 | 工作方式 |
| --- | --- | --- |
| **借壳桥接模式**（原有模式，零迁移成本） | 想把 MC 对话和 QQ 私聊直接合在同一个会话里的用户 | 复用已有 QQ/OneBot 平台实例注入消息；默认不启用 `minecraft_numen` 适配器时自动运行 |
| **独立平台适配器 `minecraft_numen`**（可选） | 没有 QQ、或想把 Minecraft 作为独立原生消息平台接入的用户 | 在 AstrBot WebUI **消息平台 → 新增适配器** 中添加 `Minecraft (Numen)`；启用后 `run_mode=auto` 会自动暂停借壳轮询与 8766 监听，由原生适配器接管，WebUI 桥接面板自动切为监控该适配器 |

## 功能

- **MCP 长轮询**：后台持续向 Numen MCP 服务器调用 `get_events`，把游戏里主人对同伴说的话变成一条 AstrBot 消息（`message_id` 以 `mc-` 开头）。
- **独立原生平台适配器（可选）**：注册 `minecraft_numen` 平台，支持 `private`（私聊，推荐配合跨平台账号关联）和 `group`（公屏群聊）两种 `session_mode`，原生支持 `send_by_session()` 主动发消息到游戏，用户 ID 自动清洗不含 `:` / 空格。
- **MC 群会话（借壳模式实验性功能，默认关）**：打开 `mc_group_enabled` 后，游戏里的话单独进一个群窗口（`<平台>:GroupMessage:<mc_group_id>`，群号默认 `mc`，只是个本地标识），不再混进 QQ 私聊。每条都带发言人身份：主人是主人的 QQ，`friend_bindings` 对照表里的好友用他的 QQ，认不出的用 `mc:名字`，系统行是 `mc:server`。注入时同时设 `is_wake` 与 `is_at_or_wake_command`（当成被点名），每次必醒；醒了回不回还是按当时语境判断。属于实验性功能，行为可能随版本调整；这个假群没有真实的 OneBot 信封，陪伴插件那类按原生群校验的模块会把它挡掉。关着时退回旧做法：当主人的假私聊塞进私聊窗口，旁观那批仍按 `public_flush_seconds` 攒着送。
- **定时唤醒（可选）**：`wake_interval_seconds > 0` 时，每隔这么久往会话里注入一条唤醒消息（内容可用 `wake_prompt` 自定义）。这一轮会正常跑起来（能看、能用工具），回复是否发出去由 `wake_swallow_reply` 决定（【实验性功能】，默认关＝照常说进游戏）；这一轮里若混进了玩家的真话（被防抖并到一起），则不吞、照常回复。
- **现场提示词**：MC 群窗口及 `minecraft_numen` 原生平台窗口的每轮请求都会往 system prompt 里追加一段「【Minecraft 现场】」提示（说明消息来自 MC 桥接、`mc:server`/`mc_server` 是系统行、工具结果会回到窗口），可用 `mc_scene_prompt` 整段替换。
- **回复原路返回**：借壳模式经 `on_decorating_result` 截下回复文本，独立平台模式经 `MinecraftNumenEvent.send()` 直接发回，默认用 `/say` 说回游戏公屏（`say_mode=command`，失败自动回退 Numen `say`），超长自动清洗并按 200 字分段。
- **公屏监听（可关）**：开一个 HTTP 端口，收 PC 端脚本推来的公屏行。群会话模式下每条实时进群、带发言人（不攒批）；私聊模式下为旁观缓冲：别人的话和系统消息先攒着，主人开口时一起带上，或按间隔单独投递。自己 `/say` 出去的行按 `[名字] 内容` 识别并丢弃，不会自己捡回来。
- **QQ 好友私聊接入（借壳模式，可关，单向）**：`friend_bridge_enabled` 打开后，`friend_bindings` 对照表里的 QQ 发来私聊，会以该 QQ 本人的身份当作对话接入，我在 QQ 里正常回；不会把内容自动 `/say` 到 MC 公屏，也不会把公屏里那位玩家的发言转回 QQ。
- **记忆插件友好**：两种模式注入的消息均带 `mc-<毫秒>-<序号>` 前缀，「我会牢牢记住你」插件的来源标记会把它们归为 `minecraft`。

## 依赖

- AstrBot（在 4.30.5 环境下测试）
- 一个可用的 MCP 客户端配置（见下）
- Numen 模组在游戏里运行，MCP 服务器监听中（默认 `http://<电脑IP>:8765/mcp`）
- 公屏监听需要：Windows + PowerShell（脚本已随插件放在 `pc/`）、Node.js 不需要

## 安装

1. 把本目录放进 `AstrBot/data/plugins/astrbot_plugin_mc_numen_bridge/`（或用 WebUI 上传 zip 安装）。
2. 在 AstrBot WebUI 的 **插件管理** 里确认插件已加载。
3. 在 WebUI 的 **插件配置**（或配置文件）中填写下面的配置项。
4. 让 AstrBot 能连上 Numen 的 MCP 服务器（两种方式任选其一）：
   - **插件配置**：填 `mcp_url` 和 `mcp_auth_token`；
   - **mcp_server.json**：在 `AstrBot/data/mcp_server.json` 的 `mcpServers` 下加一个条目，名字是 `mcp_server_name`（默认 `numen`）：

     ```json
     {
       "mcpServers": {
         "numen": {
           "url": "http://<电脑IP>:8765/mcp",
           "headers": { "Authorization": "Bearer <令牌>" },
           "transport": "streamable_http",
           "active": true
         }
       }
     }
     ```

   > 令牌在游戏里由主人执行 `/numen token create brain` 获得，只打印一次。
   > 如果 AstrBot 跑在另一台机器上，`127.0.0.1` 是连不到电脑的，要填电脑的局域网 IP，并确认 Numen 的 MCP 监听地址允许外部访问。

## WebUI 面板

插件自带一个状态 + 配置页面：在 AstrBot 的 **插件管理 → MC 桥（Numen）** 详情里点「桥接面板」即可打开（文件是 `pages/桥接面板/index.html`，AstrBot 会自动发现；包名 `astrbot_plugin_mc_numen_bridge`）。

- **状态**：MCP 是否连上、同伴名、主人 MC 名是否已填、公屏监听端口、缓冲条数、旁观投递间隔、轮询等待、最近 30 条动态，每 5 秒自动刷新。
- **配置**：页面上可以直接改全部配置项并「保存并应用」（写入插件配置；公屏端口/开关改动立刻重启监听；MCP 地址/令牌改动自动重连；令牌不回显，留空不改，填 `__CLEAR__` 清除）。

页面通过 AstrBot 的页面桥（`/api/plugin/page/bridge-sdk.js`）访问接口，嵌在面板里拿不到 cookie 也能用；直接打开时退回 `/api/plug` 路由：

- `GET  /api/plug/astrbot_plugin_mc_numen_bridge/page/status`
- `GET  /api/plug/astrbot_plugin_mc_numen_bridge/page/buffer`
- `GET  /api/plug/astrbot_plugin_mc_numen_bridge/page/config`
- `POST /api/plug/astrbot_plugin_mc_numen_bridge/page/config`

字段含义与 `_conf_schema.json` 一致。


## LLM 工具（Numen MCP）

插件会把 Numen MCP 的工具逐个注册成 AstrBot 的 LLM 工具（`numen_` 前缀），这样在 QQ / 网页对话里也能直接让游戏里的角色动起来：

- `numen_lua`：跑一段 Lua 5.2 程序，调用 Minecraft 的 API 做任何事（走、挖、放、战斗、用背包……）
- `numen_look`：看世界（返回文字 + 一张截图，截图存 `data/plugin_data/astrbot_plugin_mc_numen_bridge/images/numen_look_*.png`）
- `numen_skill` / `numen_apisearch`：查技能和 API 文档
- `numen_memory` / `numen_todowrite` / `numen_sendmessage` / `numen_readmessages` / `numen_listcontacts` / `numen_guide`
- `numen_list_companions` / `numen_create_companion` / `numen_delete_companion`（后两个会召唤/永久删除同伴，谨慎使用）

`companion` 参数由插件自动填当前配置的同伴名，不用手传；`get_events` / `say` 这两个插件自己用，不重复注册。

## 配置项

全部插件配置项位于 `_conf_schema.json`（也可在 WebUI「桥接面板」直接修改）。各配置项在双模式下的同步规则非常直观：

- **双模式自动同步（25 项）**：在 WebUI「桥接面板」保存，或到 AstrBot「消息平台 → `minecraft_numen`」修改，**两边会自动双向同步并热重载生效**（`mc_group_enabled` 自动映射为独立平台的 `session_mode = group / private`）。切 `run_mode = adapter` 时如尚未添加 `minecraft_numen` 消息平台，还会自动按当前配置一键新建并启用。
- **仅借壳 · 独立免填（5 项）**：仅借壳 QQ/OneBot 时需要（`owner_qq`、`bot_self_id`、`platform_id`、`friend_bridge_enabled`、`friend_bindings`）；独立平台模式无需填写。

| 键 | 类型 | 默认 | 适用模式 | 说明 |
|---|---|---|---|---|
| `run_mode` | string | `auto` | **双模式控制** | 运行模式：`auto`（检测到已启用 `minecraft_numen` 时自动让出，否则跑借壳桥接）、`bridge`（强制借壳桥接）、`adapter`（切为独立平台，未建时自动按当前配置新增并启用 `minecraft_numen`） |
| `mcp_server_name` | string | `numen` | **双模式自动同步** | `mcp_server.json` 里 Numen 条目的名字 |
| `mcp_url` | string | 空 | **双模式自动同步** | 可选，直接覆盖 MCP 地址 |
| `mcp_auth_token` | string | 空 | **双模式自动同步** | 可选，直接覆盖令牌（敏感信息） |
| `companion_name` | string | 空（必填） | **双模式自动同步** | 要驱动的 Numen 同伴名或 id |
| `owner_qq` | string | 空 | 仅借壳（独立免填） | 主人的 QQ 号；借壳模式下游戏里的话以这个账号的私聊身份注入 |
| `bot_self_id` | string | 空 | 仅借壳（独立免填） | 机器人的 QQ 号（OneBot self_id） |
| `platform_id` | string | 空（必填） | 仅借壳（独立免填） | 借壳目标 QQ 平台适配器 id（如 `default`） |
| `poll_wait_seconds` | int | `20` | **双模式自动同步** | 每轮 `get_events` 最多等多久；有动静立刻返回 |
| `backoff_seconds` | int | `5` | **双模式自动同步** | 轮询断了之后的重连间隔 |
| `chat_listen_enabled` | bool | `true` | **双模式自动同步** | 是否开公屏监听端口 |
| `chat_listen_host` | string | `127.0.0.1` | **双模式自动同步** | 监听地址；默认只听本机。PC 在另一台机器上时改成 `0.0.0.0` 或本机局域网 IP（强烈建议配合 `chat_listen_token` 使用） |
| `chat_listen_port` | int | `8766` | **双模式自动同步** | 监听端口 |
| `chat_listen_token` | string | 空 | **双模式自动同步** | 可选公屏监听鉴权令牌；留空不校验（适合本机 127.0.0.1），填写后 `/mc/chat` 需带 `X-Bridge-Token` 或 `Authorization: Bearer` 请求头 |
| `mc_group_enabled` | bool | `false` | **双模式自动同步** | 【实验性功能】借壳控制 MC 假群开关，独立平台自动双向映射 `session_mode`（开=`group`，关=`private`）。**注意**：选群会话时记忆与 QQ 私聊隔离，想与 QQ 互通请保持关闭（`private`） |
| `mc_group_id` | string | `mc` | **双模式自动同步** | MC 群会话的本地群标识（会话形如 `<平台>:GroupMessage:<这个值>`），别填真实 QQ 群号（独立平台默认 `mc_world`） |
| `friend_bridge_enabled` | bool | `false` | 仅借壳（独立免填） | 打开后启用 QQ 好友私聊接入：对照表里的 QQ 发来私聊会以本人身份进对话，只在 QQ 里回，不自动转公屏 |
| `friend_bindings` | string | 空 | 仅借壳（独立免填） | 好友对照表，一行一条 `QQ号 = MC 名`，最多 20 条。对照表按个人填，仓库里默认留空 |
| `say_mode` | string | `command` | **双模式自动同步** | 回复怎么说进游戏：`command` 用 `/say` 发真公屏（所有人可见，需要 OP；Numen command 权限为 ask 时会先问主人），失败自动回退 `tool`（Numen say，仅主人可见） |
| `owner_mc_name` | string | 空（必填） | **双模式自动同步** | **必填**。主人在 MC 里的名字；MCP `<query>` 和私聊模式只认这个名字说的话，留空则不识别主人（开启群会话后，公屏发言仍会以玩家名/系统身份进入群窗口） |
| `self_mc_name` | string | 空 | **双模式自动同步** | 我在 MC 里的名字；自己说的话会被丢掉 |
| `max_buffer` | int | `40` | **双模式自动同步** | 公屏旁观缓冲最多存多少行（仅私聊模式生效） |
| `public_flush_seconds` | int | `30` | **双模式自动同步** | 大于 0 时每隔这么久把旁观内容单独投递一次；`0` 关闭，只在主人说话时附带（仅私聊模式生效） |
| `wake_interval_seconds` | int | `0` | **双模式自动同步** | 【实验性功能】定时唤醒间隔（秒）；`0` 关闭。大于 0 时每隔这么久注入一条唤醒消息 |
| `wake_prompt` | string | 空 | **双模式自动同步** | 定时唤醒注入的消息正文；留空用内置默认「定时唤醒：在mc里去找点事做，不要干杵着。若之前已有命令或目标，则继续遵循；若本轮调用工具做了具体行动，回复里用一两句话简短交代做了什么与结果。」 |
| `wake_swallow_reply` | bool | `false` | **双模式自动同步** | 【实验性功能】定时唤醒那一轮是否吞掉回复：开=不发出去（只是醒着动一动）；关=跟普通说话一样把回复说进游戏。该轮混进玩家真话时不吞 |
| `mc_scene_prompt` | string | 空 | **双模式自动同步** | MC 群窗口与独立平台追加的 system prompt 提示词；留空用内置的【Minecraft 现场】提示 |
| `world_tag_enabled` | bool | `true` | **双模式自动同步** | 是否启用整合包/存档世界标签：开启后在每条注入消息前自动附带 `[MC·整合包 / 存档]`（切档首条带 `【世界切换】` 分界），并在 `system_prompt` 注入【当前 Minecraft 世界】防串台说明 |
| `world_pack_name` | string | 空 | **双模式自动同步** | 可选覆盖整合包名/别名（留空则自动使用 PC 脚本上报的版本/实例目录名） |
| `world_name` | string | 空 | **双模式自动同步** | 可选覆盖当前存档/服务器名（留空则自动使用 PC 脚本从 `latest.log` 识别的单人存档名或多人服务器地址） |

> 提示：`public_flush_seconds > 0` 会周期性触发模型调用，注意花费；这一条只在私聊旁观缓冲模式里起作用（借壳关 `mc_group_enabled` 或独立平台 `session_mode=private`），群会话模式下公屏每条都直接进群。

## 公屏监听脚本

`pc/` 目录里有三个文件：

- `mc-chat.ps1`：主脚本，基于 `.NET FileStream + StreamReader` 持续跟踪 `logs\latest.log`（支持游戏重启后的日志轮转/截断自动重开，单实例互斥防双开，失败带时间戳提示并指数退避），把 `[CHAT]` 行 POST 到 `http://<AstrBot 所在机器 IP>:端口/mc/chat`（默认只监听 `127.0.0.1`，支持可选 `$Token` 鉴权）。也可直接在 WebUI 面板中一键下载已预填地址、端口与令牌的脚本。
- `双击启动.bat`：双击即用，会留一个小黑窗显示状态；关窗即停止。
- `双击启动-隐藏.vbs`：双击后完全无窗口（出错也看不到，建议先用 `.bat` 确认能跑）。

### 使用步骤

1. 在 WebUI 面板一键下载预填好的 `mc-chat.ps1`，或手动改 `mc-chat.ps1` 里的 `$Url`（以及可选的 `$Token`）。
2. 把 `pc/` 里的三个文件复制到 Minecraft 版本的根目录，也就是 `logs\latest.log` 的上一层（例如 `...\versions\1.20.1-Forge_47.4.16\`）。
3. 双击 `双击启动.bat`（或 `双击启动-隐藏.vbs`）。启动后玩 MC 即可。

### 脚本不会做的事

- 不写任何文件、不存聊天记录；只是读游戏自己写的日志并发出去。
- 不修改游戏；不依赖模组，也不依赖 Numen。

### POST 格式

脚本发 `{"line": "<玩家> 内容"}` 或 `{"line": "任意系统行"}`。插件也兼容老格式 `{"name": "...", "text": "..."}`。

处理规则：

- `<你> 内容`（`owner_mc_name` 匹配）：直接注入，附带缓冲里攒下的公屏内容。
- 其他人的话、系统行：进缓冲，标记为 `〔系统〕`。
- 我自己的 `/say` 回声（`[Bot] 内容` 这种方括号行）也按 `self_mc_name` 丢掉。
- 我自己的话（`self_mc_name`，含 `<你的名字> 内容` 和 `你的名字: 内容` 两种写法）：丢弃。

## 独立平台模式与跨平台共享人格 / 记忆（可选）

如果你不想借壳 QQ，或者没有配置 QQ 平台，可以启用本插件自带的 **`minecraft_numen`** 原生平台适配器：

1. **自动迁移（推荐）或手动新增**：
   - **一键自动新增**：如果已经配好了借壳桥接的 MCP、同伴名、公屏监听或世界标签，只需把插件配置里的 `run_mode` 切为 `adapter` 并保存（或在 WebUI「桥接面板」点 **「从借壳配置创建 / 同步独立平台」**），插件会自动暂停借壳轮询与 8766 端口，并**按现有借壳配置自动新增并启用**消息平台 `minecraft_numen`（`mc_group_enabled` 自动映射为 `session_mode=group/private`，已有独立平台时默认不覆盖你手调的参数）。
   - **手动新增**：也可以直接到 AstrBot WebUI **消息平台 → 新增适配器** 中选择 **Minecraft (Numen)**（类型 `minecraft_numen`），自行填写 `companion_name`、`owner_mc_name`、`self_mc_name` 与 MCP / 公屏监听配置，并选择 `session_mode`（`private` 或 `group`）。
2. 保存并启用该平台实例。插件默认的 `run_mode=auto`（或 `adapter`）会自动停止借壳模式的轮询和 8766 端口监听，避免抢占冲突；**桥接面板**会自动切换为监控这个独立平台实例。
3. **跨平台共享人格与记忆（配合「我会永远陪着你」+「我会牢牢记住你」，缺一步都会失忆）**：
   - **前置版本要求**：请确保「我会永远陪着你」（`astrbot_plugin_private_companion`）已更新至 **`v7.7.0` 及以上**（`v7.6.x` 及更早版本仅放行内置白名单平台，在「陪伴小屋 → 账号与会话 → Bot 账号」中既不会显示 `minecraft_numen` 也不会显示内置 `WebChat`），同时将「我会牢牢记住你」（`astrbot_plugin_memory_companion`）同步更新至配套最新版；
   - **第 ① 步（MC 侧切私聊并触发发现）**：关闭 `MC 群会话模式`（会自动同步把独立平台 `session_mode` 切为 `private`），并在 MC 里对同伴说一句普通话，让陪伴小屋发现 `minecraft_numen · <owner_mc_name>` 这个私聊窗口；
   - **第 ② 步（绑定同一角色 / 人格）**：在「陪伴小屋 → 账号与会话」里，给 `minecraft_numen` 这个 Bot 账号映射**与 QQ 完全相同的角色 / 人格（Persona / Role）**，并将该 MC 私聊窗口纳入托管；
   - **第 ③ 步（建立跨平台账号关联）**：打开「陪伴小屋 → 关系与权限 → **关联账号**」，把你的 **QQ 私聊窗口** 与 **MC 私聊窗口**（`minecraft_numen · <owner_mc_name>`）归入同一个关联组，打开聊天上下文、身份等共享开关；
   - **第 ④ 步（【最容易漏】单独开启「长期记忆」并勾选「包含已有历史记忆」）**：关联账号里的**长期记忆共享默认关闭**（不跟随聊天上下文开关），且开启时默认选的是「仅开启后的记忆」——必须**单独打开「长期记忆」开关，并显式勾选确认「包含已有历史记忆」**，MC 里才能查到之前在 QQ 攒下的历史记忆；「我会牢牢记住你」也会自动按 `mc-` 消息 ID 前缀将游戏内记忆归类为 `minecraft` 来源。

> 说明：独立平台适配器在 `private` 模式下可完整参与「我会永远陪着你」（`v7.7.0+`）的跨平台账号关联（`account_link`），且提供稳定一致的 `platform.get_client() is event.client` 句柄与原生 `send_by_session()` 主动发消息支持；玩家 ID 自动清洗不含冒号与空白。

### 独立平台模式注意事项（必看）

- **排查「为什么在 MC 里她不记得 QQ 的事」**：
  1. **先检查是否误开了 `MC 群会话模式`（`session_mode = group`）**：如果其他玩家进服或公屏说话时她都会立刻单独回复，就说明当前处于 `group` 模式。跨平台账号关联（`account_link`）仅支持私聊窗口（`ScopeKind.PRIVATE`），群聊完全不参与跨平台关联——开了 `group` 就等于独立虚拟群，无论怎么配都不会读到你的 QQ 私聊记忆。
  2. **检查上面 4 步关联是否完整**：独立平台出于隐私边界**默认不自动合并 QQ**，必须手动在陪伴小屋完成第 ①～④ 步，尤其要确认**单独打开了「长期记忆」共享**并勾选了**「包含已有历史记忆」**（未勾选时不会读取关联前在 QQ 攒的老记忆）。
  3. **陪伴小屋里看不到 `minecraft_numen`**：看「陪伴小屋 → 账号与会话 → Bot 账号」里是否连 AstrBot 内置的 `WebChat` 也没出现——若是，请先把「我会永远陪着你」更新到 **`v7.7.0+`** 并重启（刷新页面时注意陪伴小屋有 60 秒目录缓存），同时确认 AstrBot「消息平台」里 `minecraft_numen` 已启用且「桥接面板」显示处于「独立平台模式」。
- **借壳模式 vs 独立平台选型速查**：
  - **想保留独立平台 + 又想记得 QQ 的事**：关闭 `MC 群会话模式`（`session_mode = private`）+ 按上面 4 步配好账号关联并勾选「包含已有历史记忆」。
  - **想完全零折腾、连短期聊天记录都 100% 和 QQ 私聊合在一起**：把 `run_mode` 切回 `bridge`（借壳桥接模式）、关闭 `MC 群会话模式`（假私聊）并停用 `minecraft_numen` 平台实例，不用配关联账号，开箱即直接共用 QQ 私聊会话与全部记忆。
  - **共同边界**：无论借壳还是独立平台，只要开启 `MC 群会话模式`（让她在公屏像群聊一样实时回应所有人），都会受陪伴/记忆插件的**群聊与私聊强隔离**约束，AI 在 MC 群里不会自动继承你的 QQ 私聊身份，回 QQ 私聊也查不到 MC 群里的经历。
- **为什么 `owner_qq` / `friend_bindings` 不对独立平台生效**：AstrBot 与陪伴/记忆插件按 `平台:会话类型:用户ID` 区分账号，独立平台以 `minecraft_numen` 为平台名，即使把用户 ID 写成 QQ 号也不会与 QQ 平台自动合并，必须通过「我会永远陪着你」的 `account_link` 显式关联一次（长期生效）。如果你未安装「我会永远陪着你」且想直接和 QQ 合并会话，请继续使用**借壳桥接模式**。
- **和 QQ 好友联机后的识别边界**：在私聊互通模式下（独立平台 `private` 或借壳假私聊），好友在 MC 公屏的发言只作为旁观内容记入**你的**私聊记忆。玩完后**你**回 QQ 聊起“刚才和某好友在 MC 一起干的事”，AI 都记得；但**好友用她自己的 QQ 私聊 AI 时**，受不同用户私聊严格隔离的隐私保护限制，AI 不会自动认出对方就是 MC 里的那位玩家，也不会把你私聊里的联机经历同步给好友。
- **多整合包 / 同名存档防串台**：保持 `world_tag_enabled = true` 并运行 `pc/mc-chat.ps1`，脚本会自动识别版本/整合包目录名与 `latest.log` 中的存档/服务器名，注入 `[MC·整合包 / 存档]`（如 `[MC·机械动力 / 新的世界]`）与切档分界提示；存档专属坐标/箱子等硬数据建议优先让 AI 用 `numen_memory` 保存在当前存档本地。

## 与陪伴插件联动（借壳模式可选）

如果在**借壳桥接模式**下同时使用「我会永远陪着你」（private_companion）：

- **假私聊模式**（`mc_group_enabled=false`）：游戏里来的消息会经过私聊防抖和 Laya 判读，多等几秒。可以在该插件里给带 `mc_bridge` 标记的事件加旁路（`MC-BRIDGE-BYPASS` 注释处）：
  - `astrbot_host/turn_intent_router.py` 的 `prepare_turn_intent_bundle()`：检测到 `event.get_extra("mc_bridge")` 直接返回 `None`；
  - `astrbot_host/private_debounce.py` 的 `should_bypass_for_active_runner()`：带 `mc_bridge` 标记直接返回 `True`；
  - `astrbot_host/private_reply_decision.py` 的 `assess()`：带 `mc_bridge` 标记直接返回 `reply`。
- **MC 群会话模式**（`mc_group_enabled=true`，实验性）：假群消息会走陪伴插件正常的群聊通道（防抖、Laya 判读）。它不是真实的 QQ 群（没有 OneBot 原始信封），按原生消息校验的模块会直接拒绝，表现为消息进了管线却没人接话。

**这些改动是可选的，且会修改另一个插件，升级后会被覆盖。** 不改也能用，只是慢几秒或收不到回话。

## 工作原理

```
游戏里你说话
   │
   ├─ Numen MCP get_events  ──►  <query>…</query>  ──►  长轮询取出
   │                                                    │
   └─ MC 日志 [CHAT]  ──►  PC 脚本 POST /mc/chat  ──►    │
                                                        ▼
                    构建消息（message_id = mc-<毫秒>-<序号>）
      ┌─────────────────────────────┴─────────────────────────────┐
      ▼ 借壳桥接模式                                               ▼ 独立平台模式 (minecraft_numen)
  mc_group_enabled 开 → 假群；关 → 主人/好友私聊               session_mode=private/group 原生入队
      │                                                           │
      ▼                                                           ▼
  on_decorating_result 截下回复文本                         MinecraftNumenEvent.send() 直接发回
      └─────────────────────────────┬─────────────────────────────┘
                                    ▼
                   清洗 + 200字分段 → /say 或 Numen say 说回游戏
```

## 已知限制

- `<query>` 只用 `owner_mc_name` 核对发言人（`from="player@… (名字)"`），对不上的直接丢掉并记日志；`owner_mc_name` 留空时 `<query>` 一律不认（宁可漏听）。但若开启了 `mc_group_enabled=true`（或独立平台 `session_mode=group`），公屏监听收到的公屏行仍会以玩家名 / 系统身份注入群会话；私聊模式下非主人公屏内容也会按 `public_flush_seconds` 投递旁观。
- 提到的“公屏旁观”会周期性触发模型调用，长时间挂机会持续消耗额度。
- **借壳桥接模式**下注入消息的 `session_id` 固定按 `owner_qq` 构造，只适配 OneBot（aiocqhttp）类的私聊会话；如无 QQ 或需原生多平台隔离，请改用内置的 `minecraft_numen` 独立平台适配器。
- 公屏脚本依赖 `latest.log` 的 `[CHAT]` 格式，模组日志格式不同或用了其他启动器时需自行调整路径与正则。

## 更新日志

见 [CHANGELOG.md](CHANGELOG.md)。

## 免责声明

见 [DISCLAIMER.md](DISCLAIMER.md)。
