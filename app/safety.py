import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    IST = ZoneInfo("Asia/Kolkata")
except ZoneInfoNotFoundError:
    IST = timezone(timedelta(hours=5, minutes=30))

PHONE_RE = re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)")
UPI_RE = re.compile(r"\b[a-zA-Z0-9._-]+@[a-zA-Z0-9.-]+\b")
HOUSE_RE = re.compile(
    r"\b(?:flat|house|h\.?\s*no\.?|plot|sector|lane|street|road|nagar)\s*[a-zA-Z0-9\-/]+",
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
    "रोको",
    "बंद करो",
}

FORBIDDEN_PROMISE_RE = re.compile(
    r"\b(refund|discount|cashback|coupon|promo\s*code|free\s*delivery|free\s*shipping|off\s*on\s*cod)\b",
    re.IGNORECASE,
)


def redact_pii(text: str) -> str:
    if not text:
        return text
    out = PHONE_RE.sub("[PHONE_REDACTED]", text)
    out = UPI_RE.sub("[UPI_REDACTED]", out)
    out = HOUSE_RE.sub("[ADDR_REDACTED]", out)
    return out


def is_opt_out(text: str) -> bool:
    if not text:
        return False
    normalized = " ".join(text.strip().lower().split())
    if normalized in OPT_OUT_TOKENS:
        return True
    words = set(re.findall(r"[a-z]+", normalized))
    return "stop" in words and len(words) <= 3


def has_forbidden_promise(text: str) -> bool:
    if not text:
        return False
    return bool(FORBIDDEN_PROMISE_RE.search(text))


def get_valid_ist_reattempt_dates(max_days_ahead: int = 3) -> list[str]:
    today_ist: date = datetime.now(IST).date()
    valid: list[str] = []
    for offset in range(0, max_days_ahead + 1):
        candidate = today_ist + timedelta(days=offset)
        # Monday=0 ... Sunday=6
        if candidate.weekday() != 6:
            valid.append(candidate.isoformat())
    return valid