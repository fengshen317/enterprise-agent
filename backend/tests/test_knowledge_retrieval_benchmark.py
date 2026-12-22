"""可选真实三文档检索与问答验收，使用已由原生引擎生成的分块。"""

import asyncio
import importlib.util
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from boto3.session import Session
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.schemas.model_profiles import ModelProfileDraft
from app.services.knowledge_native import NativeKnowledge
from app.services.knowledge_objects import S3KnowledgeObjectStore
from app.services.knowledge_parsing import ParsedKnowledgeChunk
from app.services.knowledge_vectors import KnowledgeVectors
from tests.auth_helpers import add_identity
from tests.test_knowledge_integration import FakeRagflow, knowledge_app, upload_document, workspace_slug  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_three_document_retrieval_benchmark(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """复用固定解析结果，实际写入对象存储和索引，分阶段调用真实检索、重排与引用接口。"""
    directory = os.getenv("KNOWLEDGE_TEST_RETRIEVAL_CORPUS")
    if not directory:
        pytest.skip("未配置原生解析验收产物")
    root = Path(directory)
    cases = json.loads((root / "questions.json").read_text(encoding="utf8"))
    app, client, _ = knowledge_app
    service = app.state.knowledge_service
    scope = app.state.test_scope
    key = os.environ["SILICONFLOW_API_KEY"]
    s3_url, qdrant = os.environ["KNOWLEDGE_TEST_S3_URL"], os.environ["KNOWLEDGE_TEST_QDRANT_URL"]
    access, secret = os.environ["KNOWLEDGE_TEST_S3_ACCESS_KEY"], os.environ["KNOWLEDGE_TEST_S3_SECRET_KEY"]
    bucket = "retrieval-eval-" + uuid4().hex
    s3 = Session(aws_access_key_id=access, aws_secret_access_key=secret).client(
        "s3", endpoint_url=s3_url, region_name="us-east-1")
    await asyncio.to_thread(s3.create_bucket, Bucket=bucket)
    settings = service.settings.model_copy(update={
        "knowledge_native_enabled": True,
        "knowledge_qdrant_url": qdrant,
        "knowledge_embedding_url": os.environ["KNOWLEDGE_TEST_EMBEDDING_URL"],
        "knowledge_embedding_model": "BAAI/bge-small-zh-v1.5",
        "knowledge_embedding_dimensions": 512,
        "knowledge_embedding_batch_size": 8,
        "knowledge_embedding_revision": uuid4().hex,
        "knowledge_top_k": 5,
        "document_control_model_url": "https://api.siliconflow.cn/v1",
        "document_control_model": "Qwen/Qwen2.5-7B-Instruct",
        "document_control_model_key": SecretStr(key),
    })
    vectors = KnowledgeVectors(settings)
    native = NativeKnowledge(service.factory, settings, S3KnowledgeObjectStore(s3_url, bucket, access, secret), vectors)
    service.native, service.settings = native, settings
    original_search = native.search
    names = {"rp.docx": "润普文控系统功能介绍2025.docx", "hxm.pdf": "海翔铭文控管理项目.pdf",
             "resume.pdf": "AI应用开发工程师简历.pdf"}
    lookup = {v: k for k, v in names.items()}

    async def parse(data: bytes, filename: str, *args: object, **kwargs: object) -> list[ParsedKnowledgeChunk]:
        """校验原件字节后复用真实解析结果，保持三种检索策略的语料一致。"""
        source = lookup[filename]
        assert data == (root / "samples" / source).read_bytes()
        values = json.loads((root / "chunks" / (source + ".json")).read_text(encoding="utf8"))["chunks"]
        return [ParsedKnowledgeChunk(c["text"], c["positions"]) for c in values]

    monkeypatch.setattr(native, "parse_content", parse)
    try:
        library = await client.post("/api/knowledge-bases", json={
            "name": "三文档检索验收", "visibility": "workspace", "control_kind": "department", "control_owner": "验收",
        })
        assert library.status_code == 201, library.text
        kb = library.json()["id"]
        base = f"/api/knowledge-bases/{kb}"
        ctl = "/api/document-control"
        ask_url = f"{ctl}/libraries/{kb}/ask"
        slug = await workspace_slug(app, scope.user_id)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as reviewer:
            approver = await add_identity(app, reviewer, workspace=slug)
            for source, name in names.items():
                row = await upload_document(client, kb, name, (root / "samples" / source).read_bytes())
                assert await native.process_next()
                indexed = await client.get(f"/api/knowledge-documents/{row['id']}")
                assert indexed.json()["status"] == "ready", indexed.text
                flow = f"{ctl}/documents/{row['id']}"
                response = await client.post(f"{flow}/submit", json={"reviewer_id": str(approver.user_id)})
                assert response.status_code == 204, response.text
                response = await reviewer.post(f"{flow}/decide", json={"decision": "approve"})
                assert response.status_code == 204, response.text
                response = await client.post(f"{flow}/release", json={"recipient_ids": [str(approver.user_id)]})
                assert response.status_code == 204, response.text

        async def defaults(profile: str | None = None) -> None:
            """使用同一 Top K、阈值和回答模型，只切换检索/重排。"""
            response = await client.patch(f"{base}/retrieval-settings", json={
                "top_k": 3, "threshold": 0.2, "reranker_model_profile_id": profile,
            })
            assert response.status_code == 200, response.text

        async def evaluate(stage: str, answers: bool) -> None:
            """每项真实请求分别保存，失败也有可复核的输出。"""
            gate = asyncio.Semaphore(3)

            async def check(case: dict[str, str]) -> dict[str, object]:
                """同时限制服务并发；不依据期望锚词修改任何结果。"""
                async with gate:
                    response = await client.post(f"{base}/retrieval-test", json={
                        "query": case["question"], "top_k": 3, "threshold": 0.2,
                    })
                    result: dict[str, object] = {"case": case, "retrieval_status": response.status_code,
                                                 "retrieval": response.json()}
                    if answers:
                        answer = await client.post(ask_url, json={"question": case["question"]})
                        result.update(answer_status=answer.status_code, answer=answer.json())
                    # 单题留存，某个上游调用超时时也可核对已经完成的结果。
                    evidence = root / stage
                    evidence.mkdir(exist_ok=True)
                    (evidence / (case["id"] + ".json")).write_text(
                        json.dumps(result, ensure_ascii=False), encoding="utf8",
                    )
                    print(stage, case["id"], response.status_code, result.get("answer_status"), flush=True)
                    return result

            rows = await asyncio.gather(*(check(case) for case in cases))
            (root / (stage + ".json")).write_text(json.dumps(rows, ensure_ascii=False), encoding="utf8")

        # 基线使用任务开始前同一仓库提交的召回函数，其余对象、模型与权限完全一致。
        if os.getenv("KNOWLEDGE_TEST_RETRIEVAL_RERANK_ONLY") != "1":
            spec = importlib.util.spec_from_file_location("benchmark_baseline_native", root / "baseline_native.py")
            assert spec and spec.loader
            previous = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = previous
            spec.loader.exec_module(previous)
            await defaults()
            monkeypatch.setattr(native, "search", previous.NativeKnowledge.search.__get__(native, NativeKnowledge))
            await evaluate("baseline", True)
            monkeypatch.setattr(native, "search", original_search)
            await evaluate("hybrid", False)
        config = app.state.config_service
        profile = await config.add_model_profile(ModelProfileDraft(
            name="验收专用重排", provider="openai_compatible", model_id="BAAI/bge-reranker-v2-m3",
            base_url="https://api.siliconflow.cn/v1", api_key=SecretStr(key),
        ), scope.user_id)
        await config.set_model_availability(profile.id, True, scope.user_id)
        await defaults(str(profile.id))
        await evaluate(os.getenv("KNOWLEDGE_TEST_RETRIEVAL_STAGE", "rerank_refined")
                       if os.getenv("KNOWLEDGE_TEST_RETRIEVAL_RERANK_ONLY") == "1"
                       else "rerank", True)
    finally:
        await native.aclose()
        s3.close()
