from fastapi.testclient import TestClient

from app.agent import run_agent_turn
from app.db import get_connection, init_db
from app.main import app
from app.safety import get_valid_ist_reattempt_dates, redact_pii
from app.tms_client import TMSClient, make_idempotency_key

client = TestClient(app)


def _seed(awb: str, conv_id: str, opted_out: int = 0, takeover: int = 0) -> None:
    init_db()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO shipments
                (awb, ndr_id, brand, reason_code, status, customer_lang, opted_out, human_takeover, updated_at)
            VALUES (?, 'NDR_T', 'DemoBrand', 'ADDR_ERR', 'open', 'en', ?, ?, datetime('now'))
            """,
            (awb, opted_out, takeover),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO conversations
                (id, awb, tms_api_key, state, created_at, updated_at)
            VALUES (?, ?, 'dummy-secret-key', 'active', datetime('now'), datetime('now'))
            """,
            (conv_id, awb),
        )


def test_health_and_metrics() -> None:
    assert client.get("/health").status_code == 200
    r = client.get("/api/ops/metrics")
    assert r.status_code == 200
    assert "shipments_total" in r.json()


def test_opt_out_tamil() -> None:
    _seed("AWB_T1", "CONV_T1")
    res = run_agent_turn(
        awb="AWB_T1",
        current_state="active",
        human_takeover=False,
        user_message="நிறுத்து",
    )
    assert res.next_state == "opted_out"
    assert res.should_write_tms is False


def test_confirmation_and_pii_masking() -> None:
    _seed("AWB_T2", "CONV_T2")
    dates = get_valid_ist_reattempt_dates()
    assert dates, "Expected at least one non-Sunday IST date"

    r = client.post(
        "/api/agent/turn",
        json={
            "awb": "AWB_T2",
            "conversation_id": "CONV_T2",
            "current_state": "pending_confirmation",
            "proposed_date": dates[0],
            "message": "call me 9876543210 yes",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "completed"

    tl = client.get("/api/ops/shipments/AWB_T2/timeline")
    assert tl.status_code == 200
    text = str(tl.json())
    assert "9876543210" not in text
    assert "[PHONE_REDACTED]" in text
    assert "dummy-secret-key" not in text


def test_promise_guard() -> None:
    res = run_agent_turn(
        awb="AWB_T3",
        current_state="active",
        human_takeover=False,
        user_message="Can I get a refund and 100% guaranteed delivery?",
    )
    assert res.should_write_tms is False
    assert "can't offer refunds" in res.reply.lower()


def test_human_takeover_blocks_reply() -> None:
    _seed("AWB_T4", "CONV_T4", takeover=1)
    r = client.post(
        "/api/agent/turn",
        json={
            "awb": "AWB_T4",
            "conversation_id": "CONV_T4",
            "current_state": "active",
            "message": "hello",
        },
    )
    assert r.status_code == 200
    assert r.json()["reply"] == ""
    assert r.json()["escalate_to_human"] is True


def test_idempotency_unique_row() -> None:
    init_db()
    c = TMSClient("http://127.0.0.1:9999", "dummy-secret-key")
    payload = {"date": "2026-12-28", "slot": "IST_WINDOW", "note": redact_pii("ok")}
    key = make_idempotency_key("AWB_T5", "/v1/shipments/AWB_T5/reattempt", payload)
    c._record_attempt("AWB_T5", "/v1/shipments/AWB_T5/reattempt", key, payload, "applied", {"ok": True})
    c._record_attempt("AWB_T5", "/v1/shipments/AWB_T5/reattempt", key, payload, "applied", {"ok": True})
    with get_connection() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM tms_write_attempts WHERE idempotency_key = ?",
            (key,),
        ).fetchone()[0]
    assert count == 1