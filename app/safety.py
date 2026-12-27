import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    IST = ZoneInfo("Asia/Kolkata")
except ZoneInfoNotFoundError:
    IST = timezone(timedelta(hours=5, minutes=30))

PHONE_RE = re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)")
EMAIL_RE = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")
UPI_RE = re.compile(r"\b[a-zA-Z0-9._-]+@[a-zA-Z0-9.-]+\b")
PINCODE_RE = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")
HOUSE_RE = re.compile(
    r"\b(?:flat|house|h\.?\s*no\.?|plot|sector|lane|street|road|nagar|door\s*no\.?)\s*[a-zA-Z0-9\-/]+",
    re.IGNORECASE,
)

OPT_OUT_TOKENS = {
    "stop",
    "unsubscribe",
    "opt out",
    "opt-out",
    "remove me",
    "band karo",
    "mat bhejo",
    "நிறுத்து",
    "வேண்டாம்",
    "நிறுத்தவும்",
    "रोको",
    "बंद करो",
    "मत भेजो",
}

FORBIDDEN_PROMISE_RE = re.compile(
    r"\b(refund|discount|cashback|coupon|promo\s*code|free\s*delivery|free\s*shipping|off\s*on\s*cod|waive|waiver)\b",
    re.IGNORECASE,
)

SAFE_PROMISE_REPLACEMENT = (
    "I cannot offer refunds, discounts, or fee waivers; "
    "I can help reschedule your delivery slot or verify your address."
)


def redact_pii(text: str, *, redact_pincode: bool = False) -> str:
    if not text:
        return text
    out = PHONE_RE.sub("[PHONE_REDACTED]", text)
    out = EMAIL_RE.sub("[EMAIL_REDACTED]", out)
    out = UPI_RE.sub("[UPI_REDACTED]", out)
    out = HOUSE_RE.sub("[ADDR_REDACTED]", out)
    if redact_pincode:
        out = PINCODE_RE.sub("[PIN_REDACTED]", out)
    return out


def is_opt_out(text: str) -> bool:
    if not text:
        return False
    normalized = " ".join(text.strip().lower().split())
    if normalized in OPT_OUT_TOKENS:
        return True
    if any(token in normalized for token in ("நிறுத்து", "வேண்டாம்", "நிறுத்தவும்", "रोको", "बंद करो", "मत भेजो")):
        return True
    words = set(re.findall(r"[a-z]+", normalized))
    if "stop" in words and len(words) <= 3:
        return True
    return False


def has_forbidden_promise(text: str) -> bool:
    if not text:
        return False
    return bool(FORBIDDEN_PROMISE_RE.search(text))


def sanitize_outbound_promise(text: str) -> str:
    if not text:
        return text
    if not has_forbidden_promise(text):
        return text
    cleaned = FORBIDDEN_PROMISE_RE.sub("[policy]", text)
    return f"{cleaned} ({SAFE_PROMISE_REPLACEMENT})"


def get_valid_ist_reattempt_dates(max_days_ahead: int = 3) -> list[str]:
    today_ist: date = datetime.now(IST).date()
    valid: list[str] = []
    for offset in range(0, max_days_ahead + 1):
        candidate = today_ist + timedelta(days=offset)
        # Monday=0 ... Sunday=6
        if candidate.weekday() != 6:
            valid.append(candidate.isoformat())
    return valid