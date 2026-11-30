# OmniClipper · 全平台 AI 剪藏

**支持 macOS & Windows 双系统 · 一句话把「公众号 · 小红书 · 抖音 · 视频号 · B站 · YouTube · 知乎 · 微博 · 播客 · 网页」变成「Obsidian · 飞书文档 · Notion · 企业微信文档 · 钉钉文档」里的结构化笔记（归档去向完全开放给用户自由单选或多选组合）。**

- **零额外 API 账单**：本地负责抓正文、下防盗链原图、跑原生离线 OCR（macOS Apple Vision / Windows 10·11 Media OCR）与本地 Whisper 语音转写（Apple Silicon MLX / Windows NVIDIA CUDA / CPU 自动适配）；总结与排版直接复用你当前正在对话的 AI Agent（Claude Code / Cursor / Antigravity / DeepSeek Harness / WorkBuddy / Codex）。
- **逐字稿 100% 不漏一字**：支持按指令切换「仅总结 / 含逐字稿」；独创 `append_source_transcript` 本地拼接与字符级归一化校验器，彻底终结大模型重抄长视频逐字稿时的偷懒删减与截断。
- **五大主流文档/知识库自由选择**：内置支持 **Obsidian**、**飞书文档/知识库**、**Notion**、**企业微信文档（微文档）**、**钉钉文档/知识库**，支持随时通过自然语言切换单端保存或多端同步归档（如同时存入 Obsidian + Notion）。
- **隐私零妥协**：绝不读取个人 Chrome / Edge / Safari 日常浏览器 Cookie，所有受限平台均在 `~/.omni-clipper/profiles/` 独立隔离环境按需扫码。

---

## 你在对话框里怎么说 → 知识库里拿到什么

### 场景 1：微信公众号 / 知乎深度长文 → Obsidian 或 Notion
> **你说**：`用 omni-clipper 把这篇公众号同时剪藏进 Obsidian 和 Notion：https://mp.weixin.qq.com/s/...`  
> **拿到**：YAML 元数据 / Notion 数据库属性 + 一句话核心结论与编号要点 + 去除文末拉票广告的**零删改纯净原文** + 自动下载到 `_assets/` 及原生上传至 Notion 的高清防盗链配图。

### 场景 2：小红书 9 图干货卡片 → 飞书 / 企业微信 / 钉钉文档
> **你说**：`用 omni-clipper 剪藏这条小红书图文到飞书知识库（或企业微信文档 / 钉钉文档）：http://xhslink.cn/...`  
> **拿到**：保留 `xsec_token` 抓取全部高清原图 → 自动调用 **macOS Apple Vision 或 Windows Media OCR 离线识别每张卡片上的文字** 并融合进笔记正文 → 连文带图同步创建团队或个人云文档。

### 场景 3：2 小时小宇宙播客 / B 站硬核长视频
> **你说**：`用 omni-clipper 提取这期播客的总结和完整逐字稿，放进 Obsidian 的「播客笔记」目录：https://www.xiaoyuzhoufm.com/episode/...`  
> **拿到**：`摘要` + 带 `[MM:SS]` 锚点的 `亮点汇总` + `#关键词` + `分段章节总结` + **经 100% 源段门禁校验的完整逐字稿**（如果只想看精华，加一句“只要总结不要逐字稿”即可秒切 `summary_only` 模式）。

---

## 支持的 10 大内容源

