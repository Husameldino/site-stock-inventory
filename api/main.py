import json
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

# --- Configuration ---
ENTRA_SUBDOMAIN = os.environ["ENTRA_SUBDOMAIN"]
ENTRA_TENANT_ID = os.environ["ENTRA_TENANT_ID"]
API_AUDIENCE = os.environ["API_AUDIENCE"]
REQUIRED_SCOPE = os.getenv("REQUIRED_SCOPE", "access_as_user")
DATABASE_URL = os.environ["DATABASE_URL"]
ALLOWED_ORIGINS = [
    o.strip()
    for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:8000").split(",")
    if o.strip()
]

ISSUER = f"https://{ENTRA_SUBDOMAIN}.ciamlogin.com/{ENTRA_TENANT_ID}/v2.0"
JWKS_URI = f"https://{ENTRA_SUBDOMAIN}.ciamlogin.com/{ENTRA_TENANT_ID}/discovery/v2.0/keys"

jwks_client = PyJWKClient(JWKS_URI, cache_keys=True, lifespan=3600)
bearer_scheme = HTTPBearer(auto_error=True)
pool: ConnectionPool | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = ConnectionPool(conninfo=DATABASE_URL, min_size=1, max_size=5, open=True)
    try:
        yield
    finally:
        pool.close()


app = FastAPI(title="SiteStock Inventory API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
)


@dataclass
class AuthUser:
    oid: str
    email: str | None


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
) -> AuthUser:
    token = credentials.credentials
    try:
        signing_key = jwks_client.get_signing_key_from_jwt(token)
        claims: dict[str, Any] = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=API_AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "iss", "aud"]},
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid or expired token: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    scopes = set(str(claims.get("scp", "")).split())
    if REQUIRED_SCOPE and REQUIRED_SCOPE not in scopes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing required API scope",
        )

    oid = claims.get("oid") or claims.get("sub")
    if not oid:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing user ID")

    return AuthUser(
        oid=str(oid),
        email=claims.get("email") or claims.get("preferred_username"),
    )


# --- Pydantic Models ---
class ItemCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=160)
    category: str = Field(default="General", max_length=80)
    quantity: int = Field(ge=0)
    reorder_level: int = Field(default=0, ge=0)
    unit_cost: float = Field(default=0.0, ge=0)


class ItemPatch(BaseModel):
    sku: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=160)
    category: str | None = Field(default=None, max_length=80)
    reorder_level: int | None = Field(default=None, ge=0)
    unit_cost: float | None = Field(default=None, ge=0)


class StockAdjust(BaseModel):
    delta: int = Field(ne=0)


def _fetch_idempotent_response(cur, user_id: str, key: str, endpoint: str) -> dict | None:
    cur.execute(
        """
        SELECT status_code, response_json
        FROM idempotency_keys
        WHERE user_id = %s AND idempotency_key = %s AND endpoint = %s
        """,
        (user_id, key, endpoint),
    )
    row = cur.fetchone()
    if not row:
        return None
    if row["status_code"] >= 400:
        raise HTTPException(status_code=row["status_code"], detail=row["response_json"].get("detail", "Replay error"))
    return row["response_json"]


def _store_idempotent_response(cur, user_id: str, key: str, endpoint: str, status_code: int, payload: dict) -> None:
    cur.execute(
        """
        INSERT INTO idempotency_keys (user_id, idempotency_key, endpoint, status_code, response_json)
        VALUES (%s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (user_id, idempotency_key, endpoint) DO NOTHING
        """,
        (user_id, key, endpoint, status_code, json.dumps(payload)),
    )


def _run_rls_tx(user_id: str, fn):
    assert pool is not None
    with pool.connection() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                # Set tenant/user context for PostgreSQL Row-Level Security
                cur.execute("SELECT set_config('app.current_user_id', %s, true)", (user_id,))
                return fn(cur)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/api/inventory")
def list_inventory(user: AuthUser = Depends(get_current_user)):
    def op(cur):
        cur.execute(
            """
            SELECT id, sku, name, category, quantity, reorder_level, unit_cost, updated_at
            FROM inventory_items
            ORDER BY name ASC
            """
        )
        return {"items": cur.fetchall()}

    return _run_rls_tx(user.oid, op)


