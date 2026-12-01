from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    db_user: str = "app"
    db_password: str = "app_password"
    db_name: str = "shop"
    db_host: str = "localhost"

    primary_port: int = 5440
    replica_ports: list[int] = [5441, 5442, 5443, 5444]

    pool_size: int = 5
    max_overflow: int = 5
    health_check_interval: float = 5.0

    def url(self, port: int) -> str:
        return (
          f"postgresql+asyncpg://{self.db_user}:{self.db_password}"
          f"@{self.db_host}:{port}/{self.db_name}"
        )

settings = Settings()
