# OmniClipper 开源架构设计文档（CLI + MCP + Skill 三位一体全平台剪藏引擎）

- **日期**：2026-11-30
- **状态**：已批准（Approved）
- **定位**：零额外大模型 API 费用、寄生于用户本地 AI Agent 的跨平台全网内容剪藏、音视频逐字稿转写与双知识库（Obsidian / 飞书知识库）归档开源组件

---

## 1. 背景、意图与核心价值（Intent & Why）

市面上现有的剪藏产品（如商业 SaaS 类工具 Clip2MD）普遍依赖云端中转解析、闭源大模型总结与按量/包年付费额度，不仅存在隐私顾虑与云端过期限制，其桌面端本地转写往往锁死轻量模型（如 `ggml-base.bin`），缺乏对长视频逐字稿完整性的校验；而现有的开源剪藏脚本或单平台 Skill（如早期的 `url-to-md` 或散装爬虫）要么强绑定第三方付费 API Key（Firecrawl、Groq、OpenAI），要么硬编码个人路径与浏览器隐私 Cookie，其他用户安装后极难复现同等体验。

**OmniClipper 的核心主张（Agent-Native Clipping）**：
在用户已经拥有本地 AI Agent（Antigravity、Claude Code、Cursor、Codex、Claude Desktop 等）的前提下，剪藏工具不应再向用户收取第二份模型费用或要求配置繁琐的外部 LLM Key。
OmniClipper 将 **「多平台确定性采集 + 防盗链图片本地化 + 离线 OCR + 高精度字幕/语音转写 + 防幻觉逐字稿硬校验 + 双知识库原子写入」** 封装为一个自包含的 **`CLI + Stdio MCP + 薄 Skill` 三位一体开源 Python 包**，而把 **「AI 结构化总结 + 尾部噪声语义清理 + 自然语言归档路由」** 交给正在调用它的宿主 Agent 大模型完成，让任何开源用户两行命令安装后即可获得与作者完全一致的高质量剪藏体验。

---

## 2. 目标、非目标与反目标（Goals, Non-Goals & Anti-Goals）

### 2.1 目标（Goals）
1. **10 类内容源一键提取为结构化底稿**：
   - 图文与社交：微信公众号推文、小红书图文笔记（含轮播图离线/多模态 OCR）、知乎（回答与专栏）、微博（含长文展开与转发原博）、通用网页。
   - 视频与音频：B站、YouTube、抖音、小红书视频笔记、微信视频号、播客（小宇宙单集、Apple Podcasts、标准 RSS 音频流）及本地音视频文件。
2. **高保真音视频处理与灵活输出模式**：
   - 继承并内聚升级版 `video-summarizer` 内核：字幕快车道优先（YouTube 人工/自动字幕、B站 `yt-dlp` 公开字幕 + 可选 `bili` CLI、小红书 `mediaV2` 官方签名 SRT 字幕），无字幕时在 macOS Apple Silicon 自动优先启用 `mlx-whisper` GPU 加速并无缝回退 `faster-whisper`（Windows/Linux 支持 CUDA/CPU `int8`）。
   - **支持按用户当次指令切换两种音视频产出模式**：
     - `summary_and_transcript`（总结 + 100% 校验完整逐字稿）；
     - `summary_only`（仅结构化总结、亮点与时间戳章节，不输出长逐字稿）。
3. **双知识库按指引精准归档**：
   - **Obsidian 本地库**：支持动态匹配/创建目标子目录、生成标准 YAML Frontmatter、将正文防盗链图片落盘至笔记同级 `_assets/` 并改写相对链接。
   - **飞书知识库（Wiki）**：基于飞书官方开源 `lark-cli`（个人 `user` 身份），支持查询知识空间与父节点树、创建知识库文档节点，并保持正文插图按原段落位置内嵌上传。
4. **三位一体开源交付与全机多 Agent 共享**：
   - 标准 `pyproject.toml` 封装，支持 `uv tool install` / `uvx` / `pipx`。
   - 提供 `omni-clipper init` 一键扫描并幂等注册本机已安装的 AI 客户端（Antigravity、Claude Code、Claude Desktop、Cursor、Codex 等）的 MCP 配置与配套薄 `SKILL.md`。
   - 内置 SQLite 本地剪藏去重账本、交互式隔离浏览器登录仓（`omni-clipper login <platform>`）与全链路环境体检（`omni-clipper doctor`）。

