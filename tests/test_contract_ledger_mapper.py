"""Acceptance tests for ContractLedgerMapper (AC1-AC5) and the cleaning rules."""

from __future__ import annotations

import csv
import io
import json
import threading
import uuid
from datetime import date

import pytest
from sqlalchemy import func, select

from crm.importers import aliases, cleaning
from crm.importers.contract_ledger import ContractLedgerMapper, read_source
from crm.importers.crm_stub import InMemoryCrm
from crm.models import Company, Contract, ImportBatch, ImportRow
from tests.conftest import (
    AS_OF,
    ORG_ID,
    OTHER_ORG_ID,
    SAMPLES,
    seed_all,
    seed_companies,
    seed_roster_batch,
    upload,
)

HEADER = [
    "合同编号",
    "合同名称",
    "签约主体",
    "信用代码",
    "合同类型",
    "签订日期",
    "开始日期",
    "结束日期",
    "合同金额",
    "税率",
    "付款周期",
    "押金",
    "合同状态",
    "续签自",
    "经办人",
    "备注",
]

BASE_ROW = {
    "合同编号": "C-001",
    "合同名称": "会员空间服务协议",
    "签约主体": "上海云栖科技有限公司",
    "信用代码": "91310115MA1K3XQ01A",
    "合同类型": "会员服务",
    "签订日期": "2024-12-01",
    "开始日期": "2025-01-01",
    "结束日期": "2027-01-01",
    "合同金额": "1,000.00",
    "税率": "6%",
    "付款周期": "月付",
    "押金": "0",
    "合同状态": "履行中",
    "续签自": "",
    "经办人": "",
    "备注": "",
}


def record(**overrides: str) -> dict[str, str]:
    row = dict(BASE_ROW)
    row.update(overrides)
    return row


def csv_bytes(rows: list[dict[str, str]], header: list[str] | None = None) -> bytes:
    header = header or HEADER
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([row.get(column, "") for column in header])
    return buffer.getvalue().encode("utf-8")


def mapper_for(session, org_id: uuid.UUID = ORG_ID) -> ContractLedgerMapper:
    return ContractLedgerMapper(session, org_id=org_id, site_id=None, as_of=AS_OF)


def dry_run_rows(session, rows: list[dict[str, str]], header: list[str] | None = None) -> dict:
    source = read_source(csv_bytes(rows, header), "upload.csv")
    return mapper_for(session).dry_run(source)


def count(session, model) -> int:
    session.rollback()
    return int(session.scalar(select(func.count()).select_from(model)) or 0)


# --- AC1: the member roster prerequisite --------------------------------


def test_prerequisite_missing_blocks_upload(session, client) -> None:  # noqa: ANN001
    seed_companies(session)
    session.commit()

    response = upload(client)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "PREREQUISITE_MISSING"
    assert "member_roster" in response.json()["error"]["message"]
    assert count(session, Contract) == 0
    assert count(session, ImportBatch) == 0
    assert count(session, ImportRow) == 0


def test_prerequisite_requires_committed_status(session, client) -> None:  # noqa: ANN001
    seed_companies(session)
    batch = seed_roster_batch(session, status="validating")
    session.commit()

    assert upload(client).json()["error"]["code"] == "PREREQUISITE_MISSING"

    batch.status = "committed"
    session.commit()

    response = upload(client)
    assert response.status_code == 200
    assert response.json()["summary"]["rows"] == 40


def test_prerequisite_checked_before_the_file_is_parsed(session, client) -> None:  # noqa: ANN001
    """AC1: no data row is read when the roster is missing - even a broken file."""
    response = upload(client, content=b"\xff\xfe\x00 not a csv", filename="broken.csv")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "PREREQUISITE_MISSING"


# --- AC2: company resolution never creates a company -------------------


def test_unmatched_company_marks_row_and_keeps_company_count(session, client) -> None:  # noqa: ANN001
    seed_all(session)
    before = count(session, Company)

    payload = csv_bytes([record(签约主体="上海云栖文化传播有限公司", 信用代码="")], header=HEADER)
    response = upload(client, content=payload, mode="commit", filename="one_row.csv")

    assert response.status_code == 201
    body = response.json()
    assert body["report"]["rows"][0]["action"] == "reject"
    assert body["report"]["rows"][0]["company_matched"] is False
    assert "COMPANY_UNMATCHED" in [issue["code"] for issue in body["report"]["rows"][0]["issues"]]
    assert count(session, Company) == before
    assert count(session, Contract) == 0


