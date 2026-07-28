"""QB Time API client — verification, discovery, and the batched write.

All HTTP is faked with httpx.MockTransport injected through the same
`connection_pool(client=...)` seam the sync worker will use, so the real
request path (URL building, bearer header, error mapping, pagination,
per-item result parsing) runs unmodified — only the wire is fake.
"""

from datetime import date

import httpx
import pytest

from services.workforce_qbtime_client import (
    ManualTimesheet,
    QBTimeApiError,
    QBTimeAuthError,
    QBTimeRateLimitError,
    connection_pool,
    create_timesheets,
    fetch_qbtime_jobcodes,
    fetch_qbtime_users,
    verify_token,
)

TOKEN = "S.test-token"


def pooled_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_verify_token_returns_identity_label():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("Authorization")
        seen["path"] = request.url.path
        return httpx.Response(
            200,
            json={
                "results": {
                    "users": {
                        "42": {
                            "id": 42,
                            "first_name": "Sahil",
                            "last_name": "Fayaz",
                            "email": "sahil.fayaz@arsenalai.com",
                        }
                    }
                }
            },
        )

    with connection_pool(pooled_client(handler)):
        label = verify_token(TOKEN)

    assert label == "Sahil Fayaz (sahil.fayaz@arsenalai.com)"
    assert seen["auth"] == f"Bearer {TOKEN}"
    assert seen["path"].endswith("/current_user")


def test_bad_token_maps_to_auth_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid token"})

    with connection_pool(pooled_client(handler)), pytest.raises(QBTimeAuthError):
        verify_token(TOKEN)


def test_rate_limit_maps_to_typed_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="Too many requests")

    with connection_pool(pooled_client(handler)), pytest.raises(QBTimeRateLimitError):
        fetch_qbtime_users(TOKEN)


def test_fetch_users_paginates_and_maps_lowercased_emails():
    pages = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        pages.append(page)
        assert request.url.params["active"] == "yes"
        if page == 1:
            return httpx.Response(
                200,
                json={
                    "results": {
                        "users": {
                            "1": {"id": 1, "email": "Alice@Arsenalai.com"},
                            "2": {"id": 2, "email": ""},  # no email → skipped
                        }
                    },
                    "more": True,
                },
            )
        return httpx.Response(
            200,
            json={
                "results": {"users": {"3": {"id": 3, "email": "bob@arsenalai.com"}}},
                "more": False,
            },
        )

    with connection_pool(pooled_client(handler)):
        mapping = fetch_qbtime_users(TOKEN)

    assert pages == [1, 2]
    assert mapping == {"alice@arsenalai.com": 1, "bob@arsenalai.com": 3}


def test_fetch_jobcodes_requests_active_regular_and_maps_names():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/jobcodes")
        assert request.url.params["type"] == "regular"
        assert request.url.params["active"] == "yes"
        return httpx.Response(
            200,
            json={
                "results": {
                    "jobcodes": {
                        "10": {"id": 10, "name": "Acme Corp"},
                        "11": {"id": 11, "name": "  "},  # unusable → skipped
                    }
                },
                "more": False,
            },
        )

    with connection_pool(pooled_client(handler)):
        mapping = fetch_qbtime_jobcodes(TOKEN)

    assert mapping == {"acme corp": 10}


def test_create_timesheets_parses_per_item_results_in_input_order():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "results": {
                    "timesheets": {
                        "1": {"_status_code": 200, "_status_message": "Created", "id": 555},
                        "2": {
                            "_status_code": 417,
                            "_status_message": "Expectation Failed",
                            "_status_extra": "user_id is not allowed to track time",
                        },
                    }
                }
            },
        )

    sheets = [
        ManualTimesheet(
            user_id=1, jobcode_id=10, txn_date=date(2026, 7, 27), duration_seconds=7200
        ),
        ManualTimesheet(
            user_id=2,
            jobcode_id=10,
            txn_date=date(2026, 7, 27),
            duration_seconds=3600,
            notes="PROJ-1",
        ),
    ]
    with connection_pool(pooled_client(handler)):
        results = create_timesheets(TOKEN, sheets)

    # Request body: {"data": [...]} with type=manual, ISO date, int seconds.
    body = captured["body"]
    assert list(body.keys()) == ["data"]
    assert body["data"][0] == {
        "user_id": 1,
        "jobcode_id": 10,
        "type": "manual",
        "date": "2026-07-27",
        "duration": 7200,
        "notes": "",
    }
    assert body["data"][1]["notes"] == "PROJ-1"

    first, second = results
    assert first.ok
    assert first.timesheet_id == 555
    assert first.status_code == 200
    assert not second.ok
    assert second.timesheet_id is None
    assert second.status_code == 417
    assert "user_id is not allowed to track time" in second.message


def test_create_timesheets_missing_result_slot_is_a_failure():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": {
                    "timesheets": {
                        "1": {"_status_code": 201, "_status_message": "Fulfilled", "id": 7}
                    }
                }
            },
        )

    sheets = [
        ManualTimesheet(user_id=1, jobcode_id=2, txn_date=date(2026, 7, 27), duration_seconds=60),
        ManualTimesheet(user_id=3, jobcode_id=2, txn_date=date(2026, 7, 27), duration_seconds=60),
    ]
    with connection_pool(pooled_client(handler)):
        results = create_timesheets(TOKEN, sheets)

    assert results[0].ok
    assert results[0].timesheet_id == 7
    assert not results[1].ok
    assert "#2" in results[1].message


def test_create_timesheets_enforces_batch_cap():
    sheets = [
        ManualTimesheet(user_id=1, jobcode_id=2, txn_date=date(2026, 7, 27), duration_seconds=60)
    ] * 51
    with pytest.raises(ValueError, match="at most 50"):
        create_timesheets(TOKEN, sheets)


def test_create_timesheets_empty_input_makes_no_request():
    def handler(_request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("no HTTP call expected for an empty batch")

    with connection_pool(pooled_client(handler)):
        assert create_timesheets(TOKEN, []) == []


def test_batch_level_http_error_raises_instead_of_returning_results():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(413, text="Request entity too large")

    sheets = [
        ManualTimesheet(user_id=1, jobcode_id=2, txn_date=date(2026, 7, 27), duration_seconds=60)
    ]
    with connection_pool(pooled_client(handler)), pytest.raises(QBTimeApiError) as exc:
        create_timesheets(TOKEN, sheets)
    assert exc.value.status_code == 413