@app.post("/api/inventory", status_code=status.HTTP_201_CREATED)
def create_item(
    body: ItemCreate,
    user: AuthUser = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    endpoint = "POST /api/inventory"

    def op(cur):
        if idempotency_key:
            cached = _fetch_idempotent_response(cur, user.oid, idempotency_key, endpoint)
            if cached is not None:
                return cached

        cur.execute(
            """
            INSERT INTO inventory_items (user_id, sku, name, category, quantity, reorder_level, unit_cost)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id, sku, name, category, quantity, reorder_level, unit_cost, updated_at
            """,
            (user.oid, body.sku, body.name, body.category, body.quantity, body.reorder_level, body.unit_cost),
        )
        created = cur.fetchone()
        payload = {"item": created}
        if idempotency_key:
            _store_idempotent_response(cur, user.oid, idempotency_key, endpoint, 201, payload)
        return payload

    return _run_rls_tx(user.oid, op)


@app.patch("/api/inventory/{item_id}")
def patch_item(
    item_id: str,
    body: ItemPatch,
    user: AuthUser = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    endpoint = f"PATCH /api/inventory/{item_id}"
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields provided to update")

    def op(cur):
        if idempotency_key:
            cached = _fetch_idempotent_response(cur, user.oid, idempotency_key, endpoint)
            if cached is not None:
                return cached

        set_clauses = [f"{col} = %s" for col in updates]
        set_clauses.append("updated_at = NOW()")
        params = list(updates.values()) + [item_id]

        cur.execute(
            f"""
            UPDATE inventory_items
            SET {", ".join(set_clauses)}
            WHERE id = %s
            RETURNING id, sku, name, category, quantity, reorder_level, unit_cost, updated_at
            """,
            params,
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Item not found")

        payload = {"item": row}
        if idempotency_key:
            _store_idempotent_response(cur, user.oid, idempotency_key, endpoint, 200, payload)
        return payload

    return _run_rls_tx(user.oid, op)


@app.post("/api/inventory/{item_id}/adjust")
def adjust_stock(
    item_id: str,
    body: StockAdjust,
    user: AuthUser = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    endpoint = f"POST /api/inventory/{item_id}/adjust"

    def op(cur):
        if idempotency_key:
            cached = _fetch_idempotent_response(cur, user.oid, idempotency_key, endpoint)
            if cached is not None:
                return cached

        cur.execute(
            """
            SELECT quantity FROM inventory_items WHERE id = %s FOR UPDATE
            """,
            (item_id,),
        )
        existing = cur.fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Item not found")

        next_qty = existing["quantity"] + body.delta
        if next_qty < 0:
            conflict_payload = {"detail": "Insufficient stock for requested adjustment"}
            if idempotency_key:
                _store_idempotent_response(cur, user.oid, idempotency_key, endpoint, 409, conflict_payload)
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=conflict_payload["detail"])

        cur.execute(
            """
            UPDATE inventory_items
            SET quantity = %s, updated_at = NOW()
            WHERE id = %s
            RETURNING id, sku, name, category, quantity, reorder_level, unit_cost, updated_at
            """,
            (next_qty, item_id),
        )
        updated = cur.fetchone()

        cur.execute(
            """
            INSERT INTO inventory_movements (item_id, actor_oid, delta, idempotency_key)
            VALUES (%s, %s, %s, %s)
            """,
            (item_id, user.oid, body.delta, idempotency_key),
        )

        payload = {"item": updated}
        if idempotency_key:
            _store_idempotent_response(cur, user.oid, idempotency_key, endpoint, 200, payload)
        return payload

    return _run_rls_tx(user.oid, op)


@app.delete("/api/inventory/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_item(
    item_id: str,
    user: AuthUser = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    endpoint = f"DELETE /api/inventory/{item_id}"

    def op(cur):
        if idempotency_key:
            cached = _fetch_idempotent_response(cur, user.oid, idempotency_key, endpoint)
            if cached is not None:
                return None

        cur.execute("DELETE FROM inventory_items WHERE id = %s RETURNING id", (item_id,))
        deleted = cur.fetchone()
        if not deleted:
            raise HTTPException(status_code=404, detail="Item not found")

        if idempotency_key:
            _store_idempotent_response(cur, user.oid, idempotency_key, endpoint, 204, {"deleted": True})
        return None

    _run_rls_tx(user.oid, op)
    return None
