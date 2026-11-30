"""Unified knowledge-base sinks: Obsidian, Feishu Wiki, Notion, WeCom Docs, and DingTalk Docs."""

from .dingtalk_sink import check_dingtalk_status, list_dingtalk_destinations, save_to_dingtalk
from .feishu_sink import check_feishu_status, list_feishu_destinations, save_to_feishu
from .notion_sink import check_notion_status, extract_notion_id, list_notion_destinations, save_to_notion
from .obsidian_sink import list_obsidian_destinations, save_to_obsidian
from .wecom_sink import check_wecom_status, list_wecom_destinations, save_to_wecom

__all__ = [
    "check_dingtalk_status",
    "check_feishu_status",
    "check_notion_status",
    "check_wecom_status",
    "extract_notion_id",
    "list_dingtalk_destinations",
    "list_feishu_destinations",
    "list_notion_destinations",
    "list_obsidian_destinations",
    "list_wecom_destinations",
    "save_to_dingtalk",
    "save_to_feishu",
    "save_to_notion",
    "save_to_obsidian",
    "save_to_wecom",
]
