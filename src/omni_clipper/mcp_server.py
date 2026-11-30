"""Zero-dependency, cross-platform (macOS & Windows binary-safe) MCP Stdio Server for OmniClipper."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import traceback
from typing import Any, BinaryIO, Dict, List, Optional, Tuple

from . import __version__
from .agent_installer import bundled_skill_text
from .doctor import run_doctor
from .models import ClipperError
from .service import run_config, run_destinations, run_extract, run_save


SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)

SERVER_INSTRUCTIONS = (
    "OmniClipper 跨平台（macOS & Windows）全网剪藏与多端文档归档引擎："
    "1) 先调 clipper_extract 提取公众号/小红书/抖音/视频号/B站/YouTube/知乎/微博/播客/网页的正文、防盗链本地资产、原生离线 OCR 或带时间戳逐字稿；"
    "2) 若用户指定了具体目录、知识空间或数据库，调 clipper_destinations 查询 Obsidian / 飞书 / Notion / 企业微信文档 / 钉钉文档的可用目录列表；"
    "3) 按规范生成中文总结与纯净正文（图文须保留所有 asset:// 插图占位符；中文长音视频可设 append_source_transcript=true 由引擎自动拼接 100% 源逐字稿），"
    "最后调 clipper_save 按用户选择的 target（支持 obsidian / feishu / notion / wecom_doc / dingtalk_doc 单选或逗号组合多选）完成校验与归档。"
)


TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "clipper_extract",
        "description": (
            "提取任意支持平台（微信公众号、小红书图文/视频、抖音、微信视频号、B站、YouTube、知乎、微博、小宇宙/Apple播客、通用网页或本地音视频文件）"
            "的正文、防盗链本地化图片（asset:// 占位符）、原生离线卡片 OCR（macOS Apple Vision / Windows Media OCR）或带时间戳的语音逐字稿。"
            "注意：请原样传入原始链接（尤其是小红书 xhslink.cn 短链切勿自行展开）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "待剪藏的原始 URL 或本地音视频文件路径。",
                },
                "whisper_model": {
                    "type": "string",
                    "description": "无字幕音视频转写模型大小（默认 medium；可选 tiny/base/small/medium/large-v3）。",
                },
                "whisper_backend": {
                    "type": "string",
                    "enum": ["auto", "mlx", "faster-whisper"],
                    "description": "Whisper 后端选择（默认 auto：Apple Silicon 优先 MLX，Windows/Linux 自动检测 CUDA 或回退 CPU）。",
                },
                "subs_only": {
                    "type": "boolean",
                    "description": "仅提取平台现成字幕，若无字幕则不跑本地 Whisper 转写（默认 false）。",
                },
                "title_hint": {
                    "type": "string",
                    "description": "可选自定义标题覆盖。",
                },
            },
            "required": ["source"],
        },
    },
    {
        "name": "clipper_destinations",
        "description": "查询本地 Obsidian 子目录树，以及飞书知识库、Notion 页面/数据库、企业微信文档空间、钉钉知识库与目录节点列表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "查询哪一端（默认 all；可选 obsidian / feishu / notion / wecom_doc / dingtalk_doc 或逗号组合）。",
                },
                "feishu_space_id": {
                    "type": "string",
                    "description": "可选：指定飞书知识空间 space_id 列出节点。",
                },
                "feishu_parent_token": {
                    "type": "string",
                    "description": "可选：指定飞书父节点 token。",
                },
                "notion_query": {
                    "type": "string",
                    "description": "可选：按关键词搜索已授权的 Notion 页面或数据库。",
                },
                "wecom_space_id": {
                    "type": "string",
                    "description": "可选：指定企业微信微文档 spaceid 查看空间详情。",
                },
                "dingtalk_workspace_id": {
                    "type": "string",
                    "description": "可选：指定钉钉知识库 workspaceId 列出其下目录节点。",
                },
                "dingtalk_parent_node_id": {
                    "type": "string",
                    "description": "可选：指定钉钉知识库父节点 parentDentryUuid。",
                },
                "obsidian_max_depth": {
                    "type": "integer",
                    "description": "Obsidian 子目录扫描深度（1~4，默认 2）。",
                },
                "check_url": {
                    "type": "string",
                    "description": "可选：检查某条 URL 是否已在本地历史账本中归档过。",
                },
            },
        },
    },
    {
        "name": "clipper_save",
        "description": (
            "对整理好的 AI 总结与纯净 Markdown 笔记执行完整性门禁校验（逐字稿 100% 不漏段、图文 asset:// 插图防丢失），"
            "并按用户选择归档至 Obsidian、飞书文档/知识库、Notion、企业微信文档、钉钉文档中的任意一端或多端组合。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {
                    "type": "string",
                    "description": "由 clipper_extract 返回的暂存任务 ID。",
                },
                "title": {
                    "type": "string",
                    "description": "最终笔记标题。",
                },
                "markdown_body": {
                    "type": "string",
                    "description": (
                        "宿主 Agent 生成的 Markdown 正文。图文须包含核心摘要 + 分隔线 + 保留全部 asset:// 插图的纯净原文；"
                        "音视频须包含『摘要』『亮点汇总（带 [MM:SS]）』『关键词』『分段视频总结』（若设 append_source_transcript=true 则无需手抄逐字稿）。"
                    ),
                },
                "target": {
                    "type": "string",
                    "description": (
                        "归档目标（省略时沿用用户默认配置）：可选 obsidian / feishu / notion / wecom_doc / dingtalk_doc，"
                        "也支持逗号分隔同时归档多端（如 'obsidian,notion' 或 'feishu,wecom_doc'）。"
                    ),
                },
                "content_mode": {
                    "type": "string",
                    "enum": ["article", "summary_and_transcript", "summary_only"],
                    "description": "图文传 article；音视频/播客按指令传 summary_and_transcript（默认含逐字稿）或 summary_only（仅总结）。",
                },
                "append_source_transcript": {
                    "type": "boolean",
                    "description": "长视频省 Token 推荐项：设为 true 时由本地引擎自动把 100% 完整源逐字稿分段拼接到文末。",
                },
                "revisions": {
                    "type": "array",
                    "description": "可选：逐字稿同音错字修正或外语逐段翻译映射（1-based 闭区间段号，每项最多 20 段）。",
                    "items": {
                        "type": "object",
                        "properties": {
                            "start": {"type": "integer", "description": "起始源段号（从 1 开始）"},
                            "end": {"type": "integer", "description": "结束源段号（闭区间）"},
                            "text": {"type": "string", "description": "修正或翻译后的文本"},
                        },
                        "required": ["start", "end", "text"],
                    },
                },
                "obsidian_subfolder": {
                    "type": "string",
                    "description": "可选：Obsidian 相对子文件夹（如 '公众号精选'）。",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：标签列表（用于 Obsidian YAML 或 Notion 数据库标签列）。",
                },
                "frontmatter": {
                    "type": "object",
                    "description": "可选：附加到 Obsidian YAML Frontmatter 的额外键值属性。",
                },
                "feishu_space_id": {
                    "type": "string",
                    "description": "可选：飞书目标知识空间 space_id（省略默认存入我的知识库 my_library）。",
                },
                "feishu_parent_token": {
                    "type": "string",
                    "description": "可选：飞书知识库指定父节点 node_token。",
                },
                "notion_parent_id": {
                    "type": "string",
                    "description": "可选：Notion 目标父页面或数据库的 ID / URL。",
                },
                "wecom_space_id": {
                    "type": "string",
                    "description": "可选：企业微信微文档目标空间 spaceid。",
                },
                "wecom_father_id": {
                    "type": "string",
                    "description": "可选：企业微信微文档父目录 fatherid。",
                },
                "dingtalk_workspace_id": {
                    "type": "string",
                    "description": "可选：钉钉目标知识库 workspaceId。",
                },
                "dingtalk_parent_node_id": {
                    "type": "string",
                    "description": "可选：钉钉目标父目录节点 parentDentryUuid。",
                },
                "allow_missing_assets": {
                    "type": "boolean",
                    "description": "仅当用户明确要求删除原帖配图时设为 true（默认 false）。",
                },
                "allow_duplicate": {
                    "type": "boolean",
                    "description": "是否允许对已剪藏过的同一 URL 再次归档（默认 true）。",
                },
                "overwrite": {
                    "type": "boolean",
                    "description": "同名 Obsidian 文件是否直接覆盖（默认 false）。",
                },
            },
            "required": ["job_id", "title", "markdown_body"],
        },
    },
    {
        "name": "clipper_doctor",
        "description": "诊断本机剪藏引擎状态（macOS / Windows / Linux）：检查原生离线 OCR、Whisper GPU/CPU 加速、隔离登录会话及五大归档端（Obsidian / 飞书 / Notion / 企业微信文档 / 钉钉文档）就绪状态。",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "clipper_config",
        "description": "读取或更新 ~/.omni-clipper/config.json 用户偏好配置（如默认归档目标 default_target 及 Obsidian / 飞书 / Notion / 企业微信文档 / 钉钉文档连接参数）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["get", "set"],
                    "description": "get 读取当前配置（密钥自动脱敏），set 更新指定字段。",
                },
                "default_target": {
                    "type": "string",
                    "description": "默认归档目标：obsidian / feishu / notion / wecom_doc / dingtalk_doc（支持逗号多选如 'obsidian,notion'）。",
                },
                "default_video_mode": {
                    "type": "string",
                    "enum": ["summary_and_transcript", "summary_only"],
                    "description": "音视频与播客默认剪藏模式。",
                },
                "default_whisper_model": {
                    "type": "string",
                    "description": "默认本地 Whisper 模型大小（如 medium / small / large-v3）。",
                },
                "default_whisper_backend": {
                    "type": "string",
                    "enum": ["auto", "mlx", "faster-whisper"],
                    "description": "默认本地 Whisper 推理后端。",
                },
                "obsidian_root": {"type": "string", "description": "本地 Obsidian 剪藏根目录路径。"},
                "feishu_default_space_id": {"type": "string", "description": "默认飞书知识空间 space_id。"},
                "feishu_default_parent_token": {"type": "string", "description": "默认飞书父节点 token。"},
                "notion_api_key": {"type": "string", "description": "Notion Internal Integration Secret (ntn_...)。"},
                "notion_default_parent_id": {"type": "string", "description": "默认 Notion 父页面或数据库 ID / 链接。"},
                "wecom_corp_id": {"type": "string", "description": "企业微信 CorpID。"},
                "wecom_corp_secret": {"type": "string", "description": "企业微信自建应用 Secret（需开启微文档权限）。"},
                "wecom_default_space_id": {"type": "string", "description": "默认企业微信文档 spaceid。"},
                "wecom_default_father_id": {"type": "string", "description": "默认企业微信文档 fatherid。"},
                "wecom_admin_users": {"type": "string", "description": "自动授予文档管理员权限的企业微信 UserID（逗号分隔）。"},
                "dingtalk_app_key": {"type": "string", "description": "钉钉开放平台应用 AppKey。"},
                "dingtalk_app_secret": {"type": "string", "description": "钉钉开放平台应用 AppSecret。"},
                "dingtalk_operator_id": {"type": "string", "description": "钉钉文档操作人 unionId。"},
                "dingtalk_default_workspace_id": {"type": "string", "description": "默认钉钉知识库 workspaceId。"},
                "dingtalk_default_parent_node_id": {"type": "string", "description": "默认钉钉知识库父节点 ID。"},
            },
        },
    },
]


PROMPTS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "clip",
        "description": "一键剪藏任意平台链接或本地音视频并归档至 Obsidian / 飞书 / Notion / 企业微信文档 / 钉钉文档",
        "arguments": [
            {"name": "source", "description": "待剪藏链接或本地音视频文件路径", "required": True},
            {"name": "instruction", "description": "可选归档要求（如存入 Notion / 企业微信文档 / 钉钉知识库 / 飞书 / Obsidian，或仅总结不含逐字稿）", "required": False},
        ],
    }
]


def dispatch_tool_call(name: str, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    """Execute one MCP tool call and return `(payload_dict, is_error)`."""
    args = arguments or {}
    try:
        if name == "clipper_extract":
            res = run_extract(
                str(args.get("source") or ""),
                whisper_model=args.get("whisper_model"),
                whisper_backend=args.get("whisper_backend"),
                subs_only=bool(args.get("subs_only", False)),
                title_hint=args.get("title_hint"),
            )
            return res, False

        if name == "clipper_destinations":
            res = run_destinations(
                target=str(args.get("target") or "all"),
                feishu_space_id=args.get("feishu_space_id"),
                feishu_parent_token=args.get("feishu_parent_token"),
                notion_query=args.get("notion_query"),
                wecom_space_id=args.get("wecom_space_id"),
                dingtalk_workspace_id=args.get("dingtalk_workspace_id"),
                dingtalk_parent_node_id=args.get("dingtalk_parent_node_id"),
                obsidian_max_depth=int(args.get("obsidian_max_depth", 2)),
                check_url=args.get("check_url"),
            )
            return res, False

        if name == "clipper_save":
            res = run_save(
                job_id=str(args.get("job_id") or ""),
                title=str(args.get("title") or ""),
                markdown_body=str(args.get("markdown_body") or ""),
                target=args.get("target"),
                content_mode=args.get("content_mode"),
                append_source_transcript=bool(args.get("append_source_transcript", False)),
                revisions=args.get("revisions"),
                obsidian_subfolder=args.get("obsidian_subfolder"),
                tags=args.get("tags"),
                frontmatter=args.get("frontmatter"),
                feishu_space_id=args.get("feishu_space_id"),
                feishu_parent_token=args.get("feishu_parent_token"),
                notion_parent_id=args.get("notion_parent_id"),
                wecom_space_id=args.get("wecom_space_id"),
                wecom_father_id=args.get("wecom_father_id"),
                dingtalk_workspace_id=args.get("dingtalk_workspace_id"),
                dingtalk_parent_node_id=args.get("dingtalk_parent_node_id"),
                allow_missing_assets=bool(args.get("allow_missing_assets", False)),
                allow_duplicate=bool(args.get("allow_duplicate", True)),
                overwrite=bool(args.get("overwrite", False)),
            )
            return res, False

        if name == "clipper_doctor":
            return run_doctor(), False

        if name == "clipper_config":
            res = run_config(
                action=str(args.get("action") or "get"),
                obsidian_root=args.get("obsidian_root"),
                default_target=args.get("default_target"),
                default_video_mode=args.get("default_video_mode"),
                default_whisper_model=args.get("default_whisper_model"),
                default_whisper_backend=args.get("default_whisper_backend"),
                feishu_default_space_id=args.get("feishu_default_space_id"),
                feishu_default_parent_token=args.get("feishu_default_parent_token"),
                notion_api_key=args.get("notion_api_key"),
                notion_default_parent_id=args.get("notion_default_parent_id"),
                wecom_corp_id=args.get("wecom_corp_id"),
                wecom_corp_secret=args.get("wecom_corp_secret"),
                wecom_default_space_id=args.get("wecom_default_space_id"),
                wecom_default_father_id=args.get("wecom_default_father_id"),
                wecom_admin_users=args.get("wecom_admin_users"),
                dingtalk_app_key=args.get("dingtalk_app_key"),
                dingtalk_app_secret=args.get("dingtalk_app_secret"),
                dingtalk_operator_id=args.get("dingtalk_operator_id"),
                dingtalk_default_workspace_id=args.get("dingtalk_default_workspace_id"),
                dingtalk_default_parent_node_id=args.get("dingtalk_default_parent_node_id"),
            )
            return res, False

        return {"ok": False, "error_code": "unknown_tool", "error": f"未知工具: {name!r}"}, True
    except ClipperError as exc:
        return exc.to_dict(), True
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "internal_error",
            "error": f"{exc.__class__.__name__}: {exc}",
            "traceback": traceback.format_exc(limit=6),
        }, True


def handle_rpc_request(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Process one JSON-RPC 2.0 message; return response dict (or None for notifications)."""
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if req_id is None:
        return None

    if method == "initialize":
        client_ver = str(params.get("protocolVersion") or "")
        negotiated = client_ver if client_ver in SUPPORTED_PROTOCOL_VERSIONS else "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {
                    "name": "omni-clipper",
                    "version": __version__,
                },
                "instructions": SERVER_INSTRUCTIONS,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SCHEMA}}

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        with contextlib.redirect_stdout(sys.stderr):
            payload, is_err = dispatch_tool_call(tool_name, tool_args)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(payload, ensure_ascii=False, indent=2),
                    }
                ],
                "isError": is_err,
            },
        }

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": PROMPTS_SCHEMA}}

    if method == "prompts/get":
        p_name = str(params.get("name") or "")
        if p_name != "clip":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Unknown prompt: {p_name}"},
            }
        p_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        src = str(p_args.get("source") or "").strip()
        inst = str(p_args.get("instruction") or "").strip()
        user_task = f"请使用 omni-clipper 剪藏该内容：{src}"
        if inst:
            user_task += f"\n附加归档指引：{inst}"
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "description": "OmniClipper 标准剪藏工作流",
                "messages": [
                    {
                        "role": "user",
                        "content": {
                            "type": "text",
                            "text": f"{user_task}\n\n---\n{bundled_skill_text()}",
                        },
                    }
                ],
            },
        }

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}

    if method == "resources/templates/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": []}}

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _read_next_rpc_message(stdin_buf: BinaryIO) -> Tuple[Optional[Dict[str, Any]], str]:
    while True:
        line = stdin_buf.readline()
        if not line:
            return None, "line"
        stripped = line.strip()
        if not stripped:
            continue

        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = stdin_buf.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stdin_buf.read(length)
            if not body:
                return None, "header"
            return json.loads(body.decode("utf-8")), "header"

        return json.loads(stripped.decode("utf-8")), "line"


