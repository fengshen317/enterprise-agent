"""验证澄清卡片的输入、原子消费与跨轮接续。"""

import asyncio
import json
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import ValidationError

from app.schemas.chat import ClarificationAnswer, ClarificationRequest, ComposerSelection, RunCreate
from app.services.chat_attachments import prepare_attachment
from app.services.chat_store import ChatStore
from tests.test_chat_integration import ControlledProvider, new_conversation, settled
from tests.test_chat_integration import chat as chat


@pytest.mark.parametrize(("mode", "options", "exclusive"), [
    ("single", ["总部"], []), ("single", ["总部", " 分公司", "总部 "], []),
    ("multiple", ["总部", "分公司"], ["其他"]), ("single", ["总部", "分公司"], ["总部"]),
    ("text", ["总部"], []),
])
def test_reject_invalid_question(mode: str, options: list[str], exclusive: list[str]) -> None:
    """拒绝无法渲染、无法勾选或含冲突互斥项的问题。"""
    with pytest.raises(ValidationError):
        ClarificationRequest.model_validate({
            "question": "适用范围", "mode": mode, "options": options, "exclusive_options": exclusive,
        })


def test_answer_accepts_text_or_choices_or_both() -> None:
    """自由说明不必先选择候选项，提交空白或重复选项会失败。"""
    question_id = uuid4()
    assert ClarificationAnswer(question_id=question_id, text=" 其他 ").text == "其他"
    assert ClarificationAnswer(question_id=question_id, selected_options=["总部"]).text == ""
    both = ClarificationAnswer(question_id=question_id, selected_options=["总部"], text="仅销售")
    assert both.selected_options == ["总部"] and both.text == "仅销售"
    for choices in ([], ["总部", "总部"]):
        with pytest.raises(ValidationError):
            ClarificationAnswer(question_id=question_id, selected_options=choices, text=" ")


@pytest.mark.integration
async def test_consume_question_once_and_restore_context(chat: tuple[FastAPI, AsyncClient, ControlledProvider]) -> None:
    """覆盖刷新、越界、互斥校验、事务回滚和幂等并发提交，续答复用原目标与附件。"""
    app, client, provider = chat
    conversation = UUID(await new_conversation(client))
    scope = app.state.test_scope
    store: ChatStore = app.state.chat_runtime.store
    original = "按制度核对这份通知"
    upload = prepare_attachment(conversation, "通知.txt", "住宿额度 600 元".encode())
    first = await store.create_run(
        conversation, RunCreate(content=original, idempotency_key="original"), "test", scope, uploads=[upload],
    )
    question = ClarificationRequest(question="哪类员工？", mode="multiple", options=["总部", "分公司", "待定"],
                                    exclusive_options=["待定"])
    await store.finish(first.run.id, "待确认适用对象。", "completed", clarification=question)
    stored = await store.snapshot(first.run.id)
    assert stored.clarification and stored.clarification == stored.message.clarification
    assert stored.clarification.status == "pending"
    url = f"/api/conversations/{conversation}/runs"
    payload = {
        "content": "分公司，仅销售部", "idempotency_key": "answer",
        "clarification_answer": {"question_id": str(first.run.id), "selected_options": ["分公司"], "text": "仅销售部"},
    }
    other = await new_conversation(client)
    assert (await client.post(f"/api/conversations/{other}/runs", json=payload)).status_code == 409
    invalid = {**payload, "clarification_answer": {
        "question_id": str(first.run.id), "selected_options": ["分公司", "待定"],
    }}
    assert (await client.post(url, json=invalid)).status_code == 422
    assert (await client.post(url, json={**payload, "attachment_ids": [str(uuid4())]})).status_code == 404
    pending = (await client.get(f"/api/conversations/{conversation}/messages")).json()["items"][-1]["clarification"]
    assert pending["id"] == str(first.run.id) and pending["status"] == "pending"
    left, right = await asyncio.gather(client.post(url, json=payload), client.post(url, json=payload))
    assert left.status_code == right.status_code == 202
    assert left.json()["run"]["id"] == right.json()["run"]["id"]
    resumed = await settled(client, left.json()["run"]["id"])
    page = (await client.get(f"/api/conversations/{conversation}/messages")).json()
    execution = resumed["message"]["execution"]
    assert execution == page["items"][-1]["execution"]
    assert execution["continued_from"] == str(first.run.id) and execution["input_sequence"] == 3
    assert execution["started_at"] == resumed["run"]["started_at"]
    assert execution["finished_at"] == resumed["run"]["finished_at"]
    assert not execution["has_activity"]
    assert page["items"][0]["execution"] is None
    latest = provider.histories[-1][-1][1]
    assert all(value in latest for value in (original, question.question, "分公司", "仅销售部", "住宿额度 600 元"))
    answered = (await client.get(f"/api/runs/{first.run.id}")).json()["clarification"]
    assert answered["status"] == "answered"
    assert (answered["selected_options"], answered["answer_text"]) == (["分公司"], "仅销售部")
    assert (await client.post(url, json={**payload, "idempotency_key": "duplicate"})).status_code == 409
    assert (await client.post(url, json={**payload, "clarification_answer": None})).status_code == 409


