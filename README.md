# MC星灵桥-Numen

仓库：https://github.com/TheMountain233/astrbot_plugin_mc_numen_bridge  
当前版本：`1.0.1`

把 Minecraft 里的对话接进 AstrBot 回复管线。配合 [Numen（言出法随）](https://github.com/Dwinovo/minecraft-numen) 模组的 MCP 服务器使用：游戏里对同伴说的话会进入 AstrBot，走正常的回复流程；回复再通过 `/say` 或 Numen `say` 自动清洗分段说回游戏。

同时内置可选的**公屏监听**与**多整合包/存档世界识别**：PC 端脚本读取 Minecraft 日志里的 `[CHAT]` 行及存档/服务器切换事件，POST 给插件，用来收集公共频道发言、非玩家系统消息（进服、退出、死亡、成就、公告等）并自动附带 `[MC·整合包 / 存档]` 世界标签。

> **AI 协作声明**：本项目由作者 **TheMountain233** 发起、测试与维护；早期核心代码与文档由 **DeepSeek** 生成，WebUI 面板视觉与 logo 由 **Gemini** 设计，可靠性与安全加固、`minecraft_numen` 独立平台适配器、配置双向同步、整合包/存档世界标签、自动化测试与文档整理完善由 **Antigravity（Google DeepMind）** 完成。使用、修改或分发前请阅读 [DISCLAIMER.md](DISCLAIMER.md)。

---

## 许可证与致谢

- **许可证**：MIT © 2026-2027 TheMountain233，完整文本见 [LICENSE](LICENSE)。`mcp_server.json`、`*_config.json` 等包含令牌或本机设置的文件已在 `.gitignore` 中排除，切勿提交到公开仓库。
- **贡献说明**：
  - **TheMountain233**：项目作者、需求定义、实机测试与维护
  - **DeepSeek**：早期核心代码与初始文档生成
  - **Gemini**：WebUI 桥接面板界面与像素风格 logo 设计
  - **Antigravity（Google DeepMind）**：代码审查与安全/可靠性重构、`minecraft_numen` 原生平台适配器、双模式配置自动双向同步、多整合包/存档世界标签识别、自动化测试套件与文档完善

---

## 文件结构

| 文件 | 内容 |
| --- | --- |
| `main.py` | 插件类本体、生命周期（启动/停止）、双模式协同（`run_mode`）、配置双向同步、`@filter` 事件钩子（必须留在入口模块，AstrBot 按 handler 所在模块路径找插件） |
| `constants.py` | 版本号、默认配置、提示词、正则、面板字段表 |
| `core/` | 两种模式复用的无状态内核：`chat_parser.py`（日志/`<query>`解析）、`dedup.py`（8 秒去重与 `mc-<ms>-<seq>` 生成）、`say_service.py`（清洗/200字分段/Lua `/say` 回执解析）、`world_context.py`（整合包与存档世界标签/切档提示）、`utils.py`（鉴权/回环判断/跨平台无冒号 ID 清洗/好友表解析） |
| `adapter/` | 可选原生平台适配器：`mc_adapter.py`（`@register_platform_adapter("minecraft_numen")`）与 `mc_event.py`（原生事件发送与唤醒吞回复） |
| `mcp_client.py` | `McpMixin`：Numen MCP 连接、长轮询、SSE/HTTP 容错与 `numen_*` 工具注册 |
| `chat_listener.py` | `ChatListenerMixin`：公屏监听 HTTP 入口、可选 Token 鉴权与旁观缓冲投递 |
| `inject.py` | `InjectMixin`：消息注入、定时唤醒、回复说回游戏、现场与世界提示词 |
| `panel_api.py` | `PanelApiMixin`：WebUI 桥接面板的状态 / 配置 / 诊断测试 / 脚本生成 / 一键建平台 API |
| `pages/桥接面板/index.html` | WebUI 状态与配置管理面板 |
| `pc/` | 公屏监听与自动识档用的 PowerShell 脚本与双击启动器 |
| `tests/` | 自动化单元测试（`python3 -m unittest discover -s tests -v`） |

## 两种运行模式（按需二选一）

插件内置双模式，通过 `run_mode`（默认 `auto`）自动防端口（8766）与 MCP `get_events` 抢占冲突，且 25 项共享配置在两种模式间**自动双向同步**：

| 模式 | 适用人群 | 工作方式 |
| --- | --- | --- |
| **借壳桥接模式**（原有模式，零迁移成本） | 想把 MC 对话和 QQ 私聊直接合在同一个会话、零折腾共享短期上下文与全部记忆的用户 | 复用已有 QQ/OneBot 平台实例注入消息；默认未启用 `minecraft_numen` 适配器时自动运行 |
| **独立平台适配器 `minecraft_numen`**（可选） | 没有 QQ、或想把 Minecraft 作为独立原生消息平台接入的用户 | 切 `run_mode=adapter` 时自动按当前借壳配置一键新建并启用 `minecraft_numen`（也可在 AstrBot「消息平台 → 新增适配器」手动添加）；启用后自动暂停借壳轮询与 8766 监听，WebUI 桥接面板自动切为监控该适配器 |

## 核心功能

- **MCP 长轮询与工具注册**：后台持续向 Numen MCP 服务器调用 `get_events`（带 `asyncio.Lock` 防并发握手、HTTP >= 400 / `isError` 显式识别与 SSE 多行解析），将游戏内主人对同伴说的话送入 AstrBot，并把 Numen 工具注册为 `numen_*` LLM 工具。
- **独立原生平台适配器（可选）**：注册 `minecraft_numen` 平台，支持 `private`（私聊，配合陪伴插件跨平台账号关联）和 `group`（公屏群聊）两种 `session_mode`，原生支持 `send_by_session()` 主动发消息到游戏，玩家 ID 自动清洗不含 `:` / 空格。
- **多整合包 / 存档世界标签（防记忆串台）**：PC 脚本自动识别版本/整合包目录名与 `latest.log` 中的单人存档或服务器地址，在每条注入消息（含定时唤醒）前附带 `[MC·整合包 / 存档]` 标签（切档首条附带 `【世界切换】` 分界），并在 system prompt 注入【当前 Minecraft 世界】说明。
- **MC 群会话（借壳模式实验性功能，默认关）**：打开 `mc_group_enabled` 后，借壳模式下的游戏对话单独进一个本地群窗口（`<平台>:GroupMessage:<mc_group_id>`），不再混进 QQ 私聊；独立平台模式下则同步映射为 `session_mode = group`。注意：借壳假群没有真实 OneBot 信封，陪伴插件按原生群校验的模块会将其拦截。
- **定时唤醒（可选）**：`wake_interval_seconds > 0` 时，每隔指定秒数往会话里注入一条唤醒消息（内容可用 `wake_prompt` 自定义，留空使用内置默认提示词），AI 会正常查看世界并调用工具行动；回复是否说进游戏由 `wake_swallow_reply` 控制（默认关＝照常说进游戏），若本轮混进了玩家的真话则始终不吞。
- **现场提示词**：MC 群窗口及 `minecraft_numen` 原生平台窗口的每轮请求都会在 system prompt 追加「【Minecraft 现场】」提示（说明消息来源、系统行与工具回传），可用 `mc_scene_prompt` 自定义替换。
- **回复清洗分段与原路返回**：借壳模式经 `on_decorating_result` 截链、独立平台模式经 `MinecraftNumenEvent.send()` 直接发回，发回前自动去 Markdown 标记、折叠多余空白、按 200 字以内优先在句号/逗号处分段并间隔 0.3 秒发出；默认用 `/say` 发真公屏（`say_mode=command`，基于 `OK:`/`ERR:` 结构化回执判定，失败自动回退 Numen `say`）。
- **公屏监听与可选鉴权**：HTTP 端口（默认 `127.0.0.1:8766`）接收 PC 脚本推送的公屏与世界事件；支持可选 `chat_listen_token`（`X-Bridge-Token` / `Authorization: Bearer`），非本机回环地址未设 Token 时在日志与面板展示明确安全警告。群会话模式下每条实时进群，私聊模式下先攒入旁观缓冲再随主人发言或按 `public_flush_seconds` 投递。
- **QQ 好友私聊接入（借壳模式，可关，单向）**：`friend_bridge_enabled` 打开后，`friend_bindings` 对照表里的 QQ 发来私聊会以该好友身份接入对话并在 QQ 里正常回复，不自动转进 MC 公屏。
- **记忆插件友好**：两种模式注入的消息均使用无碰撞的 `mc-<毫秒>-<序号>` ID，「我会牢牢记住你」会自动将其归类为 `minecraft` 来源。

## 依赖

- AstrBot（已在 `v4.30.5` 环境下测试验证）
- Numen 模组在游戏里运行，MCP 服务器监听中（默认 `http://<电脑IP>:8765/mcp`）
- 公屏监听与自动识档需要：Windows + PowerShell（脚本已随插件放在 `pc/`，无需 Node.js）
- 若在独立平台模式下配合「我会永远陪着你」+「我会牢牢记住你」共享跨平台记忆：请确保「我会永远陪着你」已更新至 **`v7.7.0` 及以上**，并将「我会牢牢记住你」更新至配套最新版

## 安装

1. 把本目录放进 `AstrBot/data/plugins/astrbot_plugin_mc_numen_bridge/`（或在 WebUI 插件管理中直接上传 zip 安装）。
2. 在 AstrBot WebUI 的 **插件管理** 里确认插件已加载。
3. 在 WebUI 的 **桥接面板** 或 **插件配置** 中填写核心配置项（`companion_name`、`owner_mc_name` 等）。
4. 让 AstrBot 连上 Numen 的 MCP 服务器（二选一）：
   - **直接在插件配置 / 桥接面板填写**：`mcp_url` 和 `mcp_auth_token`；
   - **写入 `mcp_server.json`**：在 `AstrBot/data/mcp_server.json` 的 `mcpServers` 下添加条目（名字与 `mcp_server_name` 一致，默认 `numen`）：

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

   > 令牌在游戏里由主人执行 `/numen token create brain` 获得，仅打印一次。  
   > 若 AstrBot 运行在另一台机器上，请填写游戏电脑的局域网 IP（而非 `127.0.0.1`），并确认 Numen MCP 允许外部访问。

## WebUI 桥接面板

在 AstrBot 左侧导航或 **插件管理 → MC星灵桥-Numen** 详情中打开「桥接面板」（`pages/桥接面板/index.html`）：

- **实时状态与安全提醒**：显示当前运行模式（借壳桥接 / 独立平台）、MCP 连接与工具数、当前识别的整合包/存档、公屏监听端口与缓冲条数、最近 30 条动态；页面不可见时自动暂停 5 秒轮询，回到前台立刻补刷；非回环监听未设 Token 时弹出红色安全警告。
- **可视化配置与自助工具**：
  - 所有配置项标注适用范围（「双模式自动同步」/「仅借壳 · 独立免填」），支持未保存离开提醒，保存后按改动项局部热重启；
  - 内置 **测试 MCP 连接**、**测试回复说回游戏（`/say`）**、**一键生成并下载预填地址/端口/Token 的 `mc-chat.ps1`**，以及 **从借壳配置一键创建/同步独立平台**；
  - 敏感令牌不回显：留空保持原值，填入 `__CLEAR__` 清除。

面板接口（优先走 AstrBot Bridge SDK，独立打开时回退 `/api/plug` 路由）：

- `GET  /api/plug/astrbot_plugin_mc_numen_bridge/page/status`
- `GET  /api/plug/astrbot_plugin_mc_numen_bridge/page/buffer`
- `GET  /api/plug/astrbot_plugin_mc_numen_bridge/page/config`
- `POST /api/plug/astrbot_plugin_mc_numen_bridge/page/config`
- `POST /api/plug/astrbot_plugin_mc_numen_bridge/page/test_mcp`
- `POST /api/plug/astrbot_plugin_mc_numen_bridge/page/test_say`
- `POST /api/plug/astrbot_plugin_mc_numen_bridge/page/script`
- `POST /api/plug/astrbot_plugin_mc_numen_bridge/page/provision_adapter`

## LLM 工具（Numen MCP）

插件会把 Numen MCP 工具逐个注册为 AstrBot 的 LLM 工具（`numen_` 前缀），方便在游戏内或 QQ 对话里直接驱动同伴：

- `numen_lua`：执行 Lua 5.2 脚本调用 Minecraft API（移动、采集、建造、战斗、背包管理等）
- `numen_look`：观察周围世界（返回文本 + 截图，截图异步存至 `data/plugin_data/astrbot_plugin_mc_numen_bridge/images/numen_look_*.png` 并自动清理旧图）
- `numen_skill` / `numen_apisearch`：查询技能与 API 文档
- `numen_memory` / `numen_todowrite` / `numen_sendmessage` / `numen_readmessages` / `numen_listcontacts` / `numen_guide`
- `numen_list_companions` / `numen_create_companion` / `numen_delete_companion`（后两个会召唤/永久删除同伴，谨慎使用）

`companion` 参数由插件自动填充当前配置的同伴名；`get_events` / `say` 由插件内部占用，不重复注册。

## 配置项

全部配置项定义在 `_conf_schema.json`（也可在 WebUI「桥接面板」修改），双模式下的同步规则如下：

- **双模式自动同步（26 项）**：在 WebUI「桥接面板」保存，或在 AstrBot「消息平台 → `minecraft_numen`」修改，**两边自动双向同步并热重载生效**（`mc_group_enabled` 自动映射为独立平台的 `session_mode = group / private`）。切 `run_mode = adapter` 时如尚未添加 `minecraft_numen` 平台，还会自动按当前配置新建并启用。
- **仅借壳 · 独立免填（5 项）**：仅借壳 QQ/OneBot 时需要（`owner_qq`、`bot_self_id`、`platform_id`、`friend_bridge_enabled`、`friend_bindings`）；独立平台模式无需填写。

| 键 | 类型 | 默认 | 适用模式 | 说明 |
|---|---|---|---|---|
| `run_mode` | string | `auto` | **双模式控制** | 运行模式：`auto`（检测到已启用 `minecraft_numen` 时自动让出，否则跑借壳桥接）、`bridge`（强制借壳桥接）、`adapter`（切为独立平台，未建时自动按当前配置新增并启用 `minecraft_numen`） |
| `mcp_server_name` | string | `numen` | **双模式自动同步** | `mcp_server.json` 里 Numen 条目的名字 |
| `mcp_url` | string | 空 | **双模式自动同步** | 可选，直接覆盖 MCP 地址 |
| `mcp_auth_token` | string | 空 | **双模式自动同步** | 可选，直接覆盖 MCP 令牌（敏感信息） |
| `companion_name` | string | 空（必填） | **双模式自动同步** | 要驱动的 Numen 同伴名或 id |
| `owner_qq` | string | 空 | 仅借壳（独立免填） | 主人的 QQ 号；借壳模式下游戏里的话以这个账号的私聊身份注入 |
| `bot_self_id` | string | 空 | 仅借壳（独立免填） | 机器人的 QQ 号（OneBot `self_id`） |
| `platform_id` | string | 空（必填） | 仅借壳（独立免填） | 借壳目标 QQ 平台适配器 id（如 `default`） |
| `poll_wait_seconds` | int | `20` | **双模式自动同步** | 每轮 `get_events` 最多等待秒数；有动静立刻返回 |
| `backoff_seconds` | int | `5` | **双模式自动同步** | 轮询断开后的重连间隔（秒） |
| `chat_listen_enabled` | bool | `true` | **双模式自动同步** | 是否开启公屏监听 HTTP 端口 |
| `chat_listen_host` | string | `127.0.0.1` | **双模式自动同步** | 监听地址；默认仅听本机。跨机器监听（如 `0.0.0.0`）时强烈建议配合 `chat_listen_token` |
| `chat_listen_port` | int | `8766` | **双模式自动同步** | 公屏监听端口 |
| `chat_listen_token` | string | 空 | **双模式自动同步** | 可选公屏监听鉴权令牌；留空不校验（适合 `127.0.0.1`），填写后 `/mc/chat` 需带 `X-Bridge-Token` 或 `Authorization: Bearer` |
| `ignore_voice_subtitle_echo` | bool | `true` | **双模式自动同步** | 忽略 `mc-chat.ps1` 日志采集到的 `[语音] <玩家>` 公屏字幕回声，防止与 `svc_voice_bridge` Webhook 重复推送或绕过收音范围；关闭时可智能还原真实说话人与 `[语音]` 正文 |
| `mc_group_enabled` | bool | `false` | **双模式自动同步** | 【借壳实验性】借壳控制 MC 假群开关，独立平台自动双向映射 `session_mode`（开=`group`，关=`private`）。**注意**：群会话与 QQ 私聊记忆隔离，想与 QQ 互通请保持关闭（`private`） |
| `mc_group_id` | string | `mc` | **双模式自动同步** | MC 群会话的本地群标识（形如 `<平台>:GroupMessage:<这个值>`），不要填真实 QQ 群号（独立平台默认 `mc_world`） |
| `friend_bridge_enabled` | bool | `false` | 仅借壳（独立免填） | 开启 QQ 好友私聊单向接入：对照表里的 QQ 发来私聊以本人身份进对话，仅在 QQ 回复、不转公屏 |
| `friend_bindings` | string | 空 | 仅借壳（独立免填） | 好友对照表，每行一条 `QQ号 = MC 名`（支持 `#` 注释行），最多 20 条 |
| `say_mode` | string | `command` | **双模式自动同步** | 回复说回游戏的方式：`command` 用 `/say` 发真公屏（所有人可见，需 OP；失败自动回退 `tool`）；`tool` 用 Numen `say`（仅主人可见） |
| `owner_mc_name` | string | 空（必填） | **双模式自动同步** | **必填**。主人在 MC 里的名字；MCP `<query>` 和私聊模式只认该名字（留空则不识别主人；开启群会话后公屏发言仍以玩家名/系统身份入群） |
| `self_mc_name` | string | 空 | **双模式自动同步** | 同伴在 MC 里的名字；用于丢弃自身发言与 `/say` 回声 |
| `max_buffer` | int | `40` | **双模式自动同步** | 公屏旁观缓冲最多保留行数（仅私聊模式生效） |
| `public_flush_seconds` | int | `30` | **双模式自动同步** | 大于 0 时每隔这么多秒把旁观缓冲单独投递一次；`0` 关闭，仅在主人说话时附带（仅私聊模式生效） |
| `wake_interval_seconds` | int | `0` | **双模式自动同步** | 定时唤醒间隔（秒）；`0` 关闭。大于 0 时每隔这么久注入一条唤醒消息 |
| `wake_prompt` | string | 空 | **双模式自动同步** | 定时唤醒注入的消息正文；留空用内置默认「定时唤醒：在mc里去找点事做，不要干杵着。若之前已有命令或目标，则继续遵循；若本轮调用工具做了具体行动，回复里用一两句话简短交代做了什么与结果。」 |
| `wake_swallow_reply` | bool | `false` | **双模式自动同步** | 定时唤醒那一轮是否吞掉回复：开=不发出去（只是醒着行动）；关=照常把回复说进游戏。本轮混进玩家真话时不吞 |
| `mc_scene_prompt` | string | 空 | **双模式自动同步** | MC 群窗口与独立平台追加的 system prompt 提示词；留空用内置【Minecraft 现场】提示 |
| `world_tag_enabled` | bool | `true` | **双模式自动同步** | 启用整合包/存档世界标签：开启后在注入消息（含定时唤醒）前自动附带 `[MC·整合包 / 存档]`（切档首条带 `【世界切换】` 分界），并在 system prompt 注入【当前 Minecraft 世界】防串台说明 |
| `world_pack_name` | string | 空 | **双模式自动同步** | 可选覆盖整合包名/别名（留空则自动采用 PC 脚本上报的版本/实例目录名） |
| `world_name` | string | 空 | **双模式自动同步** | 可选覆盖当前存档/服务器名（留空则自动采用 PC 脚本从 `latest.log` 识别的单人存档名或多人服务器地址） |

> 提示：`public_flush_seconds > 0` 会周期性触发模型调用，挂机时请注意额度消耗；该项仅在私聊旁观缓冲模式生效（借壳关 `mc_group_enabled` 或独立平台 `session_mode=private`），群会话模式下公屏每条都直接进群。

## 公屏监听脚本

`pc/` 目录提供三个文件：

- `mc-chat.ps1`：基于 `.NET FileStream + StreamReader` 持续跟踪 `logs\latest.log`（支持游戏重启日志轮转/截断自动重开、单实例互斥防双开、失败带时间戳与指数退避提示），自动识别整合包/版本目录名与存档/服务器切换，并将 `[CHAT]` 行及世界信息 POST 到 `http://<AstrBot IP>:端口/mc/chat`（支持可选 `$Token` 鉴权）。推荐直接在 WebUI 面板一键生成并下载预填好的脚本。
- `双击启动.bat`：双击运行，保留控制台窗口便于查看状态与排错；关窗即停。
- `双击启动-隐藏.vbs`：无窗口后台启动（建议先用 `.bat` 确认通畅后再改用隐藏启动）。

### 使用步骤

1. 在 WebUI「桥接面板」一键下载预填好的 `mc-chat.ps1`，或手动编辑 `$Url` 与可选的 `$Token`。
2. 将 `pc/` 里的三个文件放到 Minecraft 版本/整合包根目录，即 `logs\latest.log` 的上一层（例如 `...\versions\1.20.1-Forge_47.4.16\`）。
3. 双击 `双击启动.bat`（或 `双击启动-隐藏.vbs`）后进入游戏即可。

### 脚本边界

- 不写本地文件、不存聊天记录，仅只读跟踪游戏日志并推送；
- 不修改游戏，不依赖模组或 Numen。

### POST 格式

- 聊天行：`{"line": "<玩家> 内容", "pack": "整合包名", "world": "存档或服务器名"}`（也兼容系统行及老格式 `{"name": "...", "text": "..."}`）；
- 纯世界切换：`{"type": "world_update", "pack": "整合包名", "world": "存档或服务器名"}`。

处理规则：
- 匹配 `owner_mc_name` 的玩家发言：私聊模式下附带旁观缓冲立即注入，群模式下直接入群；
- 其他玩家发言与系统行：私聊模式攒入缓冲（系统行标记为 `〔系统〕`），群模式实时入群；
- 匹配 `self_mc_name` 的自身发言及 `[同伴名] ...` `/say` 回声：自动丢弃。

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

如果在**借壳桥接模式**下同时使用「我会永远陪着你」（`astrbot_plugin_private_companion`）：

- **假私聊模式**（`mc_group_enabled=false`）：游戏里来的消息会经过私聊防抖和 Laya 判读，多等几秒。如需加速，可在陪伴插件里给带 `mc_bridge` 标记的事件加旁路（`MC-BRIDGE-BYPASS`）：
  - `astrbot_host/turn_intent_router.py` 的 `prepare_turn_intent_bundle()`：检测到 `event.get_extra("mc_bridge")` 直接返回 `None`；
  - `astrbot_host/private_debounce.py` 的 `should_bypass_for_active_runner()`：带 `mc_bridge` 标记直接返回 `True`；
  - `astrbot_host/private_reply_decision.py` 的 `assess()`：带 `mc_bridge` 标记直接返回 `reply`。
- **MC 群会话模式**（`mc_group_enabled=true`，实验性）：假群没有真实 OneBot 原始信封，陪伴插件按原生群校验的模块会拒绝接收。

> 以上改动均为可选，且修改另一个插件会在其升级时被覆盖；不改也能正常使用。

## 工作原理

```
游戏里你说话 / 切档
   │
   ├─ Numen MCP get_events  ──►  <query>…</query>  ──►  长轮询取出
   │                                                    │
   └─ MC 日志 [CHAT]/世界行 ──►  PC 脚本 POST /mc/chat ──►
                                                        ▼
               附加 [MC·整合包 / 存档] + 构建消息（mc-<毫秒>-<序号>）
      ┌─────────────────────────────┴─────────────────────────────┐
      ▼ 借壳桥接模式                                               ▼ 独立平台模式 (minecraft_numen)
  mc_group_enabled 开 → 假群；关 → 主人/好友私聊               session_mode=private/group 原生入队
      │                                                           │
      ▼                                                           ▼
  on_decorating_result 截下回复文本                         MinecraftNumenEvent.send() 直接发回
      └─────────────────────────────┬─────────────────────────────┘
                                    ▼
                   去 Markdown + 200 字分段 → /say 或 Numen say 说回游戏
```

## 已知限制

- `<query>` 仅用 `owner_mc_name` 核对发言人（`from="player@… (名字)"`），不匹配则丢弃并记日志；`owner_mc_name` 留空时 `<query>` 一律不认。开启群会话后，公屏监听收到的发言仍会以玩家名 / 系统身份注入群窗口；私聊模式下非主人公屏内容也会按 `public_flush_seconds` 投递旁观。
- 公屏旁观投递与定时唤醒都会周期性触发模型调用，长时间挂机请注意额度消耗。
- **借壳桥接模式**下注入消息的 `session_id` 按 `owner_qq` 构造，仅适配 OneBot（`aiocqhttp`）类私聊会话；无 QQ 或需原生多平台隔离请使用内置 `minecraft_numen` 独立平台适配器。
- 公屏脚本依赖 `latest.log` 的常见 `[CHAT]` 与世界加载日志格式，特殊模组或启动器日志格式不同时可自行微调 `pc/mc-chat.ps1` 中的正则。

## 开发与测试

```bash
python3 -m unittest discover -s tests -v
```

## 更新日志

见 [CHANGELOG.md](CHANGELOG.md)。

## 免责声明

见 [DISCLAIMER.md](DISCLAIMER.md)。
