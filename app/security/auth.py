"""Authentication and authorization middleware/dependencies — Week 10 deliverable.

Ensures only authorized callers can reach Warden's REST mutating surfaces (§17.2).
"""

import secrets

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import get_settings

security = HTTPBearer(auto_error=True)


async def verify_api_token(
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> str:
    """Validate API token from Bearer authorization header.

    Args:
        credentials: The parsed HTTP authorization credentials.

    Returns:
        The token string if valid.

    Raises:
        HTTPException: 401 Unauthorized if token doesn't match or is missing.
    """
    settings = get_settings()
    # Constant-time comparison: a plain != leaks token content through timing.
    if not secrets.compare_digest(credentials.credentials, settings.api_token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing Warden API Token.",
        )
    return credentials.credentials
