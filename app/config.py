from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "GA Training Portal"
    secret_key: str = ""
    database_url: str = "sqlite:///./ga_training.db"
    session_cookie_name: str = "ga_training_session"
    secure_cookies: bool = False
    initial_admin_username: str = ""
    initial_admin_password: str = ""
    initial_user_username: str = ""
    initial_user_password: str = ""
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-flash-latest"
    handbook_path: str = "app/data/student_handbook.txt"
    training_content_path: str = "app/templates"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


settings = Settings()
