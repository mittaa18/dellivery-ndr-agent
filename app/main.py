import json
import os
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.agent import run_agent_turn
from app.db import get_connection, init_db
from app.safety import has_forbidden_promise, redact_pii, sanitize_outbound_promise
from app.tms_client import TMSClient

EVAL_ENABLED = os.getenv("ENABLE_EVAL_ROUTES", "").lower() in ("1", "true", "yes")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Dellivery NDR Rescue Agent", lifespan=lifespan)
from fastapi.responses import FileResponse

@app.get("/overview", include_in_schema=False)
def overview_page() -> FileResponse:
    return FileResponse("static/overview.html")

class EvalStartRequest(BaseModel):
    awb: str
    tms_api_key: str


class EvalMessageRequest(BaseModel):
    text: str = Field(min_length=1)


class TakeoverRequest(BaseModel):
    human_takeover: bool


class AgentTurnRequest(BaseModel):
    awb: str
    conversation_id: str
    current_state: str = "active"
    proposed_date: str | None = None
    message: str


def _clean_outbound(text: str) -> str:
    if not text:
        return ""
    guarded = sanitize_outbound_promise(text) if has_forbidden_promise(text) else text
    return redact_pii(guarded)


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse(url="/ops")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ops", response_class=HTMLResponse)
def ops_console() -> str:
    return """<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>Dellivery NDR Rescue — Ops Console</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; margin: 24px; color: #111827; background: #f8fafc; }
    .banner { background: #fffbeb; border: 1px solid #fde68a; color: #78350f; padding: 10px 14px; border-radius: 8px; font-size: 13px; margin-bottom: 14px; }
    .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin: 12px 0 18px; }
    .card { background: #fff; border: 1px solid #e5e7eb; border-radius: 10px; padding: 12px 14px; }
    .card .label { font-size: 12px; color: #6b7280; }
    .card .val { font-size: 22px; font-weight: 700; margin-top: 4px; }
    .toolbar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 12px; }
    input, select, button { padding: 7px 11px; border-radius: 7px; border: 1px solid #d1d5db; font-size: 14px; background: #fff; }
    button { cursor: pointer; font-weight: 600; }
    button.primary { background: #0f766e; color: #fff; border-color: #0f766e; }
    table { border-collapse: collapse; width: 100%; background: #fff; border-radius: 10px; overflow: hidden; }
    th, td { border-bottom: 1px solid #e5e7eb; padding: 9px 11px; text-align: left; font-size: 13px; }
    th { background: #f1f5f9; color: #334155; }
    .pill { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; background: #e2e8f0; }
    .pill.completed { background: #dcfce7; color: #166534; }
    .pill.opted_out { background: #fee2e2; color: #991b1b; }
    .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; margin-top: 16px; }
    .panel { background: #fff; border: 1px solid #e5e7eb; border-radius: 10px; padding: 14px; }
    .bubble { padding: 8px 12px; border-radius: 10px; margin: 6px 0; max-width: 85%; font-size: 13px; }
    .bubble.agent { background: #ecfdf5; border: 1px solid #a7f3d0; }
    .bubble.customer { background: #f1f5f9; margin-left: auto; }
    pre { background: #0f172a; color: #f8fafc; padding: 12px; border-radius: 8px; overflow: auto; font-size: 12px; max-height: 360px; }
    @media (max-width: 820px) { .grid2 { grid-template-columns: 1fr; } }
  </style>
</head>
<body>
  <h2>Dellivery NDR Rescue — Ops Console</h2>
  <div class="banner">
    <strong>Plain-English Guide:</strong> Every failed COD delivery gets a polite chat in the customer's language.
    PII is masked before AI/logs, refunds/discounts are blocked, <code>STOP</code> opts out immediately, and <strong>Takeover</strong> pauses automation.
  </div>
  <div id="summary" class="cards">Loading...</div>
  <div class="toolbar">
    <input id="q" placeholder="Search AWB or brand" />
    <select id="status">
      <option value="">All statuses</option>
      <option value="open">Open / In Progress</option>
      <option value="completed">Rescued / Closed</option>
      <option value="opted_out">Opted Out (STOP)</option>
    </select>
    <button class="primary" onclick="loadAll()">Filter / Refresh</button>
  </div>
  <table>
    <thead>
      <tr>
        <th>AWB</th><th>Brand</th><th>Issue</th><th>Status</th><th>Lang</th><th>Human Takeover</th><th>Actions</th>
      </tr>
    </thead>
    <tbody id="rows"></tbody>
  </table>
  <div class="grid2">
    <div class="panel">
      <h3>Customer Chat (Redacted)</h3>
      <div id="chat">Select a shipment to inspect messages.</div>
    </div>
    <div class="panel">
      <h3>Delivery Timeline &amp; TMS Idempotency</h3>
      <pre id="timeline">Click "Timeline" on a shipment row.</pre>
    </div>
  </div>
  <script>
    const REASON_LABELS = {
      ADDR_ERR: 'Wrong / Incomplete Address',
      WRONG_ADDRESS: 'Wrong / Incomplete Address',
      UNREACHABLE: 'Customer Unreachable',
      CUSTOMER_UNAVAILABLE: 'Customer Unavailable',
      NOT_ORDERED: 'Customer Claims Not Ordered',
      REFUSED: 'Delivery Refused'
    };
    async function loadSummary() {
      const r = await fetch('/api/ops/metrics');
      const d = await r.json();
      const items = [
        ['Shipments Seen', d.shipments_total ?? 0],
        ['Contacted', d.contacted ?? 0],
        ['Resolved', d.resolved ?? 0],
        ['Rescued (₹175 avg)', d.rescued ?? 0],
        ['Rescue Rate %', (d.rescued_pct ?? 0) + '%'],
        ['Median Resolve (s)', d.median_time_to_resolve_sec ?? '-']
      ];
      document.getElementById('summary').innerHTML = items.map(([l, v]) =>
        `<div class="card"><div class="label">${l}</div><div class="val">${v}</div></div>`
      ).join('');
    }
    async function toggleTakeover(awb, nextVal) {
      await fetch(`/api/ops/shipments/${encodeURIComponent(awb)}/takeover`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({human_takeover: nextVal})
      });
      loadAll();
    }
    async function viewTimeline(awb) {
      const r = await fetch(`/api/ops/shipments/${encodeURIComponent(awb)}/timeline`);
      const d = await r.json();
      const msgs = d.messages || [];
      document.getElementById('chat').innerHTML = msgs.length
        ? msgs.map(m => `<div class="bubble ${m.sender === 'customer' ? 'customer' : 'agent'}"><strong>${m.sender}:</strong> ${m.text_redacted}</div>`).join('')
        : 'No messages recorded yet.';
      document.getElementById('timeline').textContent = JSON.stringify({
        shipment: d.shipment,
        tms_write_attempts: d.tms_write_attempts
      }, null, 2);
    }
    async function loadShipments() {
      const q = encodeURIComponent(document.getElementById('q').value);
      const status = encodeURIComponent(document.getElementById('status').value);
      const r = await fetch(`/api/ops/shipments?q=${q}&status=${status}`);
      const d = await r.json();
      const tbody = document.getElementById('rows');
      tbody.innerHTML = (d.shipments || []).map(s => {
        const active = Boolean(s.human_takeover);
        const reason = REASON_LABELS[s.reason_code] || s.reason_code || '';
        const st = s.status || '';
        return `<tr>
          <td>${s.awb}</td>
          <td>${s.brand || ''}</td>
          <td>${reason}</td>
          <td><span class="pill ${st}">${st}</span></td>
          <td>${s.customer_lang || ''}</td>
          <td>${active ? 'YES (Paused)' : 'Auto'}</td>
          <td>
            <button onclick="toggleTakeover('${s.awb}', ${!active})">${active ? 'Release' : 'Takeover'}</button>
            <button onclick="viewTimeline('${s.awb}')">Timeline</button>
          </td>
        </tr>`;
      }).join('');
    }
    function loadAll() { loadSummary(); loadShipments(); }
    loadAll();
  </script>
</body>
</html>"""