### 2.2 非目标（Non-Goals，v1 暂不纳入）
- 不构建自建云端服务器、账号计费系统、微信服务号/小程序后台或公网分享页托管。
- 不开发重型独立 GUI 桌面客户端或复杂浏览器扩展面板（v1 聚焦 CLI + MCP + Skill 引擎）。
- 不内置 7×24 小时云端博主监控爬虫（用户如需定时巡检，可直接结合宿主 Agent 的定时任务能力调用本工具）。
- 不在 v1 直接集成 Notion / 腾讯 IMA 写入（架构预留 `SinkAdapter` 接口以便社区后续扩展）。

### 2.3 反目标（Anti-Goals：即便功能跑通也视为设计失败的红线）
- **严禁要求配置任何第三方大模型 / Firecrawl / Groq API Key 才能运行核心链路**。
- **严禁读取或拷贝用户日常主力浏览器（Chrome / Safari / Edge / Opera / Arc）的个人隐私 Cookie 数据库**；所有需登录平台只能使用用户通过 `login` 显式扫码授权的 `~/.omni-clipper/profiles/<platform>/` 独立隔离目录（或用户主动桥接的外部可选 CLI）。
- **严禁在开源源码或默认模板中硬编码任何作者私人目录路径、Token 或机器特定路径**（个人默认路径统一存于用户本机 `~/.omni-clipper/config.json`）。
- **严禁在 `summary_and_transcript` 模式下放行被大模型偷懒删减、合并或篡改数字的残缺逐字稿入库**。
- **严禁绕过付费墙、DRM、平台验证码自动破解（CAPTCHA bypass）或非公开权限控制**：遇到人工验证或登录拦截时，明确暂停并返回引导用户手动完成登录/验证的指令。

---

## 3. 约束条件（Constraints）

1. **运行环境与跨平台兼容**：
   - 包运行环境为 **Python `>=3.10`**（在装有 `uv` 的机器上即使系统默认 `python3` 为 `3.9`，`uv tool install` / `uvx` 也会自动使用独立的 Python `3.12+` 运行时，零环境污染）。
   - 核心功能必须在 **macOS（Apple Silicon / Intel）、Windows、Linux** 三端有确定性的执行或优雅降级路径。
2. **外部二进制依赖分层**：
   - 音视频下载与探测依赖 `yt-dlp` 与 `ffmpeg`/`ffprobe`（调用 `yt-dlp` 时动态探测并注入当前版本支持的隔离参数：`--no-plugin-dirs`、`--no-js-runtimes`、`--no-remote-components`）。
   - 飞书知识库归档依赖用户已安装并执行过 `lark-cli auth login` 的飞书官方 `lark-cli`。
   - 动态防爬页、抖音播放器音轨回退、强登录平台与微信视频号（元宝通道）依赖 `playwright` Chromium。
   - 所有外部依赖缺失时不得静默崩溃，必须由 `doctor` 与工具错误返回给出清晰的一行安装指引。
3. **宿主配置安全约束**：
   - `omni-clipper init` 修改各客户端 MCP 配置文件时必须先做 JSON/TOML 语法解析与同目录 `.bak` 备份，仅增改 `omni-clipper` 自身条目；在 Antigravity 环境下只写 `~/.gemini/config/mcp_config.json` 与 `~/.gemini/config/skills/omni-clipper/SKILL.md`，**绝不触碰内部状态文件 `~/.gemini/antigravity/config.json`**。

---

## 4. 方案比选与定案（Approaches Considered）

在立项阶段评估了以下三种架构方案与交付形态：

