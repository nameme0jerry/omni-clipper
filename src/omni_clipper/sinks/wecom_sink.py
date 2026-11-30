"""WeCom Docs (企业微信微文档 WeDoc) sink via official Enterprise WeChat OpenAPI."""

from __future__ import annotations

import base64
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from ..config import ClipperConfig
from ..models import AssetItem, ClipperError, ExtractorResult
from .feishu_sink import PLATFORM_DISPLAY_NAMES


WECOM_API_BASE = "https://qyapi.weixin.qq.com/cgi-bin"


def _get_wecom_access_token(client: httpx.Client, cfg: ClipperConfig) -> str:
    direct_tok = os.environ.get("WECOM_ACCESS_TOKEN", "").strip()
    if direct_tok:
        return direct_tok

    corp_id, corp_secret = cfg.resolved_wecom_credentials()
    if not corp_id or not corp_secret:
        raise ClipperError(
            "wecom_not_configured",
            "尚未配置企业微信文档凭证（wecom_corp_id / wecom_corp_secret）。",
            platform="wecom_doc",
            next_actions=[
                "1. 在企业微信管理后台创建或选择自建应用，开启『文档（微文档）』API 权限",
                '2. 运行：omni-clipper config set --wecom-corp-id "wwxxx" --wecom-corp-secret "xxx" --wecom-admin-users "YourUserID"',
            ],
        )

    resp = client.get(
        f"{WECOM_API_BASE}/gettoken",
        params={"corpid": corp_id, "corpsecret": corp_secret},
    )
    data = resp.json() if resp.status_code == 200 else {}
    if resp.status_code != 200 or data.get("errcode") != 0 or not data.get("access_token"):
        raise ClipperError(
            "wecom_auth_failed",
            f"获取企业微信 access_token 失败：{data.get('errmsg') or resp.text[:200]}",
            platform="wecom_doc",
            details={"raw": data},
        )
    return str(data["access_token"])


def check_wecom_status(cfg: ClipperConfig) -> Dict[str, Any]:
    corp_id, corp_secret = cfg.resolved_wecom_credentials()
    direct_tok = os.environ.get("WECOM_ACCESS_TOKEN", "").strip()
    if not direct_tok and (not corp_id or not corp_secret):
        return {"configured": False, "authenticated": False}
    try:
        with httpx.Client(timeout=10.0) as client:
            _get_wecom_access_token(client, cfg)
            return {
                "configured": True,
                "authenticated": True,
                "default_space_id": cfg.wecom_default_space_id or None,
                "default_father_id": cfg.wecom_default_father_id or None,
            }
    except Exception as exc:
        return {"configured": True, "authenticated": False, "note": str(exc)}


def list_wecom_destinations(cfg: ClipperConfig, *, space_id: Optional[str] = None) -> Dict[str, Any]:
    """Inspect configured WeCom Doc space or return guidance on spaceid / fatherid."""
    target_space = (space_id or cfg.wecom_default_space_id or "").strip()
    with httpx.Client(timeout=15.0) as client:
        token = _get_wecom_access_token(client, cfg)
        space_info: Optional[Dict[str, Any]] = None
        if target_space:
            resp = client.post(
                f"{WECOM_API_BASE}/wedoc/get_space_info",
                params={"access_token": token},
                json={"spaceid": target_space},
            )
            if resp.status_code == 200:
                payload = resp.json()
                if payload.get("errcode") == 0:
                    space_info = payload.get("space_info")
    return {
        "default_space_id": cfg.wecom_default_space_id or None,
        "default_father_id": cfg.wecom_default_father_id or None,
        "admin_users": [u.strip() for u in cfg.wecom_admin_users.split(",") if u.strip()],
        "space_info": space_info,
        "hint": "不指定 wecom_space_id / wecom_father_id 时默认在应用微文档根目录创建文档，并返回完整带鉴权参数的访问链接。",
    }


def _upload_wecom_image(client: httpx.Client, token: str, docid: str, asset: AssetItem) -> Optional[str]:
    """Upload a local image to WeCom WeDoc (`wedoc/image_upload`) and return the hosted WeDoc image URL."""
    src = Path(asset.local_path)
    if not src.is_file() or src.stat().st_size > 10 * 1024 * 1024:
        return None
    b64 = base64.b64encode(src.read_bytes()).decode("ascii")
    try:
        resp = client.post(
            f"{WECOM_API_BASE}/wedoc/image_upload",
            params={"access_token": token},
            json={"docid": docid, "base64_content": b64},
        )
        if resp.status_code == 200:
            data = resp.json()
            if data.get("errcode") == 0 and data.get("url"):
                return str(data["url"])
    except Exception:
        pass
    return None


