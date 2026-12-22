"""只公开可用于选型的目录字段。"""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.schemas.knowledge_embeddings import EmbeddingProfileFields
from app.services.model_catalog import read_catalog


class CatalogConnection(BaseModel):
    """管理员提供的临时连接，允许内网无鉴权服务。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    url: str = Field(min_length=1, max_length=500)
    api_key: SecretStr = Field(default=SecretStr(""), max_length=10000)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        """目录、探测和保存共用基础地址。"""
        return EmbeddingProfileFields.validate_url(value)

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, value: SecretStr) -> SecretStr:
        """避免凭据中混入非法请求头字符。"""
        if any(not 33 <= ord(c) <= 126 for c in value.get_secret_value()):
            raise ValueError("API Key 格式无效")
        return value


class DimensionRequest(CatalogConnection):
    """单模型探测请求。"""

    model: str = Field(min_length=1, max_length=200)


class MediaView(BaseModel):
    """媒体模型的公开配置。"""

    url: str
    model: str
    kind: str
    has_key: bool


class MediaDraft(DimensionRequest):
    """单独保存媒体档案，避免被误选为问答默认模型。"""

    kind: Literal["OCR", "视觉", "视频", "多模态", "语音识别", "语音合成"]


class ModelOption(BaseModel):
    """成员可见的档案标识，不含服务地址和密钥。"""

    id: str
    name: str
    roles: list[str]
    address: str | None = None
    credential_ref: str | None = None


def parsing_defaults(defaults: dict[str, str], options: list[ModelOption]) -> dict[str, str]:
    """仅继承当前可用且用途匹配的图文默认值，保留管理端原始配置以便修正。"""
    eligible = {(role, item.id) for item in options for role in item.roles}
    return {
        role: identifier for role, identifier in defaults.items()
        if role not in {"ocr", "vision", "multimodal"} or (role, identifier) in eligible
    }


class CapabilityOptions(BaseModel):
    """按用途列出可选档案与默认值。"""

    options: list[ModelOption] = Field(default_factory=list)
    providers: dict[str, str] = Field(default_factory=dict)
    defaults: dict[str, str] = Field(default_factory=dict)


class CapabilityChange(BaseModel):
    """每次只改动一种用途。"""

    role: Literal["ocr", "vision", "multimodal", "asr", "tts", "video", "rerank"]
    profile: str | None = Field(pattern=r"^[a-f0-9]{32}$")


class CatalogItem(BaseModel):
    """模型上限按厂商声明展示，缺失值保持为空。"""

    id: str
    kind: str
    inferred: bool
    context: int | None
    max_input: int | None
    max_output: int | None
    dimensions: int | None


def _limit(fields: dict[str, object], *names: str) -> int | None:
    """只接收正整数，拒绝布尔值和异常长度。"""
    for name in names:
        value = fields.get(name)
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value):
            value = int(value)
        if type(value) is int and 0 < value <= 2**31 - 1:
            return value
    return None


def image_generator(identifier: str) -> bool:
    """已知绘图系列不能用于文档图文对话，兼容带服务商前缀的目录。"""
    return bool(re.search(r"(?:^|/)(?:gpt-image|dall-e|stable-diffusion)(?:[-.:]|$)", identifier.strip(), re.I))


def is_reranker_model(identifier: str) -> bool:
    """区分标准重排模型与兼容语言模型。"""
    return "rerank" in identifier.casefold() or "cross-encoder" in identifier.casefold()


def _kind(fields: dict[str, object], identifier: str) -> tuple[str, bool]:
    """优先使用明确的模态与任务声明，仅在缺失时按名称提示。"""
    if fields.get("type") == "layout_ocr":
        return "版面识别", False
    output = str(fields.get("output_modalities", "")).lower()
    task = str(fields.get("task", "")) + " " + str(fields.get("pipeline_tag", ""))
    generation = re.search(r"text[-_]to[-_]image|image[-_]generation", task, re.I)
    if ("image" in output and "text" not in output) or generation:
        return "图像生成", False
    if image_generator(identifier):
        return "图像生成", True
    if is_reranker_model(identifier):
        return "重排", True
    tags = " ".join(str(fields.get(k, "")) for k in (
        "type", "model_type", "task", "pipeline_tag", "capabilities", "input_modalities",
        "output_modalities", "modality", "modalities", "sub_type",
    )).lower()
    for text, inferred in [(tags, False), (identifier.lower(), True)]:
        if is_reranker_model(text):
            return "重排", inferred
        if "ocr" in text or (not inferred and "ocr" in identifier.lower() and "chat" in text):
            return "OCR", inferred or "ocr" not in text
        if re.search(r"embed|feature-extraction|\bbge-(?!rerank)", text):
            return "向量", inferred
        if re.search(r"speech.to.text|automatic.speech.recognition|\basr\b|whisper", text):
            return "语音识别", inferred
        if re.search(r"text.to.speech|\btts\b", text):
            return "语音合成", inferred
        if "video" in text:
            return "视频", inferred
        if "multimodal" in text or ("text" in text and "image" in text):
            return "多模态", inferred
        if re.search(r"vision|image|\bvl\b|ocr", text):
            return "视觉", inferred
        if "chat" in text and not inferred and re.search(r"vision|\bvl\b", identifier.lower()):
            return "视觉", True
        if re.search(r"chat|llm|language|text-generation|instruct", text):
            return "语言", inferred
    return "未知", False


async def discover(connection: CatalogConnection) -> list[CatalogItem]:
    """读取兼容目录，严格区分上下文窗口和单侧上限。"""
    items = await read_catalog(connection.url + "/models", connection.api_key.get_secret_value())
    result = []
    for identifier, row in sorted(items.items()):
        fields: dict[str, object] = {}
        for key in ("metadata", "architecture", "top_provider", "limits", "model_info"):
            nested = row.get(key)
            if isinstance(nested, dict):
                fields.update(nested)
        fields.update(row)
        dimensions = _limit(fields, "dimensions", "embedding_dimension", "embedding_dimensions", "dimension")
        kind, inferred = _kind(fields, identifier)
        if dimensions and kind == "未知":
            kind, inferred = "向量", True
        result.append(CatalogItem(
            id=identifier, kind=kind, inferred=inferred,
            context=_limit(fields, "context_length", "context_window", "max_model_len", "max_context_length"),
            max_input=_limit(fields, "max_input_tokens", "max_input_length", "input_token_limit", "inputTokenLimit"),
            max_output=_limit(fields, "max_output_tokens", "max_completion_tokens", "output_token_limit",
                              "max_output_length", "outputTokenLimit"),
            dimensions=dimensions if dimensions and dimensions <= 65536 else None,
        ))
    return result
