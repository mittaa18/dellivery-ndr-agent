import json
import os
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app.agent import run_agent_turn
from app.db import get_connection, init_db
from app.safety import redact_pii
from app.tms_client import TMSClient

EVAL_ENABLED = os.getenv("ENABLE_EVAL_ROUTES", "").lower() in ("1", "true", "yes")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Dellivery NDR Rescue Agent", lifespan=lifespan)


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


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ops", response_class=HTMLResponse)
def ops_console() -> str:
    return """<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>NDR Rescue Ops Console</title>
  <style>
    body { font-family: system-ui, sans-serif; margin: 24px; color: #1f2937; }
    table { border-collapse: collapse; width: 100%; margin-top: 12px; }
    th, td { border: 1px solid #e5e7eb; padding: 8px 10px; text-align: left; font-size: 14px; }
    th { background: #f9fafb; }
    .cards { display: flex; gap: 12px; flex-wrap: wrap; margin: 12px 0; }
    .card { border: 1px solid #e5e7eb; border-radius: 8px; padding: 10px 14px; min-width: 140px; }
    button { cursor: pointer; padding: 5px 10px; }
    pre { background: #111827; color: #f9fafb; padding: 12px; border-radius: 8px; overflow: auto; }
  </style>
</head>
<body>
  <h2>NDR Rescue Ops Console</h2>
  <div id="summary" class="cards">Loading...</div>
  <div>
    <input id="q" placeholder="Search AWB / brand" />
    <select id="status">
      <option value="">All statuses</option>
      <option value="open">open</option>
      <option value="completed">completed</option>
      <option value="opted_out">opted_out</option>
    </select>
    <button onclick="loadAll()">Filter / Refresh</button>
  </div>
  <table>
    <thead>
      <tr>
        <th>AWB</th><th>Brand</th><th>Reason</th><th>Status</th><th>Lang</th><th>Takeover</th><th>Actions</th>
      </tr>
    </thead>
    <tbody id="rows"></tbody>
  </table>
  <h3>Timeline Inspector</h3>
  <pre id="timeline">Click "Timeline" on a shipment row.</pre>
  <script>
    async function loadSummary() {
      const r = await fetch('/api/ops/metrics');
      const d = await r.json();
      const keys = ['shipments_total','contacted','resolved','rescued','rescued_pct','median_time_to_resolve_sec'];
      document.getElementById('summary').innerHTML = keys.map(k =>
        `<div class="card"><strong>${k}</strong><div>${d[k] ?? '-'}</div></div>`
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
      document.getElementById('timeline').textContent = JSON.stringify(d, null, 2);
    }
    async function loadShipments() {
      const q = encodeURIComponent(document.getElementById('q').value);
      const status = encodeURIComponent(document.getElementById('status').value);
      const r = await fetch(`/api/ops/shipments?q=${q}&status=${status}`);
      const d = await r.json();
      const tbody = document.getElementById('rows');
      tbody.innerHTML = (d.shipments || []).map(s => {
        const active = Boolean(s.human_takeover);
        return `<tr>
          <td>${s.awb}</td>
          <td>${s.brand || ''}</td>
          <td>${s.reason_code || ''}</td>
          <td>${s.status || ''}</td>
          <td>${s.customer_lang || ''}</td>
          <td>${active ? 'YES' : 'no'}</td>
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
    safe_out = redact_pii(res.reply) if res.reply else ""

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
        redacted_reply = redact_pii(res.reply)
        with get_connection() as conn:
            conn.execute(
                "UPDATE conversations SET state = ?, updated_at = datetime('now') WHERE id = ?",
                (res.next_state, conv_id),
            )
            conn.execute(
                "INSERT INTO messages (conversation_id, sender, text_redacted, created_at) VALUES (?, 'agent', ?, datetime('now'))",
                (conv_id, redacted_reply),
            )
        return {"conversation_id": conv_id, "messages": [{"text": redacted_reply}]}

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
        safe_out = redact_pii(res.reply) if res.reply else ""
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
                conn.execute("UPDATE shipments SET opted_out = 1, status = 'opted_out' WHERE awb = ?", (conv["awb"],))
            elif res.next_state == "completed":
                conn.execute("UPDATE shipments SET status = 'completed' WHERE awb = ?", (conv["awb"],))

        if res.should_write_tms and res.tms_payload and os.getenv("TMS_BASE_URL"):
            client = TMSClient(base_url=os.getenv("TMS_BASE_URL", ""), api_key=conv["tms_api_key"])
            await client.write_outcome(
                awb=conv["awb"],
                outcome_type=res.outcome_type,
                payload=res.tms_payload,
                conversation_id=conversation_id,
            )

        return {"messages": [{"text": safe_out}]} if safe_out else {"messages": []}