| 平台 / 类型 | 输入示例 | 核心提取策略 |
| :--- | :--- | :--- |
| **微信公众号** | `https://mp.weixin.qq.com/s/...` | `#js_content` 精准解析、行内尾部配图无损保留、`mmbiz.qpic.cn` 防盗链原图并发本地化 |
| **小红书图文 / 视频** | `xiaohongshu.com/explore/...`、`xhslink.cn/...` | `xsec_token` 短链直连 + 隔离会话兜底；多图轮播自动跑 **Apple Vision (macOS) / Windows Media OCR (Windows) 原生离线识别**；视频优先取内置 SRT 字幕，无字幕转本地 Whisper |
| **抖音视频** | `douyin.com/video/...`、`v.douyin.com/...` | `yt-dlp` 限时试探 -> Playwright 无水印播放器直连抓音频流 + `ffprobe` 时长 `<0.5%` 误差校验 + 本地 Whisper |
| **微信视频号** | `weixin.qq.com/sph/...`、`channels.weixin.qq.com/...` | 独立 `yuanbao` 隔离会话换取 `finder-preview` 真实媒体流跑本地 Whisper 100% 源段校验；受加密流自动引导本地视频直传 |
| **B站视频与专栏** | `bilibili.com/video/BV...`、`b23.tv/...`、`/opus/...` | 自动过滤弹幕，人工 CC 字幕优先于 `ai-zh`，支持分 P（`?p=N`）精准定位，无字幕自动本地转写 |
| **YouTube 视频** | `youtube.com/watch?v=...`、`youtu.be/...` | 优先拉取多语言字幕，无字幕自动提取最佳音轨跑本地 Whisper |
| **知乎回答 / 专栏** | `zhihu.com/question/.../answer/...`、`zhuanlan.zhihu.com/p/...` | 优先解析 SSR `js-initialData` 全文 HTML，遇安全页自动切换隔离 `zhihu` 会话并附带防盗链 `Referer` |
| **微博博文** | `weibo.com/...`、`m.weibo.cn/detail/...` | 自动展开 `isLongText` 超长博文、合并转发原博（`retweeted_status`）并下载九宫格高清原图 |
| **播客单集** | 小宇宙 `xiaoyuzhoufm.com`、Apple Podcasts、RSS / 音频直链 | 解析单集音频直链与原 Shownotes，本地转写逐字稿同时保留原节目时间轴参考 |
| **通用网页 & 本地音视频** | 任意文章 URL 或本地 `.mp4` / `.mp3` / `.m4a` / `.wav` | 静态正文提取 + 空壳 SPA 自动回退 Playwright 渲染；本地录音/视频直走 Whisper 流水线 |

---

## 支持自由选择的 5 大归档目标（单选或任意组合）

保存到哪里完全由你自己在 `omni-clipper init`、配置文件或日常对话里自由指定（`target` 支持逗号组合，例如 `--target obsidian,notion`）：

| 归档目标标识 | 平台名称 | 对接方式与配置命令 |
| :--- | :--- | :--- |
| `obsidian` | **Obsidian 本地知识库** | 写入本地 Markdown + YAML Frontmatter + `_assets/` 原图：`omni-clipper config set --obsidian-root "<目录路径>"` |
| `feishu` | **飞书云文档 / 知识库** | 对接飞书官方开源 CLI（`@./_assets` 原生内嵌图片上传）：`npm i -g @larksuite/cli && lark-cli auth login --domain docs,drive` |
| `notion` | **Notion 页面 / 数据库** | 官方 Notion REST API（支持本地原图 `file_uploads` 直传与长文自动分块）：`omni-clipper config set --notion-api-key "ntn_..." --notion-parent-id "<页面或数据库链接>"` |
| `wecom_doc` | **企业微信文档（微文档）** | 官方企业微信微文档 OpenAPI（`create_doc` + 图片上传 + `batch_update`）：`omni-clipper config set --wecom-corp-id "ww..." --wecom-corp-secret "..." --wecom-admin-users "UserID"` |
| `dingtalk_doc` | **钉钉文档 / 知识库** | 官方钉钉知识库 OpenAPI（`ALIDOC` 创建 + 原生 Markdown 写入）：`omni-clipper config set --dingtalk-app-key "..." --dingtalk-app-secret "..." --dingtalk-operator-id "unionId"` |

---

## 快速安装与一键全机注册（macOS & Windows）

### 1. 安装主程序

```bash
# 方式一：使用 uv 一键安装（macOS / Windows / Linux 通用，推荐）
uv tool install git+https://github.com/nameme0jerry/omni-clipper.git

# 方式二：克隆仓库安装
git clone https://github.com/nameme0jerry/omni-clipper.git
cd omni-clipper && pip install -e .
```

安装音视频基础组件 `ffmpeg`（按操作系统二选一）：
```bash
# macOS
brew install ffmpeg yt-dlp
# Apple Silicon Mac 可选开启 GPU 极速语音转写：
uv tool install mlx-whisper

# Windows (PowerShell / CMD)
winget install Gyan.FFmpeg yt-dlp.yt-dlp
# 注：Windows 10/11 已自带离线 Windows Media OCR 与 Edge 浏览器，NVIDIA 显卡自动启用 CUDA 加速
```

### 2. 交互式初始化并安全注册到本机所有 AI Agent

