"""DingTalk Docs / Knowledge Base (钉钉文档 / 知识库) sink via official DingTalk OpenAPI (`api.dingtalk.com`)."""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from ..config import ClipperConfig
from ..models import AssetItem, ClipperError, ExtractorResult
from .feishu_sink import PLATFORM_DISPLAY_NAMES


DINGTALK_API_BASE = "https://api.dingtalk.com/v1.0"


def _get_dingtalk_token_and_operator(client: httpx.Client, cfg: ClipperConfig) -> Tuple[str, str]:
    direct_tok = os.environ.get("DINGTALK_ACCESS_TOKEN", "").strip()
    app_key, app_secret, operator_id = cfg.resolved_dingtalk_credentials()

    if not operator_id:
        raise ClipperError(
            "dingtalk_operator_missing",
            "尚未配置钉钉文档操作人 unionId（dingtalk_operator_id）。",
            platform="dingtalk_doc",
            next_actions=[
                "1. 在钉钉开放平台后台开通应用『知识库 / 文档读写权限』并获取你的员工 unionId",
                '2. 运行：omni-clipper config set --dingtalk-app-key "dingxxx" --dingtalk-app-secret "xxx" --dingtalk-operator-id "unionId"',
            ],
        )

    if direct_tok:
        return direct_tok, operator_id

    if not app_key or not app_secret:
        raise ClipperError(
            "dingtalk_not_configured",
            "尚未配置钉钉开放平台应用凭证（dingtalk_app_key / dingtalk_app_secret）。",
            platform="dingtalk_doc",
            next_actions=[
                '运行：omni-clipper config set --dingtalk-app-key "dingxxx" --dingtalk-app-secret "xxx" --dingtalk-operator-id "unionId"',
            ],
        )

    resp = client.post(
        f"{DINGTALK_API_BASE}/oauth2/accessToken",
        json={"appKey": app_key, "appSecret": app_secret},
    )
    data = resp.json() if resp.status_code == 200 else {}
    access_token = data.get("accessToken")
    if resp.status_code != 200 or not access_token:
        raise ClipperError(
            "dingtalk_auth_failed",
            f"获取钉钉 accessToken 失败 (HTTP {resp.status_code}): {data.get('message') or resp.text[:200]}",
            platform="dingtalk_doc",
            details={"raw": data},
        )
    return str(access_token), operator_id


def _dt_headers(token: str) -> Dict[str, str]:
    return {
        "x-acs-dingtalk-access-token": token,
        "Content-Type": "application/json",
    }


def check_dingtalk_status(cfg: ClipperConfig) -> Dict[str, Any]:
    app_key, app_secret, operator_id = cfg.resolved_dingtalk_credentials()
    direct_tok = os.environ.get("DINGTALK_ACCESS_TOKEN", "").strip()
    if not operator_id or (not direct_tok and (not app_key or not app_secret)):
        return {"configured": False, "authenticated": False}
    try:
        with httpx.Client(timeout=10.0) as client:
            _get_dingtalk_token_and_operator(client, cfg)
            return {
                "configured": True,
                "authenticated": True,
                "default_workspace_id": cfg.dingtalk_default_workspace_id or None,
                "default_parent_node_id": cfg.dingtalk_default_parent_node_id or None,
            }
    except Exception as exc:
        return {"configured": True, "authenticated": False, "note": str(exc)}


def list_dingtalk_destinations(
    cfg: ClipperConfig,
    *,
    workspace_id: Optional[str] = None,
    parent_node_id: Optional[str] = None,
) -> Dict[str, Any]:
    """List DingTalk Knowledge Base Workspaces or child nodes inside a workspace."""
    ws_id = (workspace_id or "").strip()
    with httpx.Client(timeout=20.0) as client:
        token, operator_id = _get_dingtalk_token_and_operator(client, cfg)
        if not ws_id:
            resp = client.get(
                f"{DINGTALK_API_BASE}/doc/workspaces",
                headers=_dt_headers(token),
                params={"operatorId": operator_id},
            )
            if resp.status_code != 200:
                raise ClipperError(
                    "dingtalk_api_error",
                    f"查询钉钉知识库列表失败 (HTTP {resp.status_code}): {resp.text[:240]}",
                    platform="dingtalk_doc",
                )
            data = resp.json()
            workspaces = data.get("workspaces") or data.get("items") or []
            return {
                "mode": "workspaces",
                "default_workspace_id": cfg.dingtalk_default_workspace_id or None,
                "workspaces": workspaces,
            }

        params: Dict[str, Any] = {"operatorId": operator_id}
        if parent_node_id and parent_node_id.strip():
            params["parentDentryUuid"] = parent_node_id.strip()
        resp = client.get(
            f"{DINGTALK_API_BASE}/doc/workspaces/{ws_id}/nodes",
            headers=_dt_headers(token),
            params=params,
        )
        if resp.status_code != 200:
            raise ClipperError(
                "dingtalk_api_error",
                f"查询钉钉知识库节点失败 (HTTP {resp.status_code}): {resp.text[:240]}",
                platform="dingtalk_doc",
            )
        data = resp.json()
        return {
            "mode": "nodes",
            "workspace_id": ws_id,
            "nodes": data.get("nodes") or data.get("items") or [],
        }


