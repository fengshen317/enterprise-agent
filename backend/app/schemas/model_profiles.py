"""可保存并切换的语言模型配置。"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StringConstraints, model_validator

ENTERPRISE_SELECTION_PREFIX = "enterprise:"
EnterpriseModelSelection = Annotated[str, StringConstraints(
    pattern=rf"^{ENTERPRISE_SELECTION_PREFIX}[0-9a-fA-F]{{8}}(?:-[0-9a-fA-F]{{4}}){{3}}-[0-9a-fA-F]{{12}}$",
)]
ModelSelection = UUID | Literal["shared"] | EnterpriseModelSelection


class ModelProfileFields(BaseModel):
    """模型配置中可展示的字段。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    provider: Literal["deepseek", "openai_compatible"]
    model_id: str = Field(min_length=1, max_length=200)
    base_url: str = Field(default="", max_length=500)
    vision_model_id: str = Field(default="", max_length=200)


class ModelProfileDraft(ModelProfileFields):
    """每个模型使用自己的凭据，包括显式的无鉴权配置。"""

    api_key: SecretStr = Field(default=SecretStr(""), max_length=10000)

    @model_validator(mode="after")
    def validate_connection(self) -> "ModelProfileDraft":
        """检查所选协议所需的字段，复用部署配置校验实际地址。"""
        if self.provider == "openai_compatible" and not self.base_url:
            raise ValueError("请填写兼容接口的 Base URL")
        if self.provider == "deepseek" and (self.base_url or self.vision_model_id):
            raise ValueError("DeepSeek 官方接口使用内置地址和图文能力")
        if self.provider == "deepseek" and not self.api_key.get_secret_value().strip():
            raise ValueError("请填写 DeepSeek API Key")
        return self

    def config_values(self) -> dict[str, str]:
        """转换为当前运行时使用的配置，同时明确传入本模型的密钥值。"""
        secret = self.api_key.get_secret_value().strip()
        if self.provider == "deepseek":
            return {"llm_provider": self.provider, "deepseek_model": self.model_id, "deepseek_api_key": secret}
        return {
            "llm_provider": self.provider,
            "llm_base_url": self.base_url,
            "llm_model": self.model_id,
            "llm_vision_model": self.vision_model_id,
            "llm_api_key": secret,
        }


class ModelProfileView(ModelProfileFields):
    """系统管理员列表中只展示密钥配置状态。"""

    id: UUID
    active: bool
    has_api_key: bool
    available_to_members: bool = False
    reference_count: int = 0


class ModelAvailability(BaseModel):
    """管理员发布或收回企业模型的按次选择权限。"""

    model_config = ConfigDict(extra="forbid")
    available_to_members: StrictBool


class EnterpriseModelOption(BaseModel):
    """问答选择器只需要公开标识和显示名称。"""

    id: UUID
    name: str
    model_id: str


class PersonalModelDraft(ModelProfileDraft):
    """创建个人配置时，可在同一事务中选为个人默认。"""

    make_default: bool = False

    def profile(self) -> ModelProfileDraft:
        """提取通用模型字段，个人偏好不进入供应商参数。"""
        return ModelProfileDraft.model_validate(self.model_dump(exclude={"make_default"}))


class ModelProfileEdit(ModelProfileFields):
    """编辑已有模型时，省略凭据可沿用相同供应商地址的原凭据。"""

    api_key: SecretStr | None = Field(default=None, max_length=10000)


class PersonalModelEdit(ModelProfileEdit):
    """编辑和个人默认选择在同一事务内保存。"""

    make_default: bool = False


class PersonalModelsView(BaseModel):
    """个人模型、公共默认项和企业开放的问答选项。"""

    profiles: list[ModelProfileView]
    shared_default: ModelProfileFields
    enterprise_models: list[EnterpriseModelOption]
