"""知识库接口与工具契约，禁止暴露 RAGFlow 内部标识。"""

from copy import deepcopy
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.image_understanding import ImagePolicy
from app.services.knowledge_strategy import ChunkOptions
from app.services.model_discovery import CapabilityOptions

CHUNKER_COMPONENT = "GeneralChunker:SixApplesFall"
PARSER_COMPONENT = "Parser:HipSignsRhyme"
EXTRACTOR_COMPONENT = "Extractor:AutoExtractDefault"
ALLOWED_PARSER_IDS = ("general", "manual")
KNOWLEDGE_TOOL = "search_knowledge_base"
MAX_RESTRICTED_DOCUMENTS = 50
MAX_DOCUMENT_READERS = 50


def component_key(config: dict[str, Any], exact: str, prefix: str) -> str:
    """定位 RAGFlow 组件名；实例会给组件追加混淆后缀。

    Args:
        config: RAGFlow parser_config。
        exact: 已知的默认组件名。
        prefix: 组件类别前缀，例如 `Parser:`。

    Returns:
        实际存在的组件键；都不存在时返回默认键，用于新建。
    """
    if exact in config:
        return exact
    for key in config:
        if key.startswith(prefix):
            return key
    return exact


class ParserSettings(BaseModel):
    """应用可编辑的解析参数白名单；None 表示不修改对应组件。"""

    model_config = ConfigDict(extra="forbid")
    chunk_token_size: int = Field(default=512, ge=64, le=4096)
    delimiters: list[str] = Field(default_factory=lambda: ["\n"], min_length=1, max_length=20)
    overlapped_percent: float = Field(default=0.0, ge=0, le=0.5)
    use_parent_child: bool = False
    parent_child_delimiter: str = Field(default="\n", min_length=1, max_length=40)
    # 新字段默认 None：旧客户端不提交时绝不触碰 Parser/Extractor 组件。
    pdf_parse_method: Literal["deepdoc", "mineru"] | None = None
    auto_keywords_top_n: int | None = Field(default=None, ge=0, le=30)
    auto_questions_top_n: int | None = Field(default=None, ge=0, le=30)

    @field_validator("delimiters")
    @classmethod
    def validate_delimiters(cls, value: list[str]) -> list[str]:
        """拒绝空分隔符和超长分隔符，避免生成不可预测的切分规则。

        Args:
            value: 客户端提交的分隔符列表。

        Returns:
            去重后的分隔符列表。
        """
        cleaned: list[str] = []
        for item in value:
            delimiter = item.strip("\r")
            if not delimiter or len(delimiter) > 20:
                raise ValueError("分隔符不能为空且不能超过 20 个字符")
            if delimiter not in cleaned:
                cleaned.append(delimiter)
        if not cleaned:
            raise ValueError("至少需要一个分隔符")
        return cleaned

    def component_config(self) -> dict[str, Any]:
        """转换为 RAGFlow 1.0 的组件配置。

        Returns:
            分块组件始终输出；Parser/Extractor 仅在显式设置时输出。
        """
        config: dict[str, Any] = {
            CHUNKER_COMPONENT: {
                "chunk_token_size": self.chunk_token_size,
                "delimiters": list(self.delimiters),
                "overlapped_percent": self.overlapped_percent,
                "children_delimiters": [],
                "image_context_size": 0,
                "table_context_size": 0,
                "parent_child": {
                    "children_delimiter": self.parent_child_delimiter,
                    "use_parent_child": self.use_parent_child,
                },
            }
        }
        if self.pdf_parse_method is not None:
            config[PARSER_COMPONENT] = {"pdf": {"parse_method": self.pdf_parse_method}}
        extractor: dict[str, Any] = {}
        if self.auto_keywords_top_n is not None:
            extractor["keywords"] = {"top_n": self.auto_keywords_top_n}
        if self.auto_questions_top_n is not None:
            extractor["questions"] = {"top_n": self.auto_questions_top_n}
        if extractor:
            config[EXTRACTOR_COMPONENT] = extractor
        return config

    def merged_into(self, existing: dict[str, Any] | None) -> dict[str, Any]:
        """保留现有其它组件，只覆盖本应用允许修改的字段。

        Args:
            existing: RAGFlow 返回的完整 parser_config。

        Returns:
            可提交给 RAGFlow 的完整配置。
        """
        result = deepcopy(existing or {})
        chunker_key = component_key(result, CHUNKER_COMPONENT, "GeneralChunker:")
        component = result.get(chunker_key)
        if not isinstance(component, dict):
            component = {}
        component.update(self.component_config()[CHUNKER_COMPONENT])
        result[chunker_key] = component
        if self.pdf_parse_method is not None:
            parser_key = component_key(result, PARSER_COMPONENT, "Parser:")
            parser = result.get(parser_key)
            if not isinstance(parser, dict):
                parser = {}
            pdf = parser.get("pdf")
            if not isinstance(pdf, dict):
                pdf = {}
            pdf["parse_method"] = self.pdf_parse_method
            parser["pdf"] = pdf
            result[parser_key] = parser
        extractor_values: dict[str, Any] = {}
        if self.auto_keywords_top_n is not None:
            extractor_values["keywords"] = {"top_n": self.auto_keywords_top_n}
        if self.auto_questions_top_n is not None:
            extractor_values["questions"] = {"top_n": self.auto_questions_top_n}
        if extractor_values:
            extractor_key = component_key(result, EXTRACTOR_COMPONENT, "Extractor:")
            extractor = result.get(extractor_key)
            if not isinstance(extractor, dict):
                extractor = {}
            for name, value in extractor_values.items():
                current = extractor.get(name)
                if not isinstance(current, dict):
                    current = {}
                current.update(value)
                extractor[name] = current
            result[extractor_key] = extractor
        return result

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> "ParserSettings":
        """从 RAGFlow 配置读取应用可编辑字段。

        Args:
            config: RAGFlow parser_config。

        Returns:
            带默认值的解析设置。
        """
        source = config or {}
        component = source.get(component_key(source, CHUNKER_COMPONENT, "GeneralChunker:"))
        parent = component.get("parent_child") if isinstance(component, dict) else None
        parent_dict = parent if isinstance(parent, dict) else {}
        delimiters = component.get("delimiters") if isinstance(component, dict) else None
        parser = source.get(component_key(source, PARSER_COMPONENT, "Parser:"))
        pdf = parser.get("pdf") if isinstance(parser, dict) else None
        pdf_dict = pdf if isinstance(pdf, dict) else {}
        raw_method = pdf_dict.get("parse_method")
        pdf_parse_method: Literal["deepdoc", "mineru"] | None = None
        if isinstance(raw_method, str) and raw_method.lower() == "deepdoc":
            pdf_parse_method = "deepdoc"
        elif isinstance(raw_method, str) and raw_method.lower() == "mineru":
            pdf_parse_method = "mineru"
        extractor = source.get(component_key(source, EXTRACTOR_COMPONENT, "Extractor:"))
        keywords = extractor.get("keywords") if isinstance(extractor, dict) else None
        questions = extractor.get("questions") if isinstance(extractor, dict) else None
        keywords_top_n = keywords.get("top_n") if isinstance(keywords, dict) else None
        questions_top_n = questions.get("top_n") if isinstance(questions, dict) else None
        return cls(
            chunk_token_size=int(component.get("chunk_token_size", 512)) if isinstance(component, dict) else 512,
            delimiters=list(delimiters) if isinstance(delimiters, list) and delimiters else ["\n"],
            overlapped_percent=float(component.get("overlapped_percent", 0.0)) if isinstance(component, dict) else 0.0,
            use_parent_child=bool(parent_dict.get("use_parent_child", False)),
            parent_child_delimiter=str(parent_dict.get("children_delimiter", "\n")),
            pdf_parse_method=pdf_parse_method,
            auto_keywords_top_n=keywords_top_n if isinstance(keywords_top_n, int) else None,
            auto_questions_top_n=questions_top_n if isinstance(questions_top_n, int) else None,
        )


