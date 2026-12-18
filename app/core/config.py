from re import fullmatch
from typing import Annotated, Literal

from pydantic import (
    AnyHttpUrl, BaseModel, ConfigDict, Field, SecretStr, StringConstraints, ValidationInfo,
    field_validator, model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from app.schemas.base import PositiveID


ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
GeminiModelName = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")
]
InferenceTimeout = Annotated[float, Field(gt=0, le=120)]
DEFAULT_KNOWLEDGE_CHUNK_SIZE = 1_000
DEFAULT_KNOWLEDGE_CHUNK_OVERLAP = 150
MAX_KNOWLEDGE_TOP_K = 10
TokenDigest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Account = Literal["operator"] | PositiveID


class IceServerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    urls: Annotated[str, StringConstraints(max_length=320)]
    username: Annotated[str, StringConstraints(min_length=1, max_length=512)] | None = None
    credential: SecretStr | None = Field(default=None, repr=False, exclude=True)

    @model_validator(mode="after")
    def validate_server(self):
        uri = fullmatch(
            r"(stun|turn|turns):[a-zA-Z0-9.-]+(?::([0-9]{1,5}))?(?:\?transport=(udp|tcp))?",
            self.urls,
        )
        if uri is None:
            raise ValueError("Invalid ICE server URI")
        scheme, port, transport = uri.groups()
        if port is not None and not 1 <= int(port) <= 65535:
            raise ValueError("Invalid ICE server port")
        if scheme == "stun":
            if transport or self.username is not None or self.credential is not None:
                raise ValueError("STUN does not accept transport or credentials")
        else:
            if scheme == "turns" and transport == "udp":
                raise ValueError("Secure TURN requires TCP")
            secret = self.credential.get_secret_value() if self.credential is not None else ""
            if self.username is None or not 1 <= len(secret) <= 512:
                raise ValueError("TURN requires a username and password")
        return self


class Settings(BaseSettings):
    APP_NAME: str = "TMS"
    APP_ENV: str = "development"
    DEBUG: bool = False
    DATABASE_URL: str = "sqlite:///./data/tms.db"
    AUTH_TOKEN_DIGESTS: dict[TokenDigest, Account] = Field(
        default_factory=dict, exclude=True, repr=False
    )
    ICE_SERVERS: list[IceServerSettings] = Field(
        default_factory=list, max_length=2, exclude=True, repr=False
    )
    WEBRTC_ALLOW_PRIVATE_ICE: bool = False
    VOICE_TRANSCRIPT_RETENTION_DAYS: int = Field(default=30, ge=1, le=365)

    KNOWLEDGE_MAX_DOCUMENT_CHARS: int = Field(default=100_000, ge=1, le=1_000_000)
    KNOWLEDGE_CHUNK_SIZE: int = Field(default=DEFAULT_KNOWLEDGE_CHUNK_SIZE, ge=1)
    KNOWLEDGE_CHUNK_OVERLAP: int = Field(default=DEFAULT_KNOWLEDGE_CHUNK_OVERLAP, ge=0)
    KNOWLEDGE_TOP_K: int = Field(default=3, ge=1, le=MAX_KNOWLEDGE_TOP_K)

    AI_CLOUD_ENABLED: bool = False
    GEMINI_API_KEY: SecretStr | None = Field(default=None, exclude=True, repr=False)
    GEMINI_MODEL: GeminiModelName = "gemini-3.5-flash-lite"
    GEMINI_TIMEOUT_SECONDS: InferenceTimeout = 30
    GEMINI_MAX_OUTPUT_TOKENS: int = Field(default=1024, ge=1, le=65536)
    OLLAMA_BASE_URL: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:11434")
    OLLAMA_MODEL: ModelName = "qwen2.5:1.5b"
    OLLAMA_TIMEOUT_SECONDS: InferenceTimeout = 60
    OLLAMA_MAX_OUTPUT_TOKENS: int = Field(default=1024, ge=1, le=32768)
    AI_MAX_CONTEXT_TOKENS: int = Field(default=4096, ge=1, le=32768)
    AI_TOTAL_TIMEOUT_SECONDS: InferenceTimeout = 90

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        hide_input_in_errors=True,
    )

    @field_validator("ICE_SERVERS")
    @classmethod
    def validate_ice_servers(cls, servers: list[IceServerSettings]) -> list[IceServerSettings]:
        kinds = {"stun" if server.urls.startswith("stun:") else "turn" for server in servers}
        if len(kinds) != len(servers):
            raise ValueError("Configure at most one STUN and one TURN server")
        return servers

    @field_validator("KNOWLEDGE_CHUNK_OVERLAP")
    @classmethod
    def validate_knowledge_chunk_overlap(cls, overlap: int, info: ValidationInfo) -> int:
        size = info.data.get("KNOWLEDGE_CHUNK_SIZE")
        if size is not None and overlap > size // 2:
            raise ValueError("Knowledge chunk overlap must not exceed half the chunk size")
        return overlap

    @field_validator("GEMINI_API_KEY")
    @classmethod
    def validate_gemini_api_key(
        cls, value: SecretStr | None, info: ValidationInfo
    ) -> SecretStr | None:
        key = value.get_secret_value().strip() if value is not None else ""
        if info.data.get("AI_CLOUD_ENABLED") and not key:
            raise ValueError("Gemini API key is required when cloud inference is enabled")
        return SecretStr(key) if key else None

    @field_validator("OLLAMA_BASE_URL")
    @classmethod
    def validate_ollama_base_url(cls, url: AnyHttpUrl) -> AnyHttpUrl:
        if url.host not in {"127.0.0.1", "[::1]", "localhost"}:
            raise ValueError("Ollama base URL must use a loopback host")
        if url.username is not None or url.password is not None:
            raise ValueError("Ollama base URL must not contain credentials")
        if url.query is not None or url.fragment is not None:
            raise ValueError("Ollama base URL must not contain a query or fragment")
        return url

    @field_validator("OLLAMA_MODEL")
    @classmethod
    def validate_ollama_model(cls, model: str) -> str:
        if model.lower().endswith((":cloud", "-cloud")):
            raise ValueError("Ollama model must use a local model tag")
        return model


settings = Settings()
