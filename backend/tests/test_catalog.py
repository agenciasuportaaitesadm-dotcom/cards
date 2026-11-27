"""Backend tests: Catálogo WhatsApp (isolamento, público, inativos, validações)."""
import os
import uuid
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))
API = os.environ["REACT_APP_BACKEND_URL"].rstrip("/") + "/api"
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "agenciasuportaaitesadm@gmail.com")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "DigitalCards@2026")


@pytest.fixture(scope="module")
def h():
    r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture(scope="module")
def two(h):
    out = []
    for _ in range(2):
        slug = f"test-cat-{uuid.uuid4().hex[:8]}"
        c = requests.post(f"{API}/clientes", json={"nome": "TEST_ Cat", "slug": slug, "status": "Rascunho"}, headers=h).json()
        s = requests.put(f"{API}/catalog/settings/{c['id']}", json={"titulo": "Loja", "whatsapp": "+55 (11) 99999-0000"}, headers=h).json()
        out.append({"cliente": c, "catalog": s})
    yield out
    db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
    for x in out:
        cid = x["cliente"]["id"]
        for col in ("catalog_settings", "catalog_categories", "catalog_products"):
            db[col].delete_many({"clienteId": cid})
        requests.delete(f"{API}/clientes/{cid}", headers=h)


def _prod(h, x, **kw):
    body = {"clienteId": x["cliente"]["id"], "catalogId": x["catalog"]["id"], "nome": "Produto", **kw}
    return requests.post(f"{API}/catalog/products", json=body, headers=h)


def test_requires_auth(two):
    cid = two[0]["cliente"]["id"]
    assert requests.get(f"{API}/catalog/settings/{cid}").status_code in (401, 403)
    assert requests.get(f"{API}/catalog/products", params={"clienteId": cid}).status_code in (401, 403)


def test_settings_one_per_client(h, two):
    a = two[0]
    s = requests.put(f"{API}/catalog/settings/{a['cliente']['id']}", json={"descricao": "x"}, headers=h).json()
    assert s["id"] == a["catalog"]["id"] and s["slug"] == a["cliente"]["slug"] and s["whatsapp"] == "+55 (11) 99999-0000"


def test_isolation(h, two):
    a, b = two
    r = requests.post(f"{API}/catalog/products", json={"clienteId": a["cliente"]["id"], "catalogId": b["catalog"]["id"], "nome": "X"}, headers=h)
    assert r.status_code == 404
    cat_b = requests.post(f"{API}/catalog/categories", json={"clienteId": b["cliente"]["id"], "catalogId": b["catalog"]["id"], "nome": "B"}, headers=h).json()
    assert _prod(h, a, categoriaId=cat_b["id"]).status_code == 400
    pa = _prod(h, a, nome="Só A").json()
    assert requests.put(f"{API}/catalog/products/{pa['id']}", json={"clienteId": b["cliente"]["id"], "nome": "hack"}, headers=h).status_code == 404
    moved = requests.put(f"{API}/catalog/products/{pa['id']}", json={"catalogId": b["catalog"]["id"]}, headers=h).json()
    assert moved["catalogId"] == a["catalog"]["id"] and moved["clienteId"] == a["cliente"]["id"]
    lb = requests.get(f"{API}/catalog/products", params={"clienteId": b["cliente"]["id"]}, headers=h).json()
    assert all(p["clienteId"] == b["cliente"]["id"] for p in lb) and not any(p["id"] == pa["id"] for p in lb)
    pub_b = requests.get(f"{API}/public/catalog/{b['cliente']['slug']}").json()
    assert not any(p["id"] == pa["id"] for p in pub_b["products"])


def test_validations(h, two):
    a = two[0]
    assert _prod(h, a, nome="  ").status_code == 400
    assert _prod(h, a, preco=-1).status_code == 400
    assert _prod(h, a, preco="abc").status_code == 422
    for bad in ("javascript:alert(1)", "data:image/png;base64,xx", "vbscript:x", "ftp://x.com/a.png"):
        assert _prod(h, a, imagemUrl=bad).status_code == 400, bad
    ok = _prod(h, a, preco=None, imagemUrl="").json()
    assert ok["preco"] is None and ok["imagemUrl"] is None
    assert requests.post(f"{API}/catalog/categories", json={"clienteId": a["cliente"]["id"], "catalogId": a["catalog"]["id"], "nome": ""}, headers=h).status_code == 400
    assert requests.post(f"{API}/catalog/categories", json={"catalogId": a["catalog"]["id"], "nome": "x"}, headers=h).status_code == 400


def test_public_active_and_inactive(h, two):
    a = two[0]
    cid, kid = a["cliente"]["id"], a["catalog"]["id"]
    cat_on = requests.post(f"{API}/catalog/categories", json={"clienteId": cid, "catalogId": kid, "nome": "On"}, headers=h).json()
    cat_off = requests.post(f"{API}/catalog/categories", json={"clienteId": cid, "catalogId": kid, "nome": "Off", "ativo": False}, headers=h).json()
    p_on = _prod(h, a, nome="Visível", preco=19.9, categoriaId=cat_on["id"], imagemUrl="https://example.com/a.png").json()
    p_off = _prod(h, a, nome="Inativo", ativo=False).json()
    p_in_off_cat = _prod(h, a, nome="Cat inativa", categoriaId=cat_off["id"]).json()
    slug = a["cliente"]["slug"]
    r = requests.get(f"{API}/public/catalog/{slug}")
    assert r.status_code == 200
    d = r.json()
    assert set(d) == {"catalog", "categories", "products"}
    assert set(d["catalog"]) == {"id", "slug", "titulo", "descricao", "whatsapp", "mensagemInicial", "path", "ativo"}
    assert d["catalog"]["ativo"] is True
    ids = {p["id"] for p in d["products"]}
    assert p_on["id"] in ids and p_off["id"] not in ids and p_in_off_cat["id"] not in ids
    assert {c["id"] for c in d["categories"]} == {cat_on["id"]}
    assert all("clienteId" not in p and "createdAt" not in p for p in d["products"])
    assert requests.get(f"{API}/public/catalog/{slug}/categories").json() == d["categories"]
    assert requests.get(f"{API}/public/catalog/{slug}/products").json() == d["products"]
    requests.put(f"{API}/catalog/settings/{cid}", json={"ativo": False}, headers=h)
    for path in ("", "/categories", "/products"):
        assert requests.get(f"{API}/public/catalog/{slug}{path}").status_code == 404
    assert requests.get(f"{API}/public/catalog/nao-existe-{uuid.uuid4().hex[:6]}").status_code == 404


def test_delete_category_unlinks_products(h, two):
    a = two[1]
    c = requests.post(f"{API}/catalog/categories", json={"clienteId": a["cliente"]["id"], "catalogId": a["catalog"]["id"], "nome": "Tmp"}, headers=h).json()
    p = _prod(h, a, categoriaId=c["id"]).json()
    assert requests.delete(f"{API}/catalog/categories/{c['id']}", headers=h).status_code == 200
    lst = requests.get(f"{API}/catalog/products", params={"clienteId": a["cliente"]["id"]}, headers=h).json()
    assert next(x for x in lst if x["id"] == p["id"])["categoriaId"] is None
    assert requests.delete(f"{API}/catalog/products/{p['id']}", headers=h).status_code == 200
