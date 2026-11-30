"""Command-line interface (`omni-clipper` / `oclip`) for setup, login, MCP serving, and scripting."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .agent_installer import register_all_agents
from .browser_profile import PLATFORM_LOGIN_URLS, interactive_login
from .config import (
    VALID_TARGETS,
    VALID_VIDEO_MODES,
    get_clipper_home,
    infer_default_target,
    load_config,
    save_config,
)
from .doctor import run_doctor
from .mcp_server import serve_stdio
from .models import ClipperError
from .service import run_config, run_destinations, run_extract, run_save
from .sinks.feishu_sink import check_feishu_status


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _cmd_init(args: argparse.Namespace) -> int:
    home = get_clipper_home()
    cfg = load_config(home)
    feishu_info = check_feishu_status()

    if not args.uninstall:
        if args.obsidian_root is not None:
            cfg.obsidian_root = str(Path(args.obsidian_root).expanduser())
        elif not cfg.obsidian_root and not args.json and sys.stdin.isatty():
            try:
                raw_path = input(
                    "请输入你的本地 Obsidian 剪藏目录路径（支持直接拖入文件夹，直接回车可跳过稍后配置）: "
                ).strip()
            except (EOFError, KeyboardInterrupt):
                raw_path = ""
            if raw_path:
                # Handle Finder drag-and-drop quotes and shell-escaped spaces
                cleaned = raw_path.strip("\"'").replace("\\ ", " ")
                cfg.obsidian_root = str(Path(cleaned).expanduser())
        if args.default_video_mode:
            cfg.default_video_mode = args.default_video_mode
        if args.feishu_space_id is not None:
            cfg.feishu_default_space_id = args.feishu_space_id
        if args.feishu_parent_token is not None:
            cfg.feishu_default_parent_token = args.feishu_parent_token

        if args.default_target:
            cfg.default_target = args.default_target
        elif not (home / "config.json").exists():
            cfg.default_target = infer_default_target(cfg.obsidian_root, bool(feishu_info.get("authenticated")))

        cfg_file = save_config(cfg, home)
    else:
        cfg_file = home / "config.json"

    agent_results = register_all_agents(
        explicit_bin=args.bin_path,
        uninstall=bool(args.uninstall),
        include_undetected=bool(args.include_undetected),
    )

    payload: Dict[str, Any] = {
        "ok": True,
        "mode": "uninstall" if args.uninstall else "install",
        "config_file": str(cfg_file),
        "config": cfg.to_dict(),
        "agents": [r.to_dict() for r in agent_results],
    }

    if args.json:
        _print_json(payload)
        return 0

    title_verb = "卸载清理完成" if args.uninstall else "初始化与全机 Agent 注册完成"
    print(f"OmniClipper v{__version__} · {title_verb}")
    if not args.uninstall:
        print(f"  配置文件: {cfg_file}")
        print(f"  默认落点: {cfg.default_target} (音视频默认模式: {cfg.default_video_mode})")
        print(f"  Obsidian: {cfg.obsidian_root or '(未设置，可用 --obsidian-root 指定)'}")
        print(f"  飞书状态: {'已登录就绪' if feishu_info.get('authenticated') else ('已安装未登录' if feishu_info.get('installed') else '未安装 lark-cli')}")
    print("\nAgent 注册结果:")
    for item in agent_results:
        badge = {
            "installed": "[已安装]",
            "updated": "[已更新]",
            "unchanged": "[已就绪]",
            "removed": "[已移除]",
            "skipped": "[未检测]",
            "error": "[失败]",
        }.get(item.action, f"[{item.action}]")
        detail = item.mcp_config_path or item.skill_path or item.note
        print(f"  {badge:8s} {item.agent:20s} -> {detail}")
        if item.backup_path:
            print(f"             备份文件: {item.backup_path}")
        if item.action == "error" and item.note:
            print(f"             错误详情: {item.note}")

    has_err = any(r.action == "error" for r in agent_results)
    return 1 if has_err else 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = run_doctor()
    if args.json:
        _print_json(report)
        return 0

    sys_info = report["system"]
    eng = report["engines"]
    sinks = report["sinks"]
    print(f"OmniClipper Doctor v{__version__} ({sys_info['os']}/{sys_info['arch']}, Python {sys_info['python_version']})")
    print(f"  OCR 引擎        : {eng['ocr_description']}")
    print(f"  MLX Whisper     : {eng['mlx_whisper'] or '未安装 (自动回退 faster-whisper)'}")
    print(f"  Faster-Whisper  : {'已就绪' if eng['faster_whisper'] else '未安装'}")
    print(f"  yt-dlp / ffmpeg : {eng['yt_dlp'] or '缺失'} / {eng['ffmpeg'] or '缺失'}")
    print(f"  Playwright      : {'已安装' if eng['playwright'] else '未安装'} (系统浏览器兜底: {eng['system_browser_fallback'] or '无'})")
    obs = sinks["obsidian"]
    print(f"  Obsidian 目录   : {obs['path'] or '未配置'} (存在={obs['exists']}, 可写={obs['writable']})")
    fs = sinks["feishu"]
    print(f"  飞书 lark-cli   : {fs['binary'] or '未安装'} (已授权={fs['authenticated']})")
    print("  隔离登录会话    :")
    for plat, pinfo in report["isolated_profiles"].items():
        status_txt = f"已授权 ({pinfo['updated_at']})" if pinfo["authorized"] else "未登录 (按需运行 omni-clipper login " + plat + ")"
        print(f"    - {plat:12s}: {status_txt}")
    if report["recommendations"]:
        print("\n建议操作:")
        for rec in report["recommendations"]:
            print(f"  * {rec}")
    return 0


def _cmd_login(args: argparse.Namespace) -> int:
    res = interactive_login(args.platform, timeout_sec=args.timeout)
    _print_json(res)
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    res = run_extract(
        args.source,
        whisper_model=args.whisper_model,
        whisper_backend=args.whisper_backend,
        subs_only=args.subs_only,
        title_hint=args.title_hint,
    )
    _print_json(res)
    return 0


def _cmd_destinations(args: argparse.Namespace) -> int:
    res = run_destinations(
        target=args.target,
        feishu_space_id=args.feishu_space_id,
        feishu_parent_token=args.feishu_parent_token,
        obsidian_max_depth=args.obsidian_max_depth,
        check_url=args.check_url,
    )
    _print_json(res)
    return 0


def _cmd_save(args: argparse.Namespace) -> int:
    body_text = (
        sys.stdin.read()
        if args.body_file == "-"
        else Path(args.body_file).expanduser().read_text(encoding="utf-8")
    )
    revisions = None
    if args.revisions_file:
        revisions = json.loads(Path(args.revisions_file).expanduser().read_text(encoding="utf-8"))
    tags = [t.strip() for t in (args.tags or "").split(",") if t.strip()] or None

    res = run_save(
        job_id=args.job_id,
        title=args.title,
        markdown_body=body_text,
        target=args.target,
        content_mode=args.content_mode,
        append_source_transcript=args.append_source_transcript,
        revisions=revisions,
        obsidian_subfolder=args.obsidian_subfolder,
        tags=tags,
        feishu_space_id=args.feishu_space_id,
        feishu_parent_token=args.feishu_parent_token,
        allow_missing_assets=args.allow_missing_assets,
        allow_duplicate=not args.no_duplicate,
        overwrite=args.overwrite,
    )
    _print_json(res)
    return 0


def _cmd_config(args: argparse.Namespace) -> int:
    res = run_config(
        action=args.action,
        obsidian_root=args.obsidian_root,
        default_target=args.default_target,
        default_video_mode=args.default_video_mode,
        default_whisper_model=args.default_whisper_model,
        default_whisper_backend=args.default_whisper_backend,
        feishu_default_space_id=args.feishu_space_id,
        feishu_default_parent_token=args.feishu_parent_token,
    )
    _print_json(res)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omni-clipper",
        description="OmniClipper: 全平台内容提取、100% 逐字稿门禁校验与 Obsidian / 飞书双知识库归档引擎（CLI + MCP）",
    )
    parser.add_argument("--version", action="version", version=f"omni-clipper {__version__}")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    # init
    p_init = sub.add_parser("init", help="初始化用户配置并安全注册到本机所有 AI Agent（Antigravity / DeepSeek Harness / WorkBuddy / Claude / Cursor / Codex）")
    p_init.add_argument("--obsidian-root", help="设置默认 Obsidian 剪藏目录路径")
    p_init.add_argument("--default-target", choices=VALID_TARGETS, help="设置默认归档目标（obsidian / feishu / both）")
    p_init.add_argument("--default-video-mode", choices=VALID_VIDEO_MODES, help="设置音视频默认剪藏模式")
    p_init.add_argument("--feishu-space-id", help="设置默认飞书知识空间 space_id")
    p_init.add_argument("--feishu-parent-token", help="设置默认飞书知识库父节点 token")
    p_init.add_argument("--bin-path", help="显式指定写入 MCP 配置的可执行文件路径")
    p_init.add_argument("--uninstall", action="store_true", help="从所有已注册的 Agent 配置中无损移除 omni-clipper")
    p_init.add_argument("--include-undetected", action="store_true", help="即使未检测到某 Agent 目录也强制生成配置")
    p_init.add_argument("--json", action="store_true", help="以 JSON 格式输出注册详情")
    p_init.set_defaults(func=_cmd_init)

    # mcp
    p_mcp = sub.add_parser("mcp", help="启动标准 Stdio MCP Server（供各 AI Agent 自动拉起）")
    p_mcp.set_defaults(func=lambda _args: serve_stdio())

    # doctor
    p_doc = sub.add_parser("doctor", help="检查本地 OCR、Whisper 硬件加速、隔离登录会话及双知识库就绪状态")
    p_doc.add_argument("--json", action="store_true", help="以 JSON 格式输出诊断结果")
    p_doc.set_defaults(func=_cmd_doctor)

    # login
    p_login = sub.add_parser("login", help="打开独立隔离浏览器窗口扫码授权指定平台（绝不读取个人日常浏览器隐私 Cookie）")
    p_login.add_argument("platform", choices=sorted(PLATFORM_LOGIN_URLS.keys()), help="需要登录授权的平台标识")
    p_login.add_argument("--timeout", type=int, default=300, help="最长等待秒数（默认 300 秒，关闭窗口立即完成）")
    p_login.set_defaults(func=_cmd_login)

    # extract
    p_ext = sub.add_parser("extract", help="提取指定 URL 或本地音视频文件的正文、本地化图片与分段逐字稿")
    p_ext.add_argument("source", help="目标 URL 或本地音视频文件路径")
    p_ext.add_argument("--whisper-model", help="Whisper 模型大小（默认 medium）")
    p_ext.add_argument("--whisper-backend", choices=["auto", "mlx", "faster-whisper"], help="Whisper 推理后端")
    p_ext.add_argument("--subs-only", action="store_true", help="仅拉取现成字幕，不触发本地 Whisper 转写")
    p_ext.add_argument("--title-hint", help="可选自定义标题")
    p_ext.set_defaults(func=_cmd_extract)

    # destinations
    p_dest = sub.add_parser("destinations", help="列出 Obsidian 目录树与飞书知识空间/节点")
    p_dest.add_argument("--target", default="all", choices=["all", "obsidian", "feishu", "both"])
    p_dest.add_argument("--feishu-space-id", help="指定飞书知识空间 space_id 查看其下节点")
    p_dest.add_argument("--feishu-parent-token", help="指定飞书父节点 token")
    p_dest.add_argument("--obsidian-max-depth", type=int, default=2)
    p_dest.add_argument("--check-url", help="顺带检查 URL 是否已剪藏过")
    p_dest.set_defaults(func=_cmd_destinations)

    # save
    p_save = sub.add_parser("save", help="校验 Markdown 并归档至 Obsidian 和/或飞书知识库")
    p_save.add_argument("--job-id", required=True, help="extract 阶段生成的 job_id")
    p_save.add_argument("--title", required=True, help="笔记标题")
    p_save.add_argument("--body-file", required=True, help="待保存的 Markdown 文件路径（传 - 从 stdin 读取）")
    p_save.add_argument("--target", choices=VALID_TARGETS, help="归档目标（省略则使用默认配置）")
    p_save.add_argument("--content-mode", choices=["article", "summary_and_transcript", "summary_only"])
    p_save.add_argument("--append-source-transcript", action="store_true", help="自动拼接 100% 源逐字稿到文末")
    p_save.add_argument("--revisions-file", help="可选：逐字稿修正/翻译 JSON 数组文件")
    p_save.add_argument("--obsidian-subfolder", help="Obsidian 子目录")
    p_save.add_argument("--tags", help="逗号分隔的标签列表")
    p_save.add_argument("--feishu-space-id", help="飞书目标知识空间 space_id")
    p_save.add_argument("--feishu-parent-token", help="飞书目标父节点 token")
    p_save.add_argument("--allow-missing-assets", action="store_true")
    p_save.add_argument("--no-duplicate", action="store_true", help="若历史账本已剪藏过则拒绝重复写入")
    p_save.add_argument("--overwrite", action="store_true", help="覆盖同名 Obsidian 文件")
    p_save.set_defaults(func=_cmd_save)

    # config
    p_cfg = sub.add_parser("config", help="查看或修改 ~/.omni-clipper/config.json")
    p_cfg.add_argument("action", nargs="?", default="get", choices=["get", "set"])
    p_cfg.add_argument("--obsidian-root", help="Obsidian 根目录")
    p_cfg.add_argument("--default-target", choices=VALID_TARGETS)
    p_cfg.add_argument("--default-video-mode", choices=VALID_VIDEO_MODES)
    p_cfg.add_argument("--default-whisper-model")
    p_cfg.add_argument("--default-whisper-backend", choices=["auto", "mlx", "faster-whisper"])
    p_cfg.add_argument("--feishu-space-id")
    p_cfg.add_argument("--feishu-parent-token")
    p_cfg.set_defaults(func=_cmd_config)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ClipperError as exc:
        _print_json(exc.to_dict())
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
