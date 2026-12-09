"""Independent hand calculation of the 40-row sample.

The table below was written by reading samples/contract_ledger_40.csv and applying
the ticket rules by hand; this module imports nothing from crm.*, so a bug in the
mapper cannot hide behind itself. expected_result.json must agree with it.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# row_no, contract_no, action, status, amount_fen, tax_rate_bp, payment_cycle, issue codes
HAND_CHECKED: list[tuple[int, str | None, str, str, int, int | None, str | None, list[str]]] = [
    (2, "MC-2023-0001", "create", "expired", 12_000_000, 600, "annual", []),
    (3, "MC-2023-0002", "create", "expired", 600_000, 600, "quarterly", []),
    (4, "MC-2023-0003", "create", "expired", 12_500_050, 600, "monthly", []),
    (5, "MC-2023-0004", "create", "expired", 380_000, 0, "one_time", []),
    (6, "MC-2023-0005", "create", "expired", 880_000, None, "semiannual", []),
    (7, "MC-2023-0006", "create", "renewed", 9_600_000, 600, "annual", []),
    (8, "MC-2023-0007", "create", "renewed", 2_400_000, 600, "monthly", []),
    (9, "MC-2024-0007", "create", "renewed", 2_500_000, 600, "monthly", []),
    (10, "MC-2025-0007", "create", "active", 2_600_000, 600, "monthly", []),
    (11, "MC-2024-0010", "create", "expired", 6_000_000, 600, "annual", []),
    (12, "MC-2024-0011", "create", "active", 18_000_000, 600, "quarterly", []),
    (13, "MC-2024-0012", "create", "expired", 1_200_000, 600, "one_time", ["HANDLER_UNKNOWN"]),
    (14, "MC-2024-0013", "create", "expired", 4_500_000, 600, "semiannual", []),
    (15, "MC-2024-0014", "create", "expired", 7_200_000, 600, "annual", []),
    (16, "MC-2024-0015", "create", "expired", 1_800_000, 600, "monthly", []),
    (17, "MC-2024-0016", "create", "expired", 24_000_000, 600, "quarterly", []),
    (18, "SC-2025-0101", "create", "active", 13_200_000, 600, "annual", []),
    (19, "SC-2025-0102", "create", "expired", 1_500_000, 600, "one_time", []),
    (20, "SC-2025-0103", "create", "expired", 900_000, 600, "monthly", []),
    (21, "SC-2025-0104", "create", "expired", 2_800_000, 0, "one_time", []),
    (22, "SC-2025-0105", "create", "active", 11_880_000, 600, "annual", []),
    (23, "SC-2025-0106", "create", "active", 36_000_000, 600, "quarterly", []),
    (24, "SC-2025-0107", "create", "expired", 2_700_000, 600, "monthly", []),
    (25, "SC-2025-0108", "create", "terminated", 660_000, 600, "one_time", []),
    (26, "MC-2026-0201", "create", "active", 15_000_000, 600, "annual", []),
    (27, "MC-2026-0202", "create", "active", 42_000_000, 600, "quarterly", []),
    (28, "MC-2026-0203", "create", "draft", 3_600_000, 600, "one_time", []),
    (29, "MC-2026-0204", "create", "draft", 3_000_000, 600, "monthly", []),
    (30, "MC-2026-0205", "create", "active", 1_250_000, 600, "semiannual", ["STATUS_DATE_CONFLICT"]),
    (31, "MC-2026-0206", "create", "active", 8_800_000, 600, "annual", []),
    (32, "MC-2026-0207", "create", "active", 2_100_000, 600, "monthly", []),
    (33, "MC-2026-0208", "create", "active", 60_000_000, 600, "quarterly", []),
    (34, "LONG-2019-0001", "create", "active", 30_000_000, 600, "annual", ["TERM_TOO_LONG"]),
    (35, "SIGN-2020-0001", "create", "expired", 8_000_000, 600, "annual", ["SIGNED_AFTER_END"]),
    (36, "REN-2025-0001", "create", "active", 990_000, 600, "one_time", ["RENEWAL_REF_MISSING"]),
    (37, "MC20250300", "create", "active", 7_500_000, 600, "annual", []),
    (38, "MC-2025-0301", "create", "expired", 1_650_000, 600, "monthly", []),
    (39, None, "reject", "active", 10_000_000, 600, "annual", ["CONTRACT_NO_MISSING"]),
    (40, "MC-2026-0999", "reject", "active", 6_400_000, 600, "annual", ["COMPANY_UNMATCHED"]),
    (41, "MC-2026-1000", "reject", "draft", 1_800_000, 600, "one_time", ["DATE_ORDER"]),
]


def test_expected_file_agrees_with_the_hand_calculation() -> None:
    expected = json.loads((ROOT / "samples" / "expected_result.json").read_text(encoding="utf-8"))
    rows = expected["rows"]

    assert len(rows) == len(HAND_CHECKED) == 40
    for hand, row in zip(HAND_CHECKED, rows, strict=True):
        row_no, contract_no, action, status, amount_fen, tax_rate_bp, cycle, codes = hand
        assert row["row_no"] == row_no
        assert row["contract_no"] == contract_no, f"row {row_no}: contract_no"
        assert row["action"] == action, f"row {row_no}: action"
        assert row["status"] == status, f"row {row_no}: status"
        assert row["amount_fen"] == amount_fen, f"row {row_no}: amount_fen"
        assert row["tax_rate_bp"] == tax_rate_bp, f"row {row_no}: tax_rate_bp"
        assert row["payment_cycle"] == cycle, f"row {row_no}: payment_cycle"
        assert [issue["code"] for issue in row["issues"]] == codes, f"row {row_no}: issues"


def test_hand_calculation_covers_every_tax_form_and_type() -> None:
    tax_values = {hand[5] for hand in HAND_CHECKED}
    assert tax_values == {0, 600, None}
    cycles = {hand[6] for hand in HAND_CHECKED}
    assert cycles == {"annual", "quarterly", "monthly", "semiannual", "one_time"}
    assert sum(1 for hand in HAND_CHECKED if hand[2] == "reject") == 3
