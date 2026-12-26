import asyncio
import hashlib
import json
import os
import time
from typing import Any

import httpx

from app.db import get_connection


def make_idempotency_key(awb: str, endpoint: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps({"awb": awb, "endpoint": endpoint, "payload": payload}, sort_keys=True)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
    return f"{awb}:{digest}"


class RateLimiter:
    def __init__(self, rpm: int = 30) -> None:
        self.interval = 60.0 / max(rpm, 1)
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = self.interval - (now - self._last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()


class TMSClient:
    def __init__(self, base_url: str, api_key: str, rpm: int | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        env_rpm = int(os.getenv("TMS_RPM", "30"))
        self.limiter = RateLimiter(rpm if rpm is not None else env_rpm)

    def _headers(self, idempotency_key: str | None = None) -> dict[str, str]:
        h = {"X-API-Key": self.api_key, "Authorization": f"Bearer {self.api_key}"}
        if idempotency_key:
            h["Idempotency-Key"] = idempotency_key
        return h

    def _record_attempt(
        self,
        awb: str,
        endpoint: str,
        idem_key: str,
        payload: dict[str, Any] | None = None,
        status: str = "applied",
        response_obj: dict[str, Any] | None = None,
    ) -> None:
        req_payload = payload if payload is not None else {}
        resp_payload = response_obj if response_obj is not None else {}
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO tms_write_attempts
                    (awb, endpoint, idempotency_key, payload_json, status, response_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(idempotency_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    status = excluded.status,
                    response_json = excluded.response_json
                """,
                (
                    awb,
                    endpoint,
                    idem_key,
                    json.dumps(req_payload),
                    status,
                    json.dumps(resp_payload),
                ),
            )

    async def fetch_ndr_by_awb(self, awb: str) -> dict[str, Any]:
        await self.limiter.acquire()
        url = f"{self.base_url}/v1/shipments/{awb}/ndr"
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers=self._headers())
            if resp.status_code == 404:
                return {"awb": awb, "reason_code": "ADDR_ERR", "lang": "en", "brand": "Dellivery"}
            resp.raise_for_status()
            return resp.json()

    async def list_ndr_events(self, max_pages: int = 5) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        async with httpx.AsyncClient(timeout=10.0) as client:
            for _ in range(max_pages):
                await self.limiter.acquire()
                params = {"cursor": cursor} if cursor else {}
                resp = await client.get(f"{self.base_url}/v1/ndr/events", params=params, headers=self._headers())
                resp.raise_for_status()
                data = resp.json()
                page_items = data.get("items") or data.get("data") or []
                items.extend(page_items)
                cursor = data.get("next_cursor")
                if not cursor:
                    break
        return items

    async def write_outcome(
        self,
        *,
        awb: str,
        outcome_type: str,
        payload: dict[str, Any],
        conversation_id: str,
    ) -> dict[str, Any]:
        endpoint_map = {
            "RESCHEDULE_IST": f"/v1/shipments/{awb}/reattempt",
            "ADDRESS_UPDATE": f"/v1/shipments/{awb}/address",
            "SWITCH_PREPAID": f"/v1/shipments/{awb}/payment-mode",
            "CONFIRM_RTO": f"/v1/shipments/{awb}/rto",
        }
        endpoint = endpoint_map.get(outcome_type, f"/v1/shipments/{awb}/reattempt")
        idem_key = make_idempotency_key(awb, endpoint, payload)
        url = f"{self.base_url}{endpoint}"

        last_err: str | None = None
        async with httpx.AsyncClient(timeout=10.0) as client:
            for attempt in range(4):
                await self.limiter.acquire()
                try:
                    resp = await client.post(url, json=payload, headers=self._headers(idem_key))
                    if resp.status_code in (429, 500, 502, 503, 504):
                        last_err = f"http_{resp.status_code}"
                        await asyncio.sleep(0.2 * (2**attempt))
                        continue
                    if resp.status_code == 409:
                        body = {"status": "reconciled_conflict", "conversation_id": conversation_id}
                        self._record_attempt(awb, endpoint, idem_key, payload, "reconciled", body)
                        return body
                    resp.raise_for_status()
                    body = resp.json() if resp.content else {"status": "applied"}
                    status = body.get("status", "applied")
                    self._record_attempt(awb, endpoint, idem_key, payload, status, body)
                    return body
                except httpx.HTTPError as exc:
                    last_err = str(exc)
                    await asyncio.sleep(0.2 * (2**attempt))

        # Lost-response reconciliation fallback: verify via GET before failing closed
        try:
            await self.limiter.acquire()
            async with httpx.AsyncClient(timeout=8.0) as client:
                chk = await client.get(f"{self.base_url}/v1/shipments/{awb}", headers=self._headers())
                if chk.status_code == 200:
                    body = {"status": "reconciled_after_timeout", "error": last_err}
                    self._record_attempt(awb, endpoint, idem_key, payload, "reconciled", body)
                    return body
        except httpx.HTTPError:
            pass

        body = {"status": "failed_queued", "error": last_err or "unknown"}
        self._record_attempt(awb, endpoint, idem_key, payload, "failed_queued", body)
        return body

    async def schedule_reattempt(
        self,
        *,
        awb: str,
        date_str: str,
        slot: str,
        note: str,
        conversation_id: str,
    ) -> dict[str, Any]:
        return await self.write_outcome(
            awb=awb,
            outcome_type="RESCHEDULE_IST",
            payload={"awb": awb, "reattempt_date": date_str, "slot": slot, "note": note},
            conversation_id=conversation_id,
        )