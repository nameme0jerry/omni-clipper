---
name: omni-clipper
description: 将微信公众号、小红书图文/视频、抖音、微信视频号、B站、YouTube、知乎、微博、播客及通用网页一键提取为 AI 结构化总结与纯净 Markdown 笔记（支持防盗链图片本地化、macOS/Windows 原生离线 OCR 与 100% 校验逐字稿），并按用户指引自由归档入 Obsidian、飞书文档/知识库、Notion、企业微信文档或钉钉文档。
---

# OmniClipper · 全平台智能剪藏与多端文档归档规程

当用户给出链接或本地音视频文件并要求剪藏、总结、提取逐字稿、转存 Markdown 或归档入知识库时，优先使用 `omni-clipper` MCP 工具执行以下三步标准闭环（无需任何外部付费大模型 API Key）：

## 第一步：确定性提取（`clipper_extract`）

调用 `clipper_extract(source="<URL 或本地音视频路径>")`：
- **严禁自行改写短链**：尤其是小红书 `xhslink.cn` 短链必须原样传入（手动展开会丢失 `xsec_token` 导致失败）。
- 若返回 `error_code` 为 `auth_required` 或 `verification_required`，直接向用户展示返回中的 `next_actions`（如在终端运行 `omni-clipper login <platform>` 扫码一次，或视频号改传本地视频文件路径），不盲目重试或读取个人日常浏览器隐私 Cookie。
- **目标落点路由**：支持五大归档端 —— `obsidian`（本地库）、`feishu`（飞书文档/知识库）、`notion`（Notion 页面/数据库）、`wecom_doc`（企业微信文档）、`dingtalk_doc`（钉钉文档/知识库），且支持逗号组合同时归档多端（如 `"obsidian,notion"`）。若用户在指令中提到模糊的目标目录/空间/数据库（如“放进 Notion 的 AI 选题库”或“存到钉钉的产品知识库”），调用 `clipper_destinations` 查询对应端的节点 ID；未提具体平台时沿用用户的 `default_target` 默认配置。

## 第二步：AI 总结与零删改纯净排版

基于 `clipper_extract` 返回的数据，按内容类别整理 `markdown_body`：

### A. 图文 / 社交笔记（公众号、小红书图文、知乎、微博、网页）
1. **前置核心摘要**：
   - 先用一句话概括全文（人物/主体 + 事件/主题 + 核心结论），点明几大要点；
   - 再列出 2–4 条带粗体小标题的编号要点（`1. **主题** — 核心论据与关键数字`）。
2. **分隔线 `---` 下方的纯净正文**：
   - **严格保留原文实质内容**：不缩写、不改写作者原意；仅根据语义逻辑补充清晰小标题、列表层级与重点加粗。
   - **语义清理尾部噪声**：识别正文逻辑终点，删除文末“分享点赞在看”“扫码关注公众号”“App 内打开”“热门评论列表”等平台尾部推广杂讯；禁止用“总结/结语”做机械截断。
   - **100% 保留正文插图占位符**：原样保留所有 `![...](asset://img_XX.ext)` 标记及顺序（保存时引擎会自动展开为本地 `_assets/` 或上传至飞书 / Notion / 企业微信文档）。
   - **小红书卡片图文字融合**：若 `assets` 中带有离线 OCR（macOS Apple Vision / Windows Media OCR / RapidOCR）提取的 `ocr_text`，将其整理在对应图片下方或正文中；若 `ocr_status == "delegate_to_host_vision"`，直接读取本地图片路径提取图内文字并合入正文。

### B. 音视频 / 播客（B站、YouTube、抖音、视频号、小红书视频、播客、本地音视频）
按用户指令决定 `content_mode`：默认 `"summary_and_transcript"`（含逐字稿）；若用户明确说“只要总结 / 不要逐字稿”则用 `"summary_only"`。

固定栏目顺序（简体中文，保留关键术语原文，不使用花哨表情符号）：
```markdown
## 视频或播客标题

**摘要**
（一段话概括背景、主讲人与核心结论）

**亮点汇总**
- [01:14] （关键观点、案例或数据及其上下文）

**关键词**
#关键词1 #关键词2 #关键词3

**分段视频总结**

（00:00 - 章节小标题）
（该时间段的核心论述、案例与数字，2–4 句话）
```
- **当 `content_mode == "summary_and_transcript"` 时**：
  - **中文长视频/长播客推荐做法**：在 `markdown_body` 中只写到上面的 `分段视频总结` 为止，调用 `clipper_save` 时传 `append_source_transcript=true`（如有核实过的同音错字修正，仅把对应段号传入 `revisions`），由本地引擎完成校验并自动将 100% 完整源段逐字稿拼入文末，避免长文本截断。
  - **外语视频翻译或全文精细标点重排**：在 `markdown_body` 末尾加上 `**全文逐字稿（必须完整输出）**` 并按源段顺序完整输出，同时提供对应的 `revisions` 段范围映射。

## 第三步：门禁校验并按所选目标归档（`clipper_save`）

调用 `clipper_save` 写入用户选择的目标文档平台（`target` 可传 `obsidian` / `feishu` / `notion` / `wecom_doc` / `dingtalk_doc` 或逗号组合）：
- 若校验器返回漏段、顺序偏差或丢失 `asset://` 插图报错，按报错指出的具体段落或图片编号修正后再次调用 `clipper_save`，绝不伪造保存成功。
- 保存成功后，向用户简洁汇报生成的本地笔记路径和/或对应线上文档（飞书 / Notion / 企业微信文档 / 钉钉文档）访问链接。