def save_to_dingtalk(
    result: ExtractorResult,
    markdown_body: str,
    *,
    title: str,
    cfg: ClipperConfig,
    dingtalk_workspace_id: Optional[str] = None,
    dingtalk_parent_node_id: Optional[str] = None,
) -> Tuple[str, Optional[str]]:
    """
    Create a DingTalk ALIDOC in the target Knowledge Base Workspace and write Markdown content natively.
    Returns `(doc_key, doc_url)`.
    """
    clean_title = (title or result.title or "未命名剪藏笔记").strip()[:150]
    ws_id = (dingtalk_workspace_id if dingtalk_workspace_id is not None else cfg.dingtalk_default_workspace_id).strip()
    parent_node = (
        dingtalk_parent_node_id if dingtalk_parent_node_id is not None else cfg.dingtalk_default_parent_node_id
    ).strip()

    with httpx.Client(timeout=45.0) as client:
        token, operator_id = _get_dingtalk_token_and_operator(client, cfg)

        # Auto-discover first workspace if not explicitly configured
        if not ws_id:
            ws_resp = client.get(
                f"{DINGTALK_API_BASE}/doc/workspaces",
                headers=_dt_headers(token),
                params={"operatorId": operator_id},
            )
            if ws_resp.status_code == 200:
                ws_list = ws_resp.json().get("workspaces") or ws_resp.json().get("items") or []
                if ws_list and isinstance(ws_list[0], dict):
                    ws_id = str(ws_list[0].get("workspaceId") or ws_list[0].get("id") or "")
            if not ws_id:
                raise ClipperError(
                    "dingtalk_workspace_missing",
                    "未指定钉钉知识库 workspaceId 且自动探测为空，请先创建知识库或配置 dingtalk_default_workspace_id。",
                    platform="dingtalk_doc",
                )

        # 1. Create ALIDOC in workspace
        create_payload: Dict[str, Any] = {
            "name": clean_title,
            "docType": "ALIDOC",
            "operatorId": operator_id,
        }
        if parent_node:
            create_payload["parentDentryUuid"] = parent_node
            create_payload["parentNodeId"] = parent_node

        create_resp = client.post(
            f"{DINGTALK_API_BASE}/doc/workspaces/{ws_id}/docs",
            headers=_dt_headers(token),
            json=create_payload,
        )
        if create_resp.status_code not in (200, 201):
            raise ClipperError(
                "dingtalk_create_failed",
                f"创建钉钉知识库文档失败 (HTTP {create_resp.status_code}): {create_resp.text[:260]}",
                platform="dingtalk_doc",
            )
        c_data = create_resp.json()
        doc_key = str(c_data.get("docKey") or c_data.get("dentryUuid") or c_data.get("nodeId") or "")
        doc_url = c_data.get("url") or c_data.get("docUrl")
        if not doc_key:
            raise ClipperError(
                "dingtalk_missing_doc_key",
                f"钉钉文档已创建但未返回 docKey：{c_data}",
                platform="dingtalk_doc",
            )

        # 2. Rewrite asset:// placeholders to accessible image links & prepend metadata callout
        by_placeholder: Dict[str, AssetItem] = {a.placeholder: a for a in result.assets}
        rewritten_md = markdown_body
        for ph, asset in by_placeholder.items():
            if ph in rewritten_md:
                rewritten_md = rewritten_md.replace(ph, asset.original_url)

        plat_label = PLATFORM_DISPLAY_NAMES.get(result.platform, result.platform)
        src_url = result.canonical_url or result.source_url
        clipped_date = time.strftime("%Y-%m-%d %H:%M", time.localtime())
        meta_parts = [f"**来源**：[原链接]({src_url})" if src_url.startswith("http") else f"**来源**：`{src_url}`"]
        meta_parts.append(f"**平台**：{plat_label}")
        if result.author:
            meta_parts.append(f"**作者**：{result.author}")
        if result.published_at:
            meta_parts.append(f"**发布**：{result.published_at}")
        meta_parts.append(f"**剪藏**：{clipped_date}")
        full_md = "> " + " ｜ ".join(meta_parts) + "\n\n" + rewritten_md.strip() + "\n"

        # 3. Write Markdown content via DingTalk Docs suite API (`content` append -> fallback `overwriteContent`)
        write_resp = client.post(
            f"{DINGTALK_API_BASE}/doc/suites/documents/{doc_key}/content",
            headers=_dt_headers(token),
            params={"operatorId": operator_id},
            json={"content": {"type": "markdown", "content": full_md}},
        )
        if write_resp.status_code not in (200, 201, 204):
            ow_resp = client.post(
                f"{DINGTALK_API_BASE}/doc/suites/documents/{doc_key}/overwriteContent",
                headers=_dt_headers(token),
                params={"operatorId": operator_id},
                json={"content": full_md, "dataType": "markdown"},
            )
            if ow_resp.status_code not in (200, 201, 204):
                raise ClipperError(
                    "dingtalk_write_failed",
                    f"写入钉钉文档 Markdown 正文失败 (HTTP {ow_resp.status_code}): {ow_resp.text[:260]}",
                    platform="dingtalk_doc",
                )

    return doc_key, (str(doc_url) if doc_url else None)
