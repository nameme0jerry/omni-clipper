"""Safe, backup-first, cross-platform (macOS, Windows & Linux) registration across all local AI Agents."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml


SERVER_NAME = "omni-clipper"
SKILL_DIR_NAME = "omni-clipper"


@dataclass
class AgentTargetResult:
    agent: str
    detected: bool
    action: str  # "installed" | "updated" | "unchanged" | "removed" | "skipped" | "error"
    mcp_config_path: Optional[str] = None
    skill_path: Optional[str] = None
    backup_path: Optional[str] = None
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agent": self.agent,
            "detected": self.detected,
            "action": self.action,
            "mcp_config_path": self.mcp_config_path,
            "skill_path": self.skill_path,
            "backup_path": self.backup_path,
            "note": self.note,
        }


def bundled_skill_text() -> str:
    skill_file = Path(__file__).resolve().parent / "resources" / "skill_template" / "SKILL.md"
    return skill_file.read_text(encoding="utf-8")


def resolve_server_launch_command(explicit_bin: Optional[str] = None) -> Tuple[str, List[str], Dict[str, str]]:
    """
    Determine the most reliable executable + args on macOS, Windows, and Linux so GUI/CLI agents
    with minimal PATH can spawn the OmniClipper Stdio MCP server without environment issues.
    """
    if explicit_bin:
        return explicit_bin, ["mcp"], {}

    which_bin = shutil.which("omni-clipper")
    if which_bin and Path(which_bin).is_file():
        return str(Path(which_bin).resolve()), ["mcp"], {}

    # On Windows, check Python Scripts directory next to sys.executable
    if sys.platform == "win32":
        py_dir = Path(sys.executable).resolve().parent
        for cand in (
            py_dir / "Scripts" / "omni-clipper.exe",
            py_dir / "omni-clipper.exe",
            Path.home() / ".local" / "bin" / "omni-clipper.exe",
        ):
            if cand.is_file():
                return str(cand), ["mcp"], {}

    src_root = str(Path(__file__).resolve().parents[1])
    env: Dict[str, str] = {}
    if "site-packages" not in str(Path(__file__).resolve()):
        env["PYTHONPATH"] = src_root
    return sys.executable, ["-m", "omni_clipper.cli", "mcp"], env


def _backup_once(path: Path) -> Optional[str]:
    if not path.is_file():
        return None
    bak = path.with_name(f"{path.name}.omni-clipper.bak")
    if not bak.exists():
        shutil.copy2(path, bak)
    return str(bak)


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode if path.exists() else 0o600
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        if sys.platform != "win32":
            try:
                os.chmod(tmp_name, mode & 0o777)
            except OSError:
                pass
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _install_skill_file(skill_root: Path, *, remove: bool = False) -> Tuple[Optional[str], bool]:
    target = skill_root / SKILL_DIR_NAME / "SKILL.md"
    if remove:
        if target.exists():
            shutil.rmtree(target.parent, ignore_errors=True)
            return str(target), True
        return str(target), False
    content = bundled_skill_text()
    if target.is_file() and target.read_text(encoding="utf-8") == content:
        return str(target), False
    _atomic_write_text(target, content)
    return str(target), True


def _patch_json_mcp_servers(
    path: Path,
    entry: Optional[Dict[str, Any]],
) -> Tuple[str, Optional[str]]:
    """Idempotently set or remove `mcpServers[SERVER_NAME]` in a JSON config file."""
    if not path.exists():
        if entry is None:
            return "unchanged", None
        doc: Dict[str, Any] = {"mcpServers": {SERVER_NAME: entry}}
        _atomic_write_text(path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        return "installed", None

    raw = path.read_text(encoding="utf-8")
    doc = json.loads(raw) if raw.strip() else {}
    if not isinstance(doc, dict):
        raise ValueError(f"{path} root must be a JSON object")

    servers = doc.get("mcpServers")
    if servers is None:
        if entry is None:
            return "unchanged", None
        servers = {}
        doc["mcpServers"] = servers
    if not isinstance(servers, dict):
        raise ValueError(f"{path} 'mcpServers' must be a JSON object")

    if entry is None:
        if SERVER_NAME not in servers:
            return "unchanged", None
        bak = _backup_once(path)
        del servers[SERVER_NAME]
        _atomic_write_text(path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        return "removed", bak

    existing = servers.get(SERVER_NAME)
    if existing == entry:
        return "unchanged", None
    bak = _backup_once(path)
    action = "updated" if SERVER_NAME in servers else "installed"
    servers[SERVER_NAME] = entry
    _atomic_write_text(path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    return action, bak


class _PermissiveYamlLoader(yaml.SafeLoader):
    """Allow custom tags like `!!js` (`tag:yaml.org,2002:js`) or `!custom` in DeepSeek Harness YAML files."""


def _construct_unknown_yaml_node(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return None


_PermissiveYamlLoader.add_constructor("tag:yaml.org,2002:js", _construct_unknown_yaml_node)
_PermissiveYamlLoader.add_multi_constructor(
    "!",
    lambda loader, _suffix, node: _construct_unknown_yaml_node(loader, node),
)


def _safe_parse_dsh_yaml(text: str) -> Dict[str, Any]:
    if not text.strip():
        return {}
    loaded = yaml.load(text, Loader=_PermissiveYamlLoader)
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ValueError("DeepSeek Harness settings root must be a mapping")
    return loaded


def _render_dsh_server_lines(entry: Dict[str, Any], base_indent: int) -> List[str]:
    pad = " " * base_indent
    inner = " " * (base_indent + 2)
    arr_pad = " " * (base_indent + 4)
    lines = [
        f"{pad}{SERVER_NAME}:",
        f"{inner}transport: {json.dumps(entry['transport'])}",
        f"{inner}command: {json.dumps(entry['command'])}",
    ]
    args = entry.get("args") or []
    if args:
        lines.append(f"{inner}args:")
        for a in args:
            lines.append(f"{arr_pad}- {json.dumps(str(a))}")
    else:
        lines.append(f"{inner}args: []")
    env = entry.get("env") or {}
    if env:
        lines.append(f"{inner}env:")
        for k, v in env.items():
            lines.append(f"{arr_pad}{k}: {json.dumps(str(v))}")
    lines.append(f"{inner}enabled: {'true' if entry.get('enabled', True) else 'false'}")
    if "toolCallTimeoutMs" in entry:
        lines.append(f"{inner}toolCallTimeoutMs: {int(entry['toolCallTimeoutMs'])}")
    return lines


def _find_yaml_mapping_block(lines: List[str], key: str, indent: int, start: int = 0, end: Optional[int] = None) -> Optional[Tuple[int, int]]:
    """Locate `[block_start, block_end)` of `{' ' * indent}{key}:` in YAML lines while preserving comments outside."""
    stop = len(lines) if end is None else end
    header_re = re.compile(rf"^ {{{indent}}}{re.escape(key)}\s*:(?:\s*(?:#.*)?)?$")
    for idx in range(start, stop):
        if header_re.match(lines[idx]):
            blk_end = idx + 1
            while blk_end < stop:
                raw = lines[blk_end]
                stripped = raw.strip()
                if not stripped or stripped.startswith("#"):
                    blk_end += 1
                    continue
                cur_indent = len(raw) - len(raw.lstrip(" "))
                if cur_indent <= indent:
                    break
                blk_end += 1
            while blk_end > idx + 1 and (not lines[blk_end - 1].strip() or lines[blk_end - 1].lstrip().startswith("#")):
                if lines[blk_end - 1].lstrip().startswith("#"):
                    c_indent = len(lines[blk_end - 1]) - len(lines[blk_end - 1].lstrip(" "))
                    if c_indent <= indent:
                        blk_end -= 1
                        continue
                break
            return idx, blk_end
    return None


def _patch_dsh_settings(dsh_home: Path, entry: Optional[Dict[str, Any]]) -> Tuple[str, Path, Optional[str]]:
    """
    Patch DeepSeek Harness settings (`settings.yaml` / `.yml` / `.json`) under `mcp-manager.servers.omni-clipper`
    while strictly preserving comments, formatting, and all sibling keys.
    """
    settings_path = dsh_home / "settings.yaml"
    for candidate_name in ("settings.yaml", "settings.yml", "settings.json"):
        cand = dsh_home / candidate_name
        if cand.is_file():
            settings_path = cand
            break

    if settings_path.suffix.lower() == ".json":
        if not settings_path.exists():
            if entry is None:
                return "unchanged", settings_path, None
            doc = {"mcp-manager": {"servers": {SERVER_NAME: entry}}}
            _atomic_write_text(settings_path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
            return "installed", settings_path, None
        doc = json.loads(settings_path.read_text(encoding="utf-8") or "{}")
        mgr = doc.setdefault("mcp-manager", {})
        servers = mgr.setdefault("servers", {})
        if entry is None:
            if SERVER_NAME not in servers:
                return "unchanged", settings_path, None
            bak = _backup_once(settings_path)
            del servers[SERVER_NAME]
            _atomic_write_text(settings_path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
            return "removed", settings_path, bak
        if servers.get(SERVER_NAME) == entry:
            return "unchanged", settings_path, None
        bak = _backup_once(settings_path)
        action = "updated" if SERVER_NAME in servers else "installed"
        servers[SERVER_NAME] = entry
        _atomic_write_text(settings_path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        return action, settings_path, bak

    if not settings_path.exists():
        if entry is None:
            return "unchanged", settings_path, None
        block = ["mcp-manager:", "  servers:"] + _render_dsh_server_lines(entry, 4)
        _atomic_write_text(settings_path, "\n".join(block) + "\n")
        return "installed", settings_path, None

    raw_text = settings_path.read_text(encoding="utf-8")
    parsed = _safe_parse_dsh_yaml(raw_text)
    existing_mgr = parsed.get("mcp-manager")
    if existing_mgr is not None and not isinstance(existing_mgr, dict):
        raise ValueError(f"{settings_path}: 'mcp-manager' must be a YAML mapping")
    existing_servers = (existing_mgr or {}).get("servers")
    if existing_servers is not None and not isinstance(existing_servers, dict):
        raise ValueError(f"{settings_path}: 'mcp-manager.servers' must be a YAML mapping")

    if entry is None:
        if not existing_servers or SERVER_NAME not in existing_servers:
            return "unchanged", settings_path, None
        lines = raw_text.splitlines()
        mgr_span = _find_yaml_mapping_block(lines, "mcp-manager", 0)
        srv_span = _find_yaml_mapping_block(lines, "servers", 2, mgr_span[0] + 1, mgr_span[1]) if mgr_span else None
        item_span = _find_yaml_mapping_block(lines, SERVER_NAME, 4, srv_span[0] + 1, srv_span[1]) if srv_span else None
        if item_span:
            bak = _backup_once(settings_path)
            new_lines = lines[: item_span[0]] + lines[item_span[1] :]
            new_text = "\n".join(new_lines).rstrip() + "\n"
            _safe_parse_dsh_yaml(new_text)
            _atomic_write_text(settings_path, new_text)
            return "removed", settings_path, bak
        return "unchanged", settings_path, None

    if existing_servers and existing_servers.get(SERVER_NAME) == entry:
        return "unchanged", settings_path, None

    lines = raw_text.splitlines()
    mgr_span = _find_yaml_mapping_block(lines, "mcp-manager", 0)
    action = "updated" if (existing_servers and SERVER_NAME in existing_servers) else "installed"

    if mgr_span is None:
        sep = [""] if lines and lines[-1].strip() else []
        new_lines = lines + sep + ["mcp-manager:", "  servers:"] + _render_dsh_server_lines(entry, 4)
    else:
        srv_span = _find_yaml_mapping_block(lines, "servers", 2, mgr_span[0] + 1, mgr_span[1])
        if srv_span is None:
            ins = ["  servers:"] + _render_dsh_server_lines(entry, 4)
            new_lines = lines[: mgr_span[0] + 1] + ins + lines[mgr_span[0] + 1 :]
        else:
            item_span = _find_yaml_mapping_block(lines, SERVER_NAME, 4, srv_span[0] + 1, srv_span[1])
            rendered = _render_dsh_server_lines(entry, 4)
            if item_span is not None:
                new_lines = lines[: item_span[0]] + rendered + lines[item_span[1] :]
            else:
                new_lines = lines[: srv_span[1]] + rendered + lines[srv_span[1] :]

    new_text = "\n".join(new_lines).rstrip() + "\n"
    verified = _safe_parse_dsh_yaml(new_text)
    if verified.get("mcp-manager", {}).get("servers", {}).get(SERVER_NAME, {}).get("command") != entry["command"]:
        raise RuntimeError(f"YAML self-verification failed for {settings_path}")
    bak = _backup_once(settings_path)
    _atomic_write_text(settings_path, new_text)
    return action, settings_path, bak


def _patch_codex_toml(path: Path, command: str, args: List[str], env: Dict[str, str], *, remove: bool = False) -> Tuple[str, Optional[str]]:
    """Safely update `[mcp_servers.omni-clipper]` in Codex `config.toml` while preserving all other TOML blocks."""
    section_re = re.compile(
        r"(?ms)^\[mcp_servers\.(?:omni-clipper|\"omni-clipper\")\]\s*\n.*?(?=^\[|\Z)"
    )
    if not path.exists():
        if remove:
            return "unchanged", None
        block = _render_codex_block(command, args, env)
        _atomic_write_text(path, block)
        return "installed", None

    raw = path.read_text(encoding="utf-8")
    has_existing = bool(section_re.search(raw))
    if remove:
        if not has_existing:
            return "unchanged", None
        bak = _backup_once(path)
        updated = section_re.sub("", raw).rstrip() + "\n"
        _atomic_write_text(path, updated)
        return "removed", bak

    block = _render_codex_block(command, args, env)
    if has_existing:
        updated = section_re.sub(block, raw)
        if updated == raw:
            return "unchanged", None
        bak = _backup_once(path)
        _atomic_write_text(path, updated)
        return "updated", bak

    bak = _backup_once(path)
    sep = "\n" if raw and not raw.endswith("\n\n") else ""
    if raw and not raw.endswith("\n"):
        sep = "\n\n"
    _atomic_write_text(path, raw + sep + block)
    return "installed", bak


def _render_codex_block(command: str, args: List[str], env: Dict[str, str]) -> str:
    args_toml = ", ".join(json.dumps(a) for a in args)
    lines = [
        f'[mcp_servers."{SERVER_NAME}"]',
        f"command = {json.dumps(command)}",
        f"args = [{args_toml}]",
    ]
    if env:
        pairs = ", ".join(f"{json.dumps(k)} = {json.dumps(v)}" for k, v in sorted(env.items()))
        lines.append(f"env = {{ {pairs} }}")
    return "\n".join(lines) + "\n"


def _claude_desktop_config_path(home: Path, *, explicit_home: bool = False) -> Path:
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") if not explicit_home else None
        if appdata:
            return Path(appdata) / "Claude" / "claude_desktop_config.json"
        return home / "AppData" / "Roaming" / "Claude" / "claude_desktop_config.json"
    return home / ".config" / "Claude" / "claude_desktop_config.json"


def _is_desktop_app_installed(app_key: str) -> bool:
    """Detect GUI desktop agent installations across macOS and Windows."""
    if sys.platform == "darwin":
        mac_map = {
            "dsh": Path("/Applications/DeepSeek Harness.app"),
            "workbuddy": Path("/Applications/WorkBuddy.app"),
            "claude": Path("/Applications/Claude.app"),
            "cursor": Path("/Applications/Cursor.app"),
        }
        cand = mac_map.get(app_key)
        return bool(cand and cand.exists())

    if sys.platform == "win32":
        local_app = Path(os.environ.get("LOCALAPPDATA", "")) if os.environ.get("LOCALAPPDATA") else None
        prog = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        win_candidates: Dict[str, List[Path]] = {
            "dsh": [
                *([local_app / "Programs" / "DeepSeek Harness"] if local_app else []),
                prog / "DeepSeek Harness",
            ],
            "workbuddy": [
                *([local_app / "Programs" / "WorkBuddy"] if local_app else []),
                prog / "WorkBuddy",
            ],
            "claude": [
                *([local_app / "AnthropicClaude"] if local_app else []),
                *([local_app / "Programs" / "claude"] if local_app else []),
            ],
            "cursor": [
                *([local_app / "Programs" / "cursor"] if local_app else []),
                prog / "Cursor",
            ],
        }
        return any(p.exists() for p in win_candidates.get(app_key, []))

    return False


def register_all_agents(
    *,
    home_dir: Optional[Path] = None,
    explicit_bin: Optional[str] = None,
    uninstall: bool = False,
    include_undetected: bool = False,
) -> List[AgentTargetResult]:
    """
    Discover and safely register (or uninstall) OmniClipper across macOS, Windows, and Linux for:
    1. Antigravity (~/.gemini/config/mcp_config.json + skills)
    2. DeepSeek Harness ($DSH_HOME / ~/.dsh/settings.yaml + ~/.dsh/skills)
    3. WorkBuddy ($WORKBUDDY_CONFIG_DIR / ~/.workbuddy/mcp.json + ~/.workbuddy/skills)
    4. Claude Code (~/.claude.json + ~/.claude/skills)
    5. Claude Desktop (claude_desktop_config.json)
    6. Cursor (~/.cursor/mcp.json)
    7. Codex & Shared .agents (~/.codex/config.toml + ~/.agents/skills)
    """
    explicit_home = home_dir is not None
    home = (home_dir or Path.home()).expanduser().resolve()
    cmd, args, env = resolve_server_launch_command(explicit_bin)

    stdio_plain: Dict[str, Any] = {"command": cmd, "args": args}
    if env:
        stdio_plain["env"] = env

    stdio_typed: Dict[str, Any] = {"type": "stdio", "command": cmd, "args": args}
    if env:
        stdio_typed["env"] = env

    dsh_entry: Dict[str, Any] = {
        "transport": "stdio",
        "command": cmd,
        "args": args,
        "enabled": True,
        "toolCallTimeoutMs": 600000,
    }
    if env:
        dsh_entry["env"] = env

    results: List[AgentTargetResult] = []

    # 1. Antigravity
    agy_root = home / ".gemini" / "config"
    agy_detected = agy_root.exists() or (home / ".gemini" / "antigravity").exists() or include_undetected
    if agy_detected:
        try:
            mcp_p = agy_root / "mcp_config.json"
            act, bak = _patch_json_mcp_servers(mcp_p, None if uninstall else stdio_plain)
            sk_p, sk_changed = _install_skill_file(agy_root / "skills", remove=uninstall)
            if act == "unchanged" and sk_changed:
                act = "removed" if uninstall else "updated"
            results.append(AgentTargetResult("antigravity", True, act, str(mcp_p), sk_p, bak))
        except Exception as exc:
            results.append(AgentTargetResult("antigravity", True, "error", note=str(exc)))
    else:
        results.append(AgentTargetResult("antigravity", False, "skipped", note="未检测到 ~/.gemini/config"))

    # 2. DeepSeek Harness (App + dsh CLI)
    dsh_env = os.environ.get("DSH_HOME", "").strip() if not explicit_home else ""
    dsh_home = Path(dsh_env).expanduser().resolve() if dsh_env else (home / ".dsh")
    dsh_app_exists = (not explicit_home) and (_is_desktop_app_installed("dsh") or shutil.which("dsh") is not None)
    dsh_detected = dsh_home.exists() or dsh_app_exists or include_undetected
    if dsh_detected:
        try:
            act, sp, bak = _patch_dsh_settings(dsh_home, None if uninstall else dsh_entry)
            sk_p, sk_changed = _install_skill_file(dsh_home / "skills", remove=uninstall)
            if act == "unchanged" and sk_changed:
                act = "removed" if uninstall else "updated"
            results.append(AgentTargetResult("deepseek-harness", True, act, str(sp), sk_p, bak))
        except Exception as exc:
            results.append(AgentTargetResult("deepseek-harness", True, "error", note=str(exc)))
    else:
        results.append(AgentTargetResult("deepseek-harness", False, "skipped", note="未检测到 ~/.dsh 或 DeepSeek Harness"))

    # 3. WorkBuddy
    wb_env = os.environ.get("WORKBUDDY_CONFIG_DIR", "").strip() if not explicit_home else ""
    wb_home = Path(wb_env).expanduser().resolve() if wb_env else (home / ".workbuddy")
    wb_app_exists = (not explicit_home) and _is_desktop_app_installed("workbuddy")
    wb_detected = wb_home.exists() or wb_app_exists or include_undetected
    if wb_detected:
        try:
            mcp_p = wb_home / "mcp.json"
            act, bak = _patch_json_mcp_servers(mcp_p, None if uninstall else stdio_typed)
            sk_p, sk_changed = _install_skill_file(wb_home / "skills", remove=uninstall)
            if act == "unchanged" and sk_changed:
                act = "removed" if uninstall else "updated"
            results.append(AgentTargetResult("workbuddy", True, act, str(mcp_p), sk_p, bak))
        except Exception as exc:
            results.append(AgentTargetResult("workbuddy", True, "error", note=str(exc)))
    else:
        results.append(AgentTargetResult("workbuddy", False, "skipped", note="未检测到 ~/.workbuddy 或 WorkBuddy"))

    # 4. Claude Code
    claude_json = home / ".claude.json"
    claude_dir = home / ".claude"
    cc_detected = claude_json.exists() or claude_dir.exists() or include_undetected
    if cc_detected:
        try:
            act, bak = _patch_json_mcp_servers(claude_json, None if uninstall else stdio_typed)
            sk_p, sk_changed = _install_skill_file(claude_dir / "skills", remove=uninstall)
            if act == "unchanged" and sk_changed:
                act = "removed" if uninstall else "updated"
            results.append(AgentTargetResult("claude-code", True, act, str(claude_json), sk_p, bak))
        except Exception as exc:
            results.append(AgentTargetResult("claude-code", True, "error", note=str(exc)))
    else:
        results.append(AgentTargetResult("claude-code", False, "skipped", note="未检测到 ~/.claude.json"))

    # 5. Claude Desktop
    cd_cfg = _claude_desktop_config_path(home, explicit_home=explicit_home)
    cd_detected = cd_cfg.parent.exists() or ((not explicit_home) and _is_desktop_app_installed("claude")) or include_undetected
    if cd_detected:
        try:
            act, bak = _patch_json_mcp_servers(cd_cfg, None if uninstall else stdio_plain)
            results.append(AgentTargetResult("claude-desktop", True, act, str(cd_cfg), None, bak))
        except Exception as exc:
            results.append(AgentTargetResult("claude-desktop", True, "error", note=str(exc)))
    else:
        results.append(AgentTargetResult("claude-desktop", False, "skipped", note="未检测到 Claude Desktop"))

    # 6. Cursor
    cursor_dir = home / ".cursor"
    cursor_detected = cursor_dir.exists() or ((not explicit_home) and _is_desktop_app_installed("cursor")) or include_undetected
    if cursor_detected:
        try:
            mcp_p = cursor_dir / "mcp.json"
            act, bak = _patch_json_mcp_servers(mcp_p, None if uninstall else stdio_plain)
            results.append(AgentTargetResult("cursor", True, act, str(mcp_p), None, bak))
        except Exception as exc:
            results.append(AgentTargetResult("cursor", True, "error", note=str(exc)))
    else:
        results.append(AgentTargetResult("cursor", False, "skipped", note="未检测到 ~/.cursor"))

    # 7. Codex & shared ~/.agents/skills
    codex_dir = home / ".codex"
    agents_dir = home / ".agents"
    codex_detected = codex_dir.exists() or include_undetected
    if codex_detected:
        try:
            toml_p = codex_dir / "config.toml"
            act, bak = _patch_codex_toml(toml_p, cmd, args, env, remove=uninstall)
            sk_p, sk_changed = _install_skill_file(agents_dir / "skills", remove=uninstall)
            if act == "unchanged" and sk_changed:
                act = "removed" if uninstall else "updated"
            results.append(AgentTargetResult("codex", True, act, str(toml_p), sk_p, bak))
        except Exception as exc:
            results.append(AgentTargetResult("codex", True, "error", note=str(exc)))
    elif agents_dir.exists():
        try:
            sk_p, sk_changed = _install_skill_file(agents_dir / "skills", remove=uninstall)
            act = ("removed" if uninstall else "installed") if sk_changed else "unchanged"
            results.append(AgentTargetResult("shared-agents-skills", True, act, None, sk_p, None))
        except Exception as exc:
            results.append(AgentTargetResult("shared-agents-skills", True, "error", note=str(exc)))
    else:
        results.append(AgentTargetResult("codex", False, "skipped", note="未检测到 ~/.codex"))

    return results
