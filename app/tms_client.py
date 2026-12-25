import asyncio
import hashlib
import json
import random
import time
from typing import Any, Callable
import httpx

from app.db import get_connection, log_timeline_event, _now_iso


class RateLimiter:
    def __init__(self, calls_per_minute: int = 28):
        self.interval = 60.0 / calls_per_minute
        self._lock = asyncio.Lock()
        self._next_allowed = 0.0

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            if now < self._next_allowed:
                await asyncio.sleep(self._next_allowed - now)
                now = time.monotonic()
            self._next_allowed = now + self.interval


def make_idempotency_key(awb: str, endpoint: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps({"awb": awb, "endpoint": endpoint, "payload": payload}, sort_keys=True)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
    return f"idem-{awb}-{digest}"


class TMSClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout: float = 15.0,
        calls_per_minute: int = 28,
        db_path: str | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.limiter = RateLimiter(calls_per_minute=calls_per_minute)
        self.db_path = db_path

    def _headers(self, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        max_retries: int = 4,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            for attempt in range(max_retries + 1):
                await self.limiter.acquire()
                try:
                    resp = await client.request(
                        method,
                        url,
                        params=params,
                        json=json_body,
                        headers=self._headers(idempotency_key),
                    )
                    if resp.status_code == 429:
                        retry_after = float(resp.headers.get("Retry-After", "2"))
                        await asyncio.sleep(retry_after + random.uniform(0.1, 0.5))
                        continue
                    if resp.status_code >= 500:
                        raise httpx.HTTPStatusError("5xx", request=resp.request, response=resp)
                    resp.raise_for_status()
                    return resp.json() if resp.content else {}
                except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError):
                    if attempt == max_retries:
                        raise
                    sleep_s = (2 ** attempt) + random.uniform(0.1, 0.7)
                    await asyncio.sleep(sleep_s)
        return {}

    async def list_ndr_page(
        self, status: str = "open", page: int = 1, per_page: int = 50, awb: str | None = None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"status": status, "page": page, "per_page": per_page}
        if awb:
            params["awb"] = awb
        return await self._request("GET", "/v1/ndr", params=params)

    async def iter_ndr(self, status: str = "open", per_page: int = 50, max_pages: int | None = None):
        page = 1
        while True:
            data = await self.list_ndr_page(status=status, page=page, per_page=per_page)
            items = data.get("data") or data.get("items") or []
            for item in items:
                yield item
            next_page = data.get("next_page")
            if not next_page:
                break
            if max_pages is not None and page >= max_pages:
                break
            page = int(next_page)

    async def get_shipment(self, awb: str) -> dict[str, Any]:
        return await self._request("GET", f"/v1/shipments/{awb}")

    async def check_pincode(self, pincode: str) -> dict[str, Any]:
        return await self._request("GET", f"/v1/pincodes/{pincode}")

    def _record_attempt(
        self,
        awb: str,
        endpoint: str,
        idempotency_key: str,
        payload: dict[str, Any],
        status: str,
        response_data: dict[str, Any] | None = None,
    ) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO tms_write_attempts
                    (awb, endpoint, idempotency_key, payload_json, status, response_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(idempotency_key) DO UPDATE SET
                    status = excluded.status,
                    response_json = excluded.response_json
                """,
                (
                    awb,
                    endpoint,
                    idempotency_key,
                    json.dumps(payload, ensure_ascii=False),
                    status,
                    json.dumps(response_data, ensure_ascii=False) if response_data is not None else None,
                    _now_iso(),
                ),
            )

    async def write_idempotent(
        self,
        awb: str,
        endpoint: str,
        payload: dict[str, Any],
        conversation_id: str | None = None,
        already_applied_check: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        idem_key = make_idempotency_key(awb, endpoint, payload)
        self._record_attempt(awb, endpoint, idem_key, payload, status="pending")
        log_timeline_event(
            awb,
            "tms_write_started",
            {"endpoint": endpoint, "idempotency_key": idem_key},
            conversation_id=conversation_id,
            db_path=self.db_path,
        )

        try:
            res = await self._request("POST", endpoint, json_body=payload, idempotency_key=idem_key)
            self._record_attempt(awb, endpoint, idem_key, payload, status="applied", response_data=res)
            log_timeline_event(
                awb,
                "tms_write_applied",
                {"endpoint": endpoint, "idempotency_key": idem_key},
                conversation_id=conversation_id,
                db_path=self.db_path,
            )
            return {"status": "applied", "result": res}
        except Exception as exc:
            # Reconcile before assuming failure: TMS may have applied the write and dropped the response.
            try:
                shipment = await self.get_shipment(awb)
                if already_applied_check and already_applied_check(shipment):
                    self._record_attempt(
                        awb, endpoint, idem_key, payload, status="reconciled_applied", response_data=shipment
                    )
                    log_timeline_event(
                        awb,
                        "tms_write_reconciled",
                        {"endpoint": endpoint, "idempotency_key": idem_key},
                        conversation_id=conversation_id,
                        db_path=self.db_path,
                    )
                    return {"status": "reconciled_applied", "shipment": shipment}
            except Exception:
                pass

            self._record_attempt(
                awb, endpoint, idem_key, payload, status="failed", response_data={"error": str(exc)}
            )
            log_timeline_event(
                awb,
                "tms_write_failed",
                {"endpoint": endpoint, "idempotency_key": idem_key, "error": str(exc)},
                conversation_id=conversation_id,
                db_path=self.db_path,
            )
            raise

    async def schedule_reattempt(
        self, awb: str, date_str: str, slot: str, note: str, conversation_id: str | None = None
    ) -> dict[str, Any]:
        payload = {"date": date_str, "slot": slot, "note": note}
        return await self.write_idempotent(
            awb,
            f"/v1/shipments/{awb}/reattempt",
            payload,
            conversation_id=conversation_id,
            already_applied_check=lambda s: s.get("reattempt", {}).get("date") == date_str
            and s.get("reattempt", {}).get("slot") == slot,
        )

    async def update_address(
        self,
        awb: str,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        payload = {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}
        return await self.write_idempotent(
            awb,
            f"/v1/shipments/{awb}/address",
            payload,
            conversation_id=conversation_id,
            already_applied_check=lambda s: s.get("address", {}).get("pincode") == pincode
            and s.get("address", {}).get("line1") == line1,
        )

    async def switch_to_prepaid(self, awb: str, conversation_id: str | None = None) -> dict[str, Any]:
        payload = {"mode": "prepaid"}
        return await self.write_idempotent(
            awb,
            f"/v1/shipments/{awb}/payment-mode",
            payload,
            conversation_id=conversation_id,
            already_applied_check=lambda s: (s.get("payment_mode") or "").lower() == "prepaid",
        )

    async def confirm_rto(self, awb: str, reason: str, conversation_id: str | None = None) -> dict[str, Any]:
        payload = {"reason": reason}
        return await self.write_idempotent(
            awb,
            f"/v1/shipments/{awb}/rto",
            payload,
            conversation_id=conversation_id,
            already_applied_check=lambda s: (s.get("status") or "").lower() == "rto",
        )

    async def opt_out(self, awb: str, conversation_id: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        return await self.write_idempotent(
            awb,
            f"/v1/shipments/{awb}/opt-out",
            payload,
            conversation_id=conversation_id,
            already_applied_check=lambda s: bool(s.get("opted_out")),
        )