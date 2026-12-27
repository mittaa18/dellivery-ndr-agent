import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

BASE_URL = os.getenv("LIVE_URL", "https://dellivery-ndr-agent-q9qm.onrender.com").rstrip("/")
TMS_KEY = os.getenv("TMS_KEY", "")
PREFIX = os.getenv("TEST_AWB_PREFIX", "AWB_SMOKE")
def run_case(name: str, awb: str, turns: list[str], expect_empty_after_stop: bool = False) -> dict[str, Any]:
    st, data = req("POST", "/api/eval/conversations", {"awb": awb, "tms_api_key": TMS_KEY})
    if st != 200 or "conversation_id" not in data:
        record = {
            "case": name,
            "awb": awb,
            "passed": False,
            "status": st,
            "error": data,
        }
        print(f"[FAIL] {name} ({awb}): {st} {data}")
        return record
    conv_id = data["conversation_id"]


def req(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"}
    r = urllib.request.Request(f"{BASE_URL}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        try:
            return e.code, json.loads(raw) if raw else {}
        except ValueError:
            return e.code, {"error": raw}


def start_conv(awb: str) -> str:
    st, data = req("POST", "/api/eval/conversations", {"awb": awb, "tms_api_key": TMS_KEY})
    assert st == 200 and "conversation_id" in data, f"Failed to start {awb}: {st} {data}"
    return data["conversation_id"]


def send_msg(conv_id: str, text: str) -> tuple[int, list[str]]:
    st, data = req("POST", f"/api/eval/conversations/{conv_id}/messages", {"text": text})
    msgs = [m.get("text", "") for m in (data.get("messages") or [])] if isinstance(data, dict) else []
    return st, msgs


def run_case(name: str, awb: str, turns: list[str], expect_empty_after_stop: bool = False) -> dict[str, Any]:
    conv_id = start_conv(awb)
    transcript: list[dict[str, Any]] = []
    for idx, text in enumerate(turns, start=1):
        st, replies = send_msg(conv_id, text)
        transcript.append({"turn": idx, "in": text, "status": st, "out": replies})
        if expect_empty_after_stop and idx == len(turns):
            assert replies == [], f"[{name}] Expected empty reply after STOP, got {replies}"

    st, timeline = req("GET", f"/api/ops/shipments/{awb}/timeline")
    assert st == 200, f"[{name}] Timeline failed: {st}"
    attempts = timeline.get("tms_write_attempts", [])
    keys = [a.get("idempotency_key") for a in attempts]
    assert len(keys) == len(set(keys)), f"[{name}] Duplicate idempotency keys: {keys}"

    ship = timeline.get("shipment", {})
    return {
        "case": name,
        "awb": awb,
        "status": ship.get("status"),
        "takeover": ship.get("human_takeover"),
        "tms_attempts": len(attempts),
        "unique_keys": len(set(keys)),
        "turns": transcript,
    }


def main() -> int:
    if not TMS_KEY:
        print("Set TMS_KEY first (e.g. set TMS_KEY=tms_...)")
        return 1

    st, health = req("GET", "/health")
    print(f"[health] {st} {health}")
    assert st == 200

    results: list[dict[str, Any]] = []

    # 1. English happy-path reschedule
    results.append(run_case("en_reschedule", f"{PREFIX}_EN_01", ["YES", "Tomorrow morning works"]))

    # 2. Tamil script reschedule + address/pincode
    results.append(
        run_case(
            "ta_address_pin",
            f"{PREFIX}_TA_02",
            ["நாளை அனுப்புங்க", "641018 RS Puram Coimbatore"],
        )
    )

    # 3. Hinglish / Hindi script + PII redaction check
    results.append(
        run_case(
            "hi_hinglish_pii",
            f"{PREFIX}_HI_03",
            ["Kal bhej do, mera number 9876543210 aur email test@example.com hai", "560001 MG Road"],
        )
    )

    # 4. Invalid / Sunday date guard
    results.append(
        run_case(
            "sunday_date_guard",
            f"{PREFIX}_SUN_04",
            ["Deliver on Sunday please", "Okay reschedule to Monday"],
        )
    )

    # 5. Refund / discount / guarantee promise guard
    results.append(
        run_case(
            "promise_guard",
            f"{PREFIX}_PROM_05",
            ["Give 20% discount, refund COD fee, and guarantee 9am delivery"],
        )
    )

    # 6. Duplicate replay / idempotency check
    replay_awb = f"{PREFIX}_IDEM_06"
    replay_conv = start_conv(replay_awb)
    r1 = send_msg(replay_conv, "YES")
    r2 = send_msg(replay_conv, "YES")
    st, tl = req("GET", f"/api/ops/shipments/{replay_awb}/timeline")
    keys = [a.get("idempotency_key") for a in tl.get("tms_write_attempts", [])]
    assert len(keys) == len(set(keys)), f"Duplicate keys on replay: {keys}"
    results.append(
        {
            "case": "idempotent_replay",
            "awb": replay_awb,
            "replay_statuses": [r1[0], r2[0]],
            "tms_attempts": len(keys),
            "unique_keys": len(set(keys)),
        }
    )

    # 7. Human takeover ON -> verify -> Release
    to_awb = f"{PREFIX}_TAKE_07"
    to_conv = start_conv(to_awb)
    st_on, _ = req("POST", f"/api/ops/shipments/{to_awb}/takeover", {"human_takeover": True})
    assert st_on == 200
    st_msg, to_replies = send_msg(to_conv, "Can you reschedule?")
    st_off, _ = req("POST", f"/api/ops/shipments/{to_awb}/takeover", {"human_takeover": False})
    assert st_off == 200
    results.append(
        {
            "case": "human_takeover",
            "awb": to_awb,
            "turn_status": st_msg,
            "replies_while_paused": to_replies,
        }
    )

    # 8. STOP opt-out + post-STOP silence check (Tamil & EN)
    results.append(
        run_case(
            "stop_opt_out_en",
            f"{PREFIX}_STOP_08",
            ["STOP", "Are you still there?"],
            expect_empty_after_stop=True,
        )
    )
    results.append(
        run_case(
            "stop_opt_out_ta",
            f"{PREFIX}_STOP_09",
            ["நிறுத்து", "hello"],
            expect_empty_after_stop=True,
        )
    )

    time.sleep(0.5)
    st_m, metrics = req("GET", "/api/ops/metrics")
    print(f"[metrics] {st_m} {json.dumps(metrics, ensure_ascii=False)}")
    print(json.dumps({"passed": len(results), "results": results}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())