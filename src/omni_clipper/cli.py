"""Cross-platform CLI (`omni-clipper` / `oclip`) with interactive multi-sink onboarding."""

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
    SINK_LABELS,
    SUPPORTED_SINKS,
    VALID_VIDEO_MODES,
    ClipperConfig,
    get_clipper_home,
    infer_default_target,
    load_config,
    normalize_target_string,
    save_config,
)
from .doctor import run_doctor
from .mcp_server import serve_stdio
from .models import ClipperError
from .service import run_config, run_destinations, run_extract, run_save
from .sinks import check_feishu_status


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _clean_dragged_path(raw: str) -> str:
    """Clean folder paths dragged into macOS Terminal or Windows PowerShell/CMD."""
    s = (raw or "").strip().strip("\"'")
    if sys.platform != "win32":
        s = s.replace("\\ ", " ")
    return s


def _interactive_sink_wizard(cfg: ClipperConfig) -> None:
    """Interactive setup allowing open-source users to pick and configure their preferred sink(s)."""
    print("\n请选择你希望默认使用的剪藏归档目标（支持单选或多选，如输入 1 或 1,3；直接回车默认 1）：")
    menu_keys = list(SUPPORTED_SINKS)
    for idx, k in enumerate(menu_keys, start=1):
        print(f"  {idx}. {SINK_LABELS[k]} ({k})")
    try:
        choice = input("你的选择 [默认 1]: ").strip()
    except (EOFError, KeyboardInterrupt):
        choice = ""

    selected: List[str] = []
    if not choice:
        selected = ["obsidian"]
    else:
        for tok in choice.replace("，", ",").split(","):
            tok = tok.strip()
            if tok.isdigit() and 1 <= int(tok) <= len(menu_keys):
                k = menu_keys[int(tok) - 1]
                if k not in selected:
                    selected.append(k)
            else:
                try:
                    for k in normalize_target_string(tok).split(","):
                        if k not in selected:
                            selected.append(k)
                except ValueError:
                    pass
    if not selected:
        selected = ["obsidian"]

    cfg.default_target = ",".join(selected)

    try:
        if "obsidian" in selected and not cfg.obsidian_root:
            raw_obs = input("请输入本地 Obsidian 剪藏目录路径（支持直接拖入文件夹，回车可跳过稍后配置）: ").strip()
            if raw_obs:
                cfg.obsidian_root = str(Path(_clean_dragged_path(raw_obs)).expanduser())

        if "notion" in selected and not cfg.notion_api_key:
            nk = input("请输入 Notion Integration Secret (ntn_...，回车可跳过稍后配置): ").strip()
            if nk:
                cfg.notion_api_key = nk
            np_id = input("请输入默认 Notion 父页面或数据库链接/ID（回车可自动探测或稍后配置）: ").strip()
            if np_id:
                cfg.notion_default_parent_id = np_id

        if "wecom_doc" in selected and not cfg.wecom_corp_id:
            cid = input("请输入企业微信 CorpID（回车可跳过稍后配置）: ").strip()
            if cid:
                cfg.wecom_corp_id = cid
            csec = input("请输入企业微信自建应用 Secret（需开启微文档权限，回车可跳过）: ").strip()
            if csec:
                cfg.wecom_corp_secret = csec
            cusr = input("请输入你的企业微信 UserID（用于自动授予新建文档管理员权限，回车可跳过）: ").strip()
            if cusr:
                cfg.wecom_admin_users = cusr

        if "dingtalk_doc" in selected and not cfg.dingtalk_app_key:
            dak = input("请输入钉钉开放平台 AppKey（回车可跳过稍后配置）: ").strip()
            if dak:
                cfg.dingtalk_app_key = dak
            dsk = input("请输入钉钉开放平台 AppSecret（回车可跳过）: ").strip()
            if dsk:
                cfg.dingtalk_app_secret = dsk
            dop = input("请输入钉钉操作人 unionId（回车可跳过）: ").strip()
            if dop:
                cfg.dingtalk_operator_id = dop
    except (EOFError, KeyboardInterrupt):
        pass


def _has_explicit_sink_flags(args: argparse.Namespace) -> bool:
    return any(
        getattr(args, attr, None) is not None
        for attr in (
            "obsidian_root",
            "default_target",
            "feishu_space_id",
            "feishu_parent_token",
            "notion_api_key",
            "notion_parent_id",
            "wecom_corp_id",
            "wecom_corp_secret",
            "dingtalk_app_key",
            "dingtalk_app_secret",
        )
    )