KnowledgeLibraryRole = Literal["reader", "contributor", "reviewer", "publisher", "manager", "history"]
KnowledgeLibraryAction = Literal["read", "contribute", "review", "publish", "manage", "history"]


class KnowledgeLibraryGrantInput(BaseModel):
    """同一授权对象在库中的业务角色。"""

    model_config = ConfigDict(extra="forbid")
    subject_type: Literal["user", "group"]
    subject_id: UUID
    roles: list[KnowledgeLibraryRole] = Field(min_length=1, max_length=6)


class KnowledgeLibraryPermissions(BaseModel):
    """授权范围及用于并发更新校验的修订号。"""

    model_config = ConfigDict(extra="forbid")
    visibility: Literal["workspace", "restricted"]
    revision: int = Field(default=0, ge=0)
    grants: list[KnowledgeLibraryGrantInput] = Field(default_factory=list, max_length=10000)


class KnowledgePermissionUser(BaseModel):
    """工作空间成员的授权目录项。"""

    user_id: UUID
    display_name: str
    workspace_role: Literal["admin", "member"] = "member"


class KnowledgePermissionGroupInput(BaseModel):
    """新建或更新一组授权成员。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["department", "project"]
    member_ids: list[UUID] = Field(default_factory=list, max_length=10000)


class KnowledgePermissionGroupView(KnowledgePermissionGroupInput):
    """包含稳定引用标识的成员组。"""

    id: UUID


class KnowledgePermissionSubjects(BaseModel):
    """工作空间内可参与权限配置的用户和组。"""

    users: list[KnowledgePermissionUser]
    groups: list[KnowledgePermissionGroupView]


class KnowledgeLibraryPermissionsView(KnowledgeLibraryPermissions, KnowledgePermissionSubjects):
    """已配置库策略和授权候选对象。"""

    owner_user_id: UUID
    online_editing_enabled: bool


class KnowledgeOnlineEditing(BaseModel):
    """当前知识库是否开放新的在线写会话。"""

    model_config = ConfigDict(extra="forbid")
    enabled: bool


class KnowledgeBaseInput(BaseModel):
    """创建与完整更新知识库的输入。"""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    visibility: Literal["workspace", "private"] = "workspace"
    control_kind: Literal["department", "project"] | None = None
    control_publish_mode: Literal["direct", "approval"] = "approval"
    control_owner: str = Field(default="", max_length=100)
    control_group_id: UUID | None = None
    permissions: KnowledgeLibraryPermissions | None = None
    parser_settings: ParserSettings = Field(default_factory=ParserSettings)
    parser_id: str = Field(default="", max_length=64)
    embedding_model: str = Field(default="", max_length=200)
    embedding_revision: str = Field(default="", max_length=100)
    language: str = Field(default="", max_length=64)

    @field_validator("parser_id")
    @classmethod
    def validate_parser_id(cls, value: str) -> str:
        """只允许已验证的 RAGFlow 解析器；空串表示沿用配置默认值。"""
        cleaned = value.strip()
        if cleaned and cleaned not in ALLOWED_PARSER_IDS:
            raise ValueError("不支持的解析器")
        return cleaned

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        """拒绝只有空白的知识库名称。"""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("知识库名称不能为空")
        return cleaned


class KnowledgeEmbeddingOption(BaseModel):
    """库管理员可选的已探测向量模型标识，不泄露服务地址和凭据状态。"""

    model: str
    revision: str
    dimensions: int
    is_default: bool


class KnowledgeEmbeddingOptions(BaseModel):
    """知识库创建页可用的向量档案选项。"""

    profiles: list[KnowledgeEmbeddingOption]
    default_model: str
    default_revision: str


class KnowledgeRetrievalSettings(BaseModel):
    """单库检索默认参数，作用于受控问答和检索测试。"""

    model_config = ConfigDict(extra="forbid")
    top_k: int = Field(ge=1, le=50)
    threshold: float = Field(ge=0, le=1)
    answer_model_profile_id: UUID | None = None
    reranker_model_profile_id: UUID | None = None
    inherit_reranker: bool = False


class NativeParseSettings(BaseModel):
    """原生索引实际使用的库级解析与分块参数。"""

    model_config = ConfigDict(extra="forbid")
    max_chunk_characters: int = Field(ge=256, le=2048)
    long_span_overlap_characters: int = Field(ge=0, le=128)
    chunk_options: ChunkOptions | None = None
    image_policy: ImagePolicy | None = None
    structure_enabled: bool = True
    parent_characters: int = Field(default=1500, ge=512, le=6000)
    visual_parse_enabled: bool = True
    visual_profile_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class KnowledgeVisualProfileChoice(BaseModel):
    """供知识库管理员选择的视觉模型标识，不包含服务地址或凭据。"""

    id: str
    model: str
    revision: str
    source: str
    enabled: bool


class KnowledgeVisualProfileChoices(BaseModel):
    """一个成员可选择的已验证视觉档案列表。"""

    active_profile_id: str | None
    profiles: list[KnowledgeVisualProfileChoice]
    capabilities: CapabilityOptions = Field(default_factory=CapabilityOptions)


class KnowledgeVectorRebuildRequest(BaseModel):
    """目标向量档案；仅允许选择系统已保存并验证过的档案。"""

    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=200)
    revision: str = Field(default="", max_length=100)


class KnowledgeVectorRebuildView(BaseModel):
    """知识库向量模型切换任务的可见进度。"""

    id: UUID
    source_model: str
    source_revision: str
    target_model: str
    target_revision: str
    status: str
    total_items: int
    completed_items: int
    failed_items: int
    error_code: str | None = None
    items: list["KnowledgeVectorRebuildItemView"] = Field(default_factory=list)
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class KnowledgeVectorRebuildItemView(BaseModel):
    """每个现行文件在候选模型构建中的状态。"""

    document_id: UUID
    document_name: str
    status: str
    error_code: str | None = None


class KnowledgeBaseView(BaseModel):
    """知识库公开视图，不包含 RAGFlow dataset/tenant ID。"""

    id: UUID
    name: str
    engine: str = "ragflow"
    migration_phase: str | None = None
    description: str
    visibility: str
    control_kind: str | None = None
    control_owner: str = ""
    control_group_id: UUID | None = None
    status: str
    error_code: str | None
    can_manage: bool = False
    capabilities: list[KnowledgeLibraryAction] = Field(default_factory=list)
    parser_settings: ParserSettings
    parser_id: str
    embedding_model: str
    embedding_revision: str = ""
    vector_rebuild_status: str = "idle"
    retrieval_top_k: int = 5
    retrieval_threshold: float = 0.2
    answer_model_profile_id: UUID | None = None
    reranker_model_profile_id: UUID | None = None
    inherit_reranker: bool = False
    native_parse_settings: NativeParseSettings = Field(default_factory=lambda: NativeParseSettings(
        max_chunk_characters=512, long_span_overlap_characters=64,
    ))
    document_count: int = 0
    chunk_count: int = 0
    created_at: datetime
    updated_at: datetime


class KnowledgeDocumentView(BaseModel):
    """文档公开视图，不包含 RAGFlow document ID。"""

    id: UUID
    kb_id: UUID
    folder_id: UUID | None = None
    restricted: bool = False
    name: str
    version_number: int = 1
    version_root_id: UUID | None = None
    is_current: bool = True
    published_at: datetime | None = None
    change_summary: str = ""
    original_available: bool = False
    preview_status: str | None = None
    searchable: bool = False
    mime: str
    size: int
    sha256: str
    status: str
    error_code: str | None
    progress: float = 0.0
    error_message: str | None = None
    chunk_count: int
    token_count: int
    created_at: datetime
    updated_at: datetime


class DocumentOperationView(BaseModel):
    """未看到提交回执时返回空操作，不能据此认定失败。"""

    operation: Literal["submit", "release", "parse"] | None = None
    write_request_id: str | None = None
    document: KnowledgeDocumentView | None = None


class KnowledgeFolderInput(BaseModel):
    """创建或重命名目录的请求。"""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    parent_id: UUID | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        """去掉无意义空格并拒绝路径分隔符。"""
        cleaned = value.strip()
        if not cleaned or any(character in cleaned for character in "/\\"):
            raise ValueError("目录名称不能为空或包含路径分隔符")
        return cleaned


class KnowledgeFolderRename(BaseModel):
    """重命名时不改变目录父级。"""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        """沿用新建目录的名称约束。"""
        cleaned = value.strip()
        if not cleaned or any(character in cleaned for character in "/\\"):
            raise ValueError("目录名称不能为空或包含路径分隔符")
        return cleaned


class KnowledgeFolderView(BaseModel):
    """库内目录公开视图。"""

    id: UUID
    kb_id: UUID
    parent_id: UUID | None
    name: str
    created_at: datetime
    updated_at: datetime


class KnowledgeDocumentFolder(BaseModel):
    """把逻辑文件的全部版本放入同一目录。"""

    model_config = ConfigDict(extra="forbid")
    folder_id: UUID | None


class KnowledgeDocumentBatchFolder(BaseModel):
    """同一事务移动一组逻辑文件。"""

    model_config = ConfigDict(extra="forbid")
    document_ids: list[UUID] = Field(min_length=1, max_length=100)
    folder_id: UUID | None

    @field_validator("document_ids")
    @classmethod
    def unique_documents(cls, value: list[UUID]) -> list[UUID]:
        """拒绝重复标识，避免同一版本根被重复处理。"""
        if len(value) != len(set(value)):
            raise ValueError("文档不能重复选择")
        return value


class KnowledgeDocumentPage(BaseModel):
    """当前筛选结果和基于可读文档生成的全库筛选项。"""

    items: list[KnowledgeDocumentView]
    total: int
    file_types: list[str]
    statuses: list[str]
    has_pending: bool


class KnowledgeDocumentVersionView(KnowledgeDocumentView):
    """在通过版本读取鉴权后公开提交人的显示名称。"""

    uploaded_by_name: str


class DocumentReaders(BaseModel):
    """受限文档的完整读取名单；空名单关闭所有内容访问。"""

    model_config = ConfigDict(extra="forbid")
    user_ids: list[UUID] = Field(max_length=MAX_DOCUMENT_READERS)


class KnowledgeVersionActivation(BaseModel):
    """发布版本时核对用户审查过的生效版本。"""

    expected_current_id: UUID


class KnowledgeVersionDiff(BaseModel):
    """按原文章节提取的版本正文差异。"""

    lines: list[str]
    truncated: bool
    source: Literal[
        "original_text", "original_structure", "spreadsheet_structure", "extracted_text", "visual_only", "identical",
    ] = "extracted_text"
    coverage: str = ""


class KnowledgeAccessMember(BaseModel):
    """成员选择器只公开授权所需的账号标识与名称。"""

    id: UUID
    username: str
    display_name: str


class DocumentParseInput(BaseModel):
    """可选的单文档解析覆盖；为空时使用知识库默认配置。"""

    model_config = ConfigDict(extra="forbid")
    parser_settings: ParserSettings | None = None
    basic_once: bool = False

    @staticmethod
    def basic_snapshot(snapshot: dict[str, object]) -> dict[str, object]:
        """为单次基础解析保留 OCR 和原分块参数，不向外部图像服务发送图片。"""
        return {**snapshot, "image_policy": None, "visual_profile_id": None, "visual_parse_enabled": True}


class KnowledgeSearchArgs(BaseModel):
    """模型只能提交查询条件和应用知识库 ID，不能提交数据集身份。"""

    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=2000)
    kb_ids: list[UUID] = Field(default_factory=list, max_length=20)
    top_k: int = Field(default=5, ge=1, le=10)


class ListKnowledgeBasesArgs(BaseModel):
    """列出当前 Agent 可访问知识库，供模型选择检索范围。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    limit: int = Field(default=20, ge=1, le=50)


