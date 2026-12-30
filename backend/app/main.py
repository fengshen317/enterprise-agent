"""应用入口与生命周期。"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import SecretStr

from app.agents.provider import DeepSeekProvider, StreamProvider
from app.agents.task_provider import DeepSeekTaskProvider, TaskProvider
from app.api.admin import router as admin_router
from app.api.agents import router as agent_router
from app.api.auth import SESSION_SLOT_HEADER
from app.api.auth import router as auth_router
from app.api.browser import router as browser_router
from app.api.browserskill import router as browserskill_router
from app.api.channels import router as channel_router
from app.api.chat import router as chat_router
from app.api.chat_memory import router as chat_memory_router
from app.api.connectors import router as connector_router
from app.api.document_control import router as document_control_router
from app.api.document_control_qa import router as document_control_qa_router
from app.api.enterprise_channels import router as enterprise_channel_router
from app.api.health import router
from app.api.initial_setup import router as initial_setup_router
from app.api.knowledge import router as knowledge_router
from app.api.knowledge_editing import router as knowledge_editing_router
from app.api.knowledge_embeddings import router as knowledge_embeddings_router
from app.api.knowledge_visual_profiles import router as knowledge_visual_profiles_router
from app.api.materials import router as material_router
from app.api.personal_models import router as personal_models_router
from app.api.ragflow_admin import router as ragflow_admin_router
from app.api.ragflow_models import router as ragflow_models_router
from app.api.schedules import router as schedule_router
from app.api.skills import router as skill_router
from app.api.system_logs import router as system_log_router
from app.api.tasks import router as task_router
from app.api.tools import router as tool_router
from app.capabilities.registry import build_default_registry
from app.channels.bus import ChannelBus
from app.channels.crypto import ChannelCrypto
from app.channels.dingtalk import DingTalkClient
from app.channels.enterprise import EnterpriseChannelService
from app.channels.feishu import FeishuClient
from app.channels.ilink import ILinkClient
from app.channels.qq_bot import QQBotClient
from app.channels.qq_onboarding import QQOnboarding
from app.channels.repository import ChannelStore
from app.channels.runtime import ChannelRuntime
from app.channels.service import ChannelService
from app.connectors.registry import ConnectorRegistry
from app.core.config import MANAGED_RAGFLOW_URL, Settings
from app.core.database import Database
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.services.agents import AgentService
from app.services.approvals import ApprovalService
from app.services.auth import AuthService
from app.services.browser_read import BrowserReadService
from app.services.browserskill import daemon as browserskill_daemon
from app.services.chat_runtime import ChatRuntime
from app.services.config_service import ConfigService
from app.services.document_control import DocumentControlService
from app.services.document_control_runtime import DocumentControlRuntime
from app.services.embedding_profiles import EmbeddingProfiles
from app.services.initial_setup import InitialSetupService
from app.services.knowledge import KnowledgeService
from app.services.knowledge_editing import KnowledgeEditingService
from app.services.knowledge_native import NativeKnowledge
from app.services.knowledge_visual_profiles import KnowledgeVisualProfiles
from app.services.provider_health import ProviderHealth
from app.services.ragflow import RagflowClient, RagflowClientProtocol
from app.services.ragflow_models import RagflowModelService
from app.services.schedule_runtime import ScheduleRuntime
from app.services.schedule_store import ScheduleStore
from app.services.skills import SkillService
from app.services.system_logs import SystemLogRecorder, emit_system_log, system_log_context
from app.services.task_runtime import TaskRuntime

logger = logging.getLogger(__name__)
DOCUMENT_WRITE_ROUTES = frozenset({
    "/api/knowledge-documents/{document_id}/parse",
    "/api/document-control/documents/{document_id}/submit",
    "/api/document-control/documents/{document_id}/release",
})


def create_app(
    settings: Settings | None = None,
    provider: StreamProvider | None = None,
    task_provider: TaskProvider | None = None,
    ragflow_client: RagflowClientProtocol | None = None,
) -> FastAPI:
    """创建可注入配置的应用。

    Args:
        settings: 测试或运行配置，默认从环境读取。
        provider: 测试可注入模型替身；默认使用部署级 LLM。
        task_provider: 独立的计划和步骤模型，测试不发送真实请求。
        ragflow_client: 测试可注入的知识库客户端；默认使用真实 RAGFlow。

    Returns:
        FastAPI 应用实例。
    """
    config = settings or Settings()
    configure_logging(config.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """按进程生命周期创建与释放连接池。

        Args:
            app: 当前应用。

        Yields:
            应用可提供服务的生命周期。
        """
        # 中间件已经记录路由模板，避免 Uvicorn 访问日志重复输出原始查询串。
        logging.getLogger("uvicorn.access").disabled = True
        database = Database(config)
        app.state.database = database
        log_recorder = SystemLogRecorder(database.session_factory, retention_days=config.system_log_retention_days)
        app.state.system_log_recorder = log_recorder
        app.state.auth_service = AuthService(database.session_factory, config)
        app.state.browser_read_service = BrowserReadService(database.session_factory, config)
        initial_setup = InitialSetupService(database.session_factory, config)
        try:
            await initial_setup.load_token()
        except Exception:
            logger.warning("initial_setup_unavailable")
        app.state.initial_setup = initial_setup
        # 集成配置服务：从 DB 加载覆盖值并同步到 Settings，支持前端管理。
        config_service = ConfigService(database.session_factory, config)
        try:
            await config_service.load()
        except Exception:
            logger.warning("config_load_failed", extra={"reason": "DB 不可用或表未创建"})
        app.state.config_service = config_service
        app.state.embedding_profiles = EmbeddingProfiles(database.session_factory, config)
        app.state.knowledge_visual_profiles = KnowledgeVisualProfiles(database.session_factory, config)
        ragflow_settings = config
        use_generated_key = (
            ragflow_client is None
            and config.knowledge_enabled
            and config.knowledge_legacy_enabled
            and not config.ragflow_api_key.get_secret_value().strip()
            and config.ragflow_base_url.rstrip("/") == MANAGED_RAGFLOW_URL
            and config.ragflow_api_key_file is not None
        )
        if use_generated_key and config.ragflow_api_key_file is not None:
            try:
                key = (await asyncio.to_thread(config.ragflow_api_key_file.read_text, encoding="utf-8")).strip()
                ragflow_settings = config.model_copy(update={"ragflow_api_key": SecretStr(key)})
            except OSError:
                logger.warning("ragflow_generated_key_unavailable")
        ragflow = ragflow_client if config.knowledge_legacy_enabled else None
        if (
            ragflow is None and config.knowledge_enabled and config.knowledge_legacy_enabled
            and ragflow_settings.ragflow_api_key.get_secret_value().strip()
        ):
            ragflow = RagflowClient(ragflow_settings)
        app.state.ragflow_model_service = (
            RagflowModelService(ragflow, config.ragflow_embedding_model) if isinstance(ragflow, RagflowClient) else None
        )
        app.state.ragflow_managed = use_generated_key
        native = (
            NativeKnowledge.configured(database.session_factory, config)
            if config.knowledge_enabled and config.knowledge_native_enabled else None
        )
        knowledge_service = (
            KnowledgeService(database.session_factory, config, ragflow, native, config_service)
            if config.knowledge_enabled and (ragflow is not None or native is not None)
            else None
        )
        app.state.knowledge_service = knowledge_service
        document_control_runtime = (
            DocumentControlRuntime(DocumentControlService(knowledge_service)) if knowledge_service is not None else None
        )
        app.state.document_control_runtime = document_control_runtime
        if document_control_runtime is not None:
            await document_control_runtime.start()
        schedule_store = ScheduleStore(database.session_factory, config.schedule_timezone)
        registry = build_default_registry(config, knowledge_service, schedule_store)
        app.state.tool_registry = registry
        # 连接器注册表：启动时加载已启用的连接器，工具注入 registry。
        connector_registry = ConnectorRegistry(database.session_factory, registry, config)
        try:
            await connector_registry.load()
        except Exception:
            logger.warning("connector_registry_load_failed")
        app.state.connector_registry = connector_registry
        connector_registry.start()
        approval_service = ApprovalService(database.session_factory, config)
        app.state.agent_service = AgentService(database.session_factory, config, registry)
        app.state.skill_service = SkillService(database.session_factory, config, registry)
        app.state.approval_service = approval_service
        runtime = ChatRuntime(
            database,
            config,
            provider or DeepSeekProvider(config),
            knowledge_service,
            registry,
            schedule_store=schedule_store,
            approval_service=approval_service,
            log_recorder=log_recorder,
            config_service=config_service,
        )
        app.state.chat_runtime = runtime
        task_runtime = TaskRuntime(database, config, task_provider or DeepSeekTaskProvider(config))
        app.state.task_runtime = task_runtime
        await task_runtime.start()
        schedule_runtime = ScheduleRuntime(database, config, runtime, schedule_store)
        app.state.schedule_runtime = schedule_runtime
        await schedule_runtime.start()
        channel_crypto = await ChannelCrypto.load(config, database.session_factory)
        ilink = ILinkClient(config)
        feishu = FeishuClient()
        dingtalk = DingTalkClient()
        qq_bot = QQBotClient()
        channel_store = ChannelStore(database.session_factory, channel_crypto)
        bus = ChannelBus(ilink, feishu, dingtalk, qq_bot, channel_store)
        app.state.channel_service = ChannelService(channel_store, ilink, channel_crypto, config)
        enterprise_channels = EnterpriseChannelService(channel_store, channel_crypto)
        qq_onboarding = QQOnboarding(enterprise_channels)
        app.state.enterprise_channels = enterprise_channels
        app.state.qq_onboarding = qq_onboarding
        channel_runtime = ChannelRuntime(
            database,
            config,
            channel_crypto,
            ilink,
            channel_store,
            runtime,
            approval_service,
            app.state.agent_service,
            bus=bus,
        )
        app.state.channel_runtime = channel_runtime
        runtime.on_run_finished.append(channel_runtime.on_run_finished)
        approval_service.on_requested.append(channel_runtime.on_approval)
        await channel_runtime.start()
        await log_recorder.start()
        knowledge_worker = (
            asyncio.create_task(native.work_forever()) if native and config.knowledge_worker_enabled else None
        )
        editing = KnowledgeEditingService(knowledge_service) if knowledge_service is not None and native else None
        editing_worker = (
            asyncio.create_task(editing.maintain_forever())
            if editing is not None and editing.office is not None
            else None
        )
        health = ProviderHealth()
        app.state.provider_health = health
        health_worker = asyncio.create_task(health.monitor(config_service, app.state.embedding_profiles))
        try:
            async with browserskill_daemon(config):
                yield
        finally:
            try:
                health_worker.cancel()
                await asyncio.gather(health_worker, return_exceptions=True)
                await qq_onboarding.close()
                await channel_runtime.close()
                if document_control_runtime is not None:
                    await document_control_runtime.close()
                await schedule_runtime.close()
                await task_runtime.close()
                await runtime.close()
                await connector_registry.close()
                await ilink.aclose()
                if ragflow is not None:
                    await ragflow.aclose()
                if knowledge_worker is not None:
                    knowledge_worker.cancel()
                    await asyncio.gather(knowledge_worker, return_exceptions=True)
                if editing_worker is not None:
                    editing_worker.cancel()
                    await asyncio.gather(editing_worker, return_exceptions=True)
                if native is not None:
                    await native.aclose()
            finally:
                try:
                    await log_recorder.close()
                finally:
                    await database.close()

    app = FastAPI(title="企业 Agent 工作台 API", version="0.1.0", lifespan=lifespan)
    app.state.settings = config
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=[
            "Content-Type", "X-Request-ID", "X-CSRF-Token", "X-Workspace-ID", "Idempotency-Key", SESSION_SLOT_HEADER,
        ],
        allow_credentials=True,
        expose_headers=["X-Request-ID", "X-Sequence-Browser-Login", "Server-Timing"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        """生成可信关联标识，避免将外部输入直接写入日志。

        Args:
            request: 当前请求。
            call_next: 下游处理器。

        Returns:
            附有请求标识的响应。
        """
        request.state.request_id = uuid4().hex
        started = perf_counter()
        status_code = 500
        recorder = getattr(request.app.state, "system_log_recorder", None)
        with system_log_context(recorder=recorder, workspace_id=None, request_id=request.state.request_id, run_id=None):
            try:
                response = await call_next(request)
                status_code = response.status_code
                response.headers["X-Request-ID"] = request.state.request_id
                # 只计到响应头就绪，不把慢链路上的正文传输算作后端业务处理。
                response.headers.append("Server-Timing", f"app;dur={(perf_counter() - started) * 1000:.2f}")
                return response
            finally:
                route = getattr(request.scope.get("route"), "path", None)
                duration_ms = round((perf_counter() - started) * 1000, 2)
                logger.info(
                    "http_request",
                    extra={
                        "request_id": request.state.request_id,
                        "method": request.method,
                        "path": route,
                        "status_code": status_code,
                        "duration_ms": duration_ms,
                    },
                )
                workspace_id = getattr(request.state, "diagnostic_workspace_id", None)
                run_id = getattr(request.state, "diagnostic_run_id", None)
                document_write = request.method == "POST" and route in DOCUMENT_WRITE_ROUTES
                if status_code >= 400 or (workspace_id is not None and (run_id is not None or document_write)):
                    success_event = "document_write_completed" if document_write else "http_request_accepted"
                    emit_system_log(
                        component="http",
                        event="http_request_failed" if status_code >= 400 else success_event,
                        outcome="error" if status_code >= 500 else "warning" if status_code >= 400 else "success",
                        workspace_id=workspace_id,
                        run_id=run_id,
                        error_code=(
                            getattr(request.state, "diagnostic_error_code", f"HTTP_{status_code}")
                            if status_code >= 400
                            else None
                        ),
                        duration_ms=duration_ms,
                        details={"route": route, "method": request.method, "status_code": status_code},
                    )

    register_error_handlers(app)
    app.include_router(router)
    app.include_router(auth_router)
    app.include_router(browser_router)
    app.include_router(browserskill_router)
    app.include_router(initial_setup_router)
    app.include_router(admin_router)
    from app.api.conversation_library import router as conversation_library_router

    app.include_router(chat_router)
    app.include_router(chat_memory_router)
    app.include_router(conversation_library_router)
    app.include_router(connector_router)
    app.include_router(task_router)
    app.include_router(schedule_router)
    app.include_router(channel_router)
    app.include_router(enterprise_channel_router)
    app.include_router(knowledge_router)
    app.include_router(knowledge_editing_router)
    app.include_router(knowledge_embeddings_router)
    app.include_router(knowledge_visual_profiles_router)
    app.include_router(document_control_router)
    app.include_router(document_control_qa_router)
    app.include_router(ragflow_models_router)
    if config.knowledge_legacy_enabled:
        app.include_router(ragflow_admin_router)
    app.include_router(personal_models_router)
    app.include_router(material_router)
    app.include_router(agent_router)
    app.include_router(skill_router)
    app.include_router(tool_router)
    app.include_router(system_log_router)
    return app


app = create_app()
