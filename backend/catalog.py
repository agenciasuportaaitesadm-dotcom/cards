"""Catálogo WhatsApp: módulo independente (contrato de API estável)."""
import math
import re
import unicodedata
import uuid
from datetime import datetime, timezone
from typing import List, Optional
from urllib.parse import urlsplit, unquote

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict

MAX_IMAGES = 8
FILES_MARKER = "/api/files/"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:80].strip("-") or "produto"


def image_list(doc: dict) -> list:
    urls = doc.get("imageUrls")
    if isinstance(urls, list) and urls:
        return urls
    return [doc["imagemUrl"]] if doc.get("imagemUrl") else []


def present(doc: dict) -> dict:
    doc["imageUrls"] = image_list(doc)
    doc["imagemUrl"] = doc["imageUrls"][0] if doc["imageUrls"] else None
    return doc


def file_path_of(url: str) -> Optional[str]:
    path = urlsplit(url).path
    i = path.find(FILES_MARKER)
    return unquote(path[i + len(FILES_MARKER):]) if i >= 0 else None


def _clean_image(url: Optional[str]) -> Optional[str]:
    url = (url or "").strip()
    if not url:
        return None
    if len(url) > 2048 or any(c.isspace() or ord(c) < 32 for c in url):
        raise HTTPException(status_code=400, detail="imagemUrl inválida.")
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise HTTPException(status_code=400, detail="imagemUrl deve começar com http:// ou https://.")
    return url


def _clean_price(preco):
    if preco is None:
        return None
    if isinstance(preco, bool) or not math.isfinite(preco) or preco < 0:
        raise HTTPException(status_code=400, detail="Preço deve ser numérico e não negativo.")
    return round(float(preco), 2)


def _required(value: Optional[str], label: str) -> str:
    value = (value or "").strip()
    if not value:
        raise HTTPException(status_code=400, detail=f"Informe {label}.")
    return value


class _In(BaseModel):
    model_config = ConfigDict(extra="ignore")


class SettingsIn(_In):
    ativo: Optional[bool] = None
    titulo: Optional[str] = None
    descricao: Optional[str] = None
    whatsapp: Optional[str] = None
    mensagemInicial: Optional[str] = None


class CategoryIn(_In):
    clienteId: Optional[str] = None
    catalogId: Optional[str] = None
    nome: Optional[str] = None
    ordem: Optional[int] = None
    ativo: Optional[bool] = None


class ProductIn(_In):
    clienteId: Optional[str] = None
    catalogId: Optional[str] = None
    categoriaId: Optional[str] = None
    nome: Optional[str] = None
    descricao: Optional[str] = None
    preco: Optional[float] = None
    imagemUrl: Optional[str] = None
    imageUrls: Optional[List[str]] = None
    sku: Optional[str] = None
    ordem: Optional[int] = None
    ativo: Optional[bool] = None


PUBLIC_CATALOG = {"_id": 0, "id": 1, "slug": 1, "titulo": 1, "descricao": 1, "whatsapp": 1, "mensagemInicial": 1, "ativo": 1}
PUBLIC_CATEGORY = {"_id": 0, "id": 1, "nome": 1, "ordem": 1}
PUBLIC_PRODUCT = {"_id": 0, "id": 1, "categoriaId": 1, "slug": 1, "nome": 1, "descricao": 1, "preco": 1,
                  "imagemUrl": 1, "imageUrls": 1, "sku": 1, "ordem": 1}


def catalog_path(slug: str) -> str:
    return f"/catalogo/{slug}"


def public_product_view(p: dict, catalog_slug: str) -> dict:
    present(p)
    p["path"] = f"{catalog_path(catalog_slug)}/produto/{p['slug']}" if p.get("slug") else None
    return p


