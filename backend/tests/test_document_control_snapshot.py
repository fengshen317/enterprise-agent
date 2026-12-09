"""文控审批快照的纯逻辑回归测试。"""

import json
from uuid import uuid4

from app.schemas.document_control import DocumentControlSettings
from app.services.document_control import _approval_template_snapshot


def test_legacy_reviewer_snapshot_serializes_uuid_as_json_string() -> None:
    """临时指定审批人的旧提交入口也必须生成可写入 JSONB 的快照。"""
    reviewer_id = uuid4()

    snapshot = _approval_template_snapshot(
        None,
        [{"name": "审批", "decision_mode": "all", "reviewer_ids": [reviewer_id], "due_hours": None}],
    )

    assert snapshot["nodes"][0]["reviewer_ids"] == [str(reviewer_id)]
    assert json.loads(json.dumps(snapshot))["publish_mode"] == "approval"


def test_configured_approval_snapshot_keeps_json_mode_serialization() -> None:
    """已保存模板和临时审批入口使用相同的 JSON 序列化规则。"""
    reviewer_id = uuid4()
    configured = DocumentControlSettings(
        nodes=[{"name": "质量审核", "reviewer_ids": [reviewer_id]}],
    )
    snapshot = _approval_template_snapshot(configured, [])

    assert snapshot["nodes"][0]["reviewer_ids"] == [str(reviewer_id)]
