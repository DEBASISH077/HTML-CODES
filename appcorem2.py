class Settings(BaseSettings):
    app_name: str = "Marketing Operations Backend"
    log_level: str = "INFO"
    database_url: str = "sqlite:///./marketing_ops.db"
    jwt_secret: str = "dev-secret-change-this-to-32-chars-minimum"
    rate_limit_per_minute: int = 60

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")