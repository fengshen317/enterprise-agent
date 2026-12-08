"""生成终态的工具证据判定。"""

from app.services.chat_runtime import missing_run_evidence, required_run_evidence


def test_rss_brief_requires_completed_call() -> None:
    """任务明确指定 RSS 工具时，不能将模型直答当作已完成简报。"""
    required = required_run_evidence(
        "每次先实际调用 rss__recent 查询，再生成今日简报。", "今日简报已有三条新闻。", scheduled=True
    )
    assert required == {"rss__recent"}
    assert missing_run_evidence(required, set()) == (
        "RSS_SOURCE_NOT_VERIFIED", "本轮未成功读取 RSS 订阅，简报未生成，请查看执行过程"
    )
    assert missing_run_evidence(required, {"rss__recent"}) is None
    assert required_run_evidence("解释 rss__recent 的用途", "这是工具说明。", scheduled=False) == set()


def test_schedule_edit_claim_requires_write_receipt() -> None:
    """开启推送的成功表述必须有本轮任务修改工具回执。"""
    required = required_run_evidence(
        "帮我更新开启推送吧", "定时任务已成功开启微信推送，修改后配置已生效。", scheduled=False
    )
    assert required == {"schedule_edit"}
    assert missing_run_evidence(required, {"list_scheduled_tasks"}) is not None
    assert missing_run_evidence(required, {"create_scheduled_task"}) is not None
    assert missing_run_evidence(required, {"update_scheduled_task"}) is None
    assert missing_run_evidence(required, {"set_scheduled_task_enabled"}) is None


def test_historical_knowledge_cannot_be_reported_as_current_search() -> None:
    """旧回答中的文档名称不能被包装为本轮检索结果。"""
    required = required_run_evidence(
        "今天的 RSS 简报是什么？", "本次自动附带的知识库资料是《旧文件.pdf》。", scheduled=False
    )
    assert required == {"search_knowledge_base"}
    assert missing_run_evidence(required, set()) is not None
    assert missing_run_evidence(required, {"search_knowledge_base"}) is None
    assert required_run_evidence("什么是知识库？", "知识库用于保存文件。", scheduled=False) == set()