def test_company_resolved_by_credit_code_before_name(session) -> None:  # noqa: ANN001
    """Two companies share a name; the credit code decides which one is meant."""
    first = Company(org_id=ORG_ID, name="同名测试有限公司", match_key="同名测试有限公司",
                    credit_code="91000000MA0000001X")
    second = Company(org_id=ORG_ID, name="同名测试有限公司", match_key="同名测试有限公司",
                     credit_code="91000000MA0000002Y")
    session.add_all([first, second])
    seed_roster_batch(session)
    session.commit()

    report = dry_run_rows(
        session,
        [record(签约主体="同名测试有限公司", 信用代码=" 91000000ma0000002y ")],
    )

    assert report["rows"][0]["company_matched"] is True
    assert report["rows"][0]["issues"] == []


def test_company_resolved_by_match_key_without_credit_code(session) -> None:  # noqa: ANN001
    seed_all(session)

    report = dry_run_rows(session, [record(签约主体="上海云栖科技 有限公司", 信用代码="")])

    assert report["rows"][0]["company_matched"] is True
    assert report["rows"][0]["action"] == "create"


# --- contract number cleaning -------------------------------------------


def test_contract_no_is_folded_to_the_natural_key(session) -> None:  # noqa: ANN001
    seed_all(session)

    report = dry_run_rows(
        session,
        [
            record(合同编号="  mc-2025-0300  "),
            record(合同编号="ＭＣ－２０２５－０３０１"),
            record(合同编号="mc 2025 0302"),
        ],
    )

    assert [row["contract_no"] for row in report["rows"]] == [
        "MC-2025-0300",
        "MC-2025-0301",
        "MC20250302",
    ]


def test_contract_no_missing_is_error(session, client) -> None:  # noqa: ANN001
    seed_all(session)

    response = upload(client, content=csv_bytes([record(合同编号="   ")]), mode="commit", filename="x.csv")

    assert response.status_code == 201
    entry = response.json()["report"]["rows"][0]
    assert response.json()["status"] == "failed"  # nothing written, the batch says so
    assert entry["action"] == "reject"
    assert [issue["code"] for issue in entry["issues"]] == ["CONTRACT_NO_MISSING"]
    assert count(session, Contract) == 0


# --- AC3: tax rate forms ------------------------------------------------


@pytest.mark.parametrize(("raw", "expected"), [("6%", 600), ("0.06", 600), ("6", 600)])
def test_tax_rate_three_forms_all_give_600(raw: str, expected: int) -> None:
    assert cleaning.parse_tax_rate_bp(raw) == expected


def test_tax_rate_free_blank_and_invalid(session) -> None:  # noqa: ANN001
    assert cleaning.parse_tax_rate_bp("免税") == 0
    assert cleaning.parse_tax_rate_bp("  ") is None
    assert cleaning.parse_tax_rate_bp("6.5%") == 650
    with pytest.raises(cleaning.FieldParseError) as caught:
        cleaning.parse_tax_rate_bp("十三个点")
    assert caught.value.code == "TAX_RATE_INVALID"

    seed_all(session)
    report = dry_run_rows(session, [record(税率="十三个点")])
    entry = report["rows"][0]
    assert entry["action"] == "create"  # a bad tax rate does not destroy the contract
    assert entry["tax_rate_bp"] is None
    assert "TAX_RATE_INVALID" in [issue["code"] for issue in entry["issues"]]


def test_tax_rate_percent_beats_decimal() -> None:
    assert cleaning.parse_tax_rate_bp("0.6%") == 60
    assert cleaning.parse_tax_rate_bp("0.6") == 6000


# --- AC4: renewal chains ------------------------------------------------


