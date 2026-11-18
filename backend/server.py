from fastapi import FastAPI, APIRouter, HTTPException, Depends, Request, UploadFile, File, Form, Response
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from urllib.parse import urlsplit
import secrets
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import ReturnDocument
from catalog import build_catalog_router, ensure_catalog_indexes
from catalog_accounts import build_catalog_accounts, ensure_account_indexes
import os
import re
import logging
import bcrypt
import jwt
import requests
from pathlib import Path
from pydantic import BaseModel, Field, ConfigDict
from typing import List, Optional, Literal
import uuid
from datetime import datetime, timezone, timedelta


ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# MongoDB connection
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]

app = FastAPI()
api_router = APIRouter(prefix="/api")

SLUG_REGEX = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')

JWT_SECRET = os.environ['JWT_SECRET']
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_HOURS = 12


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------- Auth helpers ----------------
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


def create_access_token(user_id: str, email: str) -> str:
    payload = {
        "sub": user_id,
        "email": email,
        "type": "access",
        "exp": datetime.now(timezone.utc) + timedelta(hours=ACCESS_TOKEN_HOURS),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


async def require_auth(request: Request) -> dict:
    token = None
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:]
    if not token:
        token = request.cookies.get("access_token")
    if not token:
        raise HTTPException(status_code=401, detail="Não autenticado.")
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        if payload.get("type") != "access":
            raise HTTPException(status_code=401, detail="Token inválido.")
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Sessão expirada. Faça login novamente.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Token inválido.")
    user = await db.users.find_one({"id": payload.get("sub")}, {"_id": 0, "password_hash": 0})
    if not user:
        raise HTTPException(status_code=401, detail="Usuário não encontrado.")
    return user


class LoginInput(BaseModel):
    email: str
    password: str


class ChangePasswordInput(BaseModel):
    current_password: str
    new_password: str
    confirm_password: str


# ---------------- Object storage ----------------
APP_NAME = "digital-cards-ia"
STORAGE_BASE = (os.environ.get("INTEGRATION_PROXY_URL") or "").strip() or "https://integrations.emergentagent.com"
STORAGE_URL = STORAGE_BASE.rstrip("/") + "/objstore/api/v1/storage"
EMERGENT_KEY = os.environ.get("EMERGENT_LLM_KEY")
_storage_key = None

IMAGE_EXT = {"jpg", "jpeg", "png", "webp"}
VIDEO_EXT = {"mp4", "webm"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_VIDEO_BYTES = 25 * 1024 * 1024
MIME_TYPES = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "webp": "image/webp", "mp4": "video/mp4", "webm": "video/webm",
}


def init_storage(force: bool = False):
    global _storage_key
    if _storage_key and not force:
        return _storage_key
    resp = requests.post(f"{STORAGE_URL}/init", json={"emergent_key": EMERGENT_KEY}, timeout=30)
    resp.raise_for_status()
    _storage_key = resp.json()["storage_key"]
    return _storage_key


def put_object(path: str, data: bytes, content_type: str) -> dict:
    key = init_storage()
    resp = requests.put(f"{STORAGE_URL}/objects/{path}", headers={"X-Storage-Key": key, "Content-Type": content_type}, data=data, timeout=120)
    if resp.status_code == 404:
        key = init_storage(force=True)
        resp = requests.put(f"{STORAGE_URL}/objects/{path}", headers={"X-Storage-Key": key, "Content-Type": content_type}, data=data, timeout=120)
    resp.raise_for_status()
    return resp.json()


def get_object(path: str):
    key = init_storage()
    resp = requests.get(f"{STORAGE_URL}/objects/{path}", headers={"X-Storage-Key": key}, timeout=60)
    if resp.status_code == 404:
        key = init_storage(force=True)
        resp = requests.get(f"{STORAGE_URL}/objects/{path}", headers={"X-Storage-Key": key}, timeout=60)
    resp.raise_for_status()
    return resp.content, resp.headers.get("Content-Type", "application/octet-stream")


# ---------------- Models ----------------
class Servico(BaseModel):
    model_config = ConfigDict(extra="ignore")
    nome: str = ""
    preco: Optional[str] = ""


class BotaoPersonalizado(BaseModel):
    model_config = ConfigDict(extra="ignore")
    label: str = ""
    url: str = ""
    cor: Optional[str] = ""
    ordem: Optional[int] = 0


