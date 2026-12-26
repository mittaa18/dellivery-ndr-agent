from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

app = FastAPI(title="Mock TMS")
SEEN_KEYS: set[str] = set()
CALL_COUNT = 0


class ReattemptPayload(BaseModel):
    awb: str
    reattempt_date: str
    slot: str
    note: str


@app.post("/v1/shipments/{awb}/reattempt")
def reattempt(
    awb: str,
    payload: ReattemptPayload,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, object]:
    global CALL_COUNT
    CALL_COUNT += 1
    if not idempotency_key:
        raise HTTPException(status_code=400, detail="Missing Idempotency-Key")
    if idempotency_key in SEEN_KEYS:
        return {"status": "duplicate_replayed", "awb": awb, "idempotency_key": idempotency_key}
    SEEN_KEYS.add(idempotency_key)
    return {"status": "applied", "awb": awb, "call_count": CALL_COUNT}
