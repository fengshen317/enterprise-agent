"""通过内网嵌入服务与 Qdrant 构建、查询知识库向量。"""

import hashlib
import math
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx

from app.core.config import Settings
from app.core.errors import ApplicationError
from app.services.embedding_profiles import EmbeddingConnection
from app.services.provider_health import model_failure


@dataclass(frozen=True, slots=True)
class VectorHit:
    """向量库仅返回候选标识及相似度。"""

    chunk_id: UUID
    score: float


class KnowledgeVectors:
    """应用负责正文和权限，向量库只持有检索索引。"""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """创建可在查询与后台任务间复用的 HTTP 连接池。"""
        self.settings = settings
        self.http = httpx.AsyncClient(timeout=30, transport=transport, trust_env=False)

    async def aclose(self) -> None:
        """释放向量服务和模型服务连接。"""
        await self.http.aclose()

    def collection(self, model: str, revision: str, *, dimensions: int | None = None) -> str:
        """隔离不同模型、修订号和维度的向量空间。"""
        fingerprint = hashlib.sha256(
            f"{model}|{revision}|{dimensions or self.settings.knowledge_embedding_dimensions}|cosine".encode()
        ).hexdigest()[:24]
        return f"sequence_knowledge_{fingerprint}"

    async def _request(
        self, method: str, path: str, *, body: dict[str, Any] | None = None,
        embedding: EmbeddingConnection | None = None,
    ) -> httpx.Response:
        """区分服务故障，并避免上游返回的敏感内容进入业务日志。"""
        settings = self.settings
        if embedding is not None:
            url = f"{embedding.url.rstrip('/')}/embeddings"
            key = embedding.api_key.get_secret_value()
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            code, label = "KNOWLEDGE_EMBEDDING_UNAVAILABLE", "嵌入模型"
        else:
            url = f"{settings.knowledge_qdrant_url.rstrip('/')}{path}"
            key = settings.knowledge_qdrant_key.get_secret_value()
            headers = {"api-key": key} if key else {}
            code, label = "KNOWLEDGE_VECTOR_UNAVAILABLE", "向量库"
        try:
            response = await self.http.request(method, url, json=body, headers=headers)
            if response.status_code == 404 and not embedding:
                return response
            response.raise_for_status()
            return response
        except (httpx.HTTPError, ValueError) as exc:
            if embedding and isinstance(exc, httpx.HTTPError):
                raise model_failure(exc) from exc
            raise ApplicationError(code, f"{label}暂时不可用", 502) from exc

    async def embed(self, connection: EmbeddingConnection | str, texts: list[str]) -> list[list[float]]:
        """验证嵌入接口的顺序、维度和数值，防止错位写入索引。"""
        if isinstance(connection, str):
            # 旧部署接收器的启动探针使用部署直连，业务检索传入按库绑定的档案。
            connection = EmbeddingConnection(
                self.settings.knowledge_embedding_url,
                connection,
                self.settings.knowledge_embedding_revision,
                self.settings.knowledge_embedding_dimensions,
                self.settings.knowledge_embedding_key,
            )
        response = await self._request(
            "POST", "", body={"model": connection.model, "input": texts}, embedding=connection,
        )
        try:
            items = sorted(response.json()["data"], key=lambda item: item["index"])
            if [item["index"] for item in items] != list(range(len(texts))):
                raise ValueError("embedding indices")
            vectors = [[float(value) for value in item["embedding"]] for item in items]
            if any(
                len(vector) != connection.dimensions
                or not all(math.isfinite(value) for value in vector)
                or not any(vector)
                for vector in vectors
            ):
                raise ValueError("embedding dimensions or values")
            return vectors
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            raise ApplicationError("KNOWLEDGE_EMBEDDING_INVALID", "嵌入模型返回的向量不符合配置", 502) from exc

    async def ensure_collection(self, collection: str, *, dimensions: int | None = None) -> None:
        """按需初始化 Cosine 索引，允许多个处理进程同时启动。"""
        path = f"/collections/{collection}"
        if (await self._request("GET", path)).status_code != 404:
            return
        try:
            vectors = {"size": dimensions or self.settings.knowledge_embedding_dimensions, "distance": "Cosine"}
            await self._request("PUT", path, body={"vectors": vectors})
        except ApplicationError:
            if (await self._request("GET", path)).status_code == 404:
                raise
        for key in ("workspace_id", "kb_id", "document_id", "run_id"):
            await self._request(
                "PUT", f"{path}/index?wait=true", body={"field_name": key, "field_schema": "keyword"}
            )

    async def upsert(self, collection: str, points: list[dict[str, Any]]) -> None:
        """等待 Qdrant 完成批量写入后，处理进程才可以发布索引。"""
        response = await self._request("PUT", f"/collections/{collection}/points?wait=true", body={"points": points})
        if response.status_code == 404 or response.json().get("result", {}).get("status") != "completed":
            raise ApplicationError("KNOWLEDGE_VECTOR_WRITE_FAILED", "向量索引未完成写入", 502)

    async def query(
        self, collection: str, vector: list[float], workspace_id: UUID, runs: list[UUID], limit: int,
        *, candidate_ids: list[UUID] | None = None,
    ) -> list[VectorHit]:
        """按应用确认可读取的构建运行过滤，不向向量库索取正文。"""
        if not runs or candidate_ids == []:
            return []
        filters: list[dict[str, Any]] = [
            {"key": "workspace_id", "match": {"value": str(workspace_id)}},
            {"key": "run_id", "match": {"any": [str(run_id) for run_id in runs]}},
        ]
        if candidate_ids is not None:
            filters.append({"has_id": [str(item) for item in candidate_ids]})
        response = await self._request(
            "POST", f"/collections/{collection}/points/query",
            body={
                "query": vector, "limit": limit, "with_payload": False, "with_vector": False,
                "filter": {"must": filters},
                **({"params": {"exact": True}} if candidate_ids is not None else {}),
            },
        )
        if response.status_code == 404:
            raise ApplicationError("KNOWLEDGE_VECTOR_UNAVAILABLE", "生效的向量索引不存在", 502)
        try:
            return [
                VectorHit(UUID(str(item["id"])), float(item["score"]))
                for item in response.json()["result"]["points"]
            ]
        except (KeyError, ValueError, TypeError) as exc:
            raise ApplicationError("KNOWLEDGE_VECTOR_INVALID", "向量检索返回格式无效", 502) from exc

    async def discard_run(self, collection: str, run_id: UUID) -> None:
        """清除指定过期运行的向量，隔离其他文档和生效运行。"""
        await self._request(
            "POST", f"/collections/{collection}/points/delete?wait=true",
            body={"filter": {"must": [{"key": "run_id", "match": {"value": str(run_id)}}]}},
        )

    async def count_run(self, collection: str, run_id: UUID) -> int:
        """用精确计数核验准备切换的构建。"""
        response = await self._request(
            "POST", f"/collections/{collection}/points/count",
            body={"exact": True, "filter": {"must": [{"key": "run_id", "match": {"value": str(run_id)}}]}},
        )
        if response.status_code == 404:
            return 0
        try:
            return int(response.json()["result"]["count"])
        except (KeyError, ValueError, TypeError) as exc:
            raise ApplicationError("KNOWLEDGE_VECTOR_INVALID", "向量点数返回格式无效", 502) from exc
