"""Who the agent is working for: signed by the API for one conversation, not chosen by the model."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt

ISSUER = "counter-clerk-api"
AUDIENCE = "counter-clerk-tools"
TTL = timedelta(minutes=10)


@dataclass(frozen=True)
class Identity:
    workspace: UUID
    customer: int
    conversation: UUID


def check_secret(secret: str) -> str:
    if len(secret.encode()) < 32:
        raise ValueError("the signing secret needs at least 32 bytes")
    return secret


def mint(who: Identity, secret: str, *, ttl: timedelta = TTL, now: datetime | None = None) -> str:
    issued = now or datetime.now(UTC)
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": str(who.conversation),
        "ws": str(who.workspace),
        "cus": who.customer,
        "iat": issued,
        "exp": issued + ttl,
    }
    return jwt.encode(claims, check_secret(secret), algorithm="HS256")


def verify(token: str, secret: str) -> tuple[Identity, int] | None:
    """The identity and its expiry, or None for anything that is not a live token of this shop."""
    try:
        claims = jwt.decode(
            token,
            check_secret(secret),
            algorithms=["HS256"],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["iss", "aud", "sub", "iat", "exp"]},
        )
        customer = claims["cus"]
        if type(customer) is not int:
            return None
        who = Identity(UUID(claims["ws"]), customer, UUID(claims["sub"]))
    except jwt.InvalidTokenError, KeyError, ValueError, TypeError, AttributeError:
        return None
    return who, int(claims["exp"])
