"""End to end through the HTTP API with the offline engine."""
import csv
import io

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path))


def add_and_read(c, sid):
    r = c.post(f"/api/samples/{sid}?who=Tester")
    assert r.status_code == 200, r.text
    iid = r.json()["id"]
    assert r.json()["status"] == "New"
    r = c.post(f"/api/invoices/{iid}/read?engine=offline")
    assert r.status_code == 200, r.text
    return iid, r.json()


def test_clean_invoice_flow(client):
    iid, inv = add_and_read(client, "inv01")
    assert inv["status"] == "Read"
    assert client.get(f"/api/invoices/{iid}/page/1.png").status_code == 200
    # nothing exported before approval
    assert client.get("/api/export.json").json() == []
    # a name is required
    assert client.post(f"/api/invoices/{iid}/approve", json={"entry": inv["entry"], "who": ""}).status_code == 400
    r = client.post(f"/api/invoices/{iid}/approve", json={"entry": inv["entry"], "who": "Tester"})
    assert r.status_code == 200, r.text
    assert r.json()["changed_fields"] == []
    rows = client.get("/api/export.json").json()
    assert len(rows) == 1 and rows[0]["approved_by"] == "Tester" and rows[0]["total"] == 23576.4
    lines = list(csv.DictReader(io.StringIO(client.get("/api/export.csv").text)))
    assert len(lines) == 4 and lines[0]["invoice_number"] == "BOS/26-27/0412"
    assert client.post(f"/api/invoices/{iid}/approve", json={"entry": inv["entry"], "who": "Tester"}).status_code == 409


def test_flags_need_acknowledgement_and_edits_are_audited(client):
    iid, inv = add_and_read(client, "inv07")  # printed total is 1,000 too high
    assert inv["status"] == "Needs review"
    assert "total" in inv["checks"]["flags"]
    entry = dict(inv["entry"])
    r = client.post(f"/api/invoices/{iid}/approve", json={"entry": entry, "who": "Tester"})
    assert r.status_code == 409 and r.json()["needs_ack"]
    assert client.get("/api/export.json").json() == []
    # the person corrects the total; live check passes
    entry["total"] = 109504.0
    ck = client.post(f"/api/invoices/{iid}/check", json={"entry": entry}).json()
    assert "total_matches" not in ck["failed"]
    r = client.post(f"/api/invoices/{iid}/approve", json={"entry": entry, "who": "Tester"})
    assert r.status_code == 200, r.text
    assert r.json()["changed_fields"] == ["total"]
    audit = client.get(f"/api/invoices/{iid}").json()["audit"]
    last = audit[-1]
    assert last["action"] == "approved" and last["who"] == "Tester"
    assert last["detail"]["changed_by_hand"]["total"] == {"from": 110504.0, "to": 109504.0}


def test_duplicate_is_caught(client):
    add_and_read(client, "inv01")
    iid, inv = add_and_read(client, "inv12")
    assert "duplicate" in inv["checks"]["failed"]


def test_send_back_is_not_exported(client):
    iid, inv = add_and_read(client, "inv02")
    r = client.post(f"/api/invoices/{iid}/send-back", json={"who": "Tester", "note": "Wrong PO"})
    assert r.status_code == 200
    assert client.get(f"/api/invoices/{iid}").json()["status"] == "Sent back"
    assert client.get("/api/export.json").json() == []


def test_upload_rejects_other_files(client):
    r = client.post("/api/invoices", files={"file": ("notes.txt", b"hello", "text/plain")})
    assert r.status_code == 400


def test_list_counts(client):
    add_and_read(client, "inv01")
    body = client.get("/api/invoices").json()
    assert body["counts"]["Read"] == 1 and len(body["invoices"]) == 1
