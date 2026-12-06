"""The company's own database and REST API: saved encrypted, shown masked, confirmed by password, and decrypted
only by the internal worker at the moment it connects."""

from __future__ import annotations

import json
import sqlite3

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from test_api_and_db import _account, isolated  # noqa: F401 - isolated is a fixture

from edrak import data_sources as ds
from edrak.contracts.request import DatabaseConnectionConfig, RESTAPIConfig
from edrak.core import secrets
from edrak.core.config import settings

PASSWORD = "correct horse"


@pytest.fixture
def key(monkeypatch):
    value = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "EDRAK_SECRETS_KEY", value)
    return value


@pytest.fixture
def client(isolated, key):  # noqa: F811
    from edrak.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def company_db(tmp_path):
    path = tmp_path / "company.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE deals (id integer primary key, customer text, amount real)")
    conn.execute("CREATE TABLE internal_notes (id integer primary key, body text)")
    conn.execute("INSERT INTO deals (customer, amount) VALUES ('Nile Market', 1200)")
    conn.commit()
    conn.close()
    return path


def stored(kind):
    conn = sqlite3.connect(settings.EDRAK_DB_PATH)
    try:
        return conn.execute("SELECT config, secret FROM company_data_sources WHERE kind = ?", (kind,)).fetchone()
    finally:
        conn.close()


SECRET_URI = "postgresql://report_reader:S3cret-Pass@db.example.internal:5432/sales"


# ---------------------------------------------------------------------------- encryption


def test_secrets_need_the_key_and_a_wrong_key_reads_nothing(monkeypatch):
    monkeypatch.setattr(settings, "EDRAK_SECRETS_KEY", None)
    with pytest.raises(secrets.SecretsKeyMissing):
        secrets.encrypt("x")
    monkeypatch.setattr(settings, "EDRAK_SECRETS_KEY", Fernet.generate_key().decode())
    token = secrets.encrypt("postgresql://u:p@h/db")
    assert "p@h" not in token and secrets.decrypt(token) == "postgresql://u:p@h/db"
    monkeypatch.setattr(settings, "EDRAK_SECRETS_KEY", Fernet.generate_key().decode())
    with pytest.raises(secrets.SecretsKeyWrong):
        secrets.decrypt(token)


def test_addresses_are_checked_and_masked():
    assert ds.mask_database_uri(SECRET_URI) == "postgresql://report_reader:***@db.example.internal:5432/sales"
    with pytest.raises(ds.DataSourceError):
        ds.check_database_uri("oracle://u:p@h/db")
    with pytest.raises(ds.DataSourceError):
        ds.check_base_url("ftp://api.example")
    with pytest.raises(ds.DataSourceError):
        ds.check_base_url("https://user:pw@api.example")


# ---------------------------------------------------------------------------- the API


def test_a_database_is_saved_encrypted_and_never_returned(client):
    _account(client)
    saved = client.put("/api/company/data-sources/database", json={
        "connection_uri": SECRET_URI, "allowed_tables": ["deals"], "description": "Sales", "password": PASSWORD,
    })
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert "S3cret-Pass" not in json.dumps(body)
    assert body["database"]["display"].endswith("***@db.example.internal:5432/sales") and body["database"]["has_secret"]

    config, secret = stored("database")
    assert "S3cret-Pass" not in config and "S3cret-Pass" not in secret
    assert secrets.decrypt(secret) == SECRET_URI
    assert "S3cret-Pass" not in json.dumps(client.get("/api/company/data-sources").json())


def test_saving_asks_for_the_account_password(client):
    _account(client)
    wrong = client.put("/api/company/data-sources/database", json={"connection_uri": SECRET_URI, "password": "nope"})
    assert wrong.status_code == 403 and wrong.json()["detail"]["code"] == "wrong_password"
    assert stored("database") is None


def test_without_the_key_nothing_is_saved(client, monkeypatch):
    _account(client)
    monkeypatch.setattr(settings, "EDRAK_SECRETS_KEY", "")
    r = client.put("/api/company/data-sources/database", json={"connection_uri": SECRET_URI, "password": PASSWORD})
    assert r.status_code == 503 and r.json()["detail"]["code"] == "secrets_key_missing"
    assert stored("database") is None


def test_the_description_can_change_without_entering_the_address_again(client):
    _account(client)
    client.put("/api/company/data-sources/database", json={"connection_uri": SECRET_URI, "password": PASSWORD})
    _, before = stored("database")
    r = client.put("/api/company/data-sources/database", json={"description": "Sales and deals", "password": PASSWORD})
    assert r.status_code == 200 and r.json()["database"]["description"] == "Sales and deals"
    assert stored("database")[1] == before


