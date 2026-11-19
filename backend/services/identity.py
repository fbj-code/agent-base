import secrets
from dataclasses import dataclass

from django.conf import settings

from services.errors import ServiceError


@dataclass(frozen=True)
class Actor:
    user_id: str


def authenticate(authorization: str) -> Actor:
    token = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
    for expected, identity in settings.API_TOKENS.items():
        if token and secrets.compare_digest(token, expected):
            return Actor(user_id=identity["user_id"])
    raise ServiceError("unauthorized", "Valid Bearer token required", 401)
