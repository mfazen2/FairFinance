from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_unhandled_error_is_generic_and_keeps_request_id(app: FastAPI) -> None:
    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail")

    with TestClient(app, raise_server_exceptions=False) as test_client:
        response = test_client.get("/boom", headers={"X-Request-ID": "error-request-1"})

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "internal_error",
            "message": "An unexpected error occurred.",
            "request_id": "error-request-1",
        }
    }
    assert response.headers["X-Request-ID"] == "error-request-1"
    assert "secret internal detail" not in response.text


def test_validation_error_does_not_echo_input(app: FastAPI) -> None:
    @app.get("/validate")
    async def validate(count: int) -> dict[str, int]:
        return {"count": count}

    with TestClient(app) as test_client:
        response = test_client.get("/validate", params={"count": "secret-value"})

    assert response.status_code == 422
    assert response.json()["error"]["fields"][0]["location"] == "query.count"
    assert "secret-value" not in response.text