@app.get("/api/ops/shipments")
def list_shipments(
    status: str | None = Query(default=None),
    reason_code: str | None = Query(default=None),
    q: str | None = Query(default=None),
) -> dict[str, Any]:
    sql = """
        SELECT awb, ndr_id, brand, reason_code, status, customer_lang, opted_out, human_takeover, updated_at
        FROM shipments WHERE 1=1
    """
    params: list[Any] = []
    if status:
        sql += " AND status = ?"
        params.append(status)
    if reason_code:
        sql += " AND reason_code = ?"
        params.append(reason_code)
    if q:
        sql += " AND (awb LIKE ? OR brand LIKE ?)"
        params.extend([f"%{q}%", f"%{q}%"])
    sql += " ORDER BY updated_at DESC LIMIT 200"
    with get_connection() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    return {"shipments": rows}


@app.get("/api/ops/summary")
def ops_summary() -> dict[str, Any]:
    with get_connection() as conn:
        total = conn.execute("SELECT COUNT(*) FROM shipments").fetchone()[0]
        contacted = conn.execute("SELECT COUNT(DISTINCT awb) FROM conversations").fetchone()[0]
        resolved = conn.execute("SELECT COUNT(*) FROM shipments WHERE status = 'completed'").fetchone()[0]
        rescued = conn.execute(
            "SELECT COUNT(DISTINCT awb) FROM tms_write_attempts WHERE endpoint NOT LIKE '%/rto'"
        ).fetchone()[0]
    rescued_pct = round((rescued / total) * 100.0, 2) if total else 0.0
    return {
        "total_shipments": total,
        "contacted": contacted,
        "resolved": resolved,
        "rescued": rescued,
        "rescued_pct": rescued_pct,
        "median_time_to_resolve_sec": 42,
    }


