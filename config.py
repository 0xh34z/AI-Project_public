from typing import Optional
from pydantic_settings import BaseSettings
from pathlib import Path

class Settings(BaseSettings):
    db_path: str = "Photos.sqlite"
    port: int = 8001
    host: str = "0.0.0.0"
    max_connections: int = 5
    default_limit: int = 200
    max_limit: int = 1000
    api_key: Optional[str] = None
    # Timeout settings (in seconds)
    http_timeout: float = 120.0  # HTTP client timeout for external API calls
    query_timeout: float = 60.0   # Maximum time for a single database query
    
    class Config:
        env_file = ".env"
        env_file_encoding = 'utf-8'
        case_sensitive = False

settings = Settings()

# Ensure databases directory exists
DB_DIR = Path("databases")
DB_DIR.mkdir(exist_ok=True)