| 方案 | 核心机制 | 优势 | 劣势 / 取舍 | 结论 |
| :--- | :--- | :--- | :--- | :---: |
| **方案 A（选定）：确定性本地引擎 + 宿主 Agent 协同的三位一体包（`CLI + Stdio MCP + 薄 Skill`）** | 本地包负责全平台提取、下图、离线 OCR、Whisper 转写、逐字稿校验与双库落盘；宿主 Agent 大模型负责总结、尾部语义去噪排版与自然语言归档路由；`init` 同时安装 MCP 与薄 Skill。 | **零外部 API 费用、零 Key 配置**；充分利用宿主顶配模型的理解力与多模态能力；薄 Skill + 保存校验门禁保证不同开源用户产出质量一致；CLI 支持终端扫码登录与体检。 | 单次剪藏由宿主 Agent 执行 `extract → 总结排版 → save` 两步工具调用（对用户仍是一句话全自动完成）。 | **采用** |
| **方案 B：MCP 内部自带独立大模型 API 的黑盒一体机** | 在 MCP 子进程内部接入 OpenAI/DeepSeek 等 SDK，单工具 `clip_url` 黑盒跑完抓取、总结与入库。 | 宿主上下文消耗最小，适合纯后台大批量静默队列。 | 强迫所有开源用户单独申请并付费维护外部 LLM Key；沙箱网络易遇 API 403；固定小模型对复杂归档指引理解力弱。 | 放弃 |
| **方案 C：`launchd` 本地 HTTP 常驻守护进程 + 薄 MCP 转发层** | 能力分工同方案 A，但提取/转写跑在后台常驻 HTTP 服务中，多 Agent 共享单队列。 | 避免多客户端同时触发长视频 Whisper 争抢内存；便于未来扩展浏览器插件直连。 | 增加跨平台（macOS `launchd` / Windows Service / Linux `systemd`）后台守护运维复杂度，不利于开源 v1 轻量开箱。 | 暂不采用（核心引擎与传输层解耦，v2 可平滑加装） |

---

## 5. 已敲定的产品与用户决策（User Decisions）

以下决策已由用户明确拍板：
1. **交付形态**：采用 **方案 A**，打造面向开源发布的 **`CLI + Stdio MCP + 薄 Skill` 三位一体包**，零外部 LLM API 费用，统一供本机所有 Agent 调用，并确保其他开源用户获得同等体验。
2. **默认 Obsidian 归档根目录**（写入本机 `~/.omni-clipper/config.json`，绝不硬编码入仓库）：
   通过 `omni-clipper init --obsidian-root "<your-obsidian-folder>"`（例如 `~/Documents/Obsidian/Inbox`）或环境变量 `OMNI_CLIPPER_OBSIDIAN_ROOT` 自由配置。
3. **音视频与播客剪藏输出模式**：支持按用户指令在 **「总结 + 完整校验逐字稿（`summary_and_transcript`）」** 与 **「仅总结（`summary_only`）」** 之间灵活切换。
4. **微信视频号与强登录平台边界**：默认公开内容走零 Cookie 干净提取；强登录/风控平台采用插件私有隔离的 Playwright 登录仓（`~/.omni-clipper/profiles/<platform>/`），视频号采用隔离 `yuanbao`（腾讯元宝网页会话预览解析）+ 本地视频文件 `--from-file` 双路径。
5. **飞书知识库接入方案**：直接对接飞书官方开源的 **`lark-cli`**（默认显式 `--as user` 个人身份）。

---

## 6. 系统详细设计（Architecture & Component Specification）

### 6.1 仓库目录结构（Builder Call：工程默认决策）
项目置于工作区根目录下的独立包结构（可直接 `git init` 发布至 GitHub）：