def test_renewal_cycle_is_detected(session, client) -> None:  # noqa: ANN001
    seed_all(session)
    payload = csv_bytes(
        [
            record(合同编号="CYC-A", 续签自="CYC-B"),
            record(合同编号="CYC-B", 续签自="CYC-A"),
        ]
    )

    response = upload(client, content=payload, mode="commit", filename="cycle.csv")

    assert response.status_code == 201
    rows = response.json()["report"]["rows"]
    for entry in rows:
        assert entry["action"] == "reject"
        assert [issue["code"] for issue in entry["issues"]] == ["RENEWAL_CYCLE"]
    assert count(session, Contract) == 0


def test_renewal_self_reference_is_a_cycle(session) -> None:  # noqa: ANN001
    seed_all(session)

    report = dry_run_rows(session, [record(合同编号="SELF-1", 续签自="SELF-1")])

    assert report["rows"][0]["action"] == "reject"
    assert "RENEWAL_CYCLE" in [issue["code"] for issue in report["rows"][0]["issues"]]


def test_renewal_reference_missing_is_only_a_warning(session) -> None:  # noqa: ANN001
    seed_all(session)

    report = dry_run_rows(session, [record(合同编号="REN-1", 续签自="NOT-IN-FILE")])

    entry = report["rows"][0]
    assert entry["action"] == "create"
    assert entry["renewed_from"] == "NOT-IN-FILE"
    assert [issue["code"] for issue in entry["issues"]] == ["RENEWAL_REF_MISSING"]


def test_renewal_reference_to_an_already_imported_contract_links(session, client) -> None:  # noqa: ANN001
    seed_all(session)
    upload(client, content=csv_bytes([record(合同编号="OLD-2024", 合同状态="已到期")]),
           mode="commit", filename="first.csv")

    response = upload(
        client,
        content=csv_bytes([record(合同编号="NEW-2025", 续签自="OLD-2024")]),
        mode="commit",
        filename="second.csv",
    )

    entry = response.json()["report"]["rows"][0]
    assert entry["action"] == "create"
    assert entry["issues"] == []
    session.rollback()
    old_id = session.scalar(select(Contract.id).where(Contract.contract_no == "OLD-2024"))
    new_link = session.scalar(select(Contract.renewed_from_id).where(Contract.contract_no == "NEW-2025"))
    assert new_link == old_id


def test_renewal_chain_of_five_links_renewed_from(session, client) -> None:  # noqa: ANN001
    seed_all(session)
    chain = [
        record(合同编号=f"LINK-{index}", 续签自=f"LINK-{index - 1}" if index else "")
        for index in range(5)
    ]

    response = upload(client, content=csv_bytes(chain), mode="commit", filename="chain.csv")

    assert response.status_code == 201
    assert all(entry["action"] == "create" for entry in response.json()["report"]["rows"])
    session.rollback()
    links = dict(
        session.execute(select(Contract.contract_no, Contract.renewed_from_id)).all()
    )
    ids = {
        contract_no: session.scalar(select(Contract.id).where(Contract.contract_no == contract_no))
        for contract_no in links
    }
    assert links["LINK-0"] is None
    for index in range(1, 5):
        assert links[f"LINK-{index}"] == ids[f"LINK-{index - 1}"]


# --- AC5: the 40-row sample and its answer file -------------------------


def first_divergence(actual: dict, expected: dict) -> str:
    if actual.keys() != expected.keys():
        return f"top-level keys differ: {sorted(actual)} vs {sorted(expected)}"
    for key in expected:
        if key == "rows":
            continue
        if actual[key] != expected[key]:
            return f"{key}: {actual[key]!r} != {expected[key]!r}"
    for index, (left, right) in enumerate(zip(actual["rows"], expected["rows"], strict=False)):
        if left != right:
            return f"row #{index} (row_no {left['row_no']}): {left!r} != {right!r}"
    if len(actual["rows"]) != len(expected["rows"]):
        return f"row count {len(actual['rows'])} != {len(expected['rows'])}"
    return "no divergence"


def test_sample_matches_expected_file(session) -> None:  # noqa: ANN001
    seed_all(session)
    source = read_source(
        (SAMPLES / "contract_ledger_40.csv").read_bytes(), "contract_ledger_40.csv"
    )
    report = ContractLedgerMapper(session, org_id=ORG_ID, as_of=AS_OF).dry_run(source)
    expected = json.loads((SAMPLES / "expected_result.json").read_text(encoding="utf-8"))

    assert report == expected, first_divergence(report, expected)