class KnowledgeChunk(BaseModel):
    """返回给模型的资料片段，附带可追溯的应用侧来源。"""

    content: str
    kb_id: UUID
    document_id: UUID
    document_name: str
    similarity: float | None = None
    version_number: int | None = None
    chunk_id: UUID | None = None
    index_run_id: UUID | None = None
    positions: list[Any] = Field(default_factory=list)


class KnowledgeSearchResult(BaseModel):
    """检索结果，不返回 RAGFlow 原始 dataset/document ID。"""

    chunks: list[KnowledgeChunk]


class KnowledgeChunkItem(BaseModel):
    """只读分块条目，不暴露 RAGFlow chunk ID。"""

    content: str
    reading_content: str | None = None
    available: bool = True
    ordinal: int | None = None
    char_count: int | None = None
    positions: list[object] = Field(default_factory=list)


class KnowledgeChunkStrategy(BaseModel):
    """供文件详情展示当前原生解析器的分块规则。"""

    id: str
    format: str
    description: str
    max_chunk_characters: int
    long_span_overlap_characters: int
    max_context_characters: int


class KnowledgeChunkPage(BaseModel):
    """分块分页结果。"""

    total: int
    offset: int
    limit: int
    chunks: list[KnowledgeChunkItem]
    version_number: int | None = None
    index_run_id: UUID | None = None
    strategy: KnowledgeChunkStrategy | None = None


class RetrievalTestInput(BaseModel):
    """详情页检索测试输入；与 Agent 工具入参分离，允许用户调阈值。"""

    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=50)
    threshold: float = Field(default=0.2, ge=0, le=1)


class RetrievalTestChunk(BaseModel):
    """检索测试命中的片段，来源使用应用侧文档 ID。"""

    content: str
    document_id: UUID
    document_name: str
    version_number: int | None = None
    similarity: float | None = None
    positions: list[Any] = Field(default_factory=list)


class RetrievalTestResult(BaseModel):
    """检索测试结果。"""

    effective_top_k: int = Field(ge=1, le=50)
    chunks: list[RetrievalTestChunk]