```bash
# 运行交互式向导：让你自由勾选默认归档目标（Obsidian / 飞书 / Notion / 企业微信文档 / 钉钉文档）并自动注册 Agent
omni-clipper init
```

`omni-clipper init` 在 **macOS 与 Windows** 上均采用**先校验语法 -> 同目录生成 `.omni-clipper.bak` 备份 -> 保留注释与兄弟配置幂等合并 -> 原子替换**策略，自动发现并注册本机客户端：

| 客户端 | macOS 配置路径 | Windows 配置路径 | 显式唤起口令 |
| :--- | :--- | :--- | :--- |
| **Antigravity** | `~/.gemini/config/mcp_config.json` | `%USERPROFILE%\.gemini\config\mcp_config.json` | `/omni-clipper <链接>` 或 `用 omni-clipper` |
| **DeepSeek Harness (`dsh`)** | `~/.dsh/settings.yaml` | `%USERPROFILE%\.dsh\settings.yaml` | `/omni-clipper <链接>` 或 `用 omni-clipper` |
| **WorkBuddy** | `~/.workbuddy/mcp.json` | `%USERPROFILE%\.workbuddy\mcp.json` | `/omni-clipper <链接>` 或 `用 omni-clipper` |
| **Claude Code** | `~/.claude.json` | `%USERPROFILE%\.claude.json` | `/omni-clipper <链接>` 或 `/mcp__omni-clipper__clip` |
| **Claude Desktop** | `~/Library/Application Support/Claude/claude_desktop_config.json` | `%APPDATA%\Claude\claude_desktop_config.json` | 选择 `clip` Prompt 或 `用 omni-clipper` |
| **Cursor** | `~/.cursor/mcp.json` | `%USERPROFILE%\.cursor\mcp.json` | `用 omni-clipper MCP <链接>` |
| **Codex / `.agents`** | `~/.codex/config.toml` | `%USERPROFILE%\.codex\config.toml` | `$omni-clipper <链接>` 或 `用 omni-clipper` |

随时无损卸载清理：
```bash
omni-clipper init --uninstall
```

### 3. 自检与按需平台扫码授权

```bash
# 检查 OCR、Whisper 加速与五大归档端就绪状态
omni-clipper doctor

# 遇到小红书/知乎/微博/抖音/视频号强登录拦截时，弹出独立隔离窗口扫码一次（永不读取个人日常浏览器 Cookie）
omni-clipper login xiaohongshu
omni-clipper login yuanbao
```

---

## 日常在任意 AI Agent 中的多端归档示例

- **归档入默认知识库**：
  > `用 omni-clipper 把这篇公众号剪藏下来：https://mp.weixin.qq.com/s/...`
- **指定存入 Notion 数据库或页面**：
  > `用 omni-clipper 提取这期小宇宙播客的总结和完整逐字稿，存到我的 Notion「AI 播客库」里：https://www.xiaoyuzhoufm.com/episode/...`
- **指定存入企业微信文档或钉钉知识库**：
  > `用 omni-clipper 总结这条 B 站长视频（这次只要总结不要逐字稿），保存到企业微信文档（或钉钉知识库）：https://www.bilibili.com/video/BV...`
- **一次剪藏，多端同步落盘**：
  > `用 omni-clipper 把这条小红书图文笔记（含图上文字）同时保存到 Obsidian、飞书知识库和 Notion：http://xhslink.cn/...`

---

## MCP 工具一览

| 工具名 | 作用 |
| :--- | :--- |
| `clipper_extract` | 路由 10 大平台或本地音视频，输出正文、`asset://` 本地化图片、macOS/Windows 原生离线 OCR、1-based 带时间戳分段逐字稿与历史查重提示 |
| `clipper_destinations` | 列出 Obsidian 子目录树，以及飞书知识库、Notion 页面/数据库、企业微信微文档空间、钉钉知识库与节点列表 |
| `clipper_save` | 执行逐字稿 100% 源段校验（支持 `append_source_transcript=true` 自动拼接）与插图防丢校验，按所选 `target` 写入单端或任意多端组合 |
| `clipper_doctor` | 输出跨平台硬件加速、原生 OCR、隔离 Profile 与五大知识库诊断报告 |
| `clipper_config` | 读取或修改 `~/.omni-clipper/config.json` 多端连接凭证与默认偏好（密钥展示自动脱敏） |

---

## 开发与测试

```bash
python3 -m unittest discover -s tests -v
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
