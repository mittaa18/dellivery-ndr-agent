import asyncio
import httpx
from app.db import get_connection, init_db
from app.tms_client import make_idempotency_key
from scripts.mock_tms import app as mock_tms_app


def test_mock_tms_idempotency_replay() -> None:
    init_db()
    payload = {
        "awb": "AWB_LIVE_1",
        "reattempt_date": "2026-12-28",
        "slot": "IST_WINDOW",
        "note": "customer confirmed [PHONE_REDACTED]",
    }
    key = make_idempotency_key("AWB_LIVE_1", "/v1/shipments/AWB_LIVE_1/reattempt", payload)

    async def _run():
        transport = httpx.ASGITransport(app=mock_tms_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://mock-tms") as client:
            r1 = await client.post(
                "/v1/shipments/AWB_LIVE_1/reattempt",
                json=payload,
                headers={"Idempotency-Key": key},
            )
            r2 = await client.post(
                "/v1/shipments/AWB_LIVE_1/reattempt",
                json=payload,
                headers={"Idempotency-Key": key},
            )
            return r1, r2

    r1, r2 = asyncio.run(_run())
    assert r1.status_code == 200
    assert r1.json()["status"] == "applied"
    assert r2.status_code == 200
    assert r2.json()["status"] == "duplicate_replayed"