```text
omni-clipper/
├── pyproject.toml                     # 包定义、依赖分组与 CLI 入口 (omni-clipper / oclip)
├── README.md                          # 开源中英说明、快速开始与架构图
├── docs/
│   └── superpowers/specs/
│       └── 2026-11-30-omni-clipper-design.md
├── src/omni_clipper/
│   ├── __init__.py
│   ├── cli.py                         # CLI 入口：init / mcp / extract / save / login / doctor / config
│   ├── mcp_server.py                  # 标准 Stdio MCP Server（暴露 Tools 与 Prompts）
│   ├── config.py                      # ~/.omni-clipper/config.json 与目录管理
│   ├── ledger.py                      # ~/.omni-clipper/ledger.sqlite3 URL 规范化与去重账本
│   ├── staging.py                     # 任务暂存区管理与 asset:// 占位符编解码
│   ├── router.py                      # URL 平台识别与提取器路由分发
│   ├── browser_profile.py             # 独立隔离 Playwright Profile 管理与交互式扫码登录
│   ├── extractors/
│   │   ├── base.py                    # ExtractorResult 统一数据结构契约
│   │   ├── wechat_mp.py               # 微信公众号提取（HTTP + 占位标题完整性校验 + Playwright 回退 + 内嵌图保护）
│   │   ├── xiaohongshu.py             # 小红书（移动 UA 零 Cookie SSR 直连 + 视频官方 SRT / 轮播图下载 + 隔离会话回退）
│   │   ├── zhihu.py                   # 知乎回答/专栏提取（SSR/API + Referer 防盗链下图 + 隔离会话回退）
│   │   ├── weibo.py                   # 微博正文、/ajax/statuses/longtext 长文展开与转发原博提取
│   │   ├── web_generic.py             # 通用网页（Readability 净化 + Playwright SPA 渲染回退）
│   │   ├── media_video.py             # YouTube / B站 / 抖音 / 小红书视频 / 本地音视频（字幕快车道 + MLX/faster-whisper）
│   │   ├── douyin_player.py           # 抖音播放器音轨捕获与时长完整性校验（支持无痕模式与可选隔离登录仓）
│   │   ├── wechat_channels.py         # 微信视频号（隔离 Playwright 腾讯元宝会话解析 + 本地文件兜底指引）
│   │   └── podcast.py                 # 小宇宙单集、Apple Podcasts Lookup API 与标准播客 RSS 音频流提取
│   ├── ocr/
│   │   ├── dispatcher.py              # OCR 调度：macOS 原生 Vision 优先 → 可选 RapidOCR → 宿主多模态回退
│   │   └── macos_vision.m             # Objective-C Apple Vision 原生高精度中英日韩离线 OCR 源码（按需首次编译缓存）
│   ├── verifier/
│   │   ├── transcript_verifier.py     # 100% 源段覆盖、顺序与数字一致性校验（支持 revisions 修订与翻译映射）
│   │   └── article_verifier.py        # 图文非空、占位标题拦截与 asset:// 插图保留率校验
│   ├── sinks/
│   │   ├── obsidian_sink.py           # Obsidian Vault 写入、YAML Frontmatter、_assets 本地化与防覆盖重命名
│   │   └── feishu_sink.py             # lark-cli 封装：Wiki 空间/节点树查询、相对路径内嵌图转写与节点创建
│   └── resources/
│       └── skill_template/
│           └── SKILL.md               # 随包分发的薄 Skill（排版、去噪、总结结构与双库路由 SOP）
└── tests/                             # 单元测试与端到端契约测试（路由、解析器、校验器、归档器、配置注入）
```

### 6.2 数据流与 `asset://` 零损耗占位机制（Builder Call）
为了避免原始网页中长达数百字符的防盗链签名图片 URL 撑爆宿主 Agent 上下文或被大模型改坏，采用两阶段暂存机制：

```mermaid
flowchart LR
    A["用户输入 URL + 自然语言指引"] --> B["MCP: clipper_extract"]
    B --> C["Staging 目录: 下载防盗链图片/字幕/转写文稿 + Vision OCR"]
    C --> D["返回结构化底稿（图片替换为短标签 asset://img_01.jpg）"]
    D --> E["宿主 Agent 大模型：生成前置摘要 + 尾部去噪与原文保真排版 + 解析归档落点"]
    E --> F["MCP: clipper_save（内置逐字稿/插图硬校验）"]
    F --> G1["Obsidian: 落盘 .md + 同级 _assets/ 相对路径"]
    F --> G2["飞书知识库: 临时工作目录重写 @./_assets/ 调 lark-cli 建 Wiki 节点"]
```

1. **提取与暂存（`clipper_extract`）**：
   - 创建 `~/.omni-clipper/staging/<job_id>/`，保存 `manifest.json`、原始文本/分段 `segments` 及下载好的防盗链图片（自动按来源域名注入对应 `Referer` 与 `User-Agent`，过滤 `1x1` 追踪像素、`Base64-Image-Removed`、头像与固定二维码等明显 UI 噪声图）。
   - 正文中的有效内容图片统一替换为短标记 `![原始图注](asset://img_01.jpg)`（微信推文行尾内嵌图片单独拆行保留，绝不连带删除同段文字）。
2. **智能加工与路由决策（宿主 Agent）**：
   - 若用户口头指定了模糊目录（如“放进 Obsidian 的产品思考目录”或“存到飞书 AI 知识库下面”），宿主 Agent 先调 `clipper_destinations` 查看目录/节点列表匹配目标。
   - 宿主 Agent 按返回契约与薄 Skill 规范生成结构化总结与纯净排版正文。
