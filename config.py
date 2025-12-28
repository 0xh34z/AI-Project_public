from typing import Optional
from pydantic_settings import BaseSettings
from pathlib import Path

class Settings(BaseSettings):
    db_path: str = "Photos.sqlite"
    max_connections: int = 5
    default_limit: int = 200
    max_limit: int = 1000
    api_key: Optional[str] = None
    
    class Config:
        env_file = ".env"

settings = Settings()

# Ensure databases directory exists
DB_DIR = Path("databases")
DB_DIR.mkdir(exist_ok=True)
