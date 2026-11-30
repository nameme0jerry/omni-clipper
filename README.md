# OmniClipper · 全平台 AI 剪藏与双知识库归档引擎

**一句话把「公众号 · 小红书 · 抖音 · 视频号 · B站 · YouTube · 知乎 · 微博 · 播客 · 网页」变成 Obsidian 与飞书知识库里的结构化笔记。**

- **零额外 API 账单**：本地负责抓正文、下防盗链原图、跑 Apple Vision 离线 OCR 与 Whisper 语音转写；总结与排版直接复用你当前正在对话的 AI Agent（Claude Code / Cursor / Antigravity / DeepSeek Harness / WorkBuddy / Codex）。
- **逐字稿 100% 不漏一字**：支持按指令切换「仅总结 / 含逐字稿」；独创 `append_source_transcript` 本地拼接与字符级归一化校验器，彻底终结大模型重抄长视频逐字稿时的偷懒删减与截断。
- **隐私零妥协**：绝不读取个人 Chrome / Safari 日常浏览器 Cookie，所有受限平台均在 `~/.omni-clipper/profiles/` 独立隔离环境按需扫码。

---

## 你在对话框里怎么说 → 知识库里拿到什么

### 场景 1：微信公众号 / 知乎深度长文
> **你说**：`用 omni-clipper 把这篇公众号剪藏进 Obsidian：https://mp.weixin.qq.com/s/...`  
> **拿到**：YAML Frontmatter 元数据 + 一句话核心结论与编号要点 + 去除文末拉票广告的**零删改纯净原文** + 自动下载到 `_assets/` 的高清防盗链配图。

### 场景 2：小红书 9 图干货卡片
> **你说**：`用 omni-clipper 剪藏这条小红书图文到飞书知识库：http://xhslink.cn/...`  
> **拿到**：保留 `xsec_token` 抓取全部高清原图 → 自动调用 **macOS 原生 Apple Vision 离线识别每张卡片上的文字** 并融合进笔记正文 → 连文带图原生上传至飞书文档。

### 场景 3：2 小时小宇宙播客 / B 站硬核长视频
> **你说**：`用 omni-clipper 提取这期播客的总结和完整逐字稿，放进 Obsidian 的「播客笔记」目录：https://www.xiaoyuzhoufm.com/episode/...`  
> **拿到**：`摘要` + 带 `[MM:SS]` 锚点的 `亮点汇总` + `#关键词` + `分段章节总结` + **经 100% 源段门禁校验的完整逐字稿**（如果只想看精华，加一句“只要总结不要逐字稿”即可秒切 `summary_only` 模式）。

---

## 支持的 10 大内容源

| 平台 / 类型 | 输入示例 | 核心提取策略 |
| :--- | :--- | :--- |
| **微信公众号** | `https://mp.weixin.qq.com/s/...` | `#js_content` 精准解析、行内尾部配图无损保留、`mmbiz.qpic.cn` 防盗链原图并发本地化 |
| **小红书图文 / 视频** | `xiaohongshu.com/explore/...`、`xhslink.cn/...` | `xsec_token` 短链直连 + 隔离会话兜底；多图轮播自动跑 **Apple Vision 原生离线 OCR**；视频优先取内置 SRT 字幕，无字幕转本地 Whisper |
| **抖音视频** | `douyin.com/video/...`、`v.douyin.com/...` | `yt-dlp` 限时试探 -> Playwright 无水印播放器直连抓音频流 + `ffprobe` 时长 `<0.5%` 误差校验 + 本地 Whisper |
| **微信视频号** | `weixin.qq.com/sph/...`、`channels.weixin.qq.com/...` | 独立 `yuanbao` 隔离会话换取 `finder-preview` 真实媒体流跑本地 Whisper 100% 源段校验；受加密流自动引导本地视频直传 |
| **B站视频与专栏** | `bilibili.com/video/BV...`、`b23.tv/...`、`/opus/...` | 自动过滤弹幕，人工 CC 字幕优先于 `ai-zh`，支持分 P（`?p=N`）精准定位，无字幕自动本地转写 |
| **YouTube 视频** | `youtube.com/watch?v=...`、`youtu.be/...` | 优先拉取多语言字幕，无字幕自动提取最佳音轨跑本地 Whisper |
| **知乎回答 / 专栏** | `zhihu.com/question/.../answer/...`、`zhuanlan.zhihu.com/p/...` | 优先解析 SSR `js-initialData` 全文 HTML，遇安全页自动切换隔离 `zhihu` 会话并附带防盗链 `Referer` |
| **微博博文** | `weibo.com/...`、`m.weibo.cn/detail/...` | 自动展开 `isLongText` 超长博文、合并转发原博（`retweeted_status`）并下载九宫格高清原图 |
| **播客单集** | 小宇宙 `xiaoyuzhoufm.com`、Apple Podcasts、RSS / 音频直链 | 解析单集音频直链与原 Shownotes，本地转写逐字稿同时保留原节目时间轴参考 |
| **通用网页 & 本地音视频** | 任意文章 URL 或本地 `.mp4` / `.mp3` / `.m4a` / `.wav` | 静态正文提取 + 空壳 SPA 自动回退 Playwright 渲染；本地录音/视频直走 Whisper 流水线 |

