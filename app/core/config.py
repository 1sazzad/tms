from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    APP_NAME: str = "TMS"
    APP_ENV: str = "development"
    DEBUG: bool = False
    DATABASE_URL: str = "sqlite:///./data/tms.db"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
    )


settings = Settings()