def save_to_wecom(
    result: ExtractorResult,
    markdown_body: str,
    *,
    title: str,
    cfg: ClipperConfig,
    wecom_space_id: Optional[str] = None,
    wecom_father_id: Optional[str] = None,
    wecom_admin_users: Optional[List[str]] = None,
) -> Tuple[str, str]:
    """
    Create an Enterprise WeChat WeDoc (`doc_type=3`), upload localized images, and write content.
    Returns `(docid, share_url)`.
    """
    clean_title = (title or result.title or "未命名剪藏笔记").strip()[:200]
    space = (wecom_space_id if wecom_space_id is not None else cfg.wecom_default_space_id).strip()
    father = (wecom_father_id if wecom_father_id is not None else cfg.wecom_default_father_id).strip()
    admins = wecom_admin_users if wecom_admin_users is not None else [
        u.strip() for u in cfg.wecom_admin_users.split(",") if u.strip()
    ]

    with httpx.Client(timeout=45.0) as client:
        token = _get_wecom_access_token(client, cfg)

        # 1. Create document (doc_type=3 -> standard WeCom document)
        create_body: Dict[str, Any] = {
            "doc_type": 3,
            "doc_name": clean_title,
        }
        if space:
            create_body["spaceid"] = space
        if father:
            create_body["fatherid"] = father
        if admins:
            create_body["admin_users"] = admins

        create_resp = client.post(
            f"{WECOM_API_BASE}/wedoc/create_doc",
            params={"access_token": token},
            json=create_body,
        )
        c_data = create_resp.json() if create_resp.status_code == 200 else {}
        if create_resp.status_code != 200 or c_data.get("errcode") != 0 or not c_data.get("docid"):
            raise ClipperError(
                "wecom_create_doc_failed",
                f"创建企业微信文档失败：{c_data.get('errmsg') or create_resp.text[:240]}",
                platform="wecom_doc",
                details={"raw": c_data},
            )

        docid = str(c_data["docid"])
        # Preserve exact returned URL including `?scode=...` share signature!
        doc_url = str(c_data.get("url") or "")

        # 2. Upload local images to WeDoc and rewrite asset:// placeholders
        by_placeholder: Dict[str, AssetItem] = {a.placeholder: a for a in result.assets}
        rewritten_md = markdown_body
        uploaded_img_urls: List[str] = []
        for ph, asset in by_placeholder.items():
            if ph in rewritten_md:
                w_url = _upload_wecom_image(client, token, docid, asset)
                final_img_url = w_url or asset.original_url
                if w_url:
                    uploaded_img_urls.append(w_url)
                rewritten_md = rewritten_md.replace(ph, final_img_url)

        plat_label = PLATFORM_DISPLAY_NAMES.get(result.platform, result.platform)
        src_url = result.canonical_url or result.source_url
        clipped_date = time.strftime("%Y-%m-%d %H:%M", time.localtime())
        header = f"来源：{src_url}\n平台：{plat_label}"
        if result.author:
            header += f" ｜ 作者：{result.author}"
        if result.published_at:
            header += f" ｜ 发布：{result.published_at}"
        header += f" ｜ 剪藏时间：{clipped_date}\n" + ("-" * 40) + "\n\n"
        full_content = header + rewritten_md.strip() + "\n"

        # 3. Fetch initial document version (for optimistic lock compatibility)
        doc_version: Optional[int] = None
        get_resp = client.post(
            f"{WECOM_API_BASE}/wedoc/document/get",
            params={"access_token": token},
            json={"docid": docid},
        )
        if get_resp.status_code == 200:
            g_data = get_resp.json()
            if g_data.get("errcode") == 0 and isinstance(g_data.get("version"), int):
                doc_version = g_data["version"]

        # 4. Write document body via `document/batch_update` (chunked safely <= 20,000 chars per insert)
        chunks = [full_content[i : i + 20000] for i in range(0, len(full_content), 20000)] or [full_content]
        # Insert in reverse order at index 0 so document reads top-to-bottom cleanly
        requests_list: List[Dict[str, Any]] = []
        for img_u in reversed(uploaded_img_urls[:20]):
            requests_list.append({"insert_image": {"image_id": img_u, "location": {"index": 0}}})
        for chk in reversed(chunks):
            requests_list.append({"insert_text": {"text": chk, "location": {"index": 0}}})

        # Execute in batches of <= 25 operations (WeCom limit is 30 ops per batch_update)
        for start_idx in range(0, len(requests_list), 25):
            batch_ops = requests_list[start_idx : start_idx + 25]
            upd_body: Dict[str, Any] = {"docid": docid, "requests": batch_ops}
            if doc_version is not None:
                upd_body["version"] = doc_version
            upd_resp = client.post(
                f"{WECOM_API_BASE}/wedoc/document/batch_update",
                params={"access_token": token},
                json=upd_body,
            )
            u_data = upd_resp.json() if upd_resp.status_code == 200 else {}
            if upd_resp.status_code != 200 or u_data.get("errcode") not in (0, None):
                raise ClipperError(
                    "wecom_write_failed",
                    f"写入企业微信文档内容失败：{u_data.get('errmsg') or upd_resp.text[:240]}",
                    platform="wecom_doc",
                    details={"docid": docid, "url": doc_url, "raw": u_data},
                )
            if doc_version is not None:
                doc_version += 1

    return docid, doc_url
