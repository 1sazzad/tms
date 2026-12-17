from typing import Annotated

from pydantic import AnyHttpUrl, Field, SecretStr, StringConstraints, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
GeminiModelName = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")
]
InferenceTimeout = Annotated[float, Field(gt=0, le=120)]


class Settings(BaseSettings):
    APP_NAME: str = "TMS"
    APP_ENV: str = "development"
    DEBUG: bool = False
    DATABASE_URL: str = "sqlite:///./data/tms.db"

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
