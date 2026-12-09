"""Field cleaners shared by every row of the contract ledger.

Each parser either returns a value or raises a FieldParseError carrying the issue
code the importer records, so no malformed cell is ever guessed at silently.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CONTRACT_TYPE_MAP = {
    "会员服务": "membership_service",
    "工位租赁": "workstation_lease",
    "办公室租赁": "office_lease",
    "场地使用": "venue_use",
    "增值服务": "value_added",
    "其他": "other",
}

PAYMENT_CYCLE_MAP = {
    "月付": "monthly",
    "每月": "monthly",
    "月度": "monthly",
    "季付": "quarterly",
    "每季度": "quarterly",
    "季度": "quarterly",
    "半年付": "semiannual",
    "每半年": "semiannual",
    "年付": "annual",
    "每年": "annual",
    "年度": "annual",
    "一次性": "one_time",
    "一次付清": "one_time",
}

STATUS_MAP = {
    "草稿": "draft",
    "履行中": "active",
    "执行中": "active",
    "已到期": "expired",
    "到期": "expired",
    "提前终止": "terminated",
    "已终止": "terminated",
    "已续签": "renewed",
}

TAX_FREE_WORDS = ("免税", "免征", "免")

_AMOUNT_NOISE = re.compile(r"(?i)rmb|cny|[,，\s¥￥$元]")
_NUMBER = re.compile(r"\d+(?:\.\d+)?\Z")
_DATE_PART = re.compile(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?$")
_COMPACT_DATE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_PUNCTUATION = re.compile(r"[·、,，.。;；:：\-_/\\|&()（）\[\]【】\"'“”‘’]")
_SPACES = re.compile(r"[\s\u3000]+")


class FieldParseError(ValueError):
    """A cell that cannot be read; `code` becomes the row issue code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def clean_text(raw: str | None) -> str | None:
    """NFKC, trim, collapse inner runs of whitespace; blank becomes None."""
    if raw is None:
        return None
    text = unicodedata.normalize("NFKC", str(raw)).strip()
    text = _SPACES.sub(" ", text)
    return text or None


def normalize_contract_no(raw: str | None) -> str:
    """Strip every space, fold full-width characters to half-width, upper case."""
    text = clean_text(raw)
    if text is None:
        return ""
    return _SPACES.sub("", unicodedata.normalize("NFKC", text)).upper()


def normalize_credit_code(raw: str | None) -> str | None:
    text = clean_text(raw)
    if text is None:
        return None
    return _SPACES.sub("", unicodedata.normalize("NFKC", text)).upper() or None


def company_match_key(name: str | None) -> str | None:
    """Lower-case name without spaces or punctuation: the fallback matching key."""
    text = clean_text(name)
    if text is None:
        return None
    folded = unicodedata.normalize("NFKC", text).lower()
    folded = _SPACES.sub("", folded)
    folded = _PUNCTUATION.sub("", folded)
    return folded or None


def parse_amount_fen(raw: str | None) -> int | None:
    """Turn '￥1,200.00', '1200', '９,８００．００' into integer fen.

    Accounting parentheses mark a negative amount, which a contract cannot be: the
    row is reported as AMOUNT_INVALID instead of writing a negative total.
    """
    text = clean_text(raw)
    if text is None:
        return None
    negative = False
    if (text.startswith("(") and text.endswith(")")) or (text.startswith("（") and text.endswith("）")):
        negative, text = True, text[1:-1].strip()
    text = text.replace("−", "-").replace("－", "-")
    if "万" in text or "亿" in text:
        # 1 万元 is 10000000 fen; dropping the unit would silently shrink the amount
        raise FieldParseError("AMOUNT_INVALID", f"金额含万/亿单位，无法直接换算为分: {raw!r}")
    text = _AMOUNT_NOISE.sub("", text)
    if text in ("", "-", "+"):
        return None
    if text.startswith("-"):
        negative, text = not negative, text[1:]
    elif text.startswith("+"):
        text = text[1:]
    if not _NUMBER.match(text):
        raise FieldParseError("AMOUNT_INVALID", f"金额无法解析为数字: {raw!r}")
    try:
        value = Decimal(text).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:  # pragma: no cover - guarded by the regex
        raise FieldParseError("AMOUNT_INVALID", f"金额无法解析为数字: {raw!r}") from exc
    fen = int(value * 100)
    if negative:
        raise FieldParseError("AMOUNT_INVALID", f"金额不能为负: {raw!r}")
    return fen


def parse_deposit_fen(raw: str | None) -> int | None:
    return parse_amount_fen(raw)


