import json
import uuid
from datetime import date

from app.services.advice_validator import FALLBACK_ENCOURAGEMENT
from fastapi.testclient import TestClient

from tests.advice_helpers import (
    FakeAdviceModel,
    InMemoryAdviceStore,
    make_snapshot,
    seed_advice_fixtures,
    valid_draft_json,
)
from tests.auth_helpers import InMemoryUserStore, auth_header
from tests.spending_helpers import InMemorySpendingStore

READ_ADVICE = ("read:advice",)
WRITE_ADVICE = ("write:advice",)
READ_SPENDING = ("read:spending",)


def _headers(
    sub: str = "auth0|alice",
    scopes: tuple[str, ...] = ("read:advice", "write:advice"),
) -> dict[str, str]:
    return auth_header(sub=sub, scopes=scopes)


def _provision(client: TestClient, sub: str = "auth0|alice") -> None:
    response = client.get("/v1/me", headers=_headers(sub, READ_SPENDING))
    assert response.status_code == 200, response.text


def test_advice_and_settings_routes_require_auth_and_scopes(
    advice_client: TestClient,
    user_store: InMemoryUserStore,
) -> None:
    run_id = uuid.uuid4()
    assert advice_client.post("/v1/advice").status_code == 401
    assert advice_client.get("/v1/advice/latest").status_code == 401
    assert advice_client.get(f"/v1/advice/{run_id}").status_code == 401
    assert (
        advice_client.post(
            f"/v1/advice/{run_id}/feedback",
            json={"suggestion_id": "s1", "action": "helpful"},
        ).status_code
        == 401
    )
    assert advice_client.patch("/v1/settings", json={"advice_enabled": False}).status_code == 401
    assert advice_client.get("/v1/settings").status_code == 401

    forbidden = [
        advice_client.post("/v1/advice", headers=_headers(scopes=READ_ADVICE)),
        advice_client.get("/v1/advice/latest", headers=_headers(scopes=WRITE_ADVICE)),
        advice_client.get(f"/v1/advice/{run_id}", headers=_headers(scopes=WRITE_ADVICE)),
        advice_client.post(
            f"/v1/advice/{run_id}/feedback",
            json={"suggestion_id": "s1", "action": "helpful"},
            headers=_headers(scopes=READ_ADVICE),
        ),
        advice_client.patch(
            "/v1/settings",
            json={"advice_enabled": False},
            headers=_headers(scopes=READ_ADVICE),
        ),
        advice_client.get("/v1/settings", headers=_headers(scopes=WRITE_ADVICE)),
    ]
    for response in forbidden:
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["Pragma"] == "no-cache"
    assert user_store.create_count == 0


def test_advice_end_to_end_flow_and_response_shape(
    advice_client: TestClient,
    user_store: InMemoryUserStore,
    spending_store: InMemorySpendingStore,
    advice_store: InMemoryAdviceStore,
    advice_model: FakeAdviceModel,
) -> None:
    _provision(advice_client)
    alice = user_store.users["auth0|alice"]
    seed_advice_fixtures(spending_store, alice.id)
    advice_model.queue(valid_draft_json())

    response = advice_client.post("/v1/advice", headers=_headers(scopes=WRITE_ADVICE))
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Pragma"] == "no-cache"
    body = response.json()
    assert set(body) == {
        "advice_id",
        "created_at",
        "period",
        "encouragement",
        "suggestions",
        "disclaimer",
        "stale",
    }
    assert body["period"] == {"start": "2026-09-01", "end": "2026-11-30"}
    assert body["disclaimer"] == "General information only, not financial advice."
    assert body["stale"] is False
    assert body["encouragement"]
    assert len(body["suggestions"]) == 1
    suggestion = body["suggestions"][0]
    assert set(suggestion) == {
        "id",
        "category_key",
        "title",
        "message",
        "first_step",
        "estimated_monthly_savings",
        "effort",
        "deals",
    }
    assert suggestion["id"] == "s1"
    assert suggestion["category_key"] == "dining"
    assert suggestion["estimated_monthly_savings"] == {
        "low": 20,
        "high": 40,
        "currency": "USD",
    }
    assert suggestion["deals"] == []
    assert advice_model.calls

    advice_id = body["advice_id"]
    latest = advice_client.get("/v1/advice/latest", headers=_headers(scopes=READ_ADVICE))
    assert latest.status_code == 200
    assert latest.headers["Cache-Control"] == "no-store"
    assert latest.json()["advice_id"] == advice_id

    by_id = advice_client.get(
        f"/v1/advice/{advice_id}",
        headers=_headers(scopes=READ_ADVICE),
    )
    assert by_id.status_code == 200
    assert by_id.json() == body

    # Stored output is validated advice only; never the model payload.
    stored_json = str(advice_store.runs[0].output_json)
    assert "full_months" not in stored_json
    assert "eligible_flexible_monthly_average" not in stored_json
    assert "recurring_buckets" not in stored_json
    assert "rent" not in stored_json.lower()

    # The model payload contains no protected categories or raw data.
    user_prompt = advice_model.calls[0][1]
    assert "rent" not in json.loads(user_prompt.splitlines()[0])["categories"][0]["key"]
    assert "groceries" not in user_prompt.splitlines()[0].lower()
    assert str(alice.id) not in user_prompt

    feedback = advice_client.post(
        f"/v1/advice/{advice_id}/feedback",
        json={"suggestion_id": "s1", "action": "helpful"},
        headers=_headers(scopes=WRITE_ADVICE),
    )
    assert feedback.status_code == 200, feedback.text
    assert feedback.json() == {"status": "recorded"}
    assert feedback.headers["Cache-Control"] == "no-store"
    assert len(advice_store.feedback) == 1
    assert advice_store.feedback[0].category_key == "dining"

    # Another user cannot read or leave feedback on Alice's advice run.
    bob_headers = _headers("auth0|bob", ("read:advice", "write:advice"))
    cross_read = advice_client.get(f"/v1/advice/{advice_id}", headers=bob_headers)
    assert cross_read.status_code == 404
    assert cross_read.json()["error"]["code"] == "not_found"
    cross_feedback = advice_client.post(
        f"/v1/advice/{advice_id}/feedback",
        json={"suggestion_id": "s1", "action": "helpful"},
        headers=bob_headers,
    )
    assert cross_feedback.status_code == 404
    assert len(advice_store.feedback) == 1


