"""Isolated Playwright persistent profiles for login-gated platforms (macOS, Windows & Linux)."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import get_clipper_home
from .models import ClipperError
from .staging import DEFAULT_DESKTOP_UA


PLATFORM_LOGIN_URLS: Dict[str, str] = {
    "xiaohongshu": "https://www.xiaohongshu.com/",
    "zhihu": "https://www.zhihu.com/signin",
    "weibo": "https://weibo.com/login.php",
    "douyin": "https://www.douyin.com/",
    "bilibili": "https://passport.bilibili.com/login",
    "yuanbao": "https://yuanbao.tencent.com/",
    "wechat": "https://mp.weixin.qq.com/",
}


def profiles_root(home: Optional[Path] = None) -> Path:
    root = (home or get_clipper_home()) / "profiles"
    root.mkdir(parents=True, exist_ok=True)
    return root


def profile_dir(platform: str, home: Optional[Path] = None) -> Path:
    key = platform.strip().lower()
    if key not in PLATFORM_LOGIN_URLS:
        raise ClipperError(
            "unsupported_login_platform",
            f"不支持的登录平台 {platform!r}，可选：{', '.join(sorted(PLATFORM_LOGIN_URLS))}",
        )
    return profiles_root(home) / key


def has_saved_profile(platform: str, home: Optional[Path] = None) -> bool:
    pdir = profile_dir(platform, home)
    meta = pdir / "omni_profile_meta.json"
    return pdir.is_dir() and meta.is_file()


def list_profile_statuses(home: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for plat, login_url in PLATFORM_LOGIN_URLS.items():
        pdir = profiles_root(home) / plat
        meta_file = pdir / "omni_profile_meta.json"
        if meta_file.is_file():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
            out[plat] = {
                "authorized": True,
                "profile_dir": str(pdir),
                "updated_at": meta.get("updated_at"),
                "login_url": login_url,
            }
        else:
            out[plat] = {
                "authorized": False,
                "profile_dir": str(pdir),
                "updated_at": None,
                "login_url": login_url,
            }
    return out


def find_system_chrome() -> Optional[str]:
    """Locate an installed Chromium-based browser on macOS, Windows (Chrome / pre-installed Edge), or Linux."""
    candidates: List[str] = []
    if sys.platform == "darwin":
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ]
    elif sys.platform == "win32":
        pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        pfx86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        local_app = os.environ.get("LOCALAPPDATA", "")
        candidates = [
            str(Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe"),
            str(Path(pfx86) / "Google" / "Chrome" / "Application" / "chrome.exe"),
        ]
        if local_app:
            candidates.append(str(Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe"))
        # Microsoft Edge is pre-installed on every Windows 10/11 system
        candidates.extend(
            [
                str(Path(pfx86) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                str(Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
            ]
        )
        if local_app:
            candidates.append(str(Path(local_app) / "Microsoft" / "Edge" / "Application" / "msedge.exe"))
            candidates.append(str(Path(local_app) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe"))
    else:
        candidates = ["/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/microsoft-edge"]

    for c in candidates:
        if c and Path(c).is_file():
            return c
    return None


def _launch_persistent(pw: Any, user_data_dir: Path, *, headless: bool) -> Any:
    kwargs: Dict[str, Any] = {
        "user_data_dir": str(user_data_dir),
        "headless": headless,
        "user_agent": DEFAULT_DESKTOP_UA,
        "viewport": {"width": 1366, "height": 900},
        "args": ["--disable-blink-features=AutomationControlled"],
    }
    try:
        return pw.chromium.launch_persistent_context(**kwargs)
    except Exception:
        chrome_bin = find_system_chrome()
        if chrome_bin:
            kwargs["executable_path"] = chrome_bin
            return pw.chromium.launch_persistent_context(**kwargs)
        raise


def interactive_login(platform: str, *, timeout_sec: int = 300, home: Optional[Path] = None) -> Dict[str, Any]:
    """
    Launch an isolated headed browser window so the user can scan a QR code or pass a slider.
    Cookies remain strictly inside ~/.omni-clipper/profiles/<platform>/.
    """
    key = platform.strip().lower()
    login_url = PLATFORM_LOGIN_URLS.get(key)
    if not login_url:
        raise ClipperError(
            "unsupported_login_platform",
            f"不支持的平台 {platform!r}，可选：{', '.join(sorted(PLATFORM_LOGIN_URLS))}",
        )
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise ClipperError(
            "playwright_missing",
            "未安装 playwright，无法启动交互式隔离登录窗口。",
            platform=key,
            next_actions=["pip install playwright && playwright install chromium"],
        ) from exc

    pdir = profile_dir(key, home)
    pdir.mkdir(parents=True, exist_ok=True)
    print(f"[omni-clipper] 正在打开独立隔离浏览器窗口：{login_url}", file=sys.stderr)
    print("[omni-clipper] 请在弹出的窗口中完成扫码登录或安全验证，完成后直接关闭该浏览器窗口即可保存会话。", file=sys.stderr)

    with sync_playwright() as pw:
        ctx = _launch_persistent(pw, pdir, headless=False)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(login_url, wait_until="domcontentloaded", timeout=45000)
            deadline = time.monotonic() + timeout_sec
            while time.monotonic() < deadline:
                if not ctx.pages or all(p.is_closed() for p in ctx.pages):
                    break
                time.sleep(0.5)
            cookies = ctx.cookies()
        finally:
            try:
                ctx.close()
            except Exception:
                pass

    meta = {
        "platform": key,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "cookie_count": len(cookies),
    }
    (pdir / "omni_profile_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return {"ok": True, "platform": key, "profile_dir": str(pdir), "cookie_count": len(cookies)}


def fetch_rendered_page(
    url: str,
    *,
    platform: Optional[str] = None,
    wait_selector: Optional[str] = None,
    settle_ms: int = 2500,
    use_saved_profile: bool = True,
    headless: bool = True,
    evaluate_js: Optional[str] = None,
    home: Optional[Path] = None,
) -> Tuple[str, str, Dict[str, str], Any]:
    """
    Render a page in Playwright (using the platform's isolated persistent profile if available,
    otherwise an ephemeral clean incognito context). Returns `(final_url, html, cookies_dict, eval_result)`.
    """
    from playwright.sync_api import sync_playwright

    use_persistent = bool(platform and use_saved_profile and has_saved_profile(platform, home))
    with sync_playwright() as pw:
        if use_persistent and platform:
            ctx = _launch_persistent(pw, profile_dir(platform, home), headless=headless)
            browser = None
        else:
            try:
                browser = pw.chromium.launch(headless=headless, args=["--disable-blink-features=AutomationControlled"])
            except Exception:
                chrome_bin = find_system_chrome()
                if not chrome_bin:
                    raise
                browser = pw.chromium.launch(
                    executable_path=chrome_bin,
                    headless=headless,
                    args=["--disable-blink-features=AutomationControlled"],
                )
            ctx = browser.new_context(user_agent=DEFAULT_DESKTOP_UA, viewport={"width": 1366, "height": 900})

        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=35000)
            if wait_selector:
                try:
                    page.wait_for_selector(wait_selector, timeout=12000)
                except Exception:
                    pass
            if settle_ms > 0:
                page.wait_for_timeout(settle_ms)
            eval_res = page.evaluate(evaluate_js) if evaluate_js else None
            html = page.content()
            final_url = page.url
            cookie_jar = {c["name"]: c["value"] for c in ctx.cookies() if c.get("name")}
            return final_url, html, cookie_jar, eval_res
        finally:
            try:
                ctx.close()
            except Exception:
                pass
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass
