from secrets import token_urlsafe

import pytest
from pydantic import ValidationError

from app.schemas import RegisterInput
from app.security import csrf_token, hash_password, session_digest, verify_csrf, verify_password


def test_hash_and_verify_argon2id():
    password = token_urlsafe(24)
    stored = hash_password(password)
    assert stored.startswith("$argon2id$")
    assert stored != password
    assert verify_password(password, stored)
    assert not verify_password(token_urlsafe(24), stored)
    assert not verify_password(password, None)
    assert not verify_password(password, "invalid")


def test_session_digest_and_csrf_are_distinct_and_bind_to_the_session():
    token = token_urlsafe(32)
    proof = csrf_token(token)
    assert len(session_digest(token)) == 64
    assert proof != session_digest(token)
    assert verify_csrf(token, proof)
    assert not verify_csrf(token_urlsafe(32), proof)
    assert not verify_csrf(token, "非法")


def test_registration_normalizes_identifiers_and_rejects_blank_password():
    details = RegisterInput(username="Member-Name", email="MEMBER@Example.com", password=token_urlsafe(24))
    assert details.username == "member-name"
    assert details.email == "member@example.com"
    with pytest.raises(ValidationError):
        RegisterInput(username="member", email="member@example.com", password=" " * 12)