---

## 快速安装与一键全机注册

### 1. 安装

```bash
# 方式一：uv tool（推荐）
uv tool install .

# 方式二：pipx 或本地虚拟环境可编辑安装
pip install -e .
```

可选系统增强工具（按需安装）：
```bash
# YouTube / B站字幕快通道与音视频封装处理
brew install yt-dlp ffmpeg

# Apple Silicon Mac 开启 GPU 极速语音转写（可选，未装自动回退 faster-whisper）
uv tool install mlx-whisper

# 飞书知识库归档（官方开源 CLI，仅使用飞书端时需要）
npm install -g @larksuite/cli
lark-cli config init && lark-cli auth login --domain docs,wiki,drive
```

### 2. 一键初始化并安全注册到本机所有 AI Agent

```bash
# 交互式初始化：会自动提示输入（或直接拖入）你的 Obsidian 根目录，回车可跳过
omni-clipper init

# 也可以通过参数一步指定：
omni-clipper init --obsidian-root "~/Documents/Obsidian/Inbox"
```

`omni-clipper init` 采用**先校验语法 -> 同目录生成 `.omni-clipper.bak` 备份 -> 保留注释与兄弟配置幂等合并 -> 原子替换**策略，自动发现并注册本机客户端：

| 客户端 | MCP 注册位置与契约 | 配套薄 Skill 位置 |
| :--- | :--- | :--- |
| **Antigravity** | `~/.gemini/config/mcp_config.json` (`mcpServers.omni-clipper`) | `~/.gemini/config/skills/omni-clipper/SKILL.md` |
| **DeepSeek Harness (`dsh`)** | `$DSH_HOME/settings.yaml` (`mcp-manager.servers.omni-clipper`, `transport: "stdio"`) | `~/.dsh/skills/omni-clipper/SKILL.md` |
| **WorkBuddy** | `$WORKBUDDY_CONFIG_DIR/mcp.json` (`mcpServers.omni-clipper`, `type: "stdio"`) | `~/.workbuddy/skills/omni-clipper/SKILL.md` |
| **Claude Code** | `~/.claude.json` (`mcpServers.omni-clipper`, `type: "stdio"`) | `~/.claude/skills/omni-clipper/SKILL.md` |
| **Claude Desktop** | `~/Library/Application Support/Claude/claude_desktop_config.json` | 通过 MCP `instructions` & Prompt 下发 |
| **Cursor** | `~/.cursor/mcp.json` (`mcpServers.omni-clipper`) | 通过 MCP `instructions` & Prompt 下发 |
| **Codex / `.agents`** | `~/.codex/config.toml` (`[mcp_servers."omni-clipper"]`) | `~/.agents/skills/omni-clipper/SKILL.md` |

随时无损卸载清理：
```bash
omni-clipper init --uninstall
```

### 3. 自检与按需平台扫码授权

```bash
# 检查 OCR、Whisper 加速、Obsidian 路径与飞书授权就绪度
omni-clipper doctor

# 遇到小红书/知乎/微博/抖音/视频号强登录拦截时，弹出独立隔离窗口扫码一次（永不读取个人日常浏览器 Cookie）
omni-clipper login xiaohongshu
omni-clipper login yuanbao
```

---

## 日常在任意 AI Agent 中的使用示例

注册完成后，在任意客户端对话中直接用自然语言吩咐即可：

- **默认归档入 Obsidian**：
  > 把这篇公众号剪藏进我的 Obsidian：`https://mp.weixin.qq.com/s/...`
- **指定子目录或飞书知识库**：
  > 帮我提取这期小宇宙播客的总结和完整逐字稿，存到飞书知识库的「AI 播客精读」目录下：`https://www.xiaoyuzhoufm.com/episode/...`
- **按指令切换「仅总结 / 含逐字稿」**：
  > 总结这条 B 站长视频，这次只要总结不要逐字稿，放进 Obsidian 的「技术调研」文件夹：`https://www.bilibili.com/video/BV...`
- **双端同存**：
  > 把这条小红书图文笔记（含图上文字）同时归档到 Obsidian 和飞书个人知识库：`http://xhslink.cn/...`

---

## MCP 工具一览

| 工具名 | 作用 |
| :--- | :--- |
| `clipper_extract` | 路由 10 大平台或本地音视频，输出正文、`asset://` 本地化图片、离线 OCR 文字、1-based 带时间戳分段逐字稿与历史查重提示 |
| `clipper_destinations` | 列出本地 Obsidian 子文件夹树与飞书知识空间/节点列表 |
| `clipper_save` | 执行逐字稿 100% 源段完整性校验（支持 `append_source_transcript=true` 零 Token 损耗自动拼接长逐字稿）与插图防丢校验，写入 Obsidian / 飞书并记录 SQLite 查重账本 |
| `clipper_doctor` | 输出硬件加速、依赖组件、隔离 Profile 与双端知识库诊断报告 |
| `clipper_config` | 读取或修改 `~/.omni-clipper/config.json` 默认偏好 |

---

## 开发与测试

```bash
python3 -m unittest discover -s tests -v
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
