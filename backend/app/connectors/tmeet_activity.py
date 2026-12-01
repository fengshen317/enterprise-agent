"""从腾讯会议返回中提取对话时间线需要的少量元数据。"""

from datetime import datetime

_MEETINGS = ("meeting_info_list", "meetings")
_LIST_FIELDS = {
    "search_meetings": _MEETINGS,
    "list_meetings": _MEETINGS,
    "list_ended_meetings": _MEETINGS,
    "search_minutes": ("minutes",),
    "search_records": ("records", "meet_record_basic_infos"),
    "get_short_summary": ("summaries",),
}
_RECORD_CONTENT_TYPES = ("minutes", "todos", "transcript", "paragraphs", "timeline")


def meeting_activity(name: str, arguments: dict[str, object], result: object) -> dict[str, object]:
    """提取搜索范围、本页返回条数和录制内容类型。

    Args:
        name: 腾讯会议工具动作。
        arguments: 已通过工具参数校验的参数。
        result: CLI 返回。未知结构不推断结果数量。

    Returns:
        只含可公开展示的时间、类型和数量，不带会议正文、身份及链接。
    """
    activity: dict[str, object] = {}
    if name in {"search_meetings", "search_minutes", "search_records"}:
        for key in ("start", "end"):
            value = arguments.get(key)
            if isinstance(value, str):
                try:
                    activity[key] = datetime.fromisoformat(value).isoformat()
                except ValueError:
                    continue

    if name == "get_record_content":
        action = arguments.get("action")
        if action in _RECORD_CONTENT_TYPES:
            activity["content_type"] = action

    fields = _LIST_FIELDS.get(name)
    if fields is not None and isinstance(result, dict):
        containers = (result, result.get("data"))
        for container in containers:
            if isinstance(container, dict):
                for field in fields:
                    value = container.get(field)
                    if isinstance(value, list):
                        # CLI 的 total 字段可能是所有页的总计，不能说成本次拿到的条数。
                        activity["returned_count"] = len(value)
                        return activity
    return activity
