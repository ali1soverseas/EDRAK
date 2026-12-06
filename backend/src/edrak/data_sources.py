"""The company's own data sources: one database and one REST API per workspace, read by the internal worker.

Secrets never travel with an analysis. The database address and the API's auth headers are stored encrypted
(edrak/core/secrets.py, key EDRAK_SECRETS_KEY in .env). What an analysis saves (its request, its plan, run
checkpoints, the graph, the browser) carries only a reference, ``edrak-secret://<kind>``. The internal worker
swaps the reference for the real value at the moment it connects (`resolve_db_config`, `resolve_api_config`)
and the value lives in memory for that call only.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

import aiosqlite

from edrak.contracts.request import DatabaseConnectionConfig, RESTAPIConfig
from edrak.core import secrets
from edrak.db.util import dumps, fetch_all, loads

logger = logging.getLogger(__name__)

DATABASE = "database"
REST_API = "rest_api"
KINDS = (DATABASE, REST_API)
SECRET_REF = "edrak-secret://"
SECRET_HEADER = "X-Edrak-Secret"  # the one header an analysis carries in place of the real auth headers
COMPANY_DB_ID = "company_db"
COMPANY_API_ID = "company_api"

# sqlalchemy drivers a company database may use. Anything else is refused before a connection is tried.
ALLOWED_DRIVERS = ("sqlite", "postgresql", "postgresql+psycopg2", "postgresql+psycopg", "mysql", "mysql+pymysql")

REPO_ROOT = Path(__file__).resolve().parents[3]
MOCK_DIR = REPO_ROOT / "mock_services" / "nvidia"
DEMO_DB_ID, DEMO_API_ID = "nvidia_enterprise_db", "nvidia_ops_api"  # the NVIDIA mock, offered as an example


class DataSourceError(ValueError):
    """Input that cannot be saved; the message is for the person."""


@dataclass
class TestResult:
    ok: bool
    message: str
    details: list[str]


# ----------------------------------------------------------------------------- checking input


def check_database_uri(uri: str) -> str:
    """The address, stripped, when its driver is allowed. Raises DataSourceError otherwise."""
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ArgumentError

    uri = (uri or "").strip()
    if not uri:
        raise DataSourceError("Enter the database address.")
    try:
        url = make_url(uri)
    except ArgumentError as exc:
        raise DataSourceError("That is not a database address, e.g. postgresql://user:password@host:5432/name.") from exc
    if url.drivername not in ALLOWED_DRIVERS:
        raise DataSourceError(f"Only these databases are supported: {', '.join(ALLOWED_DRIVERS)}.")
    return uri


def mask_database_uri(uri: str) -> str:
    """The address with its password hidden, to show on screen."""
    from sqlalchemy.engine import make_url

    try:
        url = make_url(uri)
        if url.drivername.startswith("sqlite"):
            return uri  # a file path: no password to hide, and shown unencoded
        return url.render_as_string(hide_password=True)
    except Exception:  # noqa: BLE001 - never show an address that could not be parsed
        return "••••"


def check_base_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise DataSourceError("The API base URL must start with http:// or https://.")
    if parts.username or parts.password:
        raise DataSourceError("Put credentials in the auth headers, not in the base URL.")
    return url


def check_headers(headers: dict[str, Any]) -> dict[str, str]:
    clean = {str(k).strip(): str(v).strip() for k, v in (headers or {}).items() if str(k).strip()}
    if any("\n" in k or "\n" in v or ":" in k for k, v in clean.items()):
        raise DataSourceError("An auth header name or value is not valid.")
    return clean


# ----------------------------------------------------------------------------- storage


async def _row(db: aiosqlite.Connection, workspace_id: str, kind: str) -> Optional[dict[str, Any]]:
    rows = await fetch_all(
        db, "SELECT * FROM company_data_sources WHERE workspace_id = ? AND kind = ?", (workspace_id, kind)
    )
    if not rows:
        return None
    row = rows[0]
    row["config"] = loads(row["config"], {})
    return row


async def _upsert(
    db: aiosqlite.Connection, workspace_id: str, kind: str, config: dict[str, Any], secret: Optional[str],
    user_id: Optional[str], keep_secret: bool,
) -> None:
    await db.execute(
        f"""
        INSERT INTO company_data_sources (workspace_id, kind, config, secret, status, last_error, tested_at, updated_by)
        VALUES (?, ?, ?, ?, 'untested', NULL, NULL, ?)
        ON CONFLICT (workspace_id, kind) DO UPDATE SET
          config = excluded.config, {'' if keep_secret else 'secret = excluded.secret,'}
          status = 'untested', last_error = NULL, tested_at = NULL, updated_by = excluded.updated_by,
          updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
        """,
        (workspace_id, kind, dumps(config), secret, user_id),
    )
    await db.commit()


async def save_database(
    db: aiosqlite.Connection, workspace_id: str, *, connection_uri: Optional[str], allowed_tables: list[str],
    description: str, user_id: Optional[str], db_id: str = COMPANY_DB_ID,
) -> None:
    """Save the database. Without `connection_uri` the saved (encrypted) address is kept."""
    current = await _row(db, workspace_id, DATABASE)
    config = {
        "db_id": db_id,
        "allowed_tables": sorted({t.strip() for t in allowed_tables if t and t.strip()}) or None,
        "description": description.strip() or None,
    }
    if connection_uri:
        uri = check_database_uri(connection_uri)
        config["display"] = mask_database_uri(uri)
        await _upsert(db, workspace_id, DATABASE, config, secrets.encrypt(uri), user_id, keep_secret=False)
        return
    if not current or not current.get("secret"):
        raise DataSourceError("Enter the database address.")
    config["display"] = current["config"].get("display")
    await _upsert(db, workspace_id, DATABASE, config, None, user_id, keep_secret=True)


async def save_rest_api(
    db: aiosqlite.Connection, workspace_id: str, *, base_url: str, openapi_spec_url: Optional[str],
    auth_headers: Optional[dict[str, Any]], description: str, user_id: Optional[str],
    openapi_spec_inline: Optional[dict[str, Any]] = None, api_id: str = COMPANY_API_ID, clear_auth: bool = False,
) -> None:
    """Save the API. `auth_headers` None keeps the saved ones, `clear_auth` removes them."""
    current = await _row(db, workspace_id, REST_API)
    spec_url = (openapi_spec_url or "").strip() or None
    if spec_url:
        check_base_url(spec_url)
    config: dict[str, Any] = {
        "api_id": api_id,
        "base_url": check_base_url(base_url),
        "openapi_spec_url": spec_url,
        "openapi_spec_inline": openapi_spec_inline,
        "description": description.strip() or None,
    }
    if clear_auth:
        config["header_names"] = []
        await _upsert(db, workspace_id, REST_API, config, None, user_id, keep_secret=False)
    elif auth_headers is not None:
        headers = check_headers(auth_headers)
        config["header_names"] = sorted(headers)
        token = secrets.encrypt(json.dumps(headers)) if headers else None
        await _upsert(db, workspace_id, REST_API, config, token, user_id, keep_secret=False)
    else:
        config["header_names"] = (current or {}).get("config", {}).get("header_names", [])
        await _upsert(db, workspace_id, REST_API, config, None, user_id, keep_secret=True)


async def delete_source(db: aiosqlite.Connection, workspace_id: str, kind: str) -> bool:
    cursor = await db.execute(
        "DELETE FROM company_data_sources WHERE workspace_id = ? AND kind = ?", (workspace_id, kind)
    )
    await db.commit()
    return bool(cursor.rowcount)


async def record_test(db: aiosqlite.Connection, workspace_id: str, kind: str, result: TestResult) -> None:
    await db.execute(
        """
        UPDATE company_data_sources SET status = ?, last_error = ?, tested_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
        WHERE workspace_id = ? AND kind = ?
        """,
        ("ok" if result.ok else "error", None if result.ok else result.message[:500], workspace_id, kind),
    )
    await db.commit()


async def overview(db: aiosqlite.Connection, workspace_id: str) -> dict[str, Any]:
    """What the screen may show: everything but the secrets, which appear only as set or not."""
    out: dict[str, Any] = {"key_configured": secrets.key_configured(), "demo_available": (MOCK_DIR / "nvidia_openapi_spec.json").exists()}
    for kind in KINDS:
        row = await _row(db, workspace_id, kind)
        if row is None:
            out[kind] = None
            continue
        config = dict(row["config"])
        has_spec = bool(config.pop("openapi_spec_inline", None))
        out[kind] = {
            **config,
            **({"has_inline_spec": has_spec} if kind == REST_API else {}),
            "has_secret": bool(row["secret"]),
            "status": row["status"],
            "last_error": row["last_error"],
            "tested_at": row["tested_at"],
            "updated_at": row["updated_at"],
        }
    return out


# ----------------------------------------------------------------------------- what an analysis carries


async def request_configs(
    db: aiosqlite.Connection, workspace_id: str
) -> tuple[Optional[DatabaseConnectionConfig], Optional[RESTAPIConfig]]:
    """The saved sources as an analysis carries them: references in place of the secrets."""
    db_row = await _row(db, workspace_id, DATABASE)
    api_row = await _row(db, workspace_id, REST_API)
    db_config = api_config = None
    if db_row and db_row.get("secret"):
        c = db_row["config"]
        db_config = DatabaseConnectionConfig(
            db_id=c.get("db_id") or COMPANY_DB_ID, connection_uri=f"{SECRET_REF}{DATABASE}",
            allowed_tables=c.get("allowed_tables"), description=c.get("description"),
        )
    if api_row:
        c = api_row["config"]
        api_config = RESTAPIConfig(
            api_id=c.get("api_id") or COMPANY_API_ID, base_url=c["base_url"],
            openapi_spec_url=c.get("openapi_spec_url"), openapi_spec_inline=c.get("openapi_spec_inline"),
            auth_headers={SECRET_HEADER: f"{SECRET_REF}{REST_API}"} if api_row.get("secret") else None,
            description=c.get("description"),
        )
    return db_config, api_config


# ----------------------------------------------------------------------------- the worker's side


def _secret_for(workspace_id: str, kind: str) -> Optional[str]:
    from edrak.db.connection import get_db_path

    conn = sqlite3.connect(get_db_path())
    try:
        row = conn.execute(
            "SELECT secret FROM company_data_sources WHERE workspace_id = ? AND kind = ?", (workspace_id, kind)
        ).fetchone()
    finally:
        conn.close()
    return secrets.decrypt(row[0]) if row and row[0] else None


def resolve_db_config(config: DatabaseConnectionConfig, workspace_id: Optional[str]) -> Optional[DatabaseConnectionConfig]:
    """The config with the real address, for one connection. None when it cannot be resolved."""
    if not config.connection_uri.startswith(SECRET_REF):
        return config
    if not workspace_id:
        return None
    try:
        uri = _secret_for(workspace_id, DATABASE)
    except Exception as exc:  # noqa: BLE001 - a missing key or a bad secret skips the database, it does not fail the run
        logger.warning("The company database could not be opened: %s", exc)
        return None
    return config.model_copy(update={"connection_uri": uri}) if uri else None


def resolve_api_config(config: RESTAPIConfig, workspace_id: Optional[str]) -> Optional[RESTAPIConfig]:
    """The config with the real auth headers, for one call. None when they cannot be resolved."""
    headers = config.auth_headers or {}
    if not any(str(v).startswith(SECRET_REF) for v in headers.values()):
        return config
    if not workspace_id:
        return None
    try:
        raw = _secret_for(workspace_id, REST_API)
    except Exception as exc:  # noqa: BLE001
        logger.warning("The company API's auth headers could not be read: %s", exc)
        return None
    return config.model_copy(update={"auth_headers": json.loads(raw) if raw else None})


# ----------------------------------------------------------------------------- testing a connection


def _test_database(uri: str, allowed: Optional[list[str]]) -> TestResult:
    from edrak.connectors.db_introspector import DatabaseSchemaIntrospector

    try:
        catalog = DatabaseSchemaIntrospector(uri, allowed).list_table_catalog()
    except Exception as exc:  # noqa: BLE001
        return TestResult(False, f"Could not open the database: {type(exc).__name__}: {str(exc)[:200]}", [])
    names = [str(t.get("table_name") or t.get("name") or t) for t in catalog]
    if not names:
        return TestResult(False, "Connected, but no table could be read (check the allowed tables).", [])
    return TestResult(True, f"Connected. {len(names)} table(s) can be read.", names[:50])


def _test_api(config: RESTAPIConfig) -> TestResult:
    from edrak.connectors.api_discoverer import DynamicAPIDiscoverer

    try:
        if config.openapi_spec_inline:
            discoverer = DynamicAPIDiscoverer(spec=config.openapi_spec_inline, base_url=config.base_url)
        else:
            spec_url = config.openapi_spec_url or f"{config.base_url.rstrip('/')}/openapi.json"
            discoverer = DynamicAPIDiscoverer.from_url(spec_url=spec_url, base_url=config.base_url)
    except Exception as exc:  # noqa: BLE001
        return TestResult(False, f"Could not read the API's OpenAPI spec: {type(exc).__name__}: {str(exc)[:200]}", [])
    paths = [str(e.get("path")) for e in discoverer.endpoints]
    if not paths:
        return TestResult(False, "The spec was read, but it has no read-only (GET) endpoints.", [])
    return TestResult(True, f"Spec read. {len(paths)} read-only endpoint(s) can be used.", paths[:50])


async def test_source(db: aiosqlite.Connection, workspace_id: str, kind: str, timeout_s: float = 30.0) -> TestResult:
    db_config, api_config = await request_configs(db, workspace_id)
    if kind == DATABASE:
        if db_config is None:
            raise DataSourceError("No database is saved.")
        resolved = resolve_db_config(db_config, workspace_id)
        if resolved is None:
            result = TestResult(False, "The saved address could not be decrypted. Check EDRAK_SECRETS_KEY, or enter it again.", [])
        else:
            result = await _within(asyncio.to_thread(_test_database, resolved.connection_uri, resolved.allowed_tables), timeout_s)
    else:
        if api_config is None:
            raise DataSourceError("No API is saved.")
        resolved_api = resolve_api_config(api_config, workspace_id)
        if resolved_api is None:
            result = TestResult(False, "The saved auth headers could not be decrypted. Check EDRAK_SECRETS_KEY, or enter them again.", [])
        else:
            result = await _within(asyncio.to_thread(_test_api, resolved_api), timeout_s)
    await record_test(db, workspace_id, kind, result)
    return result


async def _within(work: Any, timeout_s: float) -> TestResult:
    try:
        return await asyncio.wait_for(work, timeout_s)
    except asyncio.TimeoutError:
        return TestResult(False, f"No answer within {int(timeout_s)} seconds.", [])


# ----------------------------------------------------------------------------- the NVIDIA mock as an example


def demo_database_path() -> Path:
    """The NVIDIA mock database, seeded first when it is missing."""
    path = MOCK_DIR / "nvidia_enterprise.db"
    if not path.exists():
        spec = importlib.util.spec_from_file_location("edrak_mock_seed", MOCK_DIR / "seed_nvidia_db.py")
        if spec is None or spec.loader is None:
            raise DataSourceError("The demo database cannot be created: its seed script is missing.")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.seed_database(str(path))
    return path


async def save_demo(db: aiosqlite.Connection, workspace_id: str, user_id: Optional[str]) -> list[str]:
    """Save the NVIDIA mock database and API as this workspace's sources. Returns what was saved."""
    spec_file = MOCK_DIR / "nvidia_openapi_spec.json"
    if not spec_file.exists():
        raise DataSourceError("The demo sources are not in this installation (mock_services/nvidia).")
    path = await asyncio.to_thread(demo_database_path)
    await save_database(
        db, workspace_id, connection_uri=f"sqlite:///{path.as_posix()}",
        allowed_tables=["gpu_products", "enterprise_deals", "software_arr"],
        description="NVIDIA demo database (hardware pricing, deals, software ARR).", user_id=user_id, db_id=DEMO_DB_ID,
    )
    await save_rest_api(
        db, workspace_id, base_url="http://127.0.0.1:8088", openapi_spec_url=None, auth_headers={},
        description="NVIDIA demo operations API (cluster telemetry, deal desk). Start it with start_system.ps1.",
        user_id=user_id, openapi_spec_inline=json.loads(spec_file.read_text(encoding="utf-8")), api_id=DEMO_API_ID,
    )
    return [DATABASE, REST_API]
