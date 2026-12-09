"""Column alias table for the contract ledger (source_type=contract_ledger).

One spreadsheet column has four names in the field, so every header is resolved
through this table before a row is read. The canonical names on the left are the
keys of the `contract` object the mapper writes.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping

# Canonical field -> every accepted header (canonical name first).
ALIASES: dict[str, tuple[str, ...]] = {
    "contract_no": ("合同编号", "合同号", "协议编号", "协议号", "contract_no"),
    "title": ("合同名称", "合同标题", "名称", "title"),
    "company": ("签约主体", "客户名称", "承租方", "签约公司", "企业名称", "company"),
    "credit_code": ("信用代码", "统一社会信用代码", "社会信用代码", "纳税人识别号", "credit_code"),
    "contract_type": ("合同类型", "业务类型", "类型", "contract_type"),
    "signed_on": ("签订日期", "签署日期", "签约日期", "signed_on"),
    "start_on": ("开始日期", "生效日", "生效日期", "起始日", "起租日", "start_on"),
    "end_on": ("结束日期", "到期日", "到期日期", "终止日", "止租日", "end_on"),
    "amount_fen": (
        "合同金额",
        "含税金额",
        "总价",
        "合同总价",
        "金额",
        "合同金额(元)",
        "含税金额(元)",
        "amount_fen",
    ),
    "tax_rate_bp": ("税率", "增值税率", "税率(%)", "tax_rate_bp"),
    "payment_cycle": ("付款周期", "付款方式", "结算周期", "付款频次", "payment_cycle"),
    "deposit_fen": ("押金", "保证金", "押金金额", "保证金(元)", "deposit_fen"),
    "status": ("合同状态", "状态", "履约状态", "status"),
    "renewal_source_no": ("续签自", "原合同编号", "续签自合同编号", "上一份合同编号", "renewal_source_no"),
    "handler": ("经办人", "负责人", "业务员", "经办人员", "handler"),
    "remark": ("备注", "说明", "摘要", "remark"),
}

CANONICAL_FIELDS: tuple[str, ...] = tuple(ALIASES)

FIELD_LABELS: dict[str, str] = {
    "contract_no": "合同编号（自然键）",
    "title": "合同名称",
    "company": "签约主体",
    "credit_code": "统一社会信用代码",
    "contract_type": "合同类型",
    "signed_on": "签订日期",
    "start_on": "开始日期",
    "end_on": "结束日期",
    "amount_fen": "合同金额（分）",
    "tax_rate_bp": "税率（基点）",
    "payment_cycle": "付款周期",
    "deposit_fen": "押金（分）",
    "status": "合同状态",
    "renewal_source_no": "续签自（原合同编号）",
    "handler": "经办人",
    "remark": "备注",
}

# A file without a contract number column cannot form the natural key.
REQUIRED_FIELDS: tuple[str, ...] = ("contract_no",)

_BRACKETED_SUFFIX = re.compile(r"[（(][^（()）]{0,12}[)）]\s*$")


def normalize_header(header: str) -> str:
    """NFKC, drop whitespace and a trailing unit in brackets, then lower case."""
    text = unicodedata.normalize("NFKC", header or "").strip()
    text = re.sub(r"\s+", "", text)
    text = _BRACKETED_SUFFIX.sub("", text)
    return text.lower()


def _build_index() -> dict[str, str]:
    index: dict[str, str] = {}
    for field, aliases in ALIASES.items():
        for alias in aliases:
            index.setdefault(normalize_header(alias), field)
    return index


_HEADER_INDEX = _build_index()


def canonical_for(header: str) -> str | None:
    """Return the canonical field a header maps to, or None when it is ignored."""
    return _HEADER_INDEX.get(normalize_header(header))


def resolve_headers(headers: Iterable[str]) -> tuple[dict[str, str], list[str], list[str]]:
    """Map a header row onto canonical fields.

    Returns (canonical -> original header, ignored headers, duplicated headers).
    The first column wins when two columns claim the same field, and the loser is
    reported instead of silently dropped.
    """
    mapping: dict[str, str] = {}
    ignored: list[str] = []
    duplicated: list[str] = []
    for header in headers:
        field = canonical_for(header)
        if field is None:
            ignored.append(header)
            continue
        if field in mapping:
            duplicated.append(header)
            continue
        mapping[field] = header
    return mapping, ignored, duplicated


def missing_required(mapping: Mapping[str, str]) -> list[str]:
    return [field for field in REQUIRED_FIELDS if field not in mapping]


def aliases_for(field: str) -> tuple[str, ...]:
    return ALIASES[field]
