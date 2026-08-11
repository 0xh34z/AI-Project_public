from typing import Optional
from fastapi import Security, HTTPException, status, Query, Request
from fastapi.security import APIKeyHeader, HTTPBearer, HTTPAuthorizationCredentials
from config import settings

# Security
API_KEY_NAME = "X-API-Key"
security_bearer = HTTPBearer(auto_error=False)

async def get_api_key(
    request: Request = None,
    item: Optional[HTTPAuthorizationCredentials] = Security(security_bearer)
):
    # 1. Check Environment Variable
    if not settings.api_key:
        return "allowed-no-key-set"
        
    # 2. Check Bearer Token (Preferred for OpenWebUI)
    if item and item.credentials == settings.api_key:
        return item.credentials
        
    # 3. Check X-API-Key Header (Fallback)
    if request and request.headers.get(API_KEY_NAME) == settings.api_key:
        return settings.api_key
        
    # 4. Check Query Parameter (Fallback)
    if request and request.query_params.get("api_key") == settings.api_key:
        return settings.api_key
    
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Could not validate credentials"
    )
