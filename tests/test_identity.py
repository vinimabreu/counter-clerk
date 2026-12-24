from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest

from counterclerk.identity import AUDIENCE, ISSUER, Identity, mint, verify

SECRET = "s" * 32
WHO = Identity(uuid4(), 1, uuid4())


def claims(**changes: object) -> dict[str, object]:
    now = datetime.now(UTC)
    return {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": str(WHO.conversation),
        "ws": str(WHO.workspace),
        "cus": 1,
        "iat": now,
        "exp": now + timedelta(minutes=1),
    } | changes


def sign(payload: dict[str, object], secret: str = SECRET, algorithm: str = "HS256") -> str:
    return jwt.encode(payload, secret, algorithm=algorithm)


def test_a_token_carries_the_identity_back() -> None:
    found = verify(mint(WHO, SECRET), SECRET)
    assert found is not None
    assert found[0] == WHO


def test_the_hand_made_token_in_this_file_is_otherwise_valid() -> None:
    assert verify(sign(claims()), SECRET) is not None


@pytest.mark.parametrize(
    "payload",
    [
        claims(aud="somebody-else"),
        claims(iss="somebody-else"),
        claims(exp=datetime.now(UTC) - timedelta(seconds=1)),
        claims(cus="1"),
        claims(cus=True),
        claims(cus=None),
        claims(ws="not-a-uuid"),
        claims(ws=7),
        {k: v for k, v in claims().items() if k != "exp"},
        {k: v for k, v in claims().items() if k != "aud"},
        {k: v for k, v in claims().items() if k != "ws"},
    ],
)
def test_a_token_that_is_off_in_one_claim_is_refused(payload: dict[str, object]) -> None:
    assert verify(sign(payload), SECRET) is None


def test_another_key_another_algorithm_and_no_signature() -> None:
    assert verify(sign(claims(), secret="t" * 32), SECRET) is None
    assert verify(sign(claims(), secret=SECRET * 2, algorithm="HS512"), SECRET * 2) is None
    assert verify(jwt.encode(claims(), "", algorithm="none"), SECRET) is None
    assert verify("nonsense", SECRET) is None


def test_a_short_secret_does_not_start() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        mint(WHO, "short")
