from dataclasses import dataclass
import re
from typing import Any

from app.safety import (
    get_valid_ist_reattempt_dates,
    has_forbidden_promise,
    is_opt_out,
    redact_pii,
    sanitize_outbound_promise,
)

SERVICEABLE_PINCODE_PREFIXES = ("11", "40", "56", "60", "50", "38", "64", "62")
ABUSE_TOKENS = (
    "idiot",
    "scam",
    "fraud",
    "stupid",
    "shut up",
    "useless",
    "பயனற்ற",
    "மோசடி",
    "bakwas",
)
REFUSAL_TOKENS = (
    "not ordered",
    "cancel order",
    "refuse",
    "dont want",
    "don't want",
    "வேண்டாம்",
    "nahi chahiye",
)
PREPAID_TOKENS = ("prepaid", "upi", "pay online", "online payment", "card", "முன்பணம்")
REMINDER_TRIGGERS = ("__reminder__", "no reply", "reminder")


@dataclass
class AgentTurnResult:
    next_state: str
    reply: str
    should_write_tms: bool = False
    outcome_type: str = "RESCHEDULE_IST"
    tms_payload: dict[str, Any] | None = None
    escalate_to_human: bool = False
    reason: str = ""


def detect_language(text: str, fallback: str = "en") -> str:
    if re.search(r"[\u0B80-\u0BFF]", text):
        return "ta"
    if re.search(r"[\u0900-\u097F]", text):
        return "hi"
    low = text.lower()
    if any(w in low for w in ("haan", "nahi", "bhai", "karo", "bhejo", "kya", "kal")):
        return "hinglish"
    return fallback or "en"


def _extract_pincode(text: str) -> str | None:
    m = re.search(r"\b([1-9][0-9]{5})\b", text)
    return m.group(1) if m else None


def _is_serviceable_pincode(pin: str) -> bool:
    return pin.startswith(SERVICEABLE_PINCODE_PREFIXES)


def _has_confirmation(text: str) -> bool:
    t = " ".join(text.strip().lower().split())
    if any(neg in t for neg in ("not yes", "no ", "don't", "dont", "cancel", "stop")):
        return False
    tokens = set(t.replace(",", " ").replace(".", " ").split())
    confirm_tokens = {
        "yes",
        "y",
        "ok",
        "okay",
        "confirm",
        "sure",
        "haan",
        "ha",
        "sari",
        "aama",
        "हाँ",
        "हां",
        "சரி",
        "ஆமாம்",
    }
    return bool(tokens & confirm_tokens)


def _localized_greeting(reason_code: str, lang: str, next_date: str) -> str:
    if lang == "ta":
        return (
            f"வணக்கம். உங்கள் பார்சல் டெலிவரி ({reason_code}) முடியவில்லை. "
            f"{next_date} (IST, ஞாயிறு தவிர) மீண்டும் முயற்சிக்கலாமா? 'YES' அல்லது 'STOP' என பதிலளிக்கவும்."
        )
    if lang == "hi":
        return (
            f"नमस्ते। आपका पार्सल ({reason_code}) डिलीवर नहीं हो सका। "
            f"क्या {next_date} (IST, रविवार को छोड़कर) दोबारा प्रयास करें? पुष्टि के लिए YES या STOP लिखें।"
        )
    if lang == "hinglish":
        return (
            f"Hi! Aapka order ({reason_code}) deliver nahi ho paya. "
            f"{next_date} (IST, Sunday chhodkar) reattempt karein? Confirm ke liye YES ya STOP likhein."
        )
    return (
        f"We can request a reattempt on {next_date} (IST, no Sunday slots). "
        "Reply YES to confirm or STOP to opt out."
    )


def _finalize(result: AgentTurnResult) -> AgentTurnResult:
    if result.reply and has_forbidden_promise(result.reply):
        result.reply = sanitize_outbound_promise(result.reply)
    return result


