# Discovery Note — Dellivery NDR Rescue Pilot

## 1. Users & Today's Workflow
- **Stakeholders:** 40-agent Gurugram NDR desk (Fatima), Ops Head (Ritu), TMS engineering (Karan), and ~2,000 D2C brands.
- **Current Baseline:** ~18% of COD shipments hit NDR on attempt 1; manual outbound calling reaches ~35% of cases, often after RTO is already marked. Each RTO costs brands **₹150–₹200**.
- **Goal:** Automate multilingual customer outreach (English, Hinglish, Hindi script, Tamil script), capture a verified resolution, and write idempotently back to TMS while keeping humans in control via `/ops`.

## 2. Success Metrics & Guardrails
- **4-Week Pilot Targets:**
  - RTO rate: `31% -> <24%`
  - Re-attempt success rate: `>70%`
  - Median resolution time: `<2 hours`
  - Unit cost guardrail: `<= ₹10` per rescued shipment (vs. ₹150–₹200 RTO)
- **Week-1 Live Rollout Metrics (What We Measure First):**
  - `rescued_pct` vs. baseline RTO by reason code (`ADDR_ERR`, `UNREACHABLE`, `NOT_ORDERED`, `REFUSED`)
  - **Duplicate TMS write rate = `0`** (verified via unique `idempotency_key` in `tms_write_attempts`)
  - **Opt-out compliance = `100%`** (`STOP` / Hindi / Tamil stop cues halt outreach & rescue writes immediately)
  - `median_time_to_resolve_sec` and human takeover rate

## 3. Scope & Trade-Offs (3-Day Build)
- **In Scope:** NDR polling/ingest, reason-aware multilingual agent, 6-digit pincode serviceability check, non-Sunday IST reattempt dates (`+0` to `+3` days), idempotent TMS write-backs, per-shipment timeline, `/ops` console + takeover/release, PII redaction, no-refund/discount guard, env-gated eval hooks (`/api/eval/*`).
- **Out of Scope (Deferred):** Live PSTN voice calling/billing (deferred to avoid telecom/compliance risk; simulated fallback hook only), full multi-brand invoicing UI, durable external Postgres/Redis migration (SQLite WAL on Render for pilot speed; document ephemeral-disk caveat).

## 4. Top Risks & Mitigations
- **Dropped write ACK / `409 Conflict` causing duplicate courier runs:** Deterministic SHA-256 `idempotency_key` stored in SQLite (`tms_write_attempts`), DB-first replay check, and `GET /v1/shipments/{awb}` reconciliation before marking `failed_queued`.
- **TMS 30 RPM cap & intermittent 500s:** Async token-bucket rate limiter, exponential backoff, cursor-safe pagination.
- **PII leakage, false refund/discount promises, or `STOP` violations:** Inbound/outbound `redact_pii`, `sanitize_outbound_promise`, and short-circuit `opted_out` handling.
- **Invalid rescheduling dates:** Server-side IST validator blocking Sundays and out-of-window dates.
## Showcase, Telemetry & Smoke Alignment
- **Executive & QA Showcase (`/overview` -> `static/overview.html`):** Pulls live status and KPIs from `/health` and `/api/ops/metrics`, filters the 9-case smoke matrix, and provides a live eval probe + `cmd.exe` runner helper.
- **Ops Console (`/ops`):** Displays redacted customer chats, delivery timelines, TMS idempotency keys, and human takeover/release controls.
- **Local Verification:** `7/7` unit/integration tests passing via `python -m pytest -q`.