def build_catalog_router(db, catalog_actor, upload_media=None) -> APIRouter:
    router = APIRouter(prefix="/api")

    async def unique_product_slug(catalog_id: str, nome: str) -> str:
        base = slugify(nome)
        slug, n = base, 2
        while await db.catalog_products.find_one({"catalogId": catalog_id, "slug": slug}, {"_id": 1}):
            slug, n = f"{base}-{n}", n + 1
        return slug

    async def backfill_product_slugs(catalog_id: Optional[str] = None):
        q = {"slug": {"$exists": False}}
        if catalog_id:
            q["catalogId"] = catalog_id
        missing = await db.catalog_products.find(q, {"_id": 0, "id": 1, "catalogId": 1, "nome": 1}).sort("createdAt", 1).to_list(None)
        for p in missing:
            await db.catalog_products.update_one(
                {"id": p["id"], "slug": {"$exists": False}},
                {"$set": {"slug": await unique_product_slug(p["catalogId"], p.get("nome") or "")}})

    async def clean_gallery(urls: list, actor: dict, cliente_id: str, existing: Optional[dict] = None) -> list:
        if len(urls) > MAX_IMAGES:
            raise HTTPException(status_code=400, detail=f"Máximo de {MAX_IMAGES} fotos por produto.")
        out = []
        for u in urls:
            u = _clean_image(u)
            if u and u not in out:
                out.append(u)
        if is_client(actor):
            allowed = set(image_list(existing or {}))
            for u in out:
                path = file_path_of(u)
                if u in allowed or path is None:
                    continue
                if not await db.files.find_one({"storage_path": path, "is_deleted": False, "catalogClienteId": cliente_id}, {"_id": 1}):
                    raise HTTPException(status_code=400, detail="Imagem não pertence a este cliente.")
        return out

    def gallery_input(data: dict) -> Optional[list]:
        if data.get("imageUrls") is not None:
            return list(data["imageUrls"])
        if "imagemUrl" in data:
            return [data["imagemUrl"]] if (data["imagemUrl"] or "").strip() else []
        return None

    async def catalog_of(cliente_id: str) -> Optional[dict]:
        return await db.catalog_settings.find_one({"clienteId": cliente_id}, {"_id": 0, "id": 1, "clienteId": 1, "slug": 1})

    def is_client(actor: dict) -> bool:
        return actor["role"] == "catalog_client"

    def guard(actor: dict, cliente_id: Optional[str], label: str):
        if is_client(actor) and cliente_id != actor["clienteId"]:
            raise HTTPException(status_code=404, detail=f"{label} não encontrado.")

    def scope(actor: dict, cliente_id: Optional[str]) -> str:
        cid = actor["clienteId"] if is_client(actor) else cliente_id
        return _required(cid, "o clienteId")

    async def resolve_owner(actor: dict, payload) -> dict:
        if is_client(actor):
            payload.clienteId = actor["clienteId"]
            if not payload.catalogId:
                own = await db.catalog_settings.find_one({"clienteId": actor["clienteId"]}, {"_id": 0, "id": 1})
                payload.catalogId = own and own["id"]
        return await owned_catalog(payload.clienteId, payload.catalogId)

    async def find_owned(collection, item_id: str, actor: dict, payload_cliente: Optional[str], label: str) -> dict:
        doc = await collection.find_one({"id": item_id}, {"_id": 0})
        if not doc or (payload_cliente and not is_client(actor) and payload_cliente != doc["clienteId"]):
            raise HTTPException(status_code=404, detail=f"{label} não encontrado.")
        guard(actor, doc["clienteId"], label)
        return doc

    async def owned_catalog(cliente_id: Optional[str], catalog_id: Optional[str]) -> dict:
        cliente_id = _required(cliente_id, "o clienteId")
        catalog_id = _required(catalog_id, "o catalogId")
        cat = await db.catalog_settings.find_one({"id": catalog_id, "clienteId": cliente_id}, {"_id": 0})
        if not cat:
            raise HTTPException(status_code=404, detail="Catálogo não encontrado para este cliente.")
        return cat

    async def check_category(categoria_id: Optional[str], catalog: dict) -> Optional[str]:
        if not categoria_id:
            return None
        if not await db.catalog_categories.find_one(
                {"id": categoria_id, "catalogId": catalog["id"], "clienteId": catalog["clienteId"]}, {"_id": 1}):
            raise HTTPException(status_code=400, detail="Categoria não pertence a este catálogo.")
        return categoria_id

    # ---------- Admin: settings ----------
    @router.get("/catalog/settings/{cliente_id}")
    async def get_settings(cliente_id: str, actor: dict = Depends(catalog_actor)):
        guard(actor, cliente_id, "Catálogo")
        doc = await db.catalog_settings.find_one({"clienteId": cliente_id}, {"_id": 0})
        if not doc:
            raise HTTPException(status_code=404, detail="Catálogo não encontrado.")
        return doc

    @router.put("/catalog/settings/{cliente_id}")
    async def put_settings(cliente_id: str, payload: SettingsIn, actor: dict = Depends(catalog_actor)):
        guard(actor, cliente_id, "Catálogo")
        cliente = await db.clientes.find_one({"id": cliente_id}, {"_id": 0, "id": 1, "slug": 1, "nome": 1})
        if not cliente:
            raise HTTPException(status_code=404, detail="Cliente não encontrado.")
        updates = {k: v for k, v in payload.model_dump(exclude_unset=True).items() if v is not None}
        for k in ("titulo", "descricao", "whatsapp", "mensagemInicial"):
            if k in updates:
                updates[k] = str(updates[k]).strip()
        now = _now()
        doc = await db.catalog_settings.find_one({"clienteId": cliente_id}, {"_id": 0})
        if doc:
            updates["updatedAt"] = now
            await db.catalog_settings.update_one({"id": doc["id"]}, {"$set": updates})
            doc.update(updates)
            return doc
        doc = {"id": str(uuid.uuid4()), "clienteId": cliente_id, "slug": cliente["slug"], "ativo": True,
               "titulo": cliente.get("nome") or "", "descricao": "", "whatsapp": "", "mensagemInicial": "",
               **updates, "createdAt": now, "updatedAt": now}
        await db.catalog_settings.insert_one(dict(doc))
        return doc

    # ---------- Admin: categories ----------
    @router.get("/catalog/categories")
    async def list_categories(clienteId: Optional[str] = None, actor: dict = Depends(catalog_actor)):
        cat = await catalog_of(scope(actor, clienteId))
        if not cat:
            return []
        return await db.catalog_categories.find(
            {"catalogId": cat["id"], "clienteId": cat["clienteId"]}, {"_id": 0}).sort("ordem", 1).to_list(1000)

    @router.post("/catalog/categories", status_code=201)
    async def create_category(payload: CategoryIn, actor: dict = Depends(catalog_actor)):
        cat = await resolve_owner(actor, payload)
        now = _now()
        doc = {"id": str(uuid.uuid4()), "catalogId": cat["id"], "clienteId": cat["clienteId"],
               "nome": _required(payload.nome, "o nome da categoria"), "ordem": payload.ordem or 0,
               "ativo": True if payload.ativo is None else payload.ativo, "createdAt": now, "updatedAt": now}
        await db.catalog_categories.insert_one(dict(doc))
        return doc

    @router.put("/catalog/categories/{item_id}")
    async def update_category(item_id: str, payload: CategoryIn, actor: dict = Depends(catalog_actor)):
        doc = await find_owned(db.catalog_categories, item_id, actor, payload.clienteId, "Categoria")
        updates = {k: v for k, v in payload.model_dump(exclude_unset=True).items()
                   if k in ("nome", "ordem", "ativo") and v is not None}
        if "nome" in updates:
            updates["nome"] = _required(updates["nome"], "o nome da categoria")
        updates["updatedAt"] = _now()
        await db.catalog_categories.update_one({"id": item_id}, {"$set": updates})
        doc.update(updates)
        return doc

    @router.delete("/catalog/categories/{item_id}")
    async def delete_category(item_id: str, actor: dict = Depends(catalog_actor)):
        doc = await find_owned(db.catalog_categories, item_id, actor, None, "Categoria")
        await db.catalog_categories.delete_one({"id": item_id})
        await db.catalog_products.update_many(
            {"catalogId": doc["catalogId"], "clienteId": doc["clienteId"], "categoriaId": item_id},
            {"$set": {"categoriaId": None, "updatedAt": _now()}})
        return {"message": "Categoria removida."}

    # ---------- Admin: products ----------
    @router.get("/catalog/products")
    async def list_products(clienteId: Optional[str] = None, actor: dict = Depends(catalog_actor)):
        cat = await catalog_of(scope(actor, clienteId))
        if not cat:
            return []
        await backfill_product_slugs(cat["id"])
        items = await db.catalog_products.find(
            {"catalogId": cat["id"], "clienteId": cat["clienteId"]}, {"_id": 0}).sort([("ordem", 1), ("createdAt", 1)]).to_list(5000)
        return [public_product_view(p, cat["slug"]) for p in items]

    @router.get("/catalog/integrity")
    async def catalog_integrity(actor: dict = Depends(catalog_actor)):
        if is_client(actor):
            raise HTTPException(status_code=404, detail="Não encontrado.")
        owners = {c["id"]: c["clienteId"] for c in await db.catalog_settings.find({}, {"_id": 0, "id": 1, "clienteId": 1}).to_list(None)}
        cats = {c["id"]: c for c in await db.catalog_categories.find({}, {"_id": 0, "id": 1, "catalogId": 1, "ativo": 1}).to_list(None)}
        report = {"productsWithoutCatalog": 0, "productsClienteMismatch": 0, "productsWithMissingCategory": 0,
                  "productsInInactiveCategory": 0, "categoriesWithoutCatalog": 0, "categoriesClienteMismatch": 0}
        for c in await db.catalog_categories.find({}, {"_id": 0, "catalogId": 1, "clienteId": 1}).to_list(None):
            if c.get("catalogId") not in owners:
                report["categoriesWithoutCatalog"] += 1
            elif owners[c["catalogId"]] != c.get("clienteId"):
                report["categoriesClienteMismatch"] += 1
        for p in await db.catalog_products.find({}, {"_id": 0, "catalogId": 1, "clienteId": 1, "categoriaId": 1}).to_list(None):
            if p.get("catalogId") not in owners:
                report["productsWithoutCatalog"] += 1
            elif owners[p["catalogId"]] != p.get("clienteId"):
                report["productsClienteMismatch"] += 1
            if p.get("categoriaId"):
                cat = cats.get(p["categoriaId"])
                if not cat or cat.get("catalogId") != p.get("catalogId"):
                    report["productsWithMissingCategory"] += 1
                elif not cat.get("ativo"):
                    report["productsInInactiveCategory"] += 1
        return report

    @router.post("/catalog/media/upload")
    async def catalog_upload(file: UploadFile = File(...), clienteId: Optional[str] = Form(None),
                             actor: dict = Depends(catalog_actor)):
        cid = scope(actor, clienteId)
        if not await catalog_of(cid):
            raise HTTPException(status_code=404, detail="Catálogo não encontrado.")
        result = await upload_media(field="catalog", file=file, _user=actor)
        await db.files.update_one({"storage_path": result["path"]}, {"$set": {"catalogClienteId": cid}})
        return result

    @router.post("/catalog/products", status_code=201)
    async def create_product(payload: ProductIn, actor: dict = Depends(catalog_actor)):
        cat = await resolve_owner(actor, payload)
        nome = _required(payload.nome, "o nome do produto")
        gallery = await clean_gallery(gallery_input(payload.model_dump()) or [], actor, cat["clienteId"])
        now = _now()
        doc = {"id": str(uuid.uuid4()), "catalogId": cat["id"], "clienteId": cat["clienteId"],
               "categoriaId": await check_category(payload.categoriaId, cat),
               "slug": await unique_product_slug(cat["id"], nome),
               "nome": nome, "descricao": (payload.descricao or "").strip(),
               "preco": _clean_price(payload.preco), "imagemUrl": gallery[0] if gallery else None, "imageUrls": gallery,
               "sku": (payload.sku or "").strip() or None, "ordem": payload.ordem or 0,
               "ativo": True if payload.ativo is None else payload.ativo, "createdAt": now, "updatedAt": now}
        await db.catalog_products.insert_one(dict(doc))
        return public_product_view(doc, cat["slug"])

    @router.put("/catalog/products/{item_id}")
    async def update_product(item_id: str, payload: ProductIn, actor: dict = Depends(catalog_actor)):
        doc = await find_owned(db.catalog_products, item_id, actor, payload.clienteId, "Produto")
        data = payload.model_dump(exclude_unset=True)
        updates = {}
        if "nome" in data:
            updates["nome"] = _required(data["nome"], "o nome do produto")
        if "descricao" in data:
            updates["descricao"] = (data["descricao"] or "").strip()
        if "preco" in data:
            updates["preco"] = _clean_price(data["preco"])
        gallery = gallery_input(data)
        if gallery is not None:
            updates["imageUrls"] = await clean_gallery(gallery, actor, doc["clienteId"], doc)
            updates["imagemUrl"] = updates["imageUrls"][0] if updates["imageUrls"] else None
        if "sku" in data:
            updates["sku"] = (data["sku"] or "").strip() or None
        if "categoriaId" in data:
            updates["categoriaId"] = await check_category(data["categoriaId"], {"id": doc["catalogId"], "clienteId": doc["clienteId"]})
        for k in ("ordem", "ativo"):
            if data.get(k) is not None:
                updates[k] = data[k]
        updates["updatedAt"] = _now()
        await db.catalog_products.update_one({"id": item_id}, {"$set": updates})
        doc.update(updates)
        cat = await db.catalog_settings.find_one({"id": doc["catalogId"]}, {"_id": 0, "slug": 1})
        return public_product_view(doc, cat["slug"] if cat else "")

    @router.delete("/catalog/products/{item_id}")
    async def delete_product(item_id: str, actor: dict = Depends(catalog_actor)):
        await find_owned(db.catalog_products, item_id, actor, None, "Produto")
        await db.catalog_products.delete_one({"id": item_id})
        return {"message": "Produto removido."}

    # ---------- Public ----------
    async def public_catalog(slug: str) -> dict:
        cat = await db.catalog_settings.find_one({"slug": slug, "ativo": True}, {**PUBLIC_CATALOG, "clienteId": 1})
        if not cat:
            raise HTTPException(status_code=404, detail="Catálogo não encontrado.")
        return cat

    async def public_categories(cat: dict) -> list:
        return await db.catalog_categories.find(
            {"catalogId": cat["id"], "clienteId": cat["clienteId"], "ativo": True}, PUBLIC_CATEGORY
        ).sort("ordem", 1).to_list(1000)

    def public_filter(cat: dict, categories: list) -> dict:
        return {"catalogId": cat["id"], "clienteId": cat["clienteId"], "ativo": True,
                "$or": [{"categoriaId": None}, {"categoriaId": {"$in": [c["id"] for c in categories]}}]}

    async def public_products(cat: dict, categories: list) -> list:
        await backfill_product_slugs(cat["id"])
        items = await db.catalog_products.find(public_filter(cat, categories), PUBLIC_PRODUCT
                                               ).sort([("ordem", 1), ("createdAt", 1)]).to_list(5000)
        return [public_product_view(p, cat["slug"]) for p in items]

    def public_catalog_view(cat: dict) -> dict:
        view = {k: cat.get(k) for k in ("id", "slug", "titulo", "descricao", "whatsapp", "mensagemInicial")}
        view["path"] = catalog_path(cat["slug"])
        return view

    @router.get("/public/catalog/{slug}")
    async def get_public_catalog(slug: str):
        cat = await public_catalog(slug)
        categories = await public_categories(cat)
        products = await public_products(cat, categories)
        return {"catalog": {**public_catalog_view(cat), "ativo": cat["ativo"]}, "categories": categories, "products": products}

    @router.get("/public/catalog/{slug}/products/{produto_slug}")
    async def get_public_product(slug: str, produto_slug: str):
        cat = await public_catalog(slug)
        categories = await public_categories(cat)
        await backfill_product_slugs(cat["id"])
        p = await db.catalog_products.find_one({**public_filter(cat, categories), "slug": produto_slug}, PUBLIC_PRODUCT)
        if not p:
            raise HTTPException(status_code=404, detail="Produto não encontrado.")
        return {"catalog": public_catalog_view(cat), "product": public_product_view(p, cat["slug"])}

    @router.get("/public/catalog/{slug}/categories")
    async def get_public_categories(slug: str):
        return await public_categories(await public_catalog(slug))

    @router.get("/public/catalog/{slug}/products")
    async def get_public_products(slug: str):
        cat = await public_catalog(slug)
        return await public_products(cat, await public_categories(cat))

    return router


async def ensure_catalog_indexes(db):
    await db.catalog_settings.create_index("clienteId", unique=True)
    await db.catalog_settings.create_index("slug", unique=True)
    await db.catalog_categories.create_index([("clienteId", 1), ("catalogId", 1)])
    await db.catalog_products.create_index([("clienteId", 1), ("catalogId", 1)])
    await db.catalog_products.create_index([("catalogId", 1), ("slug", 1)], unique=True,
                                           partialFilterExpression={"slug": {"$type": "string"}})
