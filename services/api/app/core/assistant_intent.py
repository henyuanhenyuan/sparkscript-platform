"""Route clear workbench requests before loading evidence."""

import re
from enum import StrEnum


class Intent(StrEnum):
    GENERAL = "general"
    KNOWLEDGE = "knowledge"
    TASK_LOOKUP = "task_lookup"
    SCRIPT_LOOKUP = "script_lookup"
    REVIEW_LOOKUP = "review_lookup"
    WRITE = "write"
    MCP = "mcp"


_GREETING = re.compile(r"(?:你好|您好|嗨|哈喽|早上好|下午好|晚上好|谢谢(?:你)?|多谢|再见|hi|hello)[\s,.!?，。！？~～]*")
_MCP = re.compile(r"\bmcp\b|外部工具|已启用的工具|工具(?:列表|连接)")
_KNOWLEDGE = re.compile(r"(?:怎么|如何|怎样)(?:做|写|用|算|判断|选|生成|修改|审核|查询|检索|拍)|什么是|有哪些规则")
_LOOKUP = re.compile(r"查询|查看|查找|查一下|看一下|列出|调取|找出|找一下|打开")
_WRITE_VERBS = r"(?:生成|创建|新建|更新|修改|提交|保存|记录|删除|归档|发布)"
_WRITE = re.compile(rf"^(?:把|将)?{_WRITE_VERBS}|(?:请(?!问)|帮我|给我|麻烦你|能否|可以|我想)"
                    rf"[^。！？?!\n]{{0,24}}?{_WRITE_VERBS}")
_REVIEW = re.compile(r"反馈|审核|审阅|复核|否决|驳回")
_TASK = re.compile(r"任务|商品研究|调研")
_TASK_STATE = re.compile(r"进度|下一步|到哪|状态|阶段|卡在|完成了|成交|销量|gmv")
_SCRIPT = re.compile(r"脚本|稿件|文稿|定稿")
_SCRIPT_STATE = re.compile(r"版本|状态|全文|原文|内容")


def recognize_intent(question: str, *, task_id: str | None = None, script_id: str | None = None) -> Intent:
    text = question.strip().casefold()
    if _GREETING.fullmatch(text):
        return Intent.GENERAL
    if _MCP.search(text):
        return Intent.MCP
    if _KNOWLEDGE.search(text):
        return Intent.KNOWLEDGE
    lookup = _LOOKUP.search(text)
    write = _WRITE.search(text)
    if write and (not lookup or write.end() <= lookup.start()):
        return Intent.WRITE
    if _REVIEW.search(text):
        return Intent.REVIEW_LOOKUP
    if (task_id or _TASK.search(text)) and _TASK_STATE.search(text):
        return Intent.TASK_LOOKUP
    if (script_id or _SCRIPT.search(text)) and (lookup or _SCRIPT_STATE.search(text)):
        return Intent.SCRIPT_LOOKUP
    if _TASK.search(text) and lookup:
        return Intent.TASK_LOOKUP
    return Intent.KNOWLEDGE