3. **门禁校验与归档（`clipper_save`）**：
   - 校验通过后，将 `asset://img_XX.ext` 按目标端语法展开，写入 Obsidian 和/或飞书知识库，写入并读回确认成功后登记 `ledger.sqlite3` 并清理对应 `staging/<job_id>/` 临时大媒体文件。

### 6.3 各平台提取器关键策略细化

1. **微信公众号（`wechat_mp.py`）**：
   - 先用桌面/微信兼容 UA 直连获取 HTML，定位 `#js_content` 提取标题（`og:title` / `#activity-name`）、公众号名（`#js_name`）、发布时间与正文 HTML（优先读取微信懒加载属性 `data-src` 还原真实图片地址）。
   - **完整性校验**：若标题命中 `Weixin Official Accounts Platform` / `环境异常` / `验证` 或去空白正文少于阈值，自动切换至 Playwright 渲染等待（`wait_for_selector("#js_content")`）；若仍触发微信滑块/环境验证，返回结构化 `AUTH_OR_VERIFICATION_REQUIRED` 提示。
2. **小红书（`xiaohongshu.py`）**：
   - **严守短链原则**：保留用户传入的原始 `xhslink.cn` 或含 `xsec_token` 的完整链接，绝不提前剥离参数改写为裸 `/explore/<id>`。
   - **第 1 级（零 Cookie 移动 UA SSR 直连）**：解析页面 `window.__INITIAL_STATE__`（处理 JS `undefined`/`NaN` 后解析 JSON），读取 `noteData` 判断 `type`：
     - **`normal`（图文笔记）**：按轮播原始顺序下载高清无水印图至暂存区，依次运行 OCR 调度器（macOS 自动调用原生 `Vision` 识别简繁中英日韩文字；其他系统若无本地 OCR 则在返回结果中附带本地图片路径标记 `ocr_status="delegate_to_host_vision"` 交由宿主多模态模型识图），将「原文文案 + 按图编号的图内 OCR 文本 + `asset://` 轮播图标记」一并返回。
     - **`video`（视频笔记）**：优先二次解析 `mediaV2` 中的官方签名 `subtitles` SRT 直链；无官方字幕时，使用 `mediaV2` 音视频流或将**原始短链**交给 `media_video.py` 下载音频跑转写。
   - **第 2 级（风控回退）**：若命中 `安全限制` / `300017` / 登录墙，若本地存在已登录的 `~/.omni-clipper/profiles/xiaohongshu` 则用隔离上下文重取；否则提示执行 `omni-clipper login xiaohongshu`。
3. **B站 / YouTube / 抖音 / 本地音视频（`media_video.py` + `douyin_player.py`）**：
   - **YouTube**：人工字幕 → 自动字幕 → `yt-dlp` 多客户端音轨回退链 + Whisper 转写。
   - **B站**：支持 `b23.tv` 短链还原与分 P（`?p=N`）识别；先用隔离参数版 `yt-dlp` 试取公开字幕（过滤 `danmaku` 弹幕，人工 CC 优先于 `ai-zh`），单 P 未拿到字幕且本机存在 `bili` CLI 或隔离 B站 Profile 时尝试带登录态拉取 CC/AI 字幕；均无字幕时下载音频转写。
   - **抖音**：先限时尝试 `yt-dlp`；失败后启动 Playwright 从播放器捕获真实音频流并用 `ffprobe`/PyAV 校验音频时长误差 `<0.5%`（默认无 Cookie 干净环境；若遇强制登录/滑块且用户已配置 `douyin` 隔离 Profile 则复用该隔离会话，若触发滑块则在提示中引导 `omni-clipper login douyin` 人工过检一次）。
   - **转写加速**：`whisper_backend="auto"` 在 `Darwin arm64` 自动探测当前环境或 `uv tool` 下的 `mlx-whisper`（GPU 加速），不可用或失败时自动回退 `faster-whisper`；保留 30 秒进度日志与内存溢出自动降级模型链。