@pytest.mark.integration
async def test_cancel_or_change_topic(chat: tuple[FastAPI, AsyncClient, ControlledProvider]) -> None:
    """停止先提交时不留待答卡片，另起话题仅关闭当前卡片。"""
    app, client, _ = chat
    conversation = UUID(await new_conversation(client))
    store: ChatStore = app.state.chat_runtime.store
    scope = app.state.test_scope
    question = ClarificationRequest(question="适用哪个部门？")
    first = await store.create_run(conversation, RunCreate(content="核对通知", idempotency_key="first"), "test", scope)
    await store.cancel(first.run.id)
    await store.finish(first.run.id, "请说明", "completed", clarification=question)
    assert (await store.snapshot(first.run.id)).clarification is None
    retry = RunCreate(content="继续核对", idempotency_key="second")
    second = await store.create_run(conversation, retry, "test", scope)
    await store.finish(second.run.id, "请说明", "completed", clarification=question)
    response = await client.post(f"/api/conversations/{conversation}/runs",
                                 json={"content": "换个话题", "idempotency_key": "switch"})
    await settled(client, response.json()["run"]["id"])
    card = (await store.snapshot(second.run.id)).clarification
    assert card and card.status == "dismissed"


@pytest.mark.integration
async def test_answer_with_additional_files(chat: tuple[FastAPI, AsyncClient, ControlledProvider]) -> None:
    """接续时合并补件，继承已选模型和技能，校验失败后仍可重试原卡片。"""
    app, client, provider = chat
    conversation = UUID(await new_conversation(client))
    store: ChatStore = app.state.chat_runtime.store
    original = prepare_attachment(conversation, "原件.txt", "总部版原通知".encode())
    skill = await client.post("/api/skills", json={
        "name": "通知校对", "key": "notice_edit", "visibility": "private",
        "content_md": "保留通知原文事实", "activation": "on_demand", "tool_keys": [],
    })
    assert skill.status_code == 201
    skill_id = UUID(skill.json()["id"])
    assert (await client.post(f"/api/skills/{skill_id}/publish", json={"version": 1})).status_code == 200
    first = await app.state.chat_runtime.create_run(conversation, RunCreate(
        content="校对", idempotency_key="original", selection=ComposerSelection(model="shared", skills=[skill_id]),
    ), app.state.test_scope, uploads=[original])
    question = ClarificationRequest(question="适用范围？")
    await store.finish(first.run.id, "请补充附件", "completed", clarification=question)
    url = f"/api/conversations/{conversation}/runs/attachments"
    fields = {
        "content": "调整版见附件", "idempotency_key": "amendment",
        "clarification_answer": json.dumps({"question_id": str(first.run.id), "text": "调整版见附件"}),
        "selection": "{}",
    }
    too_many = [("files", (f"补充{index}.txt", b"new")) for index in range(4)]
    over_limit = await client.post(url, data=fields, files=too_many)
    assert over_limit.status_code == 422 and over_limit.json()["error"]["code"] == "CHAT_ATTACHMENTS_INVALID"
    fields["attachment_ids"] = json.dumps([str(original.view.id)])
    files = {"files": ("修订.txt", "临时调整金额".encode())}
    response = await client.post(url, data=fields, files=files)
    assert response.status_code == 202, response.text
    run_id = response.json()["run"]["id"]
    resumed = await settled(client, run_id)
    assert resumed["message"]["selected_resources"] == ["通知校对"]
    retry = await client.post(url, data={**fields, "selection": '{"model":"shared"}'}, files=files)
    assert retry.status_code == 202 and retry.json()["run"]["id"] == run_id
    assert all(item in provider.histories[-1][-1][1] for item in ("总部版原通知", "临时调整金额"))
    rows = (await client.get(f"/api/conversations/{conversation}/messages")).json()["items"]
    assert [item["filename"] for item in rows[-2]["attachments"]] == ["原件.txt", "修订.txt"]
    assert all(item["selected_resources"] == ["通知校对"] for item in rows)
    assert (await client.get(f"/api/conversations/{conversation}/context")).json()["model"] == "shared"
