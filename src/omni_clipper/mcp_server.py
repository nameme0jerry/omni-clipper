"""Zero-dependency, FD-isolated Model Context Protocol (MCP) Stdio Server for OmniClipper."""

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
    "OmniClipper 全平台剪藏与双知识库归档引擎："
    "1) 先调 clipper_extract 提取公众号/小红书/抖音/视频号/B站/YouTube/知乎/微博/播客/网页的纯净图文、防盗链本地资产与带时间戳逐字稿；"
    "2) 若用户指定了模糊目录或飞书空间，调 clipper_destinations 查询目录/节点列表；"
    "3) 按规范生成中文总结与纯净正文（图文须保留所有 asset:// 插图占位符；中文音视频可设 append_source_transcript=true 由引擎自动拼接 100% 源逐字稿），最后调 clipper_save 完成校验并写入 Obsidian 或飞书知识库。"
)


TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "clipper_extract",
        "description": (
            "提取任意支持平台（微信公众号、小红书图文/视频、抖音、微信视频号、B站、YouTube、知乎、微博、小宇宙/Apple播客、通用网页或本地音视频文件）"
            "的正文、防盗链本地化图片（asset:// 占位符）、离线卡片 OCR 文字或带时间戳的语音逐字稿。"
            "注意：请原样传入原始链接（尤其是小红书 xhslink.cn 短链切勿自行展开）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "待剪藏的原始 URL 或本地音视频文件绝对路径。",
                },
                "whisper_model": {
                    "type": "string",
                    "description": "无字幕音视频转写模型大小（默认读取配置 medium；可选 tiny/base/small/medium/large-v3）。",
                },
                "whisper_backend": {
                    "type": "string",
                    "enum": ["auto", "mlx", "faster-whisper"],
                    "description": "Whisper 后端选择（默认 auto：Apple Silicon 优先 MLX GPU 加速，自动回退 faster-whisper）。",
                },
                "subs_only": {
                    "type": "boolean",
                    "description": "仅提取平台现成字幕，若无字幕则不跑本地 Whisper 转写（默认 false）。",
                },
                "title_hint": {
                    "type": "string",
                    "description": "可选自定义标题覆盖（常用于无标题本地录音文件）。",
                },
            },
            "required": ["source"],
        },
    },
    {
        "name": "clipper_destinations",
        "description": "查询本地 Obsidian 配置根目录下的现有子文件夹结构，以及飞书知识库（Wiki）的空间与节点列表，便于按用户自然语言指引精准路由归档位置。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "enum": ["all", "obsidian", "feishu", "both"],
                    "description": "查询哪一端的目录结构（默认 all）。",
                },
                "feishu_space_id": {
                    "type": "string",
                    "description": "可选：指定飞书知识空间 space_id 以列出该空间下的节点树；省略则列出全部知识空间。",
                },
                "feishu_parent_token": {
                    "type": "string",
                    "description": "可选：配合 feishu_space_id 列出指定父节点下的子节点。",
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
            "对整理好的 AI 总结与纯净 Markdown 笔记执行完整性门禁校验（校验逐字稿 100% 不漏段或校验图文 asset:// 插图未丢失），"
            "随后自动完成图片落盘与路径重写，归档至本地 Obsidian 和/或飞书知识库。"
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
                    "enum": ["obsidian", "feishu", "both"],
                    "description": "归档目标：obsidian（本地库）、feishu（飞书知识库）或 both（双端同存）；省略时使用用户配置的默认目标。",
                },
                "content_mode": {
                    "type": "string",
                    "enum": ["article", "summary_and_transcript", "summary_only"],
                    "description": "图文传 article；音视频/播客按用户指令传 summary_and_transcript（默认含完整逐字稿）或 summary_only（仅总结不含逐字稿）。",
                },
                "append_source_transcript": {
                    "type": "boolean",
                    "description": "长视频省 Token 推荐项：设为 true 时，本地引擎在校验总结栏目后自动把 100% 完整源逐字稿（含 revisions 修正）分段拼接到文末。",
                },
                "revisions": {
                    "type": "array",
                    "description": "可选：逐字稿同音错字修正或外语逐段翻译映射（1-based 闭区间段号，按序不重叠，每项最多 20 段）。",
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
                    "description": "可选：Obsidian 根目录下的相对子文件夹路径（例如 '公众号精选' 或 '视频笔记/AI'）。",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：附加到笔记 YAML Frontmatter 的标签列表。",
                },
                "frontmatter": {
                    "type": "object",
                    "description": "可选：附加到 Obsidian YAML Frontmatter 的额外键值属性。",
                },
                "feishu_space_id": {
                    "type": "string",
                    "description": "可选：飞书目标知识空间 space_id（与 feishu_parent_token 均省略时默认存入『我的知识库 my_library』）。",
                },
                "feishu_parent_token": {
                    "type": "string",
                    "description": "可选：飞书知识库指定父节点 node_token。",
                },
                "allow_missing_assets": {
                    "type": "boolean",
                    "description": "仅当用户明确要求删除原帖配图时设为 true（默认 false，漏图会拦截提醒）。",
                },
                "allow_duplicate": {
                    "type": "boolean",
                    "description": "是否允许对已剪藏过的同一 URL 再次归档（默认 true，生成不覆盖旧笔记的新文件）。",
                },
                "overwrite": {
                    "type": "boolean",
                    "description": "同名 Obsidian 文件是否直接覆盖（默认 false，自动追加 _2 后缀保护旧笔记）。",
                },
            },
            "required": ["job_id", "title", "markdown_body"],
        },
    },
    {
        "name": "clipper_doctor",
        "description": "诊断本机剪藏引擎就绪状态：检查 Apple Vision / RapidOCR、MLX / faster-whisper、yt-dlp、ffmpeg、各平台隔离登录会话、Obsidian 路径及飞书 lark-cli 授权状态。",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "clipper_config",
        "description": "读取或更新 ~/.omni-clipper/config.json 用户偏好配置（如 obsidian_root、default_target、default_video_mode、默认飞书空间等）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["get", "set"],
                    "description": "get 读取当前配置，set 更新指定字段（默认 get）。",
                },
                "obsidian_root": {
                    "type": "string",
                    "description": "本地 Obsidian 剪藏根目录绝对路径。",
                },
                "default_target": {
                    "type": "string",
                    "enum": ["obsidian", "feishu", "both"],
                    "description": "用户未在指令中指定目标知识库时的默认落点。",
                },
                "default_video_mode": {
                    "type": "string",
                    "enum": ["summary_and_transcript", "summary_only"],
                    "description": "音视频与播客的默认剪藏模式。",
                },
                "default_whisper_model": {
                    "type": "string",
                    "description": "默认本地 Whisper 转写模型大小（如 medium / small / large-v3）。",
                },
                "default_whisper_backend": {
                    "type": "string",
                    "enum": ["auto", "mlx", "faster-whisper"],
                    "description": "默认本地 Whisper 推理后端。",
                },
                "feishu_default_space_id": {
                    "type": "string",
                    "description": "默认飞书知识空间 space_id。",
                },
                "feishu_default_parent_token": {
                    "type": "string",
                    "description": "默认飞书知识库父节点 token。",
                },
            },
        },
    },
]


PROMPTS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "clip",
        "description": "一键剪藏任意平台链接或本地音视频为 AI 总结 + 纯净 Markdown 并归档入 Obsidian 或飞书知识库",
        "arguments": [
            {"name": "source", "description": "待剪藏链接或本地音视频文件路径", "required": True},
            {"name": "instruction", "description": "可选归档要求（如存入飞书某知识库、Obsidian 子目录、仅总结不含逐字稿等）", "required": False},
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

    # Notifications have no `id`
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
    """
    Read next JSON-RPC message from `stdin_buf`.
    Supports standard MCP newline-delimited JSON as well as Content-Length header framing.
    Returns `(parsed_dict_or_None_on_EOF, framing_mode)`.
    """
    while True:
        line = stdin_buf.readline()
        if not line:
            return None, "line"
        stripped = line.strip()
        if not stripped:
            continue

        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            # Consume remaining headers until blank line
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
    """Run the MCP Stdio loop with OS-level stdout FD isolation."""
    rpc_fd = os.dup(sys.stdout.fileno())
    os.set_inheritable(rpc_fd, False)
    # Redirect fd 1 -> stderr so subprocesses and C libraries cannot pollute JSON-RPC stdout
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr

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