def _basis_points(number: str, factor: Decimal, raw: str | None) -> int:
    if not _NUMBER.match(number):
        raise FieldParseError("TAX_RATE_INVALID", f"税率无法解析: {raw!r}")
    value = (Decimal(number) * factor).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    points = int(value)
    if points < 0 or points > 10000:
        raise FieldParseError("TAX_RATE_INVALID", f"税率超出 0~100% 范围: {raw!r}")
    return points


def parse_tax_rate_bp(raw: str | None) -> int | None:
    """'6%', '0.06' and '6' are all 600 basis points; '免税' is 0.

    The percent sign wins over the decimal reading, so '0.6%' is 60, not 6000.
    """
    text = clean_text(raw)
    if text is None:
        return None
    compact = _SPACES.sub("", text)
    if compact in TAX_FREE_WORDS:
        return 0
    if compact.endswith("%") or compact.endswith("％"):
        return _basis_points(compact[:-1], Decimal(100), raw)
    if "." in compact:
        return _basis_points(compact, Decimal(10000), raw)
    return _basis_points(compact, Decimal(100), raw)


def parse_date(raw: str | None) -> date | None:
    """Accept the date shapes that appear in exported Chinese spreadsheets."""
    text = clean_text(raw)
    if text is None:
        return None
    head = text.replace("T", " ").split(" ", 1)[0]
    match = _DATE_PART.match(head)
    if match:
        year, month, day = (int(part) for part in match.groups())
        return _checked_date(year, month, day, raw)
    compact = _COMPACT_DATE.match(head)
    if compact:
        year, month, day = (int(part) for part in compact.groups())
        return _checked_date(year, month, day, raw)
    raise FieldParseError("DATE_INVALID", f"日期无法解析: {raw!r}")


def _checked_date(year: int, month: int, day: int, raw: str | None) -> date:
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise FieldParseError("DATE_INVALID", f"日期不存在: {raw!r}") from exc


def parse_contract_type(raw: str | None) -> str | None:
    text = clean_text(raw)
    if text is None:
        return None
    value = CONTRACT_TYPE_MAP.get(text)
    if value is None:
        raise FieldParseError("CONTRACT_TYPE_UNKNOWN", f"未知合同类型: {raw!r}")
    return value


def parse_payment_cycle(raw: str | None) -> str | None:
    text = clean_text(raw)
    if text is None:
        return None
    value = PAYMENT_CYCLE_MAP.get(text)
    if value is None:
        raise FieldParseError("PAYMENT_CYCLE_UNKNOWN", f"未知付款周期: {raw!r}")
    return value


def parse_status(raw: str | None) -> str | None:
    text = clean_text(raw)
    if text is None:
        return None
    value = STATUS_MAP.get(text)
    if value is None:
        raise FieldParseError("STATUS_UNKNOWN", f"未知合同状态: {raw!r}")
    return value


def derive_status(start_on: date | None, end_on: date | None, as_of: date) -> str | None:
    """Status implied by the dates alone (used when the status cell is empty)."""
    if start_on is None and end_on is None:
        return None
    if start_on is not None and as_of < start_on:
        return "draft"
    if end_on is not None and as_of > end_on:
        return "expired"
    return "active"


LIVE_STATES = frozenset({"draft", "active", "expired"})


def status_conflicts(status: str | None, derived: str | None) -> bool:
    """True when an explicit status contradicts the dates.

    提前终止 and 已续签 are manual end states: they never contradict the calendar.
    """
    if status is None or derived is None:
        return False
    if status not in LIVE_STATES or derived not in LIVE_STATES:
        return False
    return status != derived


def term_exceeds_years(start_on: date | None, end_on: date | None, years: int = 10) -> bool:
    if start_on is None or end_on is None:
        return False
    try:
        limit = start_on.replace(year=start_on.year + years)
    except ValueError:  # 29 February
        limit = start_on.replace(year=start_on.year + years, day=28)
    return end_on > limit


__all__ = [
    "CONTRACT_TYPE_MAP",
    "LIVE_STATES",
    "PAYMENT_CYCLE_MAP",
    "STATUS_MAP",
    "FieldParseError",
    "clean_text",
    "company_match_key",
    "derive_status",
    "normalize_contract_no",
    "normalize_credit_code",
    "parse_amount_fen",
    "parse_contract_type",
    "parse_date",
    "parse_deposit_fen",
    "parse_payment_cycle",
    "parse_status",
    "parse_tax_rate_bp",
    "status_conflicts",
    "term_exceeds_years",
]