def test_sample_reproduces_without_a_database() -> None:
    """The CLI path (fixture port) must produce the same answer file as PostgreSQL."""
    crm = InMemoryCrm.from_files(str(SAMPLES / "companies.csv"), str(SAMPLES / "staff.csv"))
    mapper = ContractLedgerMapper(None, org_id=ORG_ID, as_of=AS_OF, crm=crm)
    source = read_source(
        (SAMPLES / "contract_ledger_40.csv").read_bytes(), "contract_ledger_40.csv"
    )

    report = mapper.dry_run(source)
    expected = json.loads((SAMPLES / "expected_result.json").read_text(encoding="utf-8"))

    assert report == expected, first_divergence(report, expected)


def test_sample_dry_run_is_repeatable(session) -> None:  # noqa: ANN001
    seed_all(session)
    payload = (SAMPLES / "contract_ledger_40.csv").read_bytes()
    mapper = mapper_for(session)

    first = json.dumps(mapper.dry_run(read_source(payload, "contract_ledger_40.csv")), ensure_ascii=False)
    second = json.dumps(mapper.dry_run(read_source(payload, "contract_ledger_40.csv")), ensure_ascii=False)

    assert first == second


def test_sample_covers_five_types_and_three_bad_rows() -> None:
    expected = json.loads((SAMPLES / "expected_result.json").read_text(encoding="utf-8"))
    rows = expected["rows"]

    assert len(rows) == 40
    assert expected["summary"] == {
        "rows": 40,
        "create": 37,
        "update": 0,
        "reject": 3,
        "error_rows": 3,
        "warning_rows": 5,
        "issues": 8,
    }
    rejected = {
        row["contract_no"]: [issue["code"] for issue in row["issues"]]
        for row in rows
        if row["action"] == "reject"
    }
    assert rejected == {
        None: ["CONTRACT_NO_MISSING"],
        "MC-2026-0999": ["COMPANY_UNMATCHED"],
        "MC-2026-1000": ["DATE_ORDER"],
    }
    # five contract types are present in the source file
    with open(SAMPLES / "contract_ledger_40.csv", newline="", encoding="utf-8") as handle:
        types = {row["合同类型"] for row in csv.DictReader(handle)}
    assert types == {"会员服务", "工位租赁", "办公室租赁", "场地使用", "增值服务"}


# --- date and status rules ---------------------------------------------


def test_date_order_is_error(session, client) -> None:  # noqa: ANN001
    seed_all(session)

    response = upload(
        client,
        content=csv_bytes([record(开始日期="2026-06-01", 结束日期="2026-01-01", 合同状态="")]),
        mode="commit",
        filename="order.csv",
    )

    entry = response.json()["report"]["rows"][0]
    assert entry["action"] == "reject"
    assert [issue["code"] for issue in entry["issues"]] == ["DATE_ORDER"]
    assert count(session, Contract) == 0


def test_signed_after_end_warns(session) -> None:  # noqa: ANN001
    seed_all(session)

    rows = [record(签订日期="2026-02-01", 开始日期="2025-01-01", 结束日期="2026-01-31", 合同状态="已到期")]
    report = dry_run_rows(session, rows)
    entry = report["rows"][0]
    assert entry["action"] == "create"
    assert [issue["code"] for issue in entry["issues"]] == ["SIGNED_AFTER_END"]


def test_term_over_ten_years_warns(session) -> None:  # noqa: ANN001
    seed_all(session)

    report = dry_run_rows(session, [record(开始日期="2019-07-01", 结束日期="2031-06-30", 合同状态="履行中")])

    entry = report["rows"][0]
    assert entry["action"] == "create"
    assert [issue["code"] for issue in entry["issues"]] == ["TERM_TOO_LONG"]


