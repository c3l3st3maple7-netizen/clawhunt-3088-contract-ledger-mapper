"""HTTP surface tests: limits, tenant scope, batch detail and company search."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select

from crm.models import Contract, ImportBatch
from tests.conftest import (
    ORG_ID,
    OTHER_ORG_ID,
    SAMPLES,
    seed_all,
    seed_companies,
    seed_roster_batch,
    upload,
)


def count(session, model) -> int:  # noqa: ANN001
    session.rollback()
    return int(session.scalar(select(func.count()).select_from(model)) or 0)


def test_dry_run_writes_nothing(session, client) -> None:  # noqa: ANN001
    seed_all(session)

    response = upload(client, mode="dry_run")

    assert response.status_code == 200
    assert response.json()["summary"]["create"] == 37
    assert count(session, ImportBatch) == 1  # only the roster batch
    assert count(session, Contract) == 0


def test_file_size_limit(session, client, monkeypatch) -> None:  # noqa: ANN001
    seed_all(session)
    monkeypatch.setenv("CONTRACT_LEDGER_MAX_BYTES", "120")

    response = upload(client)

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "FILE_TOO_LARGE"


def test_row_limit(session, client, monkeypatch) -> None:  # noqa: ANN001
    seed_all(session)
    monkeypatch.setenv("CONTRACT_LEDGER_MAX_ROWS", "10")

    response = upload(client)

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "ROW_LIMIT_EXCEEDED"


def test_empty_file(session, client) -> None:  # noqa: ANN001
    seed_all(session)

    response = upload(client, content=b"")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "EMPTY_FILE"


def test_undecodable_file(session, client) -> None:  # noqa: ANN001
    seed_all(session)

    response = upload(client, content=b"\xff\xff\xff")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "BAD_ENCODING"


def test_batch_detail_is_tenant_scoped(session, client) -> None:  # noqa: ANN001
    seed_all(session)
    body = upload(client, mode="commit").json()
    batch_id = body["batch_id"]

    own = client.get(f"/api/v1/orgs/{ORG_ID}/imports/{batch_id}")
    assert own.status_code == 200
    payload = own.json()
    assert payload["batch"]["created_count"] == 37
    assert len(payload["rows"]) == 40
    assert payload["rows"][0]["issues"] == []
    rejected = [row for row in payload["rows"] if row["action"] == "reject"]
    assert len(rejected) == 3

    # A caller scoped to another organisation cannot even ask about this one.
    forbidden = client.get(f"/api/v1/orgs/{OTHER_ORG_ID}/imports/{batch_id}")
    assert forbidden.status_code == 403

    # Scoped to that organisation, the batch simply does not exist here.
    other = client.get(
        f"/api/v1/orgs/{OTHER_ORG_ID}/imports/{batch_id}",
        headers={"X-Org-Id": str(OTHER_ORG_ID)},
    )
    assert other.status_code == 404


def test_org_header_is_required(session, client) -> None:  # noqa: ANN001
    seed_all(session)

    response = client.get(
        f"/api/v1/orgs/{ORG_ID}/imports/prerequisites", headers={"X-Org-Id": ""}
    )

    assert response.status_code == 400


def test_org_header_must_match_the_path(session, client) -> None:  # noqa: ANN001
    seed_all(session)

    response = client.get(
        f"/api/v1/orgs/{ORG_ID}/imports/prerequisites",
        headers={"X-Org-Id": str(OTHER_ORG_ID)},
    )

    assert response.status_code == 403

    bad = client.get(
        f"/api/v1/orgs/{ORG_ID}/imports/prerequisites", headers={"X-Org-Id": "not-a-uuid"}
    )
    assert bad.status_code == 403


def test_unknown_batch_is_404(session, client) -> None:  # noqa: ANN001
    seed_all(session)

    response = client.get(f"/api/v1/orgs/{ORG_ID}/imports/{uuid.uuid4()}")

    assert response.status_code == 404


def test_prerequisite_endpoint(session, client) -> None:  # noqa: ANN001
    seed_companies(session)
    batch = seed_roster_batch(session, status="validating")
    session.commit()

    before = client.get(f"/api/v1/orgs/{ORG_ID}/imports/prerequisites").json()
    assert before == {
        "source_type": "contract_ledger",
        "required_source": "member_roster",
        "ok": False,
        "batch_id": None,
    }

    batch.status = "committed"
    session.commit()
    after = client.get(f"/api/v1/orgs/{ORG_ID}/imports/prerequisites").json()
    assert after["ok"] is True
    assert after["batch_id"] == str(batch.id)


def test_company_search_by_name_and_credit_code(session, client) -> None:  # noqa: ANN001
    seed_all(session)

    response = client.get(f"/api/v1/orgs/{ORG_ID}/companies/search", params={"q": "云栖"})

    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["name"] for item in items] == ["上海云栖科技有限公司"]

    by_code = client.get(
        f"/api/v1/orgs/{ORG_ID}/companies/search", params={"q": "91310115MA1K3XQ01A"}
    )
    assert by_code.json()["items"][0]["name"] == "上海云栖科技有限公司"


def test_company_search_is_tenant_scoped_and_escapes_wildcards(session, client) -> None:  # noqa: ANN001
    seed_companies(session, org_id=OTHER_ORG_ID)
    session.commit()

    empty = client.get(f"/api/v1/orgs/{ORG_ID}/companies/search", params={"q": "云栖"})
    assert empty.json()["items"] == []

    wildcard = client.get(f"/api/v1/orgs/{ORG_ID}/companies/search", params={"q": "%%%'"})
    assert wildcard.status_code == 200
    assert isinstance(wildcard.json()["items"], list)


def test_healthz(client) -> None:  # noqa: ANN001
    assert client.get("/healthz").json() == {"status": "ok"}


def test_sample_file_is_the_documented_one() -> None:
    header = (SAMPLES / "contract_ledger_40.csv").read_text(encoding="utf-8").splitlines()[0]
    assert header.split(",")[0] == "合同号"
    assert len((SAMPLES / "contract_ledger_40.csv").read_text(encoding="utf-8").splitlines()) == 41