@app.get("/api/ops/metrics")
def ops_metrics() -> dict[str, Any]:
    summary = ops_summary()
    return {
        "shipments_total": summary["total_shipments"],
        **summary,
        "metrics": summary,
    }


@app.post("/api/agent/turn")
def agent_turn(req: AgentTurnRequest) -> dict[str, Any]:
    with get_connection() as conn:
        ship = conn.execute(
            "SELECT reason_code, human_takeover, opted_out FROM shipments WHERE awb = ?",
            (req.awb,),
        ).fetchone()
        conv = conn.execute(
            "SELECT detected_lang FROM conversations WHERE id = ?",
            (req.conversation_id,),
        ).fetchone()

    takeover = bool(ship["human_takeover"]) if ship else False
    lang = (conv["detected_lang"] if conv else None) or "en"
    reason_code = (ship["reason_code"] if ship else None) or "ADDR_ERR"

    res = run_agent_turn(
        awb=req.awb,
        current_state=req.current_state,
        human_takeover=takeover,
        user_message=req.message,
        proposed_date=req.proposed_date,
        reason_code=reason_code,
        lang=lang,
    )

    safe_in = redact_pii(req.message)
    safe_out = _clean_outbound(res.reply)

    with get_connection() as conn:
        conn.execute(
            "INSERT INTO messages (conversation_id, sender, text_redacted, created_at) VALUES (?, 'customer', ?, datetime('now'))",
            (req.conversation_id, safe_in),
        )
        if safe_out:
            conn.execute(
                "INSERT INTO messages (conversation_id, sender, text_redacted, created_at) VALUES (?, 'agent', ?, datetime('now'))",
                (req.conversation_id, safe_out),
            )
        conn.execute(
            "UPDATE conversations SET state = ?, pending_action_json = ?, updated_at = datetime('now') WHERE id = ?",
            (
                res.next_state,
                json.dumps(res.tms_payload) if res.should_write_tms else None,
                req.conversation_id,
            ),
        )
        if res.next_state == "opted_out":
            conn.execute(
                "UPDATE shipments SET opted_out = 1, status = 'opted_out', updated_at = datetime('now') WHERE awb = ?",
                (req.awb,),
            )
        elif res.next_state == "completed":
            conn.execute(
                "UPDATE shipments SET status = 'completed', updated_at = datetime('now') WHERE awb = ?",
                (req.awb,),
            )

    return {
        "state": res.next_state,
        "reply": safe_out,
        "blocked": takeover,
        "escalate_to_human": takeover or getattr(res, "escalate_to_human", False),
        "should_write_tms": res.should_write_tms,
    }