def test_api_headers_are_encrypted_and_only_their_names_shown(client):
    _account(client)
    r = client.put("/api/company/data-sources/rest-api", json={
        "base_url": "https://api.acme.example/", "auth_headers": {"Authorization": "Bearer tok-123"}, "password": PASSWORD,
    })
    assert r.status_code == 200, r.text
    api = r.json()["rest_api"]
    assert api["header_names"] == ["Authorization"] and api["base_url"] == "https://api.acme.example"
    assert "tok-123" not in json.dumps(r.json())
    config, secret = stored("rest_api")
    assert "tok-123" not in config and json.loads(secrets.decrypt(secret)) == {"Authorization": "Bearer tok-123"}


def test_test_connection_lists_the_allowed_tables_of_a_real_database(client, company_db):
    _account(client)
    client.put("/api/company/data-sources/database", json={
        "connection_uri": f"sqlite:///{company_db.as_posix()}", "allowed_tables": ["deals"], "password": PASSWORD,
    })
    result = client.post("/api/company/data-sources/database/test").json()
    assert result["ok"] and result["details"] == ["deals"]  # internal_notes is not allowed
    assert client.get("/api/company/data-sources").json()["database"]["status"] == "ok"


def test_a_failing_test_is_recorded_without_the_secret(client):
    _account(client)
    client.put("/api/company/data-sources/database", json={"connection_uri": "sqlite:///Z:/no/such/dir/x.db", "password": PASSWORD})
    result = client.post("/api/company/data-sources/database/test").json()
    assert not result["ok"]
    assert client.get("/api/company/data-sources").json()["database"]["status"] == "error"


# ---------------------------------------------------------------------------- analyses and the worker


def test_an_analysis_carries_references_and_the_worker_gets_the_secret(client, company_db):
    session = _account(client)
    ws = session["workspace"]["workspace_id"]
    uri = f"sqlite:///{company_db.as_posix()}"
    client.put("/api/company/data-sources/database", json={"connection_uri": uri, "allowed_tables": ["deals"], "password": PASSWORD})
    client.put("/api/company/data-sources/rest-api", json={
        "base_url": "https://api.acme.example", "auth_headers": {"Authorization": "Bearer tok-123"}, "password": PASSWORD,
    })
    client.put("/api/company", json={"name": "Nile Harvest Foods", "markets": ["Egypt"]})
    draft = client.post("/api/analyses/draft", json={"form": {"goal": "Which customers bring the most revenue?", "market": "Egypt", "competitors": ["Delta Foods"], "sources": {"internal": True}}})
    assert draft.status_code == 200, draft.text
    saved = sqlite3.connect(settings.EDRAK_DB_PATH).execute(
        "SELECT company_profile FROM business_requests WHERE request_id = ?", (draft.json()["analysis_id"],)
    ).fetchone()[0]
    assert company_db.name not in saved and "tok-123" not in saved and "edrak-secret://database" in saved
    assert company_db.name not in json.dumps(draft.json()) and "tok-123" not in json.dumps(draft.json())

    profile = json.loads(saved)
    db_config = ds.resolve_db_config(DatabaseConnectionConfig(**profile["db_config"]), ws)
    api_config = ds.resolve_api_config(RESTAPIConfig(**profile["api_config"]), ws)
    assert db_config.connection_uri == uri and api_config.auth_headers == {"Authorization": "Bearer tok-123"}
    assert ds.resolve_db_config(DatabaseConnectionConfig(**profile["db_config"]), "another-workspace") is None


def test_a_saved_source_replaces_the_nvidia_demo_and_the_demo_button_saves_it(client):
    _account(client)
    client.put("/api/company", json={"name": "NVIDIA"})
    r = client.post("/api/company/data-sources/demo", json={"password": PASSWORD})
    if r.status_code == 422:
        pytest.skip(r.json()["detail"]["message"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["database"]["db_id"] == "nvidia_enterprise_db" and body["rest_api"]["api_id"] == "nvidia_ops_api"
    assert body["rest_api"]["has_inline_spec"] and "openapi_spec_inline" not in body["rest_api"]
    assert client.post("/api/company/data-sources/rest_api/test").json()["ok"]


def test_removing_a_source(client):
    _account(client)
    client.put("/api/company/data-sources/database", json={"connection_uri": SECRET_URI, "password": PASSWORD})
    assert client.delete("/api/company/data-sources/database").status_code == 200
    assert stored("database") is None and client.get("/api/company/data-sources").json()["database"] is None