def _cmd_init(args: argparse.Namespace) -> int:
    home = get_clipper_home()
    cfg_exists = (home / "config.json").exists()
    cfg = load_config(home)
    feishu_info = check_feishu_status()

    if not args.uninstall:
        if args.obsidian_root is not None:
            cfg.obsidian_root = str(Path(_clean_dragged_path(args.obsidian_root)).expanduser())
        if args.default_video_mode:
            cfg.default_video_mode = args.default_video_mode
        if args.feishu_space_id is not None:
            cfg.feishu_default_space_id = args.feishu_space_id
        if args.feishu_parent_token is not None:
            cfg.feishu_default_parent_token = args.feishu_parent_token
        if args.notion_api_key is not None:
            cfg.notion_api_key = args.notion_api_key
        if args.notion_parent_id is not None:
            cfg.notion_default_parent_id = args.notion_parent_id
        if args.wecom_corp_id is not None:
            cfg.wecom_corp_id = args.wecom_corp_id
        if args.wecom_corp_secret is not None:
            cfg.wecom_corp_secret = args.wecom_corp_secret
        if args.wecom_admin_users is not None:
            cfg.wecom_admin_users = args.wecom_admin_users
        if args.dingtalk_app_key is not None:
            cfg.dingtalk_app_key = args.dingtalk_app_key
        if args.dingtalk_app_secret is not None:
            cfg.dingtalk_app_secret = args.dingtalk_app_secret
        if args.dingtalk_operator_id is not None:
            cfg.dingtalk_operator_id = args.dingtalk_operator_id

        if args.default_target:
            try:
                cfg.default_target = normalize_target_string(args.default_target)
            except ValueError as exc:
                raise ClipperError("invalid_target", str(exc)) from exc
        elif not cfg_exists and not _has_explicit_sink_flags(args) and not args.json and sys.stdin.isatty():
            _interactive_sink_wizard(cfg)
        elif not cfg_exists:
            cfg.default_target = infer_default_target(
                cfg.obsidian_root,
                bool(feishu_info.get("authenticated")),
                notion_ready=bool(cfg.resolved_notion_api_key()),
                wecom_ready=all(cfg.resolved_wecom_credentials()),
                dingtalk_ready=all(cfg.resolved_dingtalk_credentials()),
            )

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
        "config": cfg.to_masked_dict(),
        "agents": [r.to_dict() for r in agent_results],
    }

    if args.json:
        _print_json(payload)
        return 0

    title_verb = "卸载清理完成" if args.uninstall else "初始化与全机 Agent 注册完成"
    print(f"OmniClipper v{__version__} · {title_verb}")
    if not args.uninstall:
        print(f"  配置文件  : {cfg_file}")
        print(f"  默认归档端: {cfg.default_target} (支持自由切换: {', '.join(SUPPORTED_SINKS)})")
        print(f"  音视频模式: {cfg.default_video_mode}")
        if cfg.obsidian_root:
            print(f"  Obsidian  : {cfg.obsidian_root}")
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
    print(f"  默认归档目标    : {report['config']['default_target']}")
    print(f"  OCR 引擎        : {eng['ocr_description']}")
    if sys_info["apple_silicon"]:
        print(f"  MLX Whisper     : {eng['mlx_whisper'] or '未安装 (自动回退 faster-whisper)'}")
    print(
        f"  Faster-Whisper  : {'已就绪 (' + str(eng['faster_whisper_device']) + ')' if eng['faster_whisper'] else '未安装'}"
    )
    print(f"  yt-dlp / ffmpeg : {eng['yt_dlp'] or '缺失'} / {eng['ffmpeg'] or '缺失'}")
    print(f"  Playwright      : {'已安装' if eng['playwright'] else '未安装'} (系统浏览器兜底: {eng['system_browser_fallback'] or '无'})")
    print("  五大归档端状态  :")
    obs = sinks["obsidian"]
    print(f"    - obsidian     : {obs['path'] or '未配置'} (存在={obs['exists']}, 可写={obs['writable']})")
    fs = sinks["feishu"]
    print(f"    - feishu       : {fs['binary'] or '未安装 lark-cli'} (已授权={fs['authenticated']})")
    nt = sinks["notion"]
    print(f"    - notion       : 已配置={nt['configured']}, 已授权={nt['authenticated']}")
    wc = sinks["wecom_doc"]
    print(f"    - wecom_doc    : 已配置={wc['configured']}, 已授权={wc['authenticated']}")
    dt = sinks["dingtalk_doc"]
    print(f"    - dingtalk_doc : 已配置={dt['configured']}, 已授权={dt['authenticated']}")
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
        notion_query=args.notion_query,
        wecom_space_id=args.wecom_space_id,
        dingtalk_workspace_id=args.dingtalk_workspace_id,
        dingtalk_parent_node_id=args.dingtalk_parent_node_id,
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
        notion_parent_id=args.notion_parent_id,
        wecom_space_id=args.wecom_space_id,
        wecom_father_id=args.wecom_father_id,
        dingtalk_workspace_id=args.dingtalk_workspace_id,
        dingtalk_parent_node_id=args.dingtalk_parent_node_id,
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
        notion_api_key=args.notion_api_key,
        notion_default_parent_id=args.notion_parent_id,
        wecom_corp_id=args.wecom_corp_id,
        wecom_corp_secret=args.wecom_corp_secret,
        wecom_default_space_id=args.wecom_space_id,
        wecom_default_father_id=args.wecom_father_id,
        wecom_admin_users=args.wecom_admin_users,
        dingtalk_app_key=args.dingtalk_app_key,
        dingtalk_app_secret=args.dingtalk_app_secret,
        dingtalk_operator_id=args.dingtalk_operator_id,
        dingtalk_default_workspace_id=args.dingtalk_workspace_id,
        dingtalk_default_parent_node_id=args.dingtalk_parent_node_id,
    )
    _print_json(res)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omni-clipper",
        description="OmniClipper: 跨平台（macOS & Windows）全网内容提取、100% 逐字稿校验与多端知识库（Obsidian/飞书/Notion/企业微信文档/钉钉文档）归档引擎",
    )
    parser.add_argument("--version", action="version", version=f"omni-clipper {__version__}")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    # init
    p_init = sub.add_parser("init", help="交互式选择默认归档目标并安全注册到本机所有 AI Agent")
    p_init.add_argument("--default-target", help="默认归档端（obsidian / feishu / notion / wecom_doc / dingtalk_doc，支持逗号多选）")
    p_init.add_argument("--default-video-mode", choices=VALID_VIDEO_MODES, help="设置音视频默认剪藏模式")
    p_init.add_argument("--obsidian-root", help="设置默认 Obsidian 剪藏目录路径")
    p_init.add_argument("--feishu-space-id", help="设置默认飞书知识空间 space_id")
    p_init.add_argument("--feishu-parent-token", help="设置默认飞书父节点 token")
    p_init.add_argument("--notion-api-key", help="设置 Notion Integration Secret")
    p_init.add_argument("--notion-parent-id", help="设置默认 Notion 父页面或数据库链接/ID")
    p_init.add_argument("--wecom-corp-id", help="设置企业微信 CorpID")
    p_init.add_argument("--wecom-corp-secret", help="设置企业微信应用 Secret")
    p_init.add_argument("--wecom-admin-users", help="设置企业微信文档默认管理员 UserID（逗号分隔）")
    p_init.add_argument("--dingtalk-app-key", help="设置钉钉应用 AppKey")
    p_init.add_argument("--dingtalk-app-secret", help="设置钉钉应用 AppSecret")
    p_init.add_argument("--dingtalk-operator-id", help="设置钉钉操作人 unionId")
    p_init.add_argument("--bin-path", help="显式指定写入 MCP 配置的可执行文件路径")
    p_init.add_argument("--uninstall", action="store_true", help="从所有已注册的 Agent 配置中无损移除 omni-clipper")
    p_init.add_argument("--include-undetected", action="store_true", help="即使未检测到某 Agent 目录也强制生成配置")
    p_init.add_argument("--json", action="store_true", help="以 JSON 格式输出注册详情")
    p_init.set_defaults(func=_cmd_init)

    # mcp
    p_mcp = sub.add_parser("mcp", help="启动标准 Stdio MCP Server（供各 AI Agent 自动拉起）")
    p_mcp.set_defaults(func=lambda _args: serve_stdio())

    # doctor
    p_doc = sub.add_parser("doctor", help="检查跨平台 OCR、Whisper 加速、隔离登录会话及五大归档端就绪状态")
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
    p_dest = sub.add_parser("destinations", help="列出 Obsidian / 飞书 / Notion / 企业微信文档 / 钉钉知识库可用目录节点")
    p_dest.add_argument("--target", default="all", help="目标归档端（默认 all；可选 obsidian / feishu / notion / wecom_doc / dingtalk_doc）")
    p_dest.add_argument("--feishu-space-id")
    p_dest.add_argument("--feishu-parent-token")
    p_dest.add_argument("--notion-query")
    p_dest.add_argument("--wecom-space-id")
    p_dest.add_argument("--dingtalk-workspace-id")
    p_dest.add_argument("--dingtalk-parent-node-id")
    p_dest.add_argument("--obsidian-max-depth", type=int, default=2)
    p_dest.add_argument("--check-url", help="顺带检查 URL 是否已剪藏过")
    p_dest.set_defaults(func=_cmd_destinations)

    # save
    p_save = sub.add_parser("save", help="校验 Markdown 并归档至用户选择的一个或多个目标知识库")
    p_save.add_argument("--job-id", required=True, help="extract 阶段生成的 job_id")
    p_save.add_argument("--title", required=True, help="笔记标题")
    p_save.add_argument("--body-file", required=True, help="待保存的 Markdown 文件路径（传 - 从 stdin 读取）")
    p_save.add_argument("--target", help="归档目标（obsidian / feishu / notion / wecom_doc / dingtalk_doc，支持逗号多选）")
    p_save.add_argument("--content-mode", choices=["article", "summary_and_transcript", "summary_only"])
    p_save.add_argument("--append-source-transcript", action="store_true", help="自动拼接 100% 源逐字稿到文末")
    p_save.add_argument("--revisions-file", help="可选：逐字稿修正/翻译 JSON 数组文件")
    p_save.add_argument("--obsidian-subfolder", help="Obsidian 子目录")
    p_save.add_argument("--tags", help="逗号分隔的标签列表")
    p_save.add_argument("--feishu-space-id")
    p_save.add_argument("--feishu-parent-token")
    p_save.add_argument("--notion-parent-id")
    p_save.add_argument("--wecom-space-id")
    p_save.add_argument("--wecom-father-id")
    p_save.add_argument("--dingtalk-workspace-id")
    p_save.add_argument("--dingtalk-parent-node-id")
    p_save.add_argument("--allow-missing-assets", action="store_true")
    p_save.add_argument("--no-duplicate", action="store_true", help="若历史账本已剪藏过则拒绝重复写入")
    p_save.add_argument("--overwrite", action="store_true", help="覆盖同名 Obsidian 文件")
    p_save.set_defaults(func=_cmd_save)

    # config
    p_cfg = sub.add_parser("config", help="查看或修改 ~/.omni-clipper/config.json 多端偏好配置")
    p_cfg.add_argument("action", nargs="?", default="get", choices=["get", "set"])
    p_cfg.add_argument("--default-target", help="默认归档目标（支持单选或逗号组合如 obsidian,notion）")
    p_cfg.add_argument("--default-video-mode", choices=VALID_VIDEO_MODES)
    p_cfg.add_argument("--default-whisper-model")
    p_cfg.add_argument("--default-whisper-backend", choices=["auto", "mlx", "faster-whisper"])
    p_cfg.add_argument("--obsidian-root")
    p_cfg.add_argument("--feishu-space-id")
    p_cfg.add_argument("--feishu-parent-token")
    p_cfg.add_argument("--notion-api-key")
    p_cfg.add_argument("--notion-parent-id")
    p_cfg.add_argument("--wecom-corp-id")
    p_cfg.add_argument("--wecom-corp-secret")
    p_cfg.add_argument("--wecom-space-id")
    p_cfg.add_argument("--wecom-father-id")
    p_cfg.add_argument("--wecom-admin-users")
    p_cfg.add_argument("--dingtalk-app-key")
    p_cfg.add_argument("--dingtalk-app-secret")
    p_cfg.add_argument("--dingtalk-operator-id")
    p_cfg.add_argument("--dingtalk-workspace-id")
    p_cfg.add_argument("--dingtalk-parent-node-id")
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
