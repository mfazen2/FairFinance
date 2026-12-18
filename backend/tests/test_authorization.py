import uuid
from dataclasses import dataclass

import pytest
from app.core.authorization import ensure_owned
from fastapi import HTTPException


@dataclass
class Resource:
    user_id: uuid.UUID


def test_ensure_owned_returns_resource_for_owner() -> None:
    user_id = uuid.uuid4()
    resource = Resource(user_id=user_id)

    assert ensure_owned(resource, user_id) is resource


def test_ensure_owned_returns_404_for_another_user() -> None:
    resource = Resource(user_id=uuid.uuid4())

    with pytest.raises(HTTPException) as exc_info:
        ensure_owned(resource, uuid.uuid4())

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "Not found."


def test_ensure_owned_returns_404_for_missing_resource() -> None:
    with pytest.raises(HTTPException) as exc_info:
        ensure_owned(None, uuid.uuid4())

    assert exc_info.value.status_code == 404
