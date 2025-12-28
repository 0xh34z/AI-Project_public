from typing import Optional
from fastapi import Security, HTTPException, status, Query
from fastapi.security import APIKeyHeader, HTTPBearer, HTTPAuthorizationCredentials
from config import settings

# Security
API_KEY_NAME = "X-API-Key"
api_key_header = APIKeyHeader(name=API_KEY_NAME, auto_error=False)
security_bearer = HTTPBearer(auto_error=False)

async def get_api_key(
    api_key_header: str = Security(api_key_header),
    token: Optional[HTTPAuthorizationCredentials] = Security(security_bearer),
    query_key: Optional[str] = Query(None, alias="api_key")
):
    if not settings.api_key:
        return "allowed-no-key-set"
        
    if api_key_header == settings.api_key:
        return api_key_header
        
    if token and token.credentials == settings.api_key:
        return token.credentials

    if query_key == settings.api_key:
        return query_key
    
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Could not validate credentials"
    )