4. **微信视频号（`wechat_channels.py`）**：
   - 检查 `~/.omni-clipper/profiles/yuanbao` 是否已授权：
     - 已授权时，在隔离 Playwright 会话中访问 `https://yuanbao.tencent.com/` 并调用其预览解析接口 `POST /api/weixin/get_parse_result`（`type="video_channel_url"`）换取带签名的 `channels.weixin.qq.com/finder-preview/pages/feed?token=...&eid=...` 地址，再请求 `/finder-preview/api/feed/get_feed_info` 获取作品标题、作者、描述、图文配图（视频号图文动态）及 `finder.video.qq.com` 音视频流元数据。
     - 若成功取得可解码音视频流，下载后统一交由 `media_video.py` 跑本地 Whisper 转写并通过 `transcript_verifier` 100% 源段校验（**严禁使用外部聊天大模型生成的无时间轴概括文本冒充逐字稿**）。
     - 若未授权、会话过期或流受加密限制（如未公开 `decodeKey` 无法本地直解），立即返回结构化双选项指引：① 运行 `omni-clipper login yuanbao` 扫码授权；② 将视频文件保存至本机后直接传本地路径给 `clipper_extract` 走本地转写。
5. **知乎与微博（`zhihu.py` / `weibo.py`）**：
   - **知乎**：支持问题回答（`/question/.../answer/...`）与专栏文章（`zhuanlan.zhihu.com/p/...`），优先 SSR `js-initialData` 提取，撞登录/知乎安全页时使用隔离 `zhihu` Profile 渲染提取，图片下载自动附带对应知乎域名 `Referer`。
   - **微博**：解析数值 ID 或 `mblogid`，通过移动端/Ajax 接口（或隔离 `weibo` Profile）读取微博正文，命中 `isLongText` 自动拉取 `/ajax/statuses/longtext` 完整长文，若含转发（`retweeted_status`）一并提取原博内容并下载九宫格原图（附 `https://weibo.com/` `Referer`）。
6. **播客（`podcast.py`）**：
   - **小宇宙**：直连单集页提取 `__NEXT_DATA__` / JSON-LD 中的 `enclosure` / `media.source.url` 音频直链、节目名、单集标题与 Shownotes。
   - **Apple Podcasts & 泛用播客**：通过公开 iTunes Lookup API（`itunes.apple.com/lookup`）反查 `episodeUrl` 或解析 RSS Feed `<enclosure>` 音频地址。
   - 下载单集音频至暂存区后，统一复用 `media_video.py` 本地转写流水线，同时保留原播客 Shownotes 供总结参考。
7. **通用网页（`web_generic.py`）**：
   - 先走 `httpx` + `readability-lxml` + `markdownify` 提取干净正文与主图；若检测到空壳 SPA（正文过短且含大量脚本挂载点）自动回退 Playwright 等待 DOM 稳定后提取。

### 6.4 MCP 工具契约与长逐字稿零重抄优化（Builder Call）

MCP Server（`omni-clipper`）暴露 **5 个核心工具** 与 **1 个标准工作流 Prompt**：

1. `clipper_extract(source, whisper_model="medium", whisper_backend="auto", subs_only=False)`
   - 输入：任意支持的 URL 或本地音视频文件路径。
   - 输出：`job_id`、标准化元数据、正文/OCR/分段逐字稿、`assets` 列表、URL 是否已在历史账本归档过的查重提示，以及针对该内容类型的结构化排版指引。
2. `clipper_destinations(target="all", feishu_space_id=None, feishu_parent_token=None, obsidian_max_depth=2)`
   - 输出：本地 Obsidian 配置根目录下的现有子文件夹树，以及通过 `lark-cli wiki +space-list --as user --format json` / `+node-list` 查询到的飞书知识空间与节点列表，供 Agent 精准匹配用户的归档指引。
