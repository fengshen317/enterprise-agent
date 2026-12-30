"""集中加载并校验环境配置。"""

from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

BACKEND_DIR = Path(__file__).resolve().parents[2]
MANAGED_RAGFLOW_URL = "http://ragflow:80"
DEFAULT_COMPATIBLE_LLM_URL = "https://api.openai.com/v1"


class Settings(BaseSettings):
    """应用配置；连接凭证禁止出现在日志与响应中。"""

    model_config = SettingsConfigDict(
        env_prefix="EA_", env_file=BACKEND_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )
    environment: Literal["development", "test", "production"] = "development"
    database_host: str = Field(default="127.0.0.1", min_length=1)
    database_port: int = Field(default=5432, ge=1, le=65535)
    database_user: str = Field(default="postgres", min_length=1)
    database_password: SecretStr = SecretStr("")
    database_password_file: Path | None = None
    database_name: str = Field(default="enterprise_agent", min_length=1)
    test_database_name: str | None = None
    # 工程检查不依赖模型凭证；调用模型时再检查是否已配置。
    deepseek_api_key: SecretStr = SecretStr("")
    deepseek_model: str = Field(default="deepseek-flash", min_length=1, max_length=200)
    llm_provider: Literal["deepseek", "openai_compatible"] = "deepseek"
    llm_base_url: str = Field(default=DEFAULT_COMPATIBLE_LLM_URL, min_length=1, max_length=500)
    llm_model: str = Field(default="", max_length=200)
    llm_api_key: SecretStr = SecretStr("")
    llm_vision_model: str = Field(default="", max_length=200)
    integration_config_key_file: Path = Path.home() / ".enterprise-agent" / "integration-config.key"
    model_timeout_seconds: float = Field(default=120, gt=0, le=600)
    chat_run_timeout_seconds: float = Field(default=1800, gt=0, le=3600)
    model_max_tokens: int = Field(default=4096, ge=1, le=8192)
    model_context_characters: int = Field(default=100000, ge=1000, le=500000)
    context_compression_enabled: bool = True
    context_compression_trigger_ratio: float = Field(default=0.7, gt=0, lt=1)
    context_compression_recent_turns: int = Field(default=4, ge=0, le=50)
    context_summary_characters: int = Field(default=4000, ge=100, le=10000)
    context_summary_batch_characters: int = Field(default=32000, ge=1000, le=64000)
    model_output_characters: int = Field(default=40000, ge=1000, le=200000)
    cors_origins: list[str] = ["http://localhost:8686", "http://127.0.0.1:8686"]
    tools_enabled: bool = True
    browser_pilot_enabled: bool = True
    browserskill_enabled: bool = False
    browserskill_cli: str = "bsk"
    browserskill_home: Path = Path.home() / ".enterprise-agent" / "browserskill"
    browserskill_port: int = Field(default=52818, ge=1024, le=65535)
    browser_allowed_origin: str = ""
    browser_runner_url: str = ""
    browser_runner_token: SecretStr = SecretStr("")
    browser_state_key: SecretStr = SecretStr("")
    tool_timeout_seconds: float = Field(default=5, gt=0, le=30)
    # 旧配置保留为单工具硬上限；分类配额与整轮总量分别控制。
    tool_max_calls_per_run: int = Field(default=15, ge=1, le=100)
    tool_search_max_calls_per_run: int = Field(default=8, ge=1, le=100)
    tool_read_max_calls_per_run: int = Field(default=15, ge=1, le=100)
    tool_total_calls_per_run: int = Field(default=30, ge=1, le=200)
    tool_no_progress_limit: int = Field(default=3, ge=2, le=10)
    model_max_calls_per_run: int = Field(default=30, ge=2, le=200)
    report_sandbox_image: str = Field(default="", max_length=250)
    report_sandbox_runtime: str = Field(default="", max_length=80)
    report_sandbox_broker_url: str = Field(default="", max_length=500)
    report_sandbox_broker_token: SecretStr = SecretStr("")
    report_sandbox_timeout_seconds: float = Field(default=30, ge=5, le=90)
    connector_monitor_enabled: bool = True
    connector_monitor_interval_seconds: float = Field(default=60, ge=1, le=3600)
    connector_credential_key: SecretStr = SecretStr("")
    connector_credential_key_file: Path = Path.home() / ".enterprise-agent" / "personal-connectors.key"
    personal_connector_data_dir: Path = Path.home() / ".enterprise-agent" / "personal-connectors"
    connector_check_timeout_seconds: float = Field(default=15, gt=0, le=60)
    # 显式归属用于兼容已有本机凭据；网页首次扫码会用登录身份建立绑定。
    yangjibao_owner_user_id: UUID | None = None
    yangjibao_cli_path: Path | None = None
    yangjibao_config_dir: Path | None = None
    task_scheduler_enabled: bool = True
    task_retry_attempts: int = Field(default=3, ge=1, le=5)
    task_retry_base_seconds: float = Field(default=2, gt=0, le=60)
    task_retry_max_seconds: float = Field(default=30, gt=0, le=300)
    task_retry_max_wait_seconds: float = Field(default=300, gt=0, le=1800)
    task_poll_seconds: float = Field(default=0.5, gt=0, le=10)
    task_heartbeat_seconds: float = Field(default=5, gt=0, le=10)
    task_parallel_steps: int = Field(default=1, ge=1, le=2)
    task_concurrent_runs: int = Field(default=2, ge=1, le=4)
    # 定时问答：单进程调度，按 Cron 向固定对话追加新运行。
    schedule_enabled: bool = True
    schedule_poll_seconds: float = Field(default=5, gt=0, le=60)
    schedule_timezone: str = Field(default="Asia/Shanghai", min_length=1, max_length=64)
    # 知识库：RAGFlow 只作为解析与检索底座，访问凭证只在后端。
    knowledge_enabled: bool = True
    knowledge_legacy_enabled: bool = True
    ragflow_base_url: str = Field(default="http://localhost", min_length=1, max_length=300)
    ragflow_api_key: SecretStr = SecretStr("")
    ragflow_api_key_file: Path | None = None
    ragflow_ui_port: int = Field(default=9388, ge=1, le=65535)
    ragflow_admin_public_url: str = Field(default="", max_length=300)
    ragflow_admin_login_file: Path = Path("/var/lib/ea-ragflow-api/admin-login.json")
    ragflow_timeout_seconds: float = Field(default=15, gt=0, le=120)
    ragflow_parser_id: str = Field(default="general", min_length=1, max_length=64)
    ragflow_parse_type: int = Field(default=1, ge=1, le=16)
    ragflow_embedding_model: str = Field(default="", max_length=200)
    ragflow_language: str = Field(default="", max_length=64)
    knowledge_top_k: int = Field(default=5, ge=1, le=20)
    knowledge_test_top_k: int = Field(default=20, ge=1, le=50)
    knowledge_similarity_threshold: float = Field(default=0.2, ge=0, le=1)
    knowledge_max_context_characters: int = Field(default=8000, ge=1000, le=50000)
    knowledge_max_calls_per_run: int = Field(default=8, ge=1, le=100)
    knowledge_max_file_bytes: int = Field(default=20_000_000, ge=1_000_000, le=100_000_000)
    knowledge_editor_url: str = ""
    knowledge_editor_internal_url: str = ""
    knowledge_editor_platform_url: str = ""
    knowledge_editor_secret: SecretStr = SecretStr("")
    knowledge_editor_secret_file: Path | None = None
    knowledge_native_enabled: bool = False
    document_control_model_url: str = ""
    document_control_model: str = ""
    document_control_model_key: SecretStr = SecretStr("")
    knowledge_worker_enabled: bool = False
    knowledge_preview_spool: Path | None = None
    knowledge_s3_url: str = ""
    knowledge_s3_bucket: str = "sequence-documents"
    knowledge_s3_access_key: SecretStr = SecretStr("")
    knowledge_s3_secret_key: SecretStr = SecretStr("")
    knowledge_s3_region: str = "us-east-1"
    knowledge_qdrant_url: str = ""
    knowledge_qdrant_key: SecretStr = SecretStr("")
    knowledge_embedding_url: str = ""
    knowledge_embedding_key: SecretStr = SecretStr("")
    knowledge_embedding_config_key_file: Path = Path.home() / ".enterprise-agent" / "knowledge-embedding.key"
    knowledge_embedding_model: str = ""
    knowledge_embedding_revision: str = "1"
    knowledge_embedding_dimensions: int = Field(default=1024, ge=1, le=65536)
    knowledge_embedding_batch_size: int = Field(default=32, ge=1, le=32)
    knowledge_native_similarity_threshold: float = Field(default=0.35, ge=0, le=1)
    knowledge_tesseract_command: str = ""
    knowledge_pdftoppm_command: str = ""
    knowledge_ocr_language: str = "chi_sim+eng"
    knowledge_visual_service_url: str = ""
    # 联网搜索：Tavily API，密钥只在后端。
    tavily_api_key: SecretStr = SecretStr("")
    web_search_timeout_seconds: float = Field(default=10, gt=0, le=60)
    web_search_max_results: int = Field(default=5, ge=1, le=10)
    # Agent 工作台：能力装配、技能预算与写操作审批。
    agent_max_tools: int = Field(default=20, ge=1, le=50)
    agent_instructions_characters: int = Field(default=8000, ge=100, le=20000)
    skill_context_characters: int = Field(default=12000, ge=1000, le=50000)
    skill_always_on_max: int = Field(default=3, ge=0, le=10)
    skill_load_max_characters: int = Field(default=6000, ge=500, le=20000)
    skill_load_max_calls: int = Field(default=3, ge=1, le=10)
    approval_timeout_seconds: float = Field(default=300, gt=0, le=1800)
    tool_output_characters: int = Field(default=8000, ge=1000, le=50000)
    # 微信 iLink 渠道。未配置密钥时不轮询、不提供绑定接口。
    # channel_version 前三段必须是 openclaw-weixin 插件版本，宿主版本放在斜杠后面。
    channel_enabled: bool = True
    channel_token_key: SecretStr = SecretStr("")
    channel_token_key_file: Path | None = None
    channel_reply_window_hours: int = Field(default=24, ge=1, le=168)
    channel_window_reminder_hours: int = Field(default=2, ge=0, le=23)
    channel_progress_after_seconds: float = Field(default=10, ge=0, le=120)
    channel_progress_interval_seconds: float = Field(default=20, ge=0.01, le=120)
    channel_reply_preview_characters: int = Field(default=500, ge=80, le=1800)
    public_app_base_url: str = Field(default="http://127.0.0.1:8686", min_length=1, max_length=300)
    ilink_base_url: str = Field(default="https://ilinkai.weixin.qq.com", min_length=1, max_length=300)
    ilink_channel_version: str = Field(default="3.0.0/enterprise-agent-0.1.0", min_length=5, max_length=128)
    ilink_bot_agent: str = Field(default="EnterpriseAgent/0.1.0", min_length=1, max_length=256)
    ilink_session_pause_seconds: int = Field(default=3600, ge=1, le=86400)
    ilink_long_poll_seconds: float = Field(default=35, gt=1, le=120)
    ilink_message_chunk_characters: int = Field(default=1800, ge=100, le=5000)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    system_log_retention_days: int = Field(default=30, ge=1, le=365)
    auth_session_hours: int = Field(default=12, ge=1, le=168)
    system_admin_username: str = Field(default="", max_length=64)
    member_initial_password: SecretStr = SecretStr("")
    member_initial_password_file: Path = Path.home() / ".enterprise-agent" / "member-initial-password"
    initial_setup_token: SecretStr = SecretStr("")
    initial_setup_token_file: Path | None = None
    auth_cookie_secure: bool = False
    auth_login_max_failures: int = Field(default=5, ge=1, le=20)
    auth_login_window_seconds: int = Field(default=900, ge=60, le=3600)
    auth_trusted_origins: list[str] = [
        "http://127.0.0.1:8686",
        "http://localhost:8686",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
    ]
    database_timeout_seconds: float = Field(default=3, gt=0, le=30)

    @property
    def browser_origin(self) -> str:
        """默认读取部署方配置的序列站点，允许部署显式指定独立来源。"""
        return self.browser_allowed_origin or self.public_app_base_url

    @property
    def active_llm_model(self) -> str:
        """返回当前部署使用的文本模型标识。"""
        return self.llm_model if self.llm_provider == "openai_compatible" else self.deepseek_model

    @field_validator("database_host", "database_user", "database_name")
    @classmethod
    def validate_database_part(cls, value: str) -> str:
        """拒绝空白连接参数，不对密码执行裁剪。

        Args:
            value: 地址、用户名或数据库名。

        Returns:
            去除首尾空白后的参数。
        """
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("数据库地址、用户名和数据库名不能为空")
        return cleaned

    @property
    def sqlalchemy_url(self) -> URL:
        """由独立参数构造连接对象，保留密码中的特殊字符。

        Returns:
            可直接传给 SQLAlchemy 的连接对象，默认字符串表示隐藏密码。
        """
        password = self.database_password.get_secret_value()
        if not password and self.database_password_file is not None:
            password = self.database_password_file.read_bytes().decode("utf-8").rstrip("\n")
            if not password:
                raise ValueError("数据库密码文件为空")
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.database_user,
            password=password,
            host=self.database_host,
            port=self.database_port,
            database=self.database_name,
        )

    @property
    def test_sqlalchemy_url(self) -> URL:
        """只替换数据库名，并阻止测试连接到开发库。

        Returns:
            共用连接参数的测试库连接对象。

        Raises:
            ValueError: 未配置测试库或测试库名称不安全。
        """
        name = (self.test_database_name or "").strip()
        if not name or not name.endswith("_test") or name == self.database_name:
            raise ValueError("测试库名必须以 _test 结尾，且不能与开发库相同")
        return self.sqlalchemy_url.set(database=name)
