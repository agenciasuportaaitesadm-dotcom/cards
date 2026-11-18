"""Backend tests: visibilidade admin/cliente/público, galeria e links amigáveis do Catálogo."""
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
PWD = "Temp-" + uuid.uuid4().hex[:10]
IMG = [f"https://example.com/foto-{i}.webp" for i in range(1, 4)]


def _db():
    return MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]


@pytest.fixture(scope="module")
def h():
    r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture(scope="module")
def env(h):
    out, paths = [], []
    for _ in range(2):
        slug = f"test-gal-{uuid.uuid4().hex[:8]}"
        c = requests.post(f"{API}/clientes", json={"nome": "TEST_ Gal", "slug": slug, "status": "Rascunho"}, headers=h).json()
        s = requests.put(f"{API}/catalog/settings/{c['id']}", json={"titulo": "Loja"}, headers=h).json()
        email = f"test_{uuid.uuid4().hex[:8]}@example.com"
        requests.post(f"{API}/catalog/accounts", json={"clienteId": c["id"], "email": email, "password": PWD}, headers=h)
        tok = requests.post(f"{API}/catalog/auth/login", json={"email": email, "password": PWD}).json()["access_token"]
        out.append({"cliente": c, "catalog": s, "email": email, "t": {"Authorization": f"Bearer {tok}"}, "paths": paths})
    yield out
    db = _db()
    for x in out:
        cid = x["cliente"]["id"]
        for col in ("catalog_settings", "catalog_categories", "catalog_products", "catalog_accounts"):
            db[col].delete_many({"clienteId": cid})
        db.catalog_login_attempts.delete_many({"email": x["email"]})
        requests.delete(f"{API}/clientes/{cid}", headers=h)
    db.files.delete_many({"storage_path": {"$in": paths}})


def _ids(lst):
    return {p["id"] for p in lst}


def test_visibility_admin_client_public(h, env):
    a, b = env
    pa = requests.post(f"{API}/catalog/products", json={"clienteId": a["cliente"]["id"], "catalogId": a["catalog"]["id"],
                       "nome": "Camiseta Básica Ação!", "imageUrls": IMG}, headers=h)
    assert pa.status_code == 201, pa.text
    pa = pa.json()
    assert requests.get(f"{API}/catalog/auth/me", headers=a["t"]).json()["catalogId"] == a["catalog"]["id"]
    assert pa["id"] in _ids(requests.get(f"{API}/catalog/products", headers=a["t"]).json())
    assert pa["id"] not in _ids(requests.get(f"{API}/catalog/products", headers=b["t"]).json())
    pub = requests.get(f"{API}/public/catalog/{a['cliente']['slug']}").json()
    assert pa["id"] in _ids(pub["products"])
    pc = requests.post(f"{API}/catalog/products", json={"nome": "Produto do cliente", "clienteId": b["cliente"]["id"]}, headers=a["t"])
    assert pc.status_code == 201 and pc.json()["catalogId"] == a["catalog"]["id"]
    pc = pc.json()
    admin_list = _ids(requests.get(f"{API}/catalog/products", params={"clienteId": a["cliente"]["id"]}, headers=h).json())
    assert {pa["id"], pc["id"]} <= admin_list
    assert {pa["id"], pc["id"]} <= _ids(requests.get(f"{API}/public/catalog/{a['cliente']['slug']}").json()["products"])
    assert not admin_list & _ids(requests.get(f"{API}/catalog/products", params={"clienteId": b["cliente"]["id"]}, headers=h).json())
    a["pa"], a["pc"] = pa, pc


def test_gallery_order_and_compat(h, env):
    a = env[0]
    pa = a["pa"]
    assert pa["imageUrls"] == IMG and pa["imagemUrl"] == IMG[0]
    pub = next(p for p in requests.get(f"{API}/public/catalog/{a['cliente']['slug']}").json()["products"] if p["id"] == pa["id"])
    assert pub["imageUrls"] == IMG and pub["imagemUrl"] == IMG[0]
    rev = list(reversed(IMG))
    e = requests.put(f"{API}/catalog/products/{pa['id']}", json={"imageUrls": rev}, headers=h).json()
    assert e["imageUrls"] == rev and e["imagemUrl"] == rev[0]
    leg = requests.put(f"{API}/catalog/products/{pa['id']}", json={"imagemUrl": "https://example.com/legacy.png"}, headers=h).json()
    assert leg["imageUrls"] == ["https://example.com/legacy.png"]
    bad = lambda body: requests.post(f"{API}/catalog/products", json={"clienteId": a["cliente"]["id"], "catalogId": a["catalog"]["id"], "nome": "x", **body}, headers=h).status_code
    assert bad({"imageUrls": [f"https://e.com/{i}.png" for i in range(9)]}) == 400
    for u in ("javascript:alert(1)", "data:image/png;base64,AAAA", "vbscript:x"):
        assert bad({"imageUrls": ["https://e.com/a.png", u]}) == 400