class Lead(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    nome: Optional[str] = ""
    empresa: Optional[str] = ""
    email: Optional[str] = ""
    telefone: Optional[str] = ""
    mensagem: Optional[str] = ""
    origem: Optional[str] = "landing"
    status: str = "Novo"
    precoOriginal: float = 250.0
    cupomCodigo: Optional[str] = ""
    cupomValido: bool = False
    percentualAplicado: float = 0.0
    valorDesconto: float = 0.0
    valorFinal: float = 250.0
    motivoRecusa: Optional[str] = ""
    createdAt: str = Field(default_factory=now_iso)


class LeadCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    nome: Optional[str] = ""
    empresa: Optional[str] = ""
    email: Optional[str] = ""
    telefone: Optional[str] = ""
    mensagem: Optional[str] = ""
    origem: Optional[str] = "landing"
    cupom: Optional[str] = ""


class LeadStatusUpdate(BaseModel):
    status: str


class Coupon(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    codigo: str
    percentual: int
    ativo: bool = True
    validadeInicio: Optional[str] = ""
    validadeFim: Optional[str] = ""
    usos: int = 0
    createdAt: str = Field(default_factory=now_iso)


class CouponCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    codigo: str
    percentual: int
    ativo: Optional[bool] = True
    validadeInicio: Optional[str] = ""
    validadeFim: Optional[str] = ""


class CouponUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    codigo: Optional[str] = None
    percentual: Optional[int] = None
    ativo: Optional[bool] = None
    validadeInicio: Optional[str] = None
    validadeFim: Optional[str] = None


LEAD_STATUSES = {"Novo", "Em contato", "Concluído"}
BASE_PRICE = 250.0


def _parse_iso(s):
    try:
        return datetime.fromisoformat((s or "").replace("Z", "+00:00"))
    except Exception:
        return None


async def evaluate_coupon(code):
    codigo = (code or "").strip().lower()
    result = {"codigo": codigo, "valido": False, "percentual": 0, "motivo": ""}
    if not codigo:
        return result
    c = await db.coupons.find_one({"codigo": codigo})
    if not c:
        result["motivo"] = "Cupom inexistente."
        return result
    if not c.get("ativo"):
        result["motivo"] = "Cupom inativo."
        return result
    now = datetime.now(timezone.utc)
    vi = _parse_iso(c.get("validadeInicio"))
    vf = _parse_iso(c.get("validadeFim"))
    if vi and now < vi:
        result["motivo"] = "Cupom ainda não está válido."
        return result
    if vf and now > vf:
        result["motivo"] = "Cupom expirado."
        return result
    result["valido"] = True
    result["percentual"] = int(c.get("percentual", 0))
    return result


def _price_from_coupon(ev):
    pct = ev["percentual"] if ev["valido"] else 0
    desconto = round(BASE_PRICE * pct / 100, 2)
    return pct, desconto, round(BASE_PRICE - desconto, 2)


class ClienteBase(BaseModel):
    model_config = ConfigDict(extra="ignore")

    nome: str
    slug: str
    descricao: Optional[str] = ""
    telefone: Optional[str] = ""
    whatsapp: Optional[str] = ""
    endereco: Optional[str] = ""
    mapsUrl: Optional[str] = ""
    horario: Optional[str] = ""
    instagram: Optional[str] = ""
    facebook: Optional[str] = ""
    tiktok: Optional[str] = ""
    website: Optional[str] = ""
    googleReviewUrl: Optional[str] = ""
    seoTitle: Optional[str] = ""
    seoDesc: Optional[str] = ""
    seoKeywords: Optional[str] = ""
    logoUrl: Optional[str] = ""
    profileUrl: Optional[str] = ""
    headerUrl: Optional[str] = ""
    headerType: Optional[str] = ""
    corFundo: Optional[str] = "#09090B"
    corBotoes: Optional[str] = "#6366F1"
    status: Optional[str] = "Rascunho"  # "Publicado" | "Rascunho"
    servicos: Optional[List[Servico]] = []
    botoesPersonalizados: Optional[List[BotaoPersonalizado]] = []
    corBotoesOpacidade: Optional[float] = 1.0


class Cliente(ClienteBase):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    createdAt: str = Field(default_factory=now_iso)
    updatedAt: str = Field(default_factory=now_iso)


class ClienteCreate(ClienteBase):
    pass


class ClienteUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    nome: Optional[str] = None
    slug: Optional[str] = None
    descricao: Optional[str] = None
    telefone: Optional[str] = None
    whatsapp: Optional[str] = None
    endereco: Optional[str] = None
    mapsUrl: Optional[str] = None
    horario: Optional[str] = None
    instagram: Optional[str] = None
    facebook: Optional[str] = None
    tiktok: Optional[str] = None
    website: Optional[str] = None
    googleReviewUrl: Optional[str] = None
    seoTitle: Optional[str] = None
    seoDesc: Optional[str] = None
    seoKeywords: Optional[str] = None
    logoUrl: Optional[str] = None
    profileUrl: Optional[str] = None
    headerUrl: Optional[str] = None
    headerType: Optional[str] = None
    corFundo: Optional[str] = None
    corBotoes: Optional[str] = None
    status: Optional[str] = None
    servicos: Optional[List[Servico]] = None
    botoesPersonalizados: Optional[List[BotaoPersonalizado]] = None
    corBotoesOpacidade: Optional[float] = None


def validate_slug(slug: str):
    if not SLUG_REGEX.match(slug or ""):
        raise HTTPException(
            status_code=400,
            detail="Slug inválido. Use apenas letras minúsculas, números e hífens.",
        )


# ---------------- Routes ----------------
@api_router.get("/")
async def root():
    return {"message": "Digital Cards IA API"}


@api_router.post("/auth/login")
async def login(payload: LoginInput):
    email = (payload.email or "").lower().strip()
    user = await db.users.find_one({"email": email})
    if not user or not verify_password(payload.password, user.get("password_hash", "")):
        raise HTTPException(status_code=401, detail="E-mail ou senha inválidos.")
    token = create_access_token(user["id"], email)
    safe = {k: v for k, v in user.items() if k not in ("_id", "password_hash")}
    return {"access_token": token, "token_type": "bearer", "user": safe}


@api_router.get("/auth/me")
async def me(user: dict = Depends(require_auth)):
    return user


@api_router.post("/auth/logout")
async def logout(user: dict = Depends(require_auth)):
    return {"message": "Sessão encerrada com sucesso."}


@api_router.post("/auth/change-password")
async def change_password(payload: ChangePasswordInput, user: dict = Depends(require_auth)):
    if payload.new_password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="As novas senhas não coincidem.")
    if len(payload.new_password) < 8:
        raise HTTPException(status_code=400, detail="A nova senha deve ter pelo menos 8 caracteres.")
    full = await db.users.find_one({"id": user["id"]})
    if not full or not verify_password(payload.current_password, full.get("password_hash", "")):
        raise HTTPException(status_code=400, detail="Senha atual incorreta.")
    await db.users.update_one(
        {"id": user["id"]},
        {"$set": {"password_hash": hash_password(payload.new_password)}},
    )
    return {"message": "Senha alterada com sucesso. Faça login novamente."}


@api_router.post("/media/upload")
async def upload_media(field: str = Form(...), file: UploadFile = File(...), _user: dict = Depends(require_auth)):
    ext = file.filename.rsplit(".", 1)[-1].lower() if (file.filename and "." in file.filename) else ""
    is_video = ext in VIDEO_EXT
    allowed = (IMAGE_EXT | VIDEO_EXT) if field == "header" else IMAGE_EXT
    if ext not in allowed:
        msg = "Formato não suportado. Use JPG, PNG ou WEBP" + (", ou vídeo MP4/WEBM." if field == "header" else ".")
        raise HTTPException(status_code=400, detail=msg)
    data = await file.read()
    limit = MAX_VIDEO_BYTES if is_video else MAX_IMAGE_BYTES
    if len(data) > limit:
        raise HTTPException(
            status_code=400,
            detail="Vídeo muito grande. Limite de 25 MB." if is_video else "Imagem muito grande. Limite de 5 MB.",
        )
    content_type = MIME_TYPES.get(ext, file.content_type or "application/octet-stream")
    path = f"{APP_NAME}/uploads/{uuid.uuid4()}.{ext}"
    try:
        result = put_object(path, data, content_type)
    except Exception as e:
        logging.getLogger(__name__).error(f"Upload falhou: {e}")
        raise HTTPException(status_code=502, detail="Não foi possível enviar o arquivo. Tente novamente.")
    stored = result.get("path", path)
    await db.files.insert_one({
        "id": str(uuid.uuid4()),
        "storage_path": stored,
        "original_filename": file.filename,
        "content_type": content_type,
        "size": result.get("size", len(data)),
        "is_deleted": False,
        "created_at": now_iso(),
    })
    return {"path": stored, "type": "video" if is_video else "image", "content_type": content_type, "filename": file.filename}


@api_router.get("/files/{path:path}")
async def serve_file(path: str):
    record = await db.files.find_one({"storage_path": path, "is_deleted": False}, {"_id": 0})
    if not record:
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
    try:
        content, ct = get_object(path)
    except Exception:
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
    return Response(
        content=content,
        media_type=record.get("content_type") or ct,
        headers={"Cache-Control": "public, max-age=3600"},
    )


@api_router.get("/clientes", response_model=List[Cliente])
async def list_clientes(_user: dict = Depends(require_auth)):
    docs = await db.clientes.find({}, {"_id": 0}).sort("createdAt", -1).to_list(1000)
    return docs


@api_router.get("/clientes/{cliente_id}", response_model=Cliente)
async def get_cliente(cliente_id: str, _user: dict = Depends(require_auth)):
    doc = await db.clientes.find_one({"id": cliente_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Cliente não encontrado.")
    return doc


@api_router.post("/clientes", response_model=Cliente, status_code=201)
async def create_cliente(payload: ClienteCreate, _user: dict = Depends(require_auth)):
    validate_slug(payload.slug)
    existing = await db.clientes.find_one({"slug": payload.slug})
    if existing:
        raise HTTPException(status_code=409, detail="Este slug já está em uso. Escolha outro.")
    cliente = Cliente(**payload.model_dump())
    await db.clientes.insert_one(cliente.model_dump())
    return cliente


@api_router.put("/clientes/{cliente_id}", response_model=Cliente)
async def update_cliente(cliente_id: str, payload: ClienteUpdate, _user: dict = Depends(require_auth)):
    doc = await db.clientes.find_one({"id": cliente_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Cliente não encontrado.")

    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    # Defensivo: nunca despublicar por status vazio vindo do formulário.
    if updates.get("status") == "":
        updates.pop("status", None)

    if "slug" in updates:
        validate_slug(updates["slug"])
        clash = await db.clientes.find_one({"slug": updates["slug"], "id": {"$ne": cliente_id}})
        if clash:
            raise HTTPException(status_code=409, detail="Este slug já está em uso. Escolha outro.")

    updates["updatedAt"] = now_iso()
    await db.clientes.update_one({"id": cliente_id}, {"$set": updates})
    doc.update(updates)
    return doc


@api_router.delete("/clientes/{cliente_id}")
async def delete_cliente(cliente_id: str, _user: dict = Depends(require_auth)):
    result = await db.clientes.delete_one({"id": cliente_id})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Cliente não encontrado.")
    return {"message": "Cliente removido com sucesso."}


@api_router.get("/public/clientes/{slug}", response_model=Cliente)
async def get_public_cliente(slug: str):
    # Segurança: somente clientes publicados são expostos publicamente.
    # Rascunhos e slugs inexistentes retornam 404 sem vazar dados.
    doc = await db.clientes.find_one({"slug": slug, "status": "Publicado"}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Página não encontrada.")
    return doc


# ---------------- Leads / Demo ----------------
DEMO_DEFAULT = {
    "nome": "Studio Exemplo",
    "descricao": "Estúdio de beleza e estética avançada. Atendimento personalizado com hora marcada.",
    "telefone": "(11) 4000-0000",
    "whatsapp": "5511990000000",
    "endereco": "Av. Paulista, 1000 — Bela Vista, São Paulo/SP",
    "mapsUrl": "https://maps.google.com/?q=Av.+Paulista+1000+Sao+Paulo",
    "horario": "Segunda a Sexta: 09:00 — 19:00\nSábado: 09:00 — 16:00\nDomingo: Fechado",
    "instagram": "https://instagram.com/studioexemplo",
    "facebook": "https://facebook.com/studioexemplo",
    "tiktok": "",
    "website": "https://studioexemplo.com.br",
    "googleReviewUrl": "https://g.page/r/exemplo/review",
    "profileUrl": "https://images.unsplash.com/photo-1560250097-0b93528c311a?crop=entropy&cs=srgb&fm=jpg&w=400&q=80",
    "headerUrl": "https://images.pexels.com/photos/13068380/pexels-photo-13068380.jpeg?auto=compress&cs=tinysrgb&dpr=2&h=650&w=940",
    "headerType": "image",
    "corFundo": "#121215",
    "corBotoes": "#6366F1",
    "corBotoesOpacidade": 1.0,
    "servicos": [
        {"nome": "Corte & Escova", "preco": "A partir de R$ 80"},
        {"nome": "Coloração", "preco": "A partir de R$ 150"},
        {"nome": "Design de Sobrancelhas", "preco": "A partir de R$ 45"},
    ],
    "botoesPersonalizados": [],
}


@api_router.post("/leads", status_code=201)
async def create_lead(payload: LeadCreate):
    ev = await evaluate_coupon(payload.cupom)
    pct, desconto, final = _price_from_coupon(ev)
    data = payload.model_dump()
    data.pop("cupom", None)
    lead = Lead(
        **data,
        precoOriginal=BASE_PRICE,
        cupomCodigo=ev["codigo"],
        cupomValido=ev["valido"],
        percentualAplicado=pct,
        valorDesconto=desconto,
        valorFinal=final,
        motivoRecusa=(ev["motivo"] if (ev["codigo"] and not ev["valido"]) else ""),
    )
    await db.leads.insert_one(lead.model_dump())
    if ev["valido"] and ev["codigo"]:
        await db.coupons.update_one({"codigo": ev["codigo"]}, {"$inc": {"usos": 1}})
    return {"message": "Recebemos seu contato! Em breve entraremos em contato.", "id": lead.id}


@api_router.get("/leads", response_model=List[Lead])
async def list_leads(_user: dict = Depends(require_auth)):
    docs = await db.leads.find({}, {"_id": 0}).sort("createdAt", -1).to_list(1000)
    return docs


@api_router.patch("/leads/{lead_id}/status")
async def update_lead_status(lead_id: str, payload: LeadStatusUpdate, _user: dict = Depends(require_auth)):
    if payload.status not in LEAD_STATUSES:
        raise HTTPException(status_code=400, detail="Status inválido.")
    result = await db.leads.update_one({"id": lead_id}, {"$set": {"status": payload.status}})
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Lead não encontrado.")
    return {"message": "Status atualizado."}


@api_router.post("/coupons/validate")
async def validate_coupon(payload: dict):
    ev = await evaluate_coupon(payload.get("codigo"))
    pct, desconto, final = _price_from_coupon(ev)
    if not ev["codigo"]:
        msg = "Nenhum cupom informado."
    elif ev["valido"]:
        msg = f"Cupom aplicado: {pct}% de desconto. Valor final R$ {final:.2f}".replace(".", ",")
    else:
        msg = ev["motivo"] or "Cupom inválido."
    return {"valido": ev["valido"], "percentual": pct, "precoOriginal": BASE_PRICE, "valorDesconto": desconto, "valorFinal": final, "message": msg}


@api_router.get("/coupons", response_model=List[Coupon])
async def list_coupons(_user: dict = Depends(require_auth)):
    docs = await db.coupons.find({}, {"_id": 0}).sort("createdAt", -1).to_list(1000)
    return docs


@api_router.post("/coupons", response_model=Coupon, status_code=201)
async def create_coupon(payload: CouponCreate, _user: dict = Depends(require_auth)):
    codigo = (payload.codigo or "").strip().lower().replace(" ", "")
    if not codigo:
        raise HTTPException(status_code=400, detail="Informe o código do cupom.")
    if not (1 <= int(payload.percentual) <= 100):
        raise HTTPException(status_code=400, detail="O percentual deve estar entre 1% e 100%.")
    if await db.coupons.find_one({"codigo": codigo}):
        raise HTTPException(status_code=409, detail="Já existe um cupom com este código.")
    coupon = Coupon(**{**payload.model_dump(), "codigo": codigo, "percentual": int(payload.percentual)})
    await db.coupons.insert_one(coupon.model_dump())
    return coupon


@api_router.put("/coupons/{coupon_id}", response_model=Coupon)
async def update_coupon(coupon_id: str, payload: CouponUpdate, _user: dict = Depends(require_auth)):
    doc = await db.coupons.find_one({"id": coupon_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Cupom não encontrado.")
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    if "codigo" in updates:
        updates["codigo"] = updates["codigo"].strip().lower().replace(" ", "")
        clash = await db.coupons.find_one({"codigo": updates["codigo"], "id": {"$ne": coupon_id}})
        if clash:
            raise HTTPException(status_code=409, detail="Já existe um cupom com este código.")
    if "percentual" in updates and not (1 <= int(updates["percentual"]) <= 100):
        raise HTTPException(status_code=400, detail="O percentual deve estar entre 1% e 100%.")
    await db.coupons.update_one({"id": coupon_id}, {"$set": updates})
    doc.update(updates)
    return doc


@api_router.delete("/coupons/{coupon_id}")
async def delete_coupon(coupon_id: str, _user: dict = Depends(require_auth)):
    result = await db.coupons.delete_one({"id": coupon_id})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Cupom não encontrado.")
    return {"message": "Cupom removido com sucesso."}


# ---------------- QR Codes dinâmicos ----------------
QrTipo = Literal["google", "whatsapp", "pix", "instagram", "facebook", "tiktok", "url"]
HOST_REGEX = re.compile(r'^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$')
QR_HOST_RULES = {
    "whatsapp": ({"wa.me", "api.whatsapp.com"}, False, True),
    "instagram": ({"instagram.com", "www.instagram.com"}, False, True),
    "facebook": ({"facebook.com", "fb.com", "fb.me"}, True, False),
    "tiktok": ({"tiktok.com"}, True, False),
}


class DynamicQR(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    codigoInterno: Optional[str] = None
    nome: str
    token: str
    tipo: QrTipo
    targetUrl: Optional[str] = None
    clienteId: Optional[str] = None
    ativo: bool = True
    createdAt: str = Field(default_factory=now_iso)
    updatedAt: str = Field(default_factory=now_iso)


class QRCreate(BaseModel):
    nome: str
    tipo: QrTipo = "url"
    targetUrl: Optional[str] = None
    clienteId: Optional[str] = None
    ativo: bool = True


class QRUpdate(BaseModel):
    nome: Optional[str] = None
    tipo: Optional[QrTipo] = None
    targetUrl: Optional[str] = None
    clienteId: Optional[str] = None
    ativo: Optional[bool] = None


def validate_qr_target(tipo: str, url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="Informe o destino do QR Code.")
    if any(c.isspace() or ord(c) < 32 for c in url):
        raise HTTPException(status_code=400, detail="Destino inválido.")
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        raise HTTPException(status_code=400, detail="Destino inválido.")
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        if tipo == "pix":
            raise HTTPException(status_code=400, detail="Para Pix, informe um link/página Pix (http/https), não a chave Pix.")
        raise HTTPException(status_code=400, detail="O destino deve ser uma URL http ou https.")
    if not HOST_REGEX.match(host) or parts.username or parts.password:
        raise HTTPException(status_code=400, detail="Destino inválido.")
    rule = QR_HOST_RULES.get(tipo)
    if rule:
        hosts, allow_sub, https_only = rule
        ok = host in hosts or (allow_sub and any(host.endswith("." + h) for h in hosts))
        if not ok or (https_only and scheme != "https"):
            raise HTTPException(status_code=400, detail=f"Destino inválido para o tipo {tipo}.")
    return url


async def validate_qr_cliente(cliente_id: Optional[str]):
    if cliente_id and not await db.clientes.find_one({"id": cliente_id}, {"_id": 1}):
        raise HTTPException(status_code=400, detail="Cliente associado não encontrado.")


def _qr_code_number(code) -> int:
    m = re.fullmatch(r"QR-(\d+)", code or "")
    return int(m.group(1)) if m else 0


async def sync_qr_counter():
    codes = await db.qrcodes.find({"codigoInterno": {"$type": "string"}}, {"_id": 0, "codigoInterno": 1}).to_list(None)
    top = max([_qr_code_number(d["codigoInterno"]) for d in codes] or [0])
    await db.counters.update_one({"_id": "qrcodes"}, {"$max": {"seq": top}}, upsert=True)


async def next_qr_code() -> str:
    doc = await db.counters.find_one_and_update(
        {"_id": "qrcodes"}, {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER)
    return f"QR-{doc['seq']:04d}"


async def backfill_qr_codes():
    missing = await db.qrcodes.find({"codigoInterno": {"$exists": False}}, {"_id": 0, "id": 1}).sort("createdAt", 1).to_list(None)
    if not missing:
        return
    await sync_qr_counter()
    for d in missing:
        await db.qrcodes.update_one({"id": d["id"], "codigoInterno": {"$exists": False}}, {"$set": {"codigoInterno": await next_qr_code()}})


async def generate_qr_token() -> str:
    while True:
        token = secrets.token_urlsafe(9)
        if not await db.qrcodes.find_one({"token": token}, {"_id": 1}):
            return token


@api_router.post("/qrcodes", response_model=DynamicQR, status_code=201)
async def create_qrcode(payload: QRCreate, _user: dict = Depends(require_auth)):
    nome = payload.nome.strip()
    if not nome:
        raise HTTPException(status_code=400, detail="Informe o nome do QR Code.")
    target = validate_qr_target(payload.tipo, payload.targetUrl) if (payload.targetUrl or "").strip() else None
    cliente_id = payload.clienteId or None
    await validate_qr_cliente(cliente_id)
    qr = DynamicQR(nome=nome, codigoInterno=await next_qr_code(), token=await generate_qr_token(), tipo=payload.tipo,
                   targetUrl=target, clienteId=cliente_id, ativo=payload.ativo)
    await db.qrcodes.insert_one(qr.model_dump())
    return qr


@api_router.get("/qrcodes", response_model=List[DynamicQR])
async def list_qrcodes(q: Optional[str] = None, _user: dict = Depends(require_auth)):
    await backfill_qr_codes()
    query = {}
    if q and q.strip():
        rx = {"$regex": re.escape(q.strip()), "$options": "i"}
        query = {"$or": [{"codigoInterno": rx}, {"nome": rx}, {"token": rx}]}
    return await db.qrcodes.find(query, {"_id": 0}).sort("createdAt", -1).to_list(1000)


@api_router.get("/qrcodes/{qr_id}", response_model=DynamicQR)
async def get_qrcode(qr_id: str, _user: dict = Depends(require_auth)):
    doc = await db.qrcodes.find_one({"id": qr_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="QR Code não encontrado.")
    return doc


@api_router.put("/qrcodes/{qr_id}", response_model=DynamicQR)
async def update_qrcode(qr_id: str, payload: QRUpdate, _user: dict = Depends(require_auth)):
    doc = await db.qrcodes.find_one({"id": qr_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="QR Code não encontrado.")
    updates = payload.model_dump(exclude_unset=True)
    for k in ("nome", "tipo", "ativo"):
        if k in updates and updates[k] is None:
            updates.pop(k)
    if "targetUrl" in updates and not (updates["targetUrl"] or "").strip():
        updates["targetUrl"] = None
    if "nome" in updates:
        updates["nome"] = updates["nome"].strip()
        if not updates["nome"]:
            raise HTTPException(status_code=400, detail="Informe o nome do QR Code.")
    target = updates.get("targetUrl", doc.get("targetUrl"))
    if ("tipo" in updates or "targetUrl" in updates) and target:
        updates["targetUrl"] = validate_qr_target(updates.get("tipo", doc["tipo"]), target)
    if "clienteId" in updates:
        updates["clienteId"] = updates["clienteId"] or None
        await validate_qr_cliente(updates["clienteId"])
    updates["updatedAt"] = now_iso()
    await db.qrcodes.update_one({"id": qr_id}, {"$set": updates})
    doc.update(updates)
    return doc


@api_router.delete("/qrcodes/{qr_id}")
async def delete_qrcode(qr_id: str, _user: dict = Depends(require_auth)):
    result = await db.qrcodes.delete_one({"id": qr_id})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="QR Code não encontrado.")
    return {"message": "QR Code removido com sucesso."}


@api_router.get("/r/{token}")
async def qr_redirect(token: str):
    doc = await db.qrcodes.find_one({"token": token, "ativo": True}, {"_id": 0, "targetUrl": 1})
    if not doc or not doc.get("targetUrl"):
        raise HTTPException(status_code=404, detail="QR Code não encontrado.")
    return RedirectResponse(url=doc["targetUrl"], status_code=302, headers={"Cache-Control": "no-store"})


ALLOWED_DEMO_KEYS = {
    "nome", "descricao", "telefone", "whatsapp", "endereco", "mapsUrl", "horario",
    "instagram", "facebook", "tiktok", "website", "googleReviewUrl",
    "profileUrl", "headerUrl", "headerType", "corFundo", "corBotoes",
    "corBotoesOpacidade", "servicos", "botoesPersonalizados",
}


@api_router.get("/public/demo")
async def get_demo():
    doc = await db.demo_config.find_one({"id": "demo"}, {"_id": 0})
    if not doc:
        return {"id": "demo", **DEMO_DEFAULT}
    return doc


@api_router.put("/demo")
async def update_demo(payload: dict, _user: dict = Depends(require_auth)):
    updates = {k: payload[k] for k in ALLOWED_DEMO_KEYS if k in payload}
    updates["updatedAt"] = now_iso()
    await db.demo_config.update_one({"id": "demo"}, {"$set": updates}, upsert=True)
    doc = await db.demo_config.find_one({"id": "demo"}, {"_id": 0})
    return doc


# ---------------- Seed ----------------
SEED_CLIENTE = {
    "nome": "Studio Exemplo",
    "slug": "studio-exemplo",
    "descricao": "Estúdio de beleza e estética avançada. Atendimento personalizado com hora marcada no coração da cidade.",
    "telefone": "(11) 4000-0000",
    "whatsapp": "5511990000000",
    "endereco": "Av. Paulista, 1000 — Bela Vista, São Paulo/SP",
    "mapsUrl": "https://maps.google.com/?q=Av.+Paulista+1000+Sao+Paulo",
    "horario": "Segunda a Sexta: 09:00 — 19:00\nSábado: 09:00 — 16:00\nDomingo: Fechado",
    "instagram": "https://instagram.com/studioexemplo",
    "facebook": "https://facebook.com/studioexemplo",
    "tiktok": "https://tiktok.com/@studioexemplo",
    "website": "https://studioexemplo.com.br",
    "googleReviewUrl": "https://g.page/r/exemplo/review",
    "seoTitle": "Studio Exemplo — Beleza e Estética em São Paulo",
    "seoDesc": "Estúdio de beleza e estética avançada com atendimento personalizado.",
    "seoKeywords": "salão, estética, beleza, São Paulo",
    "corFundo": "#121215",
    "corBotoes": "#6366F1",
    "status": "Publicado",
}


@app.on_event("startup")
async def seed_db():
    logger = logging.getLogger(__name__)
    await db.qrcodes.create_index("token", unique=True)
    await ensure_catalog_indexes(db)
    await ensure_account_indexes(db)
    await backfill_qr_codes()
    await sync_qr_counter()
    await db.qrcodes.create_index("codigoInterno", unique=True, partialFilterExpression={"codigoInterno": {"$type": "string"}})
    try:
        init_storage()
        logger.info("Storage inicializado.")
    except Exception as e:
        logger.error(f"Falha ao inicializar storage: {e}")
    # Admin user (idempotent)
    admin_email = os.environ["ADMIN_EMAIL"].lower().strip()
    admin_password = os.environ["ADMIN_PASSWORD"]
    try:
        await db.users.create_index("email", unique=True)
    except Exception:
        pass
    existing_admin = await db.users.find_one({"email": admin_email})
    if not existing_admin:
        await db.users.insert_one({
            "id": str(uuid.uuid4()),
            "email": admin_email,
            "password_hash": hash_password(admin_password),
            "name": "Administrador",
            "role": "admin",
            "created_at": now_iso(),
        })
        logger.info("Seed: usuário admin criado.")
    # Observação: não sobrescrevemos a senha aqui para preservar
    # alterações feitas pelo próprio administrador em "Segurança da conta".

    # Cliente de demonstração (idempotente)
    existing = await db.clientes.find_one({"slug": SEED_CLIENTE["slug"]})
    if not existing:
        cliente = Cliente(**SEED_CLIENTE)
        await db.clientes.insert_one(cliente.model_dump())
        logger.info("Seed: cliente 'Studio Exemplo' criado.")

    # Configuração do mini site demonstrativo (idempotente)
    existing_demo = await db.demo_config.find_one({"id": "demo"})
    if not existing_demo:
        await db.demo_config.insert_one({"id": "demo", **DEMO_DEFAULT, "createdAt": now_iso()})
        logger.info("Seed: configuração 'demo' criada.")

    # Cupom inicial adriano10 (idempotente)
    if not await db.coupons.find_one({"codigo": "adriano10"}):
        await db.coupons.insert_one(Coupon(codigo="adriano10", percentual=10, ativo=True).model_dump())
        logger.info("Seed: cupom 'adriano10' criado.")


app.include_router(api_router)
catalog_accounts_router, catalog_actor = build_catalog_accounts(db, require_auth, JWT_SECRET, hash_password, verify_password)
app.include_router(build_catalog_router(db, catalog_actor, upload_media))
app.include_router(catalog_accounts_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get('CORS_ORIGINS', '*').split(','),
    allow_methods=["*"],
    allow_headers=["*"],
)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()