def _write_rpc_message(out_buf: BinaryIO, payload: Dict[str, Any], mode: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if mode == "header":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        out_buf.write(header + encoded)
    else:
        out_buf.write(encoded + b"\n")
    out_buf.flush()


def serve_stdio() -> int:
    """Run the MCP Stdio loop with OS-level stdout FD isolation and Windows binary-mode safety."""
    if sys.platform == "win32":
        import msvcrt  # type: ignore

        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)

    rpc_fd = os.dup(sys.stdout.fileno())
    try:
        os.set_inheritable(rpc_fd, False)
    except OSError:
        pass
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr

    if sys.platform == "win32":
        import msvcrt  # type: ignore

        msvcrt.setmode(rpc_fd, os.O_BINARY)

    rpc_out = os.fdopen(rpc_fd, "wb", buffering=0)
    stdin_buf = sys.stdin.buffer

    try:
        while True:
            try:
                msg, mode = _read_next_rpc_message(stdin_buf)
            except json.JSONDecodeError as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                _write_rpc_message(rpc_out, err_resp, "line")
                continue

            if msg is None:
                break

            if isinstance(msg, list):
                responses = [r for item in msg if isinstance(item, dict) for r in [handle_rpc_request(item)] if r is not None]
                if responses:
                    _write_rpc_message(rpc_out, responses, mode)  # type: ignore[arg-type]
                continue

            if not isinstance(msg, dict):
                continue

            resp = handle_rpc_request(msg)
            if resp is not None:
                _write_rpc_message(rpc_out, resp, mode)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            rpc_out.close()
        except OSError:
            pass
    return 0
