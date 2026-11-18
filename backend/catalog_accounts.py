"""Contas de cliente do Catálogo WhatsApp: login próprio (role catalog_client)."""
import re
import uuid
from datetime import datetime, timezone, timedelta
from typing import Optional

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

CLIENT_TOKEN_TYPE = "catalog_access"
CLIENT_ROLE = "catalog_client"
TOKEN_HOURS = 12
MAX_FAILS = 5
LOCK_MINUTES = 15
EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SAFE = {"_id": 0, "passwordHash": 0}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _email(value: Optional[str]) -> str:
    value = (value or "").strip().lower()
    if not EMAIL_REGEX.match(value):
        raise HTTPException(status_code=400, detail="E-mail inválido.")
    return value


def _password(value: Optional[str]) -> str:
    if not value or len(value) < 8:
        raise HTTPException(status_code=400, detail="A senha deve ter pelo menos 8 caracteres.")
    return value


class _In(BaseModel):
    model_config = ConfigDict(extra="ignore")


class AccountCreate(_In):
    clienteId: Optional[str] = None
    email: Optional[str] = None
    password: Optional[str] = None
    ativo: bool = True


class AccountUpdate(_In):
    email: Optional[str] = None
    ativo: Optional[bool] = None


class PasswordIn(_In):
    password: Optional[str] = None


class LoginIn(_In):
    email: Optional[str] = None
    password: Optional[str] = None


class ChangePasswordIn(_In):
    current_password: Optional[str] = None
    new_password: Optional[str] = None


