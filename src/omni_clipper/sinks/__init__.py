"""Knowledge-base sinks for local Obsidian vaults and Feishu Wiki (via lark-cli)."""

from .feishu_sink import check_feishu_status, list_feishu_destinations, save_to_feishu
from .obsidian_sink import list_obsidian_destinations, save_to_obsidian

__all__ = [
    "check_feishu_status",
    "list_feishu_destinations",
    "list_obsidian_destinations",
    "save_to_feishu",
    "save_to_obsidian",
]
