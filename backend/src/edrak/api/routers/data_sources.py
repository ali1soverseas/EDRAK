"""The company's own database and REST API (Company profile > Data sources).

Only the signed-in account of the workspace reaches these routes, and saving a source asks for that account's
password again, so a session left open cannot point the workers at another database or take the API token
elsewhere. Secrets go in, never out: responses show a masked address and the names of the auth headers.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from edrak import data_sources as ds
from edrak.api.deps import get_current_session, get_db_conn
from edrak.api.schemas import SessionOut
from edrak.core.secrets import SecretsKeyMissing, SecretsKeyWrong
from edrak.core.security import verify_password
from edrak.db.repositories import audit as audit_repo
from edrak.db.util import fetch_one

router = APIRouter(prefix="/company/data-sources", tags=["data sources"])

Kind = Literal["database", "rest_api"]


class DatabaseIn(BaseModel):
    connection_uri: Optional[str] = Field(default=None, description="Leave out to keep the saved (encrypted) address.")
    allowed_tables: list[str] = Field(default_factory=list)
    description: str = ""
    password: str = Field(description="The account password, asked again before a source is saved.")


class RestApiIn(BaseModel):
    base_url: str
    openapi_spec_url: Optional[str] = None
    auth_headers: Optional[dict[str, str]] = Field(default=None, description="Leave out to keep the saved headers.")
    clear_auth: bool = False
    description: str = ""
    password: str


class PasswordIn(BaseModel):
    password: str


class TestOut(BaseModel):
    ok: bool
    message: str
    details: list[str] = Field(default_factory=list)


async def _confirm_password(db: aiosqlite.Connection, session: SessionOut, password: str) -> None:
    row = await fetch_one(db, "SELECT password_hash FROM users WHERE id = ?", (session.user.user_id,))
    if not row or not verify_password(row["password_hash"], password or ""):
        raise HTTPException(status_code=403, detail={"code": "wrong_password", "message": "The password is not right."})


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, SecretsKeyMissing):
        return HTTPException(status_code=503, detail={"code": "secrets_key_missing", "message": str(exc)})
    if isinstance(exc, SecretsKeyWrong):
        return HTTPException(status_code=409, detail={"code": "secrets_key_wrong", "message": str(exc)})
    return HTTPException(status_code=422, detail={"code": "invalid_source", "message": str(exc)})


async def _audit(db: aiosqlite.Connection, session: SessionOut, action: str, kind: str) -> None:
    await audit_repo.record(
        db, workspace_id=session.workspace.workspace_id, action=f"data_source.{action}", target_type="data_source",
        target_id=kind, actor_id=session.user.user_id,
    )


@router.get("")
async def get_data_sources(
    session: SessionOut = Depends(get_current_session), db: aiosqlite.Connection = Depends(get_db_conn)
) -> dict[str, Any]:
    return await ds.overview(db, session.workspace.workspace_id)


@router.put("/database")
async def save_database(
    body: DatabaseIn, session: SessionOut = Depends(get_current_session), db: aiosqlite.Connection = Depends(get_db_conn)
) -> dict[str, Any]:
    await _confirm_password(db, session, body.password)
    try:
        await ds.save_database(
            db, session.workspace.workspace_id, connection_uri=body.connection_uri, allowed_tables=body.allowed_tables,
            description=body.description, user_id=session.user.user_id,
        )
    except (ds.DataSourceError, SecretsKeyMissing, SecretsKeyWrong) as exc:
        raise _fail(exc) from exc
    await _audit(db, session, "saved", ds.DATABASE)
    return await ds.overview(db, session.workspace.workspace_id)


@router.put("/rest-api")
async def save_rest_api(
    body: RestApiIn, session: SessionOut = Depends(get_current_session), db: aiosqlite.Connection = Depends(get_db_conn)
) -> dict[str, Any]:
    await _confirm_password(db, session, body.password)
    try:
        await ds.save_rest_api(
            db, session.workspace.workspace_id, base_url=body.base_url, openapi_spec_url=body.openapi_spec_url,
            auth_headers=body.auth_headers, clear_auth=body.clear_auth, description=body.description,
            user_id=session.user.user_id,
        )
    except (ds.DataSourceError, SecretsKeyMissing, SecretsKeyWrong) as exc:
        raise _fail(exc) from exc
    await _audit(db, session, "saved", ds.REST_API)
    return await ds.overview(db, session.workspace.workspace_id)


@router.post("/demo")
async def use_demo_sources(
    body: PasswordIn, session: SessionOut = Depends(get_current_session), db: aiosqlite.Connection = Depends(get_db_conn)
) -> dict[str, Any]:
    """Save the bundled NVIDIA mock database and API, as an example of what a source looks like."""
    await _confirm_password(db, session, body.password)
    try:
        await ds.save_demo(db, session.workspace.workspace_id, session.user.user_id)
    except (ds.DataSourceError, SecretsKeyMissing) as exc:
        raise _fail(exc) from exc
    await _audit(db, session, "demo_saved", "both")
    return await ds.overview(db, session.workspace.workspace_id)


@router.post("/{kind}/test", response_model=TestOut)
async def test_data_source(
    kind: Kind, session: SessionOut = Depends(get_current_session), db: aiosqlite.Connection = Depends(get_db_conn)
) -> TestOut:
    try:
        result = await ds.test_source(db, session.workspace.workspace_id, kind)
    except ds.DataSourceError as exc:
        raise HTTPException(status_code=404, detail={"code": "not_saved", "message": str(exc)}) from exc
    return TestOut(ok=result.ok, message=result.message, details=result.details)


@router.delete("/{kind}")
async def delete_data_source(
    kind: Kind, session: SessionOut = Depends(get_current_session), db: aiosqlite.Connection = Depends(get_db_conn)
) -> dict[str, Any]:
    if not await ds.delete_source(db, session.workspace.workspace_id, kind):
        raise HTTPException(status_code=404, detail={"code": "not_saved", "message": "Nothing is saved for that source."})
    await _audit(db, session, "removed", kind)
    return await ds.overview(db, session.workspace.workspace_id)