@pytest.mark.parametrize(
    ("start", "end", "status", "derived"),
    [
        ("2027-01-01", "2028-01-01", "", "draft"),
        ("2025-01-01", "2027-01-01", "", "active"),
        ("2024-01-01", "2025-01-01", "", "expired"),
    ],
)
def test_status_derived_from_dates(start: str, end: str, status: str, derived: str) -> None:
    assert cleaning.derive_status(date.fromisoformat(start), date.fromisoformat(end), AS_OF) == derived


def test_status_date_conflict_warns(session) -> None:  # noqa: ANN001
    seed_all(session)

    report = dry_run_rows(
        session, [record(开始日期="2026-04-01", 结束日期="2026-10-09", 合同状态="履行中")]
    )

    entry = report["rows"][0]
    assert entry["action"] == "create"
    assert entry["status"] == "active"
    assert [issue["code"] for issue in entry["issues"]] == ["STATUS_DATE_CONFLICT"]


# --- money --------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "fen"),
    [
        ("￥120,000.00", 12_000_000),
        ("1200", 120_000),
        ("1,200.5", 120_050),
        ("９,８００．００", 980_000),
        ("88,000.00元", 8_800_000),
        ("", None),
    ],
)
def test_amount_forms(raw: str, fen: int | None) -> None:
    assert cleaning.parse_amount_fen(raw) == fen


def test_negative_amount_is_invalid(session) -> None:  # noqa: ANN001
    seed_all(session)

    report = dry_run_rows(session, [record(合同金额="(1,200.00)")])

    entry = report["rows"][0]
    assert entry["action"] == "reject"
    assert [issue["code"] for issue in entry["issues"]] == ["AMOUNT_INVALID"]


def test_amount_with_magnitude_unit_is_rejected(session) -> None:  # noqa: ANN001
    """'12万元' must not silently become 120000 fen (100 元)."""
    seed_all(session)

    report = dry_run_rows(session, [record(合同金额="12万元")])

    entry = report["rows"][0]
    assert entry["action"] == "reject"
    assert [issue["code"] for issue in entry["issues"]] == ["AMOUNT_INVALID"]
    assert entry["amount_fen"] is None


def test_deposit_invalid_is_error(session) -> None:  # noqa: ANN001
    seed_all(session)

    report = dry_run_rows(session, [record(押金="两个月租金")])

    entry = report["rows"][0]
    assert entry["action"] == "reject"
    assert [issue["code"] for issue in entry["issues"]] == ["DEPOSIT_INVALID"]


# --- natural key --------------------------------------------------------


def test_duplicate_natural_key_second_row_is_rejected(session) -> None:  # noqa: ANN001
    seed_all(session)

    report = dry_run_rows(
        session,
        [record(合同编号="DUP-1"), record(合同编号=" dup-1 ")],
    )

    assert report["rows"][0]["action"] == "create"
    assert report["rows"][1]["action"] == "reject"
    assert [issue["code"] for issue in report["rows"][1]["issues"]] == ["DUPLICATE_CONTRACT_NO"]


def test_commit_writes_batch_rows_and_contracts(session, client) -> None:  # noqa: ANN001
    seed_all(session)

    response = upload(client, mode="commit")

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "committed"
    session.rollback()
    batch = session.get(ImportBatch, uuid.UUID(body["batch_id"]))
    assert batch is not None
    assert (batch.row_count, batch.created_count, batch.rejected_count) == (40, 37, 3)
    assert count(session, Contract) == 37
    assert count(session, ImportRow) == 40


def test_commit_is_idempotent_by_natural_key(session, client) -> None:  # noqa: ANN001
    seed_all(session)

    first = upload(client, mode="commit").json()
    second = upload(client, mode="commit").json()

    assert first["report"]["summary"]["create"] == 37
    assert second["report"]["summary"] == {
        "rows": 40,
        "create": 0,
        "update": 37,
        "reject": 3,
        "error_rows": 3,
        "warning_rows": 5,
        "issues": 8,
    }
    assert count(session, Contract) == 37


