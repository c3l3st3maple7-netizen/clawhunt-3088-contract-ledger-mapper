"""ContractLedgerMapper - historical contract ledger cleaning and import.

source_type=contract_ledger. A CSV/XLSX export is read header-first through the
alias table, every cell is cleaned by its own rule, companies are resolved against
existing master data (never created), and the renewal column is resolved in a
second pass once every row is known.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from crm import core
from crm.importers import aliases, cleaning, prerequisites
from crm.importers.crm_stub import CrmPort, DbCrm, InMemoryCrm
from crm.models.imports import ImportBatch, ImportRow

SOURCE_TYPE = "contract_ledger"

# Issue codes this mapper can emit. A row with an error is never written.
ISSUE_LEVELS: dict[str, str] = {
    "CONTRACT_NO_MISSING": "error",
    "COMPANY_UNMATCHED": "error",
    "DATE_ORDER": "error",
    "DATE_INVALID": "error",
    "AMOUNT_INVALID": "error",
    "DEPOSIT_INVALID": "error",
    "DUPLICATE_CONTRACT_NO": "error",
    "RENEWAL_CYCLE": "error",
    "RENEWAL_REF_MISSING": "warning",
    "SIGNED_AFTER_END": "warning",
    "TERM_TOO_LONG": "warning",
    "STATUS_DATE_CONFLICT": "warning",
    "STATUS_UNKNOWN": "warning",
    "CONTRACT_TYPE_UNKNOWN": "warning",
    "PAYMENT_CYCLE_UNKNOWN": "warning",
    "TAX_RATE_INVALID": "warning",
    "HANDLER_UNKNOWN": "warning",
    "COLUMN_COUNT_MISMATCH": "warning",
}
ERROR_CODES = frozenset(code for code, level in ISSUE_LEVELS.items() if level == "error")


@dataclass(frozen=True)
class Issue:
    code: str
    field: str
    message: str

    @property
    def level(self) -> str:
        return ISSUE_LEVELS[self.code]

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "level": self.level, "field": self.field, "message": self.message}


@dataclass
class ParsedRow:
    """One spreadsheet line after cleaning; `resolve` fills the references."""

    row_no: int
    raw: dict[str, str]
    contract_no: str | None = None
    title: str | None = None
    company_raw: str | None = None
    credit_code: str | None = None
    company_id: uuid.UUID | None = None
    contract_type: str | None = None
    signed_on: date | None = None
    start_on: date | None = None
    end_on: date | None = None
    amount_fen: int | None = None
    tax_rate_bp: int | None = None
    payment_cycle: str | None = None
    deposit_fen: int | None = None
    status: str | None = None
    renewal_source_no: str | None = None
    renewed_from_no: str | None = None
    renewed_from_id: uuid.UUID | None = None
    handler_raw: str | None = None
    handler_user_id: uuid.UUID | None = None
    remark: str | None = None
    issues: list[Issue] = field(default_factory=list)

    def add(self, code: str, field_name: str, message: str) -> None:
        self.issues.append(Issue(code=code, field=field_name, message=message))

    @property
    def has_error(self) -> bool:
        return any(issue.level == "error" for issue in self.issues)

    @property
    def sorted_issues(self) -> list[Issue]:
        return sorted(self.issues, key=lambda issue: (issue.code, issue.field))

    def report_fields(self) -> dict[str, Any]:
        return {
            "contract_no": self.contract_no,
            "company_matched": self.company_id is not None,
            "status": self.status,
            "amount_fen": self.amount_fen,
            "tax_rate_bp": self.tax_rate_bp,
            "payment_cycle": self.payment_cycle,
            "deposit_fen": self.deposit_fen,
            "renewed_from": self.renewed_from_no,
        }


@dataclass(frozen=True)
class CsvRecord:
    line_no: int
    values: dict[str, str]
    column_count_mismatch: bool = False


@dataclass
class SourceFile:
    """A parsed upload: resolved header map plus the raw canonical cells."""

    file_name: str
    sha256: str
    header_map: dict[str, str]
    ignored_columns: list[str]
    duplicated_columns: list[str]
    records: list[CsvRecord]


class SourceFileError(Exception):
    """The upload itself is unusable (before any row is interpreted)."""

    status_code = 400

    def __init__(self, code: str, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        if status_code is not None:
            self.status_code = status_code


def _safe_file_name(file_name: str) -> str:
    """Keep the display name only: no directory part, bounded length."""
    return file_name.replace("\\", "/").rsplit("/", 1)[-1][:120] or "upload.csv"


def read_source(data: bytes, file_name: str = "upload.csv") -> SourceFile:
    """Decode, resolve headers through the alias table, and keep line numbers."""
    file_name = _safe_file_name(file_name)
    if not data:
        raise SourceFileError("EMPTY_FILE", "上传文件为空")
    text: str | None = None
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise SourceFileError("BAD_ENCODING", "文件既不是 UTF-8 也不是 GB18030 编码")

    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = next(reader)
    except StopIteration as exc:
        raise SourceFileError("EMPTY_FILE", "上传文件没有表头") from exc
    if not any(cell.strip() for cell in header):
        raise SourceFileError("EMPTY_FILE", "上传文件没有表头")

    header_map, ignored, duplicated = aliases.resolve_headers(header)
    missing = aliases.missing_required(header_map)
    if missing:
        labels = "、".join(aliases.FIELD_LABELS[field] for field in missing)
        raise SourceFileError(
            "MISSING_REQUIRED_COLUMN",
            f"缺少必需列：{labels}（别名：{'/'.join(aliases.aliases_for(missing[0]))}）",
        )

    column_index = {canonical: header.index(column) for canonical, column in header_map.items()}
    records: list[CsvRecord] = []
    for raw_row in reader:
        if not any(cell.strip() for cell in raw_row):
            continue  # a blank separator line is not a data row
        values = {
            canonical: (raw_row[index] if index < len(raw_row) else "")
            for canonical, index in column_index.items()
        }
        records.append(
            CsvRecord(
                line_no=reader.line_num,
                values=values,
                column_count_mismatch=len(raw_row) != len(header),
            )
        )
    if len(records) > core.max_rows():
        raise SourceFileError(
            "ROW_LIMIT_EXCEEDED",
            f"数据行 {len(records)} 超过单次上限 {core.max_rows()}",
            status_code=413,
        )
    return SourceFile(
        file_name=file_name,
        sha256=hashlib.sha256(data).hexdigest(),
        header_map=header_map,
        ignored_columns=ignored,
        duplicated_columns=duplicated,
        records=records,
    )


class ContractLedgerMapper:
    """Parse -> resolve -> dry_run / commit for one uploaded ledger."""

    source_type = SOURCE_TYPE

    def __init__(
        self,
        session: Session | None,
        *,
        org_id: uuid.UUID,
        site_id: uuid.UUID | None = None,
        as_of: date | None = None,
        crm: CrmPort | None = None,
    ) -> None:
        self.session = session
        self.org_id = org_id
        self.site_id = site_id
        self.as_of = as_of or core.reference_date()
        if crm is not None:
            self.crm: CrmPort = crm
        elif session is not None:
            self.crm = DbCrm(session, org_id, site_id)
        else:
            raise ValueError("either a session or an explicit crm port is required")

    # --- prerequisites ----------------------------------------------------
    def check_prerequisites(self) -> uuid.UUID:
        if self.session is None:  # pragma: no cover - offline CLI is dry-run only
            raise RuntimeError("the member roster prerequisite needs a database session")
        batch = prerequisites.committed_roster_batch(self.session, self.org_id)
        return batch.id

    # --- parse ------------------------------------------------------------
    def parse(self, source: SourceFile) -> list[ParsedRow]:
        rows: list[ParsedRow] = []
        for record in source.records:
            rows.append(self._parse_row(record))
        return rows

    def _parse_row(self, record: CsvRecord) -> ParsedRow:
        values = record.values
        row = ParsedRow(row_no=record.line_no, raw=dict(values))

        if record.column_count_mismatch:
            row.add("COLUMN_COUNT_MISMATCH", "file", "该行列数与表头不一致，缺失单元格按空值处理")

        contract_no = cleaning.normalize_contract_no(values.get("contract_no"))
        if not contract_no:
            row.add("CONTRACT_NO_MISSING", "contract_no", "合同编号为空，无法建立自然键")
            row.contract_no = None
        else:
            row.contract_no = contract_no

        row.title = cleaning.clean_text(values.get("title"))
        row.company_raw = cleaning.clean_text(values.get("company"))
        row.credit_code = cleaning.normalize_credit_code(values.get("credit_code"))
        row.remark = cleaning.clean_text(values.get("remark"))
        row.handler_raw = cleaning.clean_text(values.get("handler"))
        row.renewal_source_no = cleaning.normalize_contract_no(values.get("renewal_source_no")) or None

        try:
            row.contract_type = cleaning.parse_contract_type(values.get("contract_type"))
        except cleaning.FieldParseError as exc:
            row.add(exc.code, "contract_type", exc.message)
            row.contract_type = "other"

        for field_name in ("signed_on", "start_on", "end_on"):
            try:
                setattr(row, field_name, cleaning.parse_date(values.get(field_name)))
            except cleaning.FieldParseError as exc:
                row.add(exc.code, field_name, exc.message)

        try:
            row.amount_fen = cleaning.parse_amount_fen(values.get("amount_fen"))
        except cleaning.FieldParseError as exc:
            row.add(exc.code, "amount_fen", exc.message)

        try:
            row.deposit_fen = cleaning.parse_deposit_fen(values.get("deposit_fen"))
        except cleaning.FieldParseError as exc:
            row.add("DEPOSIT_INVALID", "deposit_fen", exc.message)

        try:
            row.tax_rate_bp = cleaning.parse_tax_rate_bp(values.get("tax_rate_bp"))
        except cleaning.FieldParseError as exc:
            row.add(exc.code, "tax_rate_bp", exc.message)
            row.tax_rate_bp = None

        try:
            row.payment_cycle = cleaning.parse_payment_cycle(values.get("payment_cycle"))
        except cleaning.FieldParseError as exc:
            row.add(exc.code, "payment_cycle", exc.message)
            row.payment_cycle = None

        self._apply_dates_and_status(row, values.get("status"))
        return row

    def _apply_dates_and_status(self, row: ParsedRow, status_raw: str | None) -> None:
        if row.start_on and row.end_on and row.start_on > row.end_on:
            row.add(
                "DATE_ORDER",
                "start_on",
                f"开始日期 {row.start_on.isoformat()} 晚于结束日期 {row.end_on.isoformat()}",
            )
        if row.signed_on and row.end_on and row.signed_on > row.end_on:
            row.add(
                "SIGNED_AFTER_END",
                "signed_on",
                f"签订日期 {row.signed_on.isoformat()} 晚于结束日期 {row.end_on.isoformat()}",
            )
        if (
            row.start_on is not None
            and row.end_on is not None
            and cleaning.term_exceeds_years(row.start_on, row.end_on)
        ):
            row.add(
                "TERM_TOO_LONG",
                "end_on",
                f"期限超过 10 年：{row.start_on.isoformat()} ~ {row.end_on.isoformat()}",
            )

        explicit: str | None = None
        try:
            explicit = cleaning.parse_status(status_raw)
        except cleaning.FieldParseError as exc:
            row.add(exc.code, "status", exc.message)

        derived = cleaning.derive_status(row.start_on, row.end_on, self.as_of)
        if explicit is None:
            row.status = derived
            return
        row.status = explicit
        if cleaning.status_conflicts(explicit, derived):
            row.add(
                "STATUS_DATE_CONFLICT",
                "status",
                f"状态 {explicit} 与日期推导出的 {derived} 矛盾（参考日 {self.as_of.isoformat()}）",
            )

    # --- resolve ----------------------------------------------------------
    def resolve(self, rows: Sequence[ParsedRow]) -> list[ParsedRow]:
        """Attach company / handler ids and walk the renewal column."""
        first_by_no: dict[str, ParsedRow] = {}
        for row in rows:
            if not row.contract_no:
                continue
            if row.contract_no in first_by_no:
                first = first_by_no[row.contract_no]
                row.add(
                    "DUPLICATE_CONTRACT_NO",
                    "contract_no",
                    f"合同编号 {row.contract_no} 与第 {first.row_no} 行重复（自然键唯一）",
                )
                continue
            first_by_no[row.contract_no] = row

        for row in rows:
            if row.company_id is None:
                company_id = self.crm.find_company(
                    credit_code=row.credit_code, match_key=row.company_raw
                )
                if company_id is None:
                    shown = row.credit_code or row.company_raw or "(空)"
                    row.add(
                        "COMPANY_UNMATCHED",
                        "company",
                        f"签约主体未匹配到已有企业：{shown}（不自动新建企业）",
                    )
                else:
                    row.company_id = company_id
            if row.handler_raw:
                staff_id = self.crm.find_staff(employee_no=row.handler_raw, match_key=row.handler_raw)
                if staff_id is None:
                    row.add("HANDLER_UNKNOWN", "handler", f"经办人未找到：{row.handler_raw}")
                else:
                    row.handler_user_id = staff_id

        self._resolve_renewals(rows, first_by_no)
        return list(rows)

    def _resolve_renewals(
        self, rows: Sequence[ParsedRow], first_by_no: dict[str, ParsedRow]
    ) -> None:
        unresolved: list[ParsedRow] = []
        for row in rows:
            source_no = row.renewal_source_no
            if not source_no:
                continue
            row.renewed_from_no = source_no
            if row.contract_no is None:
                continue
            if source_no in first_by_no:
                continue
            unresolved.append(row)
        # A ledger may be split over months: a 续签自 pointing at a contract that is
        # already imported (but not in this file) is a link, not a missing reference.
        stored = self.crm.contract_ids({row.renewed_from_no for row in unresolved if row.renewed_from_no})
        for row in unresolved:
            source_no = row.renewed_from_no or ""
            if source_no in stored:
                row.renewed_from_id = stored[source_no]
                continue
            row.add(
                "RENEWAL_REF_MISSING",
                "renewal_source_no",
                f"续签自的原合同编号 {source_no} 不在本次台账中，也未在已有合同中找到",
            )
        self._mark_cycles(first_by_no)

    @staticmethod
    def _mark_cycles(first_by_no: dict[str, ParsedRow]) -> None:
        settled: set[str] = set()
        for start_no in first_by_no:
            if start_no in settled:
                continue
            path: list[str] = []
            position: dict[str, int] = {}
            current: str | None = start_no
            while current is not None and current in first_by_no:
                if current in position:
                    for node in path[position[current] :]:
                        first_by_no[node].add(
                            "RENEWAL_CYCLE",
                            "renewal_source_no",
                            f"续签链成环：{' → '.join([*path[position[current] :], current])}",
                        )
                    break
                position[current] = len(path)
                path.append(current)
                current = first_by_no[current].renewal_source_no
            settled.update(path)

    # --- dry run ----------------------------------------------------------
    def dry_run(self, source: SourceFile) -> dict[str, Any]:
        rows = self.resolve(self.parse(source))
        return self._build_report(source, rows)

    def _build_report(self, source: SourceFile, rows: Sequence[ParsedRow]) -> dict[str, Any]:
        candidates = [row.contract_no for row in rows if row.contract_no and not row.has_error]
        existing = self.crm.existing_contract_nos(candidates)
        reported: list[dict[str, Any]] = []
        counts = {"create": 0, "update": 0, "reject": 0}
        by_code: dict[str, int] = {}
        for row in rows:
            action = "reject" if row.has_error else ("update" if row.contract_no in existing else "create")
            counts[action] += 1
            for issue in row.issues:
                by_code[issue.code] = by_code.get(issue.code, 0) + 1
            reported.append({"row_no": row.row_no, "action": action, **row.report_fields(),
                             "issues": [issue.as_dict() for issue in row.sorted_issues]})
        return {
            "source_type": SOURCE_TYPE,
            "file": source.file_name,
            "sha256": source.sha256,
            "as_of": self.as_of.isoformat(),
            "headers": dict(sorted(source.header_map.items())),
            "ignored_columns": list(source.ignored_columns),
            "duplicated_columns": list(source.duplicated_columns),
            "summary": {
                "rows": len(rows),
                "create": counts["create"],
                "update": counts["update"],
                "reject": counts["reject"],
                "error_rows": sum(1 for row in rows if row.has_error),
                "warning_rows": sum(1 for row in rows if row.issues and not row.has_error),
                "issues": sum(len(row.issues) for row in rows),
            },
            "by_code": dict(sorted(by_code.items())),
            "rows": reported,
        }

    # --- commit -----------------------------------------------------------
    def commit(self, source: SourceFile, *, created_by: str | None = None) -> dict[str, Any]:
        if self.session is None:  # pragma: no cover - offline port is dry run only
            raise RuntimeError("commit needs a database session")
        self.check_prerequisites()
        # Two imports for the same organisation must not race on the natural key.
        self.session.execute(select(func.pg_advisory_xact_lock(func.hashtext(str(self.org_id)))))

        rows = self.resolve(self.parse(source))
        report = self._build_report(source, rows)
        actions = {entry["row_no"]: entry["action"] for entry in report["rows"]}

        create_rows = [row for row in rows if actions[row.row_no] == "create"]
        update_rows = [row for row in rows if actions[row.row_no] == "update"]

        batch = ImportBatch(
            org_id=self.org_id,
            site_id=self.site_id,
            source_type=SOURCE_TYPE,
            status="validating",
            file_name=source.file_name,
            file_sha256=source.sha256,
            header_map=source.header_map,
            row_count=len(rows),
            created_by=created_by,
        )
        self.session.add(batch)
        self.session.flush()

        created = self.crm.create_contracts(create_rows, created_by=created_by)
        updated = self.crm.update_contracts(update_rows, created_by=created_by)
        ids = self.crm.contract_ids([row.contract_no for row in rows if row.contract_no])
        links = {}
        for row in rows:
            if not row.contract_no or row.has_error or not row.renewed_from_no:
                continue
            if row.renewed_from_no == row.contract_no:
                continue
            source_id = ids.get(row.renewed_from_no) or row.renewed_from_id
            if source_id is not None:
                links[row.contract_no] = source_id
        if links:
            self.crm.set_renewal_links(links)

        for row in rows:
            self.session.add(
                ImportRow(
                    org_id=self.org_id,
                    site_id=self.site_id,
                    batch_id=batch.id,
                    row_no=row.row_no,
                    action=actions[row.row_no],
                    contract_no=row.contract_no,
                    contract_id=ids.get(row.contract_no or ""),
                    issues=[issue.as_dict() for issue in row.sorted_issues] or None,
                    raw=row.raw or None,
                    created_by=created_by,
                )
            )

        summary = report["summary"]
        batch.created_count = created
        batch.updated_count = updated
        batch.rejected_count = summary["reject"]
        batch.error_count = summary["error_rows"]
        batch.warning_count = summary["warning_rows"]
        batch.status = "committed" if created + updated else "failed"
        batch.committed_at = datetime.now(tz=UTC)
        self.session.flush()
        return {"batch_id": str(batch.id), "status": batch.status, "report": report}


# --- CLI ------------------------------------------------------------------


def _load_source(path: str) -> SourceFile:
    with open(path, "rb") as handle:
        return read_source(handle.read(), file_name=path.rsplit("/", 1)[-1])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ContractLedgerMapper dry run")
    parser.add_argument("csv", help="contract ledger CSV exported from the spreadsheet")
    parser.add_argument("--companies", help="fictional company fixture CSV (offline mode)")
    parser.add_argument("--staff", help="fictional staff fixture CSV (offline mode)")
    parser.add_argument("--as-of", dest="as_of", help="reference date YYYY-MM-DD for status derivation")
    parser.add_argument("--org", dest="org_id", help="organisation UUID (defaults to ORG_ID)")
    parser.add_argument("--out", help="write the report JSON here instead of stdout")
    args = parser.parse_args(argv)

    source = _load_source(args.csv)
    try:
        as_of = date.fromisoformat(args.as_of) if args.as_of else None
    except ValueError:
        parser.error("--as-of must be YYYY-MM-DD")
    try:
        org_id = uuid.UUID(args.org_id) if args.org_id else core.env_uuid("ORG_ID")
    except ValueError:
        parser.error("--org must be a UUID")
    if org_id is None:
        org_id = uuid.uuid5(core.ID_NAMESPACE, "offline-org")

    if args.companies:
        crm: CrmPort = InMemoryCrm.from_files(args.companies, args.staff)
        mapper = ContractLedgerMapper(None, org_id=org_id, as_of=as_of, crm=crm)
        report: dict[str, Any] = mapper.dry_run(source)
    else:
        session = core.get_session_factory()()
        try:
            mapper = ContractLedgerMapper(session, org_id=org_id, as_of=as_of)
            report = mapper.dry_run(source)
        finally:
            session.close()

    payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(payload)
    else:
        sys.stdout.write(payload)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
