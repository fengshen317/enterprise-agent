"""企业管理员按档案引用复用同址凭据。"""

from fastapi import Request
from pydantic import SecretStr

from app.core.errors import ApplicationError
from app.schemas.knowledge_embeddings import EmbeddingProfileFields
from app.services.config_service import ConfigService
from app.services.embedding_profiles import EmbeddingProfiles


async def provider_key(request: Request, source: str, address: str, supplied: SecretStr | None) -> SecretStr:
    """仅供管理员端点调用，拒绝含糊的凭据和变更后的目标地址。"""
    if supplied and supplied.get_secret_value():
        raise ApplicationError("INVALID_PROVIDER", "请只选用一种密钥来源", 422)
    try:
        url = EmbeddingProfileFields.validate_url(address)
    except ValueError as exc:
        raise ApplicationError("INVALID_PROVIDER", "服务地址无效", 422) from exc
    if source.startswith("embedding:"):
        profiles: EmbeddingProfiles = request.app.state.embedding_profiles
        return await profiles.provider_key(source.removeprefix("embedding:"), url)
    config: ConfigService = request.app.state.config_service
    return await config.provider_key(source, url)
