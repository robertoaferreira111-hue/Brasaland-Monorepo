"""Incident routes against the real Brasaland CSV."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.incidents import default_csv_path, get_incident_record, read_incident_csv, seed_incidents
from app.main import app

CSV_FIELDS = (
    "incident_id",
    "date",
    "location_id",
    "category",
    "description",
    "status",
    "customer_id",
    "satisfaction_score",
    "reporter_id",
)


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "suppliers.json"
    monkeypatch.setattr("app.database.DEFAULT_DB_PATH", path)
    return path


@pytest.fixture
def client(db_path: Path):
    seed_incidents(db_path)
    with TestClient(app) as test_client:
        registered = test_client.post(
            "/users",
            json={"email": "staff@brasaland.com", "password": "secret-pass"},
        )
        assert registered.status_code == 201
        login = test_client.post(
            "/auth/login",
            json={"email": "staff@brasaland.com", "password": "secret-pass"},
        )
        assert login.status_code == 200
        test_client.headers.update(
            {"Authorization": f"Bearer {login.json()['access_token']}"}
        )
        yield test_client


def _csv_by_id() -> dict[str, dict]:
    return {record.incident_id: record.model_dump(mode="json") for record in read_incident_csv()}


def test_incident_routes_require_a_staff_token(db_path: Path):
    seed_incidents(db_path)
    with TestClient(app) as anonymous:
        listed = anonymous.get("/api/incidents")
        single = anonymous.get("/api/incidents/BRS-000001")
        created = anonymous.post("/api/incidents", json=_create_body())
        changed = anonymous.patch(
            "/api/incidents/BRS-000001/status",
            json={"status": "CLOSED"},
        )
    assert listed.status_code == 401
    assert listed.json()["detail"] == "Not authenticated"
    assert single.status_code == 401
    assert created.status_code == 401
    assert changed.status_code == 401


def test_list_returns_every_csv_row(client: TestClient):
    response = client.get("/api/incidents")
    assert response.status_code == 200
    body = response.json()
    expected = _csv_by_id()
    assert [row["incident_id"] for row in body] == list(expected)
    assert set(body[0]) == set(CSV_FIELDS)
    assert body[0] == expected["BRS-000001"]


def test_filters_match_the_csv(client: TestClient):
    records = list(_csv_by_id().values())
    listed = client.get("/api/incidents", params={"status": "OPEN", "category": "STAFF"})
    assert listed.status_code == 200
    assert listed.json() == [
        row for row in records if row["status"] == "OPEN" and row["category"] == "STAFF"
    ]


def test_status_filter_and_unknown_status(client: TestClient):
    records = list(_csv_by_id().values())
    opened = client.get("/api/incidents", params={"status": "OPEN"})
    assert opened.status_code == 200
    assert [row["incident_id"] for row in opened.json()] == [
        row["incident_id"] for row in records if row["status"] == "OPEN"
    ]
    rejected = client.get("/api/incidents", params={"status": "pending"})
    assert rejected.status_code == 422


def test_single_incident_and_missing(client: TestClient):
    expected = _csv_by_id()
    found = client.get("/api/incidents/BRS-000001")
    assert found.status_code == 200
    assert found.json() == expected["BRS-000001"]
    missing = client.get("/api/incidents/BRS-999999")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Incident not found"


def test_blank_csv_cells_stay_null_and_the_row_is_kept(client: TestClient):
    expected = _csv_by_id()
    assert expected["BRS-000044"]["location_id"] is None
    assert expected["BRS-000049"]["category"] is None
    assert expected["BRS-000079"]["description"] is None
    assert expected["BRS-000086"]["status"] == "CLOSED"
    assert expected["BRS-000086"]["satisfaction_score"] is None
    for incident_id in ("BRS-000044", "BRS-000049", "BRS-000079", "BRS-000086"):
        response = client.get(f"/api/incidents/{incident_id}")
        assert response.status_code == 200
        assert response.json() == expected[incident_id]


def test_seed_is_idempotent_and_in_process_read_matches(db_path: Path):
    first = seed_incidents(db_path)
    second = seed_incidents(db_path)
    assert first.inserted == first.total == 100
    assert second.inserted == 0
    assert second.total == 100
    assert get_incident_record("BRS-000001").model_dump(mode="json") == _csv_by_id()[
        "BRS-000001"
    ]
    assert get_incident_record("BRS-999999") is None


def test_csv_path_follows_brasaland_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("BRASALAND_ROOT", str(tmp_path))
    assert default_csv_path() == tmp_path / "data" / "raw" / "incidents-brasaland.csv"


def test_openapi_lists_the_approved_incident_routes(client: TestClient):
    document = client.get("/openapi.json")
    assert document.status_code == 200
    paths = document.json()["paths"]
    assert set(paths["/api/incidents"]) == {"get", "post"}
    assert set(paths["/api/incidents/{incident_id}"]) == {"get"}
    assert set(paths["/api/incidents/{incident_id}/status"]) == {"patch"}


def test_create_assigns_the_next_id_and_open_status(client: TestClient):
    created = client.post("/api/incidents", json=_create_body())
    assert created.status_code == 201
    body = created.json()
    expected_id = _next_csv_id()
    assert body["incident_id"] == expected_id
    assert body["status"] == "OPEN"
    assert body["satisfaction_score"] is None
    assert body["customer_id"] is None
    assert body["location_id"] == "FLA-03"
    assert body["category"] == "EQUIPMENT"
    assert body["reporter_id"] == "MGR-02"
    stored = client.get(f"/api/incidents/{expected_id}")
    assert stored.status_code == 200
    assert stored.json() == body

    with_customer = client.post(
        "/api/incidents",
        json={**_create_body(), "customer_id": "CLI-100001"},
    )
    assert with_customer.status_code == 201
    assert with_customer.json()["incident_id"] == _id_after(expected_id)
    assert with_customer.json()["customer_id"] == "CLI-100001"
    assert with_customer.json()["status"] == "OPEN"


def test_create_rejects_server_owned_fields(client: TestClient):
    for extra in (
        {"incident_id": "BRS-000200"},
        {"status": "CLOSED"},
        {"satisfaction_score": 5},
    ):
        rejected = client.post("/api/incidents", json={**_create_body(), **extra})
        assert rejected.status_code == 422
    missing = client.post(
        "/api/incidents",
        json={key: value for key, value in _create_body().items() if key != "reporter_id"},
    )
    assert missing.status_code == 422
    assert client.get("/api/incidents/BRS-000200").status_code == 404


def test_status_change_allows_only_open_to_closed_or_discarded(client: TestClient):
    created = client.post("/api/incidents", json=_create_body())
    incident_id = created.json()["incident_id"]
    same = client.patch(f"/api/incidents/{incident_id}/status", json={"status": "OPEN"})
    assert same.status_code == 409
    assert same.json()["detail"] == "Illegal transition from OPEN to OPEN."

    closed = client.patch(f"/api/incidents/{incident_id}/status", json={"status": "CLOSED"})
    assert closed.status_code == 200
    assert closed.json()["status"] == "CLOSED"
    assert closed.json()["description"] == _create_body()["description"]

    reopened = client.patch(f"/api/incidents/{incident_id}/status", json={"status": "OPEN"})
    assert reopened.status_code == 409
    assert reopened.json()["detail"] == "Illegal transition from CLOSED to OPEN."
    discarded = client.patch(
        f"/api/incidents/{incident_id}/status",
        json={"status": "DISCARDED"},
    )
    assert discarded.status_code == 409
    assert discarded.json()["detail"] == "Illegal transition from CLOSED to DISCARDED."

    second = client.post("/api/incidents", json=_create_body())
    second_id = second.json()["incident_id"]
    dropped = client.patch(
        f"/api/incidents/{second_id}/status",
        json={"status": "DISCARDED"},
    )
    assert dropped.status_code == 200
    assert dropped.json()["status"] == "DISCARDED"
    revived = client.patch(f"/api/incidents/{second_id}/status", json={"status": "OPEN"})
    assert revived.status_code == 409
    assert revived.json()["detail"] == "Illegal transition from DISCARDED to OPEN."

    missing = client.patch("/api/incidents/BRS-999999/status", json={"status": "CLOSED"})
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Incident not found"
    unknown = client.patch(f"/api/incidents/{second_id}/status", json={"status": "pending"})
    assert unknown.status_code == 422
    extra = client.patch(
        f"/api/incidents/{second_id}/status",
        json={"status": "CLOSED", "description": "changed"},
    )
    assert extra.status_code == 422


def _create_body() -> dict[str, str]:
    return {
        "date": "2026-11-30",
        "location_id": "FLA-03",
        "category": "EQUIPMENT",
        "description": "Oven thermostat failed during service",
        "reporter_id": "MGR-02",
    }


def _next_csv_id() -> str:
    numbers = [int(incident_id.split("-")[1]) for incident_id in _csv_by_id()]
    return f"BRS-{max(numbers) + 1:06d}"


def _id_after(incident_id: str) -> str:
    match = re.fullmatch(r"BRS-(\d{6})", incident_id)
    assert match is not None
    return f"BRS-{int(match.group(1)) + 1:06d}"