3. `clipper_save(...)`
   - 核心参数：
     - `job_id`: 关联 `clipper_extract` 产生的暂存任务；
     - `target`: `"obsidian"` | `"feishu"` | `"both"`（省略时读取 `config.json` 中的 `default_target`：当用户未在指令中提及具体知识库时，本机默认值为 `"obsidian"`；`omni-clipper init` 会根据开源用户本机实际就绪端——仅配了 Obsidian、仅登录了 `lark-cli`、或双端就绪——自动初始化 `default_target`，确保只用单一知识库的用户开箱零报错）；
     - `title`: 最终笔记标题；
     - `content_mode`: 图文固定 `"article"`；音视频/播客按用户当次指令传 `"summary_and_transcript"`（默认）或 `"summary_only"`；
     - `markdown_body`: 宿主 Agent 生成好的 Markdown 内容；
     - `append_source_transcript`（布尔值，默认 `False`，**长视频省 Token 利器**）：当中文长视频/长播客已有高质量字幕或转写、无需全文逐句重译时，宿主 Agent 只需在 `markdown_body` 中写好「摘要 + 亮点汇总 + 关键词 + 分段总结」，设 `append_source_transcript=True` 并可选传入 `revisions`（仅登记修正过的专有名词/错别字段落），由 `clipper_save` 在本地做完校验后自动将完整逐字稿分段拼接到文末——既保证 100% 原文不漏一字，又免去大模型在上下文里重抄几万字的延迟与截断风险！若宿主 Agent 选择自己在 `markdown_body` 中输出完整逐字稿（如外语视频全文翻译或精细标点重排），`clipper_save` 则运行 `transcript_verifier` 做 100% 源段覆盖与数字一致性核验，漏段立即报错拦截并返回首个偏差段号与时间戳。
     - `obsidian_subfolder` / `frontmatter`：Obsidian 子目录与额外 YAML 属性；
     - `feishu_space_id` / `feishu_parent_token`：飞书目标空间或父节点 Token（均省略时按 `lark-cli` 规范回退至个人知识库 `my_library`）。
4. `clipper_doctor()`
   - 输出：全量依赖、硬件加速状态（MLX / Vision）、各平台隔离 Profile 登录状态、Obsidian 目录可写性与 `lark-cli` 认证状态。
5. `clipper_config(action="get"|"set", ...)`
   - 读取或更新 `~/.omni-clipper/config.json` 中的默认 `obsidian_root`、默认音视频模式 `default_video_mode`、默认飞书落点等偏好。

### 6.5 Markdown 输出规范与双库写入细节（Builder Call）

1. **统一正文排版结构**：
   - **图文 / 社交笔记**：
     - Obsidian 端写入 YAML Frontmatter（`title`、`source`、`platform`、`author`、`published`、`clipped_at`、`type`、`tags`）；飞书端在文档顶部生成紧凑元信息引用块。
     - 紧接 **「核心内容摘要」**（一句话全局概括 + `1. / 2. / 3.` 粗体主题要点）。
     - 分隔线下方为 **「纯净正文」**（严格保留原文信息与 `asset://` 插图顺序，按逻辑补小标题与重点加粗，小红书图文在对应图片旁或文末附上离线 OCR 识别出的卡片文字以便全文检索）。
   - **音视频 / 播客**：
     - 包含 `摘要`、`亮点汇总`（带 `[MM:SS]` 锚点）、`关键词`、`分段总结`（从 `00:00` 起按主题切章）；
     - 当 `content_mode == "summary_and_transcript"` 时，文末输出 `全文逐字稿`；当 `content_mode == "summary_only"` 时不输出逐字稿章节。
2. **Obsidian 写入规则（`obsidian_sink.py`）**：
   - 目标路径：`Path(obsidian_root) / obsidian_subfolder / f"{safe_title}_{YYYYMMDD}.md"`（过滤跨平台非法文件名字符 `\ / : * ? " < > |`，超 60 字符安全截断；同名文件默认自动追加 `_2`、`_3` 绝不静默覆盖旧笔记）。
   - 图片落地：复制到目标笔记所在目录的 `_assets/` 子目录，命名 `<safe_title>_01.jpg`，并将正文中的 `asset://...` 替换为相对路径 `_assets/<safe_title>_01.jpg`（含空格路径用 `<...>` 包裹以兼容标准 CommonMark 与 Obsidian）。