def test_legacy_product_only_imagemurl(h, env):
    a = env[0]
    legacy = {"id": str(uuid.uuid4()), "catalogId": a["catalog"]["id"], "clienteId": a["cliente"]["id"], "categoriaId": None,
              "nome": "Produto Antigo", "descricao": "", "preco": 10.0, "imagemUrl": "https://example.com/antiga.jpg",
              "sku": None, "ordem": 0, "ativo": True, "createdAt": "2020-01-01T00:00:00+00:00", "updatedAt": "2020-01-01T00:00:00+00:00"}
    _db().catalog_products.insert_one(dict(legacy))
    pub = requests.get(f"{API}/public/catalog/{a['cliente']['slug']}").json()
    p = next(x for x in pub["products"] if x["id"] == legacy["id"])
    assert p["imagemUrl"] == legacy["imagemUrl"] and p["imageUrls"] == [legacy["imagemUrl"]]
    assert p["slug"] == "produto-antigo"
    stored = _db().catalog_products.find_one({"id": legacy["id"]})
    assert stored["imagemUrl"] == legacy["imagemUrl"] and "imageUrls" not in stored and stored["nome"] == "Produto Antigo"


def test_friendly_slug_and_public_product(h, env):
    a = env[0]
    pa, slug = a["pa"], a["cliente"]["slug"]
    assert pa["slug"] == "camiseta-basica-acao" and pa["path"] == f"/catalogo/{slug}/produto/camiseta-basica-acao"
    dup = requests.post(f"{API}/catalog/products", json={"nome": "Camiseta básica ação"}, headers=a["t"]).json()
    assert dup["slug"] == "camiseta-basica-acao-2"
    ren = requests.put(f"{API}/catalog/products/{pa['id']}", json={"nome": "Outro nome"}, headers=h).json()
    assert ren["slug"] == "camiseta-basica-acao"
    r = requests.get(f"{API}/public/catalog/{slug}/products/camiseta-basica-acao")
    assert r.status_code == 200
    d = r.json()
    assert d["product"]["id"] == pa["id"] and d["catalog"]["path"] == f"/catalogo/{slug}"
    assert not {"clienteId", "catalogId", "createdAt", "updatedAt"} & set(d["product"])
    assert "clienteId" not in d["catalog"]
    requests.put(f"{API}/catalog/products/{dup['id']}", json={"ativo": False}, headers=h)
    assert requests.get(f"{API}/public/catalog/{slug}/products/camiseta-basica-acao-2").status_code == 404
    assert requests.get(f"{API}/public/catalog/{slug}/products/nao-existe").status_code == 404
    assert requests.get(f"{API}/public/catalog/{env[1]['cliente']['slug']}/products/camiseta-basica-acao").status_code == 404
    assert requests.get(f"{API}/public/catalog/nao-existe-{uuid.uuid4().hex[:6]}/products/camiseta-basica-acao").status_code == 404


def test_client_cannot_use_other_client_file(h, env):
    a, b = env
    db = _db()
    pa_path, pb_path = f"test-gal/{uuid.uuid4()}.png", f"test-gal/{uuid.uuid4()}.png"
    a["paths"] += [pa_path, pb_path]
    db.files.insert_many([{"id": str(uuid.uuid4()), "storage_path": pa_path, "is_deleted": False, "catalogClienteId": a["cliente"]["id"]},
                          {"id": str(uuid.uuid4()), "storage_path": pb_path, "is_deleted": False, "catalogClienteId": b["cliente"]["id"]}])
    base = API + "/files/"
    assert requests.post(f"{API}/catalog/products", json={"nome": "Com foto própria", "imageUrls": [base + pa_path]}, headers=a["t"]).status_code == 201
    assert requests.post(f"{API}/catalog/products", json={"nome": "Foto alheia", "imageUrls": [base + pb_path]}, headers=a["t"]).status_code == 400
    assert requests.put(f"{API}/catalog/products/{a['pc']['id']}", json={"imageUrls": [base + pb_path]}, headers=a["t"]).status_code == 400


def test_integrity_and_existing_features(h, env):
    rep = requests.get(f"{API}/catalog/integrity", headers=h)
    assert rep.status_code == 200 and "productsClienteMismatch" in rep.json()
    assert requests.get(f"{API}/catalog/integrity", headers=env[0]["t"]).status_code == 404
    assert requests.get(f"{API}/auth/me", headers=h).status_code == 200
    assert requests.get(f"{API}/catalog/auth/me", headers=env[0]["t"]).status_code == 200
    assert requests.get(f"{API}/qrcodes", headers=h).status_code == 200
    assert requests.get(f"{API}/r/naoexiste-{uuid.uuid4().hex[:6]}", allow_redirects=False).status_code == 404
    assert requests.get(f"{API}/public/clientes/studio-exemplo").status_code == 200
