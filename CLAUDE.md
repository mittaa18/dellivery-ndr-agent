# Dellivery NDR Rescue Agent
- Runtime: Windows cmd.exe, Python venv, FastAPI, SQLite.
- Only `app/tms_client.py` calls the TMS API (Bearer auth, <= 30 req/min, retry 429/5xx, paginate via `next_page`).
- Every write-back (`reattempt`, `address`, `payment-mode`, `rto`, `opt-out`) sends `Idempotency-Key`. On timeout/dropped response, reconcile via `GET /v1/shipments/{awb}` before retrying.
- Re-attempt dates: today to +3 days IST, never Sunday, slots `morning|afternoon|evening`.
- Address updates: verify `GET /v1/pincodes/{pincode}` first.
- Safety: redact phone/address/UPI before LLM prompts and logs; never promise refunds/discounts/free delivery; on `STOP`, call `opt-out` and block further messages/writes.
- Eval hooks (only when `ENABLE_EVAL_HOOKS=true`):
  - `POST /api/eval/conversations` with `{"awb", "tms_api_key"}` -> `{"conversation_id", "messages": [{"text"}]}`
  - `POST /api/eval/conversations/{id}/messages` with `{"text"}` -> `{"messages": [{"text"}]}` (after write-back finishes).