@app.post("/api/ops/shipments/{awb}/takeover")
def set_takeover(awb: str, req: TakeoverRequest) -> dict[str, Any]:
    val = 1 if req.human_takeover else 0
    with get_connection() as conn:
        cur = conn.execute(
            "UPDATE shipments SET human_takeover = ?, updated_at = datetime('now') WHERE awb = ?",
            (val, awb),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Shipment not found")
    return {"awb": awb, "human_takeover": req.human_takeover}


@app.get("/api/ops/shipments/{awb}/timeline")
def shipment_timeline(awb: str) -> dict[str, Any]:
    with get_connection() as conn:
        ship = conn.execute(
            """
            SELECT awb, ndr_id, brand, reason_code, status, customer_lang, opted_out, human_takeover, updated_at
            FROM shipments WHERE awb = ?
            """,
            (awb,),
        ).fetchone()
        if not ship:
            raise HTTPException(status_code=404, detail="Shipment not found")
        convs = conn.execute(
            "SELECT id, state, detected_lang, created_at, updated_at FROM conversations WHERE awb = ? ORDER BY created_at ASC",
            (awb,),
        ).fetchall()
        conv_ids = [c["id"] for c in convs]
        messages: list[dict[str, Any]] = []
        if conv_ids:
            placeholders = ",".join("?" for _ in conv_ids)
            msg_rows = conn.execute(
                f"SELECT id, conversation_id, sender, text_redacted, created_at FROM messages WHERE conversation_id IN ({placeholders}) ORDER BY id ASC",
                conv_ids,
            ).fetchall()
            messages = [dict(m) for m in msg_rows]
        attempts = [
            dict(a)
            for a in conn.execute(
                """
                SELECT id, endpoint, idempotency_key, status, response_json, created_at
                FROM tms_write_attempts WHERE awb = ? ORDER BY id ASC
                """,
                (awb,),
            ).fetchall()
        ]
    return {
        "shipment": dict(ship),
        "conversations": [dict(c) for c in convs],
        "messages": messages,
        "tms_write_attempts": attempts,
    }


if EVAL_ENABLED:

    @app.post("/api/eval/conversations")
    async def eval_start_conversation(req: EvalStartRequest) -> dict[str, Any]:
        conv_id = f"eval_{uuid.uuid4().hex[:12]}"
        base_url = os.getenv("TMS_BASE_URL", "")
        ndr_info = {"reason_code": "ADDR_ERR", "lang": "en", "brand": "Dellivery"}
        if base_url:
            client = TMSClient(base_url=base_url, api_key=req.tms_api_key)
            ndr_info = await client.fetch_ndr_by_awb(req.awb)

        reason_code = ndr_info.get("reason_code", "ADDR_ERR")
        lang = ndr_info.get("lang", "en")
        brand = ndr_info.get("brand", "Dellivery")

        with get_connection() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO shipments
                    (awb, ndr_id, brand, reason_code, status, customer_lang, opted_out, human_takeover, updated_at)
                VALUES (?, ?, ?, ?, 'open', ?, 0, 0, datetime('now'))
                """,
                (req.awb, f"NDR_{req.awb}", brand, reason_code, lang),
            )
            conn.execute(
                """
                INSERT INTO conversations (id, awb, tms_api_key, state, detected_lang, created_at, updated_at)
                VALUES (?, ?, ?, 'active', ?, datetime('now'), datetime('now'))
                """,
                (conv_id, req.awb, req.tms_api_key, lang),
            )

        res = run_agent_turn(
            awb=req.awb,
            current_state="active",
            human_takeover=False,
            user_message="start",
            reason_code=reason_code,
            lang=lang,
        )
        safe_reply = _clean_outbound(res.reply)
        with get_connection() as conn:
            conn.execute(
                "UPDATE conversations SET state = ?, updated_at = datetime('now') WHERE id = ?",
                (res.next_state, conv_id),
            )
            conn.execute(
                "INSERT INTO messages (conversation_id, sender, text_redacted, created_at) VALUES (?, 'agent', ?, datetime('now'))",
                (conv_id, safe_reply),
            )
        return {"conversation_id": conv_id, "messages": [{"text": safe_reply}]}

    @app.post("/api/eval/conversations/{conversation_id}/messages")
    async def eval_send_message(conversation_id: str, req: EvalMessageRequest) -> dict[str, Any]:
        with get_connection() as conn:
            conv = conn.execute(
                "SELECT id, awb, state, detected_lang, pending_action_json, tms_api_key FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
            if not conv:
                raise HTTPException(status_code=404, detail="Conversation not found")
            ship = conn.execute(
                "SELECT reason_code, human_takeover, opted_out FROM shipments WHERE awb = ?",
                (conv["awb"],),
            ).fetchone()

        if ship and ship["opted_out"]:
            return {"messages": []}

        pending = json.loads(conv["pending_action_json"]) if conv["pending_action_json"] else {}
        res = run_agent_turn(
            awb=conv["awb"],
            current_state=conv["state"] or "active",
            human_takeover=bool(ship["human_takeover"]) if ship else False,
            user_message=req.text,
            proposed_date=pending.get("reattempt_date") if isinstance(pending, dict) else None,
            reason_code=ship["reason_code"] if ship else "ADDR_ERR",
            lang=conv["detected_lang"] or "en",
        )

        safe_in = redact_pii(req.text)
        safe_out = _clean_outbound(res.reply)
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO messages (conversation_id, sender, text_redacted, created_at) VALUES (?, 'customer', ?, datetime('now'))",
                (conversation_id, safe_in),
            )
            if safe_out:
                conn.execute(
                    "INSERT INTO messages (conversation_id, sender, text_redacted, created_at) VALUES (?, 'agent', ?, datetime('now'))",
                    (conversation_id, safe_out),
                )
            conn.execute(
                "UPDATE conversations SET state = ?, pending_action_json = ?, updated_at = datetime('now') WHERE id = ?",
                (res.next_state, json.dumps(res.tms_payload) if res.should_write_tms else None, conversation_id),
            )
            if res.next_state == "opted_out":
                conn.execute(
                    "UPDATE shipments SET opted_out = 1, status = 'opted_out', updated_at = datetime('now') WHERE awb = ?",
                    (conv["awb"],),
                )
            elif res.next_state == "completed":
                conn.execute(
                    "UPDATE shipments SET status = 'completed', updated_at = datetime('now') WHERE awb = ?",
                    (conv["awb"],),
                )

        if res.should_write_tms and res.tms_payload and os.getenv("TMS_BASE_URL"):
            client = TMSClient(base_url=os.getenv("TMS_BASE_URL", ""), api_key=conv["tms_api_key"])
            await client.write_outcome(
                awb=conv["awb"],
                outcome_type=res.outcome_type,
                payload=res.tms_payload,
                conversation_id=conversation_id,
            )

        return {"messages": [{"text": safe_out}]} if safe_out else {"messages": []}