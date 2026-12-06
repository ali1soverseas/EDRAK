# Company data sources

A workspace can connect its own **database** and **REST API** under **Company profile > Data sources**. The
internal researcher reads them in every analysis, read-only: `SELECT` queries checked by the SQL guardrail
(`connectors/sql_guardrail.py`) and `GET` requests to endpoints found in the API's OpenAPI spec.

## Setup

Set the encryption key in the project's `.env` once, and back it up:

```powershell
.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

```dotenv
EDRAK_SECRETS_KEY=<the printed key>
```

Without the key the section shows that saving is off, and the API refuses to save a secret (`503
secrets_key_missing`). If the key changes, saved secrets can no longer be read: enter them again.

## Where things are kept

| What | Where | Form |
|---|---|---|
| Database address (may hold a password), API auth headers | `company_data_sources.secret` in `data/edrak.db` | Encrypted (Fernet) with `EDRAK_SECRETS_KEY` |
| The key | `.env` on the server, never in the database | Plain, like the other keys there |
| Description, allowed tables, base URL, OpenAPI spec, masked address, header names | `company_data_sources.config` | Readable |

- The browser gets the masked address (`postgresql://user:***@host/db`) and the header names only.
- An analysis carries a reference (`edrak-secret://database`, `edrak-secret://rest_api`), never the secret: not in
  `business_requests`, the plan, run checkpoints, the graph (which keeps only the source's name and description)
  or a report. The internal worker decrypts the secret when it connects, for that call only
  (`data_sources.resolve_db_config` / `resolve_api_config`), and only for its own workspace.

## Who can change them

Only the workspace's signed-in account (one account per workspace). Saving or replacing a source, or saving the
demo sources, asks for the account password again (`403 wrong_password` otherwise). Every change is written to
the audit log as `data_source.saved`, `data_source.demo_saved` or `data_source.removed`.

## API

| Route | Does |
|---|---|
| `GET /api/company/data-sources` | Both sources without their secrets, whether the key is set, whether the demo is available |
| `PUT /api/company/data-sources/database` | `{connection_uri?, allowed_tables, description, password}`; without `connection_uri` the saved address is kept |
| `PUT /api/company/data-sources/rest-api` | `{base_url, openapi_spec_url?, auth_headers?, clear_auth, description, password}`; without `auth_headers` the saved ones are kept |
| `POST /api/company/data-sources/{database,rest_api}/test` | Database: opens it and lists the tables it may read. API: reads the spec and counts the GET endpoints |
| `POST /api/company/data-sources/demo` | `{password}`: saves the bundled NVIDIA mock database (seeded when missing) and API |
| `DELETE /api/company/data-sources/{database,rest_api}` | Removes it |

Supported databases: SQLite, PostgreSQL, MySQL (`sqlite`, `postgresql[+psycopg2|+psycopg]`, `mysql[+pymysql]`).

## The NVIDIA demo

**Use the demo sources** saves `mock_services/nvidia/nvidia_enterprise.db` and the mock operations API
(`http://127.0.0.1:8088`, started by `start_system.ps1`). A workspace whose company is NVIDIA still gets these
automatically when nothing is saved; no other company ever does.

## Limits

- Anyone with both `.env` and `edrak.db` can read the secrets. A key held outside the server (a secrets manager
  or the OS credential store) would remove that.
- The server connects to the address entered, so whoever can sign in to the workspace can point it at hosts
  the server can reach.