def test_settings_pause_and_resume_blocks_generation(
    advice_client: TestClient,
    user_store: InMemoryUserStore,
    spending_store: InMemorySpendingStore,
    advice_model: FakeAdviceModel,
) -> None:
    _provision(advice_client)
    alice = user_store.users["auth0|alice"]
    seed_advice_fixtures(spending_store, alice.id)

    initial = advice_client.get("/v1/settings", headers=_headers(scopes=READ_ADVICE))
    assert initial.status_code == 200
    assert initial.json() == {"advice_enabled": True}

    paused = advice_client.patch(
        "/v1/settings",
        json={"advice_enabled": False},
        headers=_headers(scopes=WRITE_ADVICE),
    )
    assert paused.status_code == 200, paused.text
    assert paused.json() == {"advice_enabled": False}
    assert paused.headers["Cache-Control"] == "no-store"

    blocked = advice_client.post("/v1/advice", headers=_headers(scopes=WRITE_ADVICE))
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "advice_disabled"
    assert advice_model.calls == []

    resumed = advice_client.patch(
        "/v1/settings",
        json={"advice_enabled": True},
        headers=_headers(scopes=WRITE_ADVICE),
    )
    assert resumed.status_code == 200
    assert resumed.json() == {"advice_enabled": True}


def test_insufficient_data_error_envelope_is_safe(
    advice_client: TestClient,
    advice_model: FakeAdviceModel,
) -> None:
    _provision(advice_client)
    response = advice_client.post("/v1/advice", headers=_headers(scopes=WRITE_ADVICE))
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "insufficient_data"
    assert body["error"]["request_id"]
    assert response.headers["Cache-Control"] == "no-store"
    assert advice_model.calls == []


def test_fallback_response_when_model_fails(
    advice_client: TestClient,
    user_store: InMemoryUserStore,
    spending_store: InMemorySpendingStore,
    advice_model: FakeAdviceModel,
) -> None:
    _provision(advice_client)
    alice = user_store.users["auth0|alice"]
    seed_advice_fixtures(spending_store, alice.id)
    advice_model.queue("not json", "still not json")

    response = advice_client.post("/v1/advice", headers=_headers(scopes=WRITE_ADVICE))
    assert response.status_code == 200
    body = response.json()
    assert body["suggestions"] == []
    assert body["encouragement"] == FALLBACK_ENCOURAGEMENT
    assert body["stale"] is False
    assert len(advice_model.calls) == 2


def test_validation_errors_do_not_echo_input(
    advice_client: TestClient,
    user_store: InMemoryUserStore,
) -> None:
    _provision(advice_client)
    run_id = uuid.uuid4()
    bad_feedback = advice_client.post(
        f"/v1/advice/{run_id}/feedback",
        json={"suggestion_id": "secret-suggestion", "action": "make_me_rich"},
        headers=_headers(scopes=WRITE_ADVICE),
    )
    assert bad_feedback.status_code == 422
    assert bad_feedback.json()["error"]["code"] == "validation_error"
    assert "secret-suggestion" not in bad_feedback.text
    assert "make_me_rich" not in bad_feedback.text
    assert bad_feedback.headers["Cache-Control"] == "no-store"

    bad_settings = advice_client.patch(
        "/v1/settings",
        json={"advice_enabled": False, "email": "person@example.com"},
        headers=_headers(scopes=WRITE_ADVICE),
    )
    assert bad_settings.status_code == 422
    assert "person@example.com" not in bad_settings.text


def test_daily_generation_rate_limit_returns_429_with_retry_after(
    advice_client: TestClient,
    user_store: InMemoryUserStore,
    spending_store: InMemorySpendingStore,
    advice_model: FakeAdviceModel,
) -> None:
    _provision(advice_client)
    alice = user_store.users["auth0|alice"]
    seed_advice_fixtures(spending_store, alice.id)
    advice_model.queue(*[valid_draft_json() for _ in range(6)])

    for attempt in range(5):
        current = [
            row
            for row in spending_store.rows
            if row.user_id == alice.id
            and row.period_start == date(2026, 12, 1)
            and row.category_key == "dining"
        ]
        spending_store.rows = [row for row in spending_store.rows if row not in current]
        spending_store.rows.append(
            make_snapshot(alice.id, date(2026, 12, 1), "dining", str(35 + attempt))
        )
        response = advice_client.post("/v1/advice", headers=_headers(scopes=WRITE_ADVICE))
        assert response.status_code == 200, response.text

    spending_store.rows = [
        row
        for row in spending_store.rows
        if not (
            row.user_id == alice.id
            and row.period_start == date(2026, 12, 1)
            and row.category_key == "dining"
        )
    ]
    spending_store.rows.append(make_snapshot(alice.id, date(2026, 12, 1), "dining", "99"))
    limited = advice_client.post("/v1/advice", headers=_headers(scopes=WRITE_ADVICE))
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) >= 1
    assert limited.headers["Cache-Control"] == "no-store"
    assert len(advice_model.calls) == 5

    latest = advice_client.get("/v1/advice/latest", headers=_headers(scopes=READ_ADVICE))
    assert latest.status_code == 200