def build_catalog_accounts(db, require_auth, secret: str, hash_password, verify_password):
    router = APIRouter(prefix="/api")

    def issue_token(acc: dict) -> dict:
        exp = datetime.now(timezone.utc) + timedelta(hours=TOKEN_HOURS)
        token = jwt.encode({"sub": acc["id"], "clienteId": acc["clienteId"], "role": CLIENT_ROLE,
                            "type": CLIENT_TOKEN_TYPE, "ver": acc["updatedAt"], "exp": exp}, secret, algorithm="HS256")
        return {"access_token": token, "token_type": "bearer", "expiresAt": exp.isoformat(),
                "user": {"userId": acc["id"], "clienteId": acc["clienteId"], "role": CLIENT_ROLE,
                         "email": acc["email"], "mustChangePassword": acc["mustChangePassword"]}}

    def bearer(request: Request) -> Optional[str]:
        h = request.headers.get("Authorization", "")
        return h[7:] if h.startswith("Bearer ") else None

    async def require_client(request: Request) -> dict:
        token = bearer(request)
        if not token:
            raise HTTPException(status_code=401, detail="Não autenticado.")
        try:
            payload = jwt.decode(token, secret, algorithms=["HS256"])
        except jwt.ExpiredSignatureError:
            raise HTTPException(status_code=401, detail="Sessão expirada. Faça login novamente.")
        except jwt.InvalidTokenError:
            raise HTTPException(status_code=401, detail="Token inválido.")
        if payload.get("type") != CLIENT_TOKEN_TYPE:
            raise HTTPException(status_code=401, detail="Token inválido.")
        acc = await db.catalog_accounts.find_one({"id": payload.get("sub")}, {"_id": 0})
        if not acc or not acc.get("ativo") or acc.get("updatedAt") != payload.get("ver") \
                or acc.get("clienteId") != payload.get("clienteId"):
            raise HTTPException(status_code=401, detail="Sessão inválida. Faça login novamente.")
        return {"role": CLIENT_ROLE, "id": acc["id"], "clienteId": acc["clienteId"], "account": acc,
                "exp": datetime.fromtimestamp(payload["exp"], timezone.utc).isoformat()}

    async def catalog_actor(request: Request) -> dict:
        token = bearer(request)
        if token:
            try:
                kind = jwt.decode(token, options={"verify_signature": False}).get("type")
            except jwt.InvalidTokenError:
                kind = None
            if kind == CLIENT_TOKEN_TYPE:
                return await require_client(request)
        user = await require_auth(request)
        return {"role": "admin", "id": user.get("id")}

    async def get_account(cliente_id: str) -> dict:
        acc = await db.catalog_accounts.find_one({"clienteId": cliente_id}, SAFE)
        if not acc:
            raise HTTPException(status_code=404, detail="Conta não encontrada.")
        return acc

    async def email_free(email: str, except_id: Optional[str] = None):
        q = {"email": email}
        if except_id:
            q["id"] = {"$ne": except_id}
        if await db.catalog_accounts.find_one(q, {"_id": 1}):
            raise HTTPException(status_code=409, detail="E-mail já utilizado por outra conta.")

    # ---------- Admin ----------
    @router.post("/catalog/accounts", status_code=201, dependencies=[Depends(require_auth)])
    async def create_account(payload: AccountCreate):
        cliente_id = (payload.clienteId or "").strip()
        if not cliente_id or not await db.clientes.find_one({"id": cliente_id}, {"_id": 1}):
            raise HTTPException(status_code=404, detail="Cliente não encontrado.")
        if await db.catalog_accounts.find_one({"clienteId": cliente_id}, {"_id": 1}):
            raise HTTPException(status_code=409, detail="Este cliente já possui uma conta.")
        email = _email(payload.email)
        await email_free(email)
        now = _now()
        doc = {"id": str(uuid.uuid4()), "clienteId": cliente_id, "email": email,
               "passwordHash": hash_password(_password(payload.password)), "role": CLIENT_ROLE,
               "ativo": payload.ativo, "mustChangePassword": True, "createdAt": now, "updatedAt": now,
               "lastLoginAt": None}
        await db.catalog_accounts.insert_one(dict(doc))
        doc.pop("passwordHash")
        return doc

    @router.get("/catalog/accounts/{cliente_id}", dependencies=[Depends(require_auth)])
    async def read_account(cliente_id: str):
        return await get_account(cliente_id)

    @router.put("/catalog/accounts/{cliente_id}", dependencies=[Depends(require_auth)])
    async def update_account(cliente_id: str, payload: AccountUpdate):
        acc = await get_account(cliente_id)
        updates = {}
        if payload.email is not None:
            updates["email"] = _email(payload.email)
            await email_free(updates["email"], acc["id"])
        if payload.ativo is not None:
            updates["ativo"] = payload.ativo
        updates["updatedAt"] = _now()
        await db.catalog_accounts.update_one({"id": acc["id"]}, {"$set": updates})
        acc.update(updates)
        return acc

    @router.post("/catalog/accounts/{cliente_id}/reset-password", dependencies=[Depends(require_auth)])
    async def reset_password(cliente_id: str, payload: PasswordIn):
        acc = await get_account(cliente_id)
        updates = {"passwordHash": hash_password(_password(payload.password)), "mustChangePassword": True,
                   "updatedAt": _now()}
        await db.catalog_accounts.update_one({"id": acc["id"]}, {"$set": updates})
        await db.catalog_login_attempts.delete_one({"email": acc["email"]})
        return {"message": "Senha redefinida. O cliente deverá trocá-la no próximo acesso."}

    # ---------- Cliente ----------
    @router.post("/catalog/auth/login")
    async def client_login(payload: LoginIn):
        email = (payload.email or "").strip().lower()
        now = datetime.now(timezone.utc)
        att = await db.catalog_login_attempts.find_one({"email": email}, {"_id": 0})
        if att and att.get("lockedUntil") and att["lockedUntil"] > now.isoformat():
            raise HTTPException(status_code=429, detail="Muitas tentativas. Tente novamente em alguns minutos.")
        acc = await db.catalog_accounts.find_one({"email": email}, {"_id": 0})
        if not acc or not acc.get("ativo") or not verify_password(payload.password or "", acc.get("passwordHash", "")):
            fails = (att or {}).get("fails", 0) + 1
            lock = (now + timedelta(minutes=LOCK_MINUTES)).isoformat() if fails >= MAX_FAILS else None
            await db.catalog_login_attempts.update_one(
                {"email": email}, {"$set": {"fails": 0 if lock else fails, "lockedUntil": lock}}, upsert=True)
            raise HTTPException(status_code=401, detail="E-mail ou senha inválidos.")
        await db.catalog_login_attempts.delete_one({"email": email})
        await db.catalog_accounts.update_one({"id": acc["id"]}, {"$set": {"lastLoginAt": now.isoformat()}})
        return issue_token(acc)

    @router.get("/catalog/auth/me")
    async def client_me(actor: dict = Depends(require_client)):
        acc = actor["account"]
        cat = await db.catalog_settings.find_one({"clienteId": acc["clienteId"]}, {"_id": 0, "id": 1, "slug": 1})
        return {"userId": acc["id"], "clienteId": acc["clienteId"], "role": CLIENT_ROLE, "email": acc["email"],
                "catalogId": cat["id"] if cat else None, "catalogSlug": cat["slug"] if cat else None,
                "mustChangePassword": acc["mustChangePassword"], "expiresAt": actor["exp"]}

    @router.post("/catalog/auth/logout")
    async def client_logout(_actor: dict = Depends(require_client)):
        return {"message": "Sessão encerrada com sucesso."}

    @router.post("/catalog/auth/change-password")
    async def client_change_password(payload: ChangePasswordIn, actor: dict = Depends(require_client)):
        acc = actor["account"]
        if not verify_password(payload.current_password or "", acc["passwordHash"]):
            raise HTTPException(status_code=400, detail="Senha atual incorreta.")
        updates = {"passwordHash": hash_password(_password(payload.new_password)), "mustChangePassword": False,
                   "updatedAt": _now()}
        await db.catalog_accounts.update_one({"id": acc["id"]}, {"$set": updates})
        acc.update(updates)
        return issue_token(acc)

    return router, catalog_actor


async def ensure_account_indexes(db):
    await db.catalog_accounts.create_index("clienteId", unique=True)
    await db.catalog_accounts.create_index("email", unique=True)
    await db.catalog_login_attempts.create_index("email", unique=True)