3. **飞书知识库写入规则（`feishu_sink.py`）**：
   - 在独立临时工作目录 `feishu_stage/` 下落盘 `./_draft.md` 与 `./_assets/img_XX.ext`（严格遵守 `lark-cli` 对 `@./...` 仅接受当前工作目录相对路径的安全约束），自动处理必要的特殊符号转义并将图片写为 `![图注](@./_assets/img_01.jpg)`。
   - **当指定 `feishu_parent_token` 或默认回退个人知识库 `my_library` 时**：以 `cwd=feishu_stage` 调用 `lark-cli docs +create --as user --doc-format markdown --title "<title>" --content "@./_draft.md" --parent-token <token>`（或 `--parent-position my_library`）。
   - **当指定非 `my_library` 的具体 `feishu_space_id` 根目录（无 `parent_token`）时**：先调用 `lark-cli wiki +node-create --as user --space-id <space_id> --title "<title>" --format json` 拿到新建空白节点的 `obj_token` 与 `node_token`，再以 `cwd=feishu_stage` 调用 `lark-cli docs +update --as user --doc <obj_token> --command overwrite --doc-format markdown --content "@./_draft.md"` 写入图文内容，最终返回飞书知识库节点链接。

### 6.6 `omni-clipper init` 全机多 Agent 安全注册范围（User Decision + Source-Verified Schemas）
执行 `omni-clipper init` 时（可通过 `--obsidian-root` 将本地 Obsidian 目录写入 `~/.omni-clipper/config.json`），所有写入均遵循 **「先解析校验原文件 → 同目录 `.bak` 原子备份 → 仅幂等更新 `omni-clipper` 自身键位并完整保留注释/兄弟配置 → 原子替换落盘」**，支持以下全系列客户端：
- **Antigravity**：合并写入 `~/.gemini/config/mcp_config.json` 的 `mcpServers.omni-clipper`（`{"command": "...", "args": ["mcp"]}`），并同步薄 Skill 至 `~/.gemini/config/skills/omni-clipper/SKILL.md`（绝不触碰内部 `~/.gemini/antigravity/config.json`）。
- **DeepSeek Harness（`DeepSeek Harness.app` / `dsh`）**：按 `@deepseek-ai/dsh-mcp-manager` 与 `dsh-settings-file` 官方契约，在 `$DSH_HOME/settings.yaml`（默认 `~/.dsh/settings.yaml`，若用户已有 `settings.yml`/`settings.json` 则沿用现有文件并保留 YAML 注释与兄弟节点）的 `mcp-manager.servers.omni-clipper` 下写入 `{transport: "stdio", command: "...", args: ["mcp"], enabled: true, toolCallTimeoutMs: 600000}`；同时将薄 Skill 同步至 `~/.dsh/skills/omni-clipper/SKILL.md`。
- **WorkBuddy（`WorkBuddy.app`）**：按 WorkBuddy 配置规范，在 `$WORKBUDDY_CONFIG_DIR/mcp.json`（默认 `~/.workbuddy/mcp.json`）的 `mcpServers.omni-clipper` 下写入 `{"type": "stdio", "command": "...", "args": ["mcp"]}`，并将薄 Skill 同步至 `~/.workbuddy/skills/omni-clipper/SKILL.md`。
- **Claude Code**：合并写入 `~/.claude.json` 的 `mcpServers.omni-clipper`（含 `"type": "stdio"`），并同步薄 Skill 至 `~/.claude/skills/omni-clipper/SKILL.md`。
- **Claude Desktop**（若存在配置目录）：合并写入 `claude_desktop_config.json` 的 `mcpServers.omni-clipper`。
- **Cursor**（若存在 `~/.cursor`）：合并写入 `~/.cursor/mcp.json` 的 `mcpServers.omni-clipper`。
- **Codex / 通用 `.agents` 生态**：合并写入 `~/.codex/config.toml`（若存在 `~/.codex`）的 `[mcp_servers.omni-clipper]`，并同步薄 Skill 至共享 `~/.agents/skills/omni-clipper/SKILL.md`。

---

## 7. 留给实现阶段的工程自由度（Left to the Builder）

以下细节不影响产品外部行为与用户核心体验，交由编码实现阶段按工程最佳实践自行裁定：
- 具体内部 Python 异常类层级、重试退避间隔（建议网络请求 2 次指数退避）与超时阈值。
- SQLite `ledger.sqlite3` 的具体索引字段命名与暂存目录过期自动清理时长（默认保留最近 24 小时失败现场便于排障，成功归档后立即清理大体积音视频临时文件）。
- `macos_vision.m` 二进制在 `~/.omni-clipper/bin/` 下的缓存哈希校验机制。
- CLI 终端帮助信息排版、进度条展示细节与单元测试 Mock 夹具的组织结构。
