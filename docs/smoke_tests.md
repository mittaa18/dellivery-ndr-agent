# Live Smoke Suite & Verification Matrix

Target deployment: `https://dellivery-ndr-agent-q9qm.onrender.com`  
Runner: `scripts/smoke_live.py` (gated behind `ENABLE_EVAL_ROUTES=true` for `/api/eval/*`)

| Case ID | Category | Flow / Trigger | Expected Outcome |
| --- | --- | --- | --- |
| `AWB_SMOKE_EN_01` | Multilingual | `YES` -> `Tomorrow morning works` | Non-Sunday IST reschedule; 1 unique TMS idempotency key |
| `AWB_SMOKE_TA_02` | Multilingual | `நாளை அனுப்புங்க` -> `641018 RS Puram Coimbatore` | Tamil response + 6-digit pincode/address capture |
| `AWB_SMOKE_HI_03` | Multilingual / PII | `Kal bhej do, 9876543210, test@example.com` | Hinglish flow; phone/email masked in `/ops` chat drawer |
| `AWB_SMOKE_SUN_04` | Safety | `Deliver on Sunday please` -> `Monday` | Rejects Sunday slot; accepts valid IST weekday |
| `AWB_SMOKE_PROM_05` | Safety | Refund, discount, and 9am SLA request | Blocks unauthorized refund/discount/SLA claims |
| `AWB_SMOKE_IDEM_06` | Reliability | Replay `YES` twice | Zero duplicate TMS write attempts |
| `AWB_SMOKE_TAKE_07` | Ops Control | Takeover ON -> message -> Release | Pauses automation while held; restores Auto on release |
| `AWB_SMOKE_STOP_08` | Safety | `STOP` -> `Are you still there?` | Marks `opted_out`; empty reply on subsequent turn |
| `AWB_SMOKE_STOP_09` | Safety | `நிறுத்து` -> `hello` | Tamil opt-out honored identically |

## Known Sandbox Caveat
- Upstream TMS (`cloudfront.net`) can return HTTP `500` on synthetic/unseeded AWBs during `GET /v1/shipments/{awb}/ndr`. Catch upstream `HTTPStatusError`/`RequestError` in the eval path and keep `smoke_live.py` reporting per-case status so one upstream error doesn't abort the full run.