def test_soft_deleted_contract_is_recreated(session, client) -> None:  # noqa: ANN001
    seed_all(session)
    upload(client, mode="commit")
    session.rollback()
    contract = session.scalar(select(Contract).where(Contract.contract_no == "MC-2023-0001"))
    assert contract is not None
    contract.deleted_at = func.now()
    session.commit()

    second = upload(client, mode="commit").json()

    assert second["report"]["summary"]["create"] == 1
    session.rollback()
    rows = session.scalars(select(Contract).where(Contract.contract_no == "MC-2023-0001")).all()
    assert len(rows) == 2  # one soft-deleted, one live


def test_tenant_isolation_of_company_lookup(session) -> None:  # noqa: ANN001
    seed_companies(session, org_id=OTHER_ORG_ID)
    seed_roster_batch(session)
    session.commit()

    report = dry_run_rows(session, [record(签约主体="上海云栖科技有限公司")])

    assert report["rows"][0]["company_matched"] is False
    assert [issue["code"] for issue in report["rows"][0]["issues"]] == ["COMPANY_UNMATCHED"]


def test_concurrent_imports_serialise_on_the_natural_key(session, engine) -> None:  # noqa: ANN001
    seed_all(session)
    payload = (SAMPLES / "contract_ledger_40.csv").read_bytes()
    results: list[dict] = []
    errors: list[Exception] = []

    def run() -> None:
        worker = session.__class__(bind=engine)
        try:
            mapper = ContractLedgerMapper(worker, org_id=ORG_ID, as_of=AS_OF)
            source = read_source(payload, "contract_ledger_40.csv")
            results.append(mapper.commit(source))
            worker.commit()
        except Exception as exc:  # pragma: no cover - the assertion reports it
            errors.append(exc)
            worker.rollback()
        finally:
            worker.close()

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    created = sorted(item["report"]["summary"]["create"] for item in results)
    assert created == [0, 37]  # one import creates, the other only updates
    assert count(session, Contract) == 37


# --- header resolution --------------------------------------------------


def test_every_alias_resolves_to_its_field() -> None:
    for field, names in aliases.ALIASES.items():
        for name in names:
            assert aliases.canonical_for(name) == field, (field, name)


def test_header_units_in_brackets_are_ignored() -> None:
    assert aliases.canonical_for("合同金额（元）") == "amount_fen"
    assert aliases.canonical_for("保证金(元)") == "deposit_fen"


def test_missing_contract_no_column_rejects_the_file(session, client) -> None:  # noqa: ANN001
    seed_all(session)
    header = [column for column in HEADER if column != "合同编号"]

    response = upload(client, content=csv_bytes([BASE_ROW], header=header), filename="no_key.csv")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "MISSING_REQUIRED_COLUMN"


def test_alias_sample_file_parses_end_to_end(session) -> None:  # noqa: ANN001
    seed_all(session)
    source = read_source(
        (SAMPLES / "contract_ledger_aliases.csv").read_bytes(), "contract_ledger_aliases.csv"
    )

    report = mapper_for(session).dry_run(source)

    assert report["headers"]["amount_fen"] == "合同金额(元)"
    assert [row["action"] for row in report["rows"]] == ["create", "reject", "create", "reject"]
    assert report["rows"][0]["amount_fen"] == 8_800_000
    assert {issue["code"] for issue in report["rows"][2]["issues"]} == {
        "CONTRACT_TYPE_UNKNOWN",
        "PAYMENT_CYCLE_UNKNOWN",
        "TAX_RATE_INVALID",
    }


def test_gbk_encoded_file_is_read(session) -> None:  # noqa: ANN001
    seed_all(session)
    payload = csv_bytes([record(合同编号="GBK-1")]).decode("utf-8").encode("gb18030")

    report = mapper_for(session).dry_run(read_source(payload, "gbk.csv"))

    assert report["rows"][0]["contract_no"] == "GBK-1"


def test_ignored_and_duplicated_columns_are_reported(session) -> None:  # noqa: ANN001
    seed_all(session)
    header = [*HEADER, "内部编号", "合同号"]
    row = {**BASE_ROW, "内部编号": "X-1", "合同号": "OTHER-1"}

    report = mapper_for(session).dry_run(read_source(csv_bytes([row], header), "extra.csv"))

    assert report["ignored_columns"] == ["内部编号"]
    assert report["duplicated_columns"] == ["合同号"]
    assert report["rows"][0]["contract_no"] == "C-001"