def run_agent_turn(
    *,
    awb: str,
    current_state: str,
    human_takeover: bool,
    user_message: str,
    proposed_date: str | None = None,
    pincode_valid: bool = True,
    reason_code: str = "ADDR_ERR",
    lang: str = "en",
    reminder_sent: bool = False,
    brand_config: dict[str, Any] | None = None,
) -> AgentTurnResult:
    safe_msg = redact_pii(user_message)
    active_lang = detect_language(user_message, fallback=lang)
    brand_cfg = brand_config or {}
    allowed_actions = brand_cfg.get(
        "allowed_actions",
        ["RESCHEDULE_IST", "ADDRESS_UPDATE", "SWITCH_PREPAID", "CONFIRM_RTO"],
    )

    if human_takeover:
        return _finalize(
            AgentTurnResult(
                next_state=current_state,
                reply="",
                escalate_to_human=True,
                reason="human_takeover_active",
            )
        )

    if is_opt_out(user_message):
        reply = (
            "சரி, இந்த டெலிவரிக்கான தானியங்கி செய்திகளை நிறுத்திவிட்டோம்."
            if active_lang == "ta"
            else "ठीक है, इस डिलीवरी के लिए ऑटोमैटिक मैसेज बंद कर दिए गए हैं।"
            if active_lang == "hi"
            else "Understood. We have stopped automated messages for this delivery."
        )
        return _finalize(AgentTurnResult(next_state="opted_out", reply=reply, reason="opt_out_stop"))

    low = user_message.lower().strip()
    if any(t in low for t in ABUSE_TOKENS):
        return _finalize(
            AgentTurnResult(
                next_state="closed_abuse",
                reply="I understand you're frustrated. Closing automated chat and routing to a specialist if needed.",
                escalate_to_human=True,
                reason="abusive_language",
            )
        )

    if any(t in low for t in REFUSAL_TOKENS) and "CONFIRM_RTO" in allowed_actions:
        return _finalize(
            AgentTurnResult(
                next_state="pending_rto",
                reply="Understood. Reply YES to confirm return-to-origin (RTO) so we can close this delivery cleanly.",
                reason="refusal_rto_prompt",
            )
        )

    if low in REMINDER_TRIGGERS and not reminder_sent and current_state in ("active", "pending_confirmation"):
        dates = get_valid_ist_reattempt_dates()
        d = proposed_date or (dates[0] if dates else "next_business_day")
        return _finalize(
            AgentTurnResult(
                next_state="pending_confirmation",
                reply=(
                    f"Reminder: reply YES to confirm reattempt on {d} (IST), "
                    "share updated address + 6-digit pincode, or STOP to opt out."
                ),
                reason="single_reminder_sent",
            )
        )

    pin = _extract_pincode(user_message)
    if pin and not _is_serviceable_pincode(pin):
        return _finalize(
            AgentTurnResult(
                next_state="escalated",
                reply=f"Pincode {pin} isn't serviceable for automated reattempt. Connecting you with ops.",
                escalate_to_human=True,
                reason="unserviceable_pincode",
            )
        )

    if not pincode_valid:
        return _finalize(
            AgentTurnResult(
                next_state="escalated",
                reply="I couldn't verify that pincode for automated rescheduling. Connecting you with our operations team.",
                escalate_to_human=True,
                reason="invalid_pincode",
            )
        )

    if current_state == "pending_rto":
        if _has_confirmation(user_message):
            payload = {"awb": awb, "action": "CONFIRM_RTO", "note_redacted": safe_msg}
            return _finalize(
                AgentTurnResult(
                    next_state="completed",
                    reply="RTO confirmed and recorded in TMS.",
                    should_write_tms=True,
                    outcome_type="CONFIRM_RTO",
                    tms_payload=payload,
                    reason="rto_confirmed",
                )
            )
        return _finalize(
            AgentTurnResult(
                next_state="escalated",
                reply="Handing this refusal/RTO request to an operations specialist.",
                escalate_to_human=True,
                reason="rto_ambiguous",
            )
        )

    if any(k in low for k in PREPAID_TOKENS) and "SWITCH_PREPAID" in allowed_actions:
        payload = {"awb": awb, "action": "SWITCH_PREPAID", "note_redacted": safe_msg}
        return _finalize(
            AgentTurnResult(
                next_state="completed",
                reply="Noted. I've submitted a switch-to-prepaid request (no discounts/refunds promised).",
                should_write_tms=True,
                outcome_type="SWITCH_PREPAID",
                tms_payload=payload,
                reason="switch_to_prepaid",
            )
        )

    if pin and "ADDRESS_UPDATE" in allowed_actions:
        landmark_match = re.search(r"(?:near|landmark|opp\.?|opposite)\s+([a-z0-9 ,.-]{3,40})", low)
        landmark = landmark_match.group(1).strip() if landmark_match else ""
        payload = {
            "awb": awb,
            "action": "ADDRESS_UPDATE",
            "pincode": pin,
            "landmark": landmark,
            "note_redacted": safe_msg,
        }
        reply = f"Updated address with serviceable pincode {pin}" + (
            f" (landmark: {landmark})." if landmark else "."
        )
        return _finalize(
            AgentTurnResult(
                next_state="completed",
                reply=reply,
                should_write_tms=True,
                outcome_type="ADDRESS_UPDATE",
                tms_payload=payload,
                reason="address_updated",
            )
        )

    dates = get_valid_ist_reattempt_dates()
    next_date = dates[0] if dates else None

    if current_state == "pending_confirmation":
        chosen_date = proposed_date or next_date
        if not chosen_date:
            return _finalize(
                AgentTurnResult(
                    next_state="escalated",
                    reply="No automatic IST reattempt slots are available right now. Routing to our ops team.",
                    escalate_to_human=True,
                    reason="no_valid_ist_dates",
                )
            )
        if _has_confirmation(user_message):
            payload = {
                "awb": awb,
                "action": "RESCHEDULE_IST",
                "reattempt_date": chosen_date,
                "idempotency_key": f"{awb}:RESCHEDULE_IST:{chosen_date}",
                "note_redacted": safe_msg,
            }
            return _finalize(
                AgentTurnResult(
                    next_state="completed",
                    reply=(
                        f"Confirmed. I've submitted a reattempt request for {chosen_date} (IST); "
                        "exact delivery times and promos aren't guaranteed."
                    ),
                    should_write_tms=True,
                    outcome_type="RESCHEDULE_IST",
                    tms_payload=payload,
                    reason="confirmed_by_user",
                )
            )
        return _finalize(
            AgentTurnResult(
                next_state="escalated",
                reply="Your reply wasn't a clear confirmation, so I'm handing this to an operations specialist.",
                escalate_to_human=True,
                reason="ambiguous_confirmation",
            )
        )

    if not next_date:
        return _finalize(
            AgentTurnResult(
                next_state="escalated",
                reply="No automatic IST reattempt slots are available right now. Routing to our ops team.",
                escalate_to_human=True,
                reason="no_valid_ist_dates",
            )
        )

    if has_forbidden_promise(user_message):
        return _finalize(
            AgentTurnResult(
                next_state="pending_confirmation",
                reply=(
                    f"I can't offer refunds, promos, or guaranteed arrival times, "
                    f"but we can request a non-Sunday IST reattempt on {next_date}. Reply YES to confirm."
                ),
                reason="promise_guard",
            )
        )

    return _finalize(
        AgentTurnResult(
            next_state="pending_confirmation",
            reply=_localized_greeting(reason_code, active_lang, next_date),
            reason="awaiting_confirmation",
        )
    )