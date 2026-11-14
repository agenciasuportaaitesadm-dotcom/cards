"""Backend tests: login individual de clientes do Catálogo (catalog_client)."""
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


def _db():
    return MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]


@pytest.fixture(scope="module")
def h():
    r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture(scope="module")
def env(h):
    out = []
    for _ in range(2):
        slug = f"test-acc-{uuid.uuid4().hex[:8]}"
        c = requests.post(f"{API}/clientes", json={"nome": "TEST_ Acc", "slug": slug, "status": "Rascunho"}, headers=h).json()
        s = requests.put(f"{API}/catalog/settings/{c['id']}", json={"titulo": "Loja"}, headers=h).json()
        out.append({"cliente": c, "catalog": s, "email": f"test_{uuid.uuid4().hex[:8]}@example.com"})
    yield out
    db = _db()
    for x in out:
        cid = x["cliente"]["id"]
        for col in ("catalog_settings", "catalog_categories", "catalog_products", "catalog_accounts"):
            db[col].delete_many({"clienteId": cid})
        db.catalog_login_attempts.delete_many({"email": x["email"]})
        requests.delete(f"{API}/clientes/{cid}", headers=h)


def _login(email, pwd=PWD):
    return requests.post(f"{API}/catalog/auth/login", json={"email": email, "password": pwd})


def test_admin_creates_account(h, env):
    a, b = env
    r = requests.post(f"{API}/catalog/accounts", json={"clienteId": a["cliente"]["id"], "email": a["email"].upper(), "password": PWD}, headers=h)
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["email"] == a["email"] and d["role"] == "catalog_client" and d["mustChangePassword"] is True
    assert "passwordHash" not in d and "password" not in d
    assert _db().catalog_accounts.find_one({"id": d["id"]})["passwordHash"].startswith("$2")
    assert requests.post(f"{API}/catalog/accounts", json={"clienteId": a["cliente"]["id"], "email": "x" + a["email"], "password": PWD}, headers=h).status_code == 409
    assert requests.post(f"{API}/catalog/accounts", json={"clienteId": b["cliente"]["id"], "email": a["email"], "password": PWD}, headers=h).status_code == 409
    assert requests.post(f"{API}/catalog/accounts", json={"clienteId": b["cliente"]["id"], "email": b["email"], "password": PWD}, headers=h).status_code == 201
    g = requests.get(f"{API}/catalog/accounts/{a['cliente']['id']}", headers=h).json()
    assert "passwordHash" not in g
    assert requests.post(f"{API}/catalog/accounts", json={"clienteId": b["cliente"]["id"], "email": "z@z.com", "password": PWD}).status_code == 401


def test_client_login_and_me(env):
    a = env[0]
    r = _login(a["email"])
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["user"]["clienteId"] == a["cliente"]["id"] and d["user"]["role"] == "catalog_client" and d["expiresAt"]
    t = {"Authorization": f"Bearer {d['access_token']}"}
    me = requests.get(f"{API}/catalog/auth/me", headers=t).json()
    assert me["userId"] == d["user"]["userId"] and me["clienteId"] == a["cliente"]["id"] and me["expiresAt"]
    assert _login(a["email"], "errada123").status_code == 401
    a["t"] = t


def test_client_own_catalog_and_products(env):
    a, b = env
    t = a["t"]
    s = requests.get(f"{API}/catalog/settings/{a['cliente']['id']}", headers=t)
    assert s.status_code == 200 and s.json()["id"] == a["catalog"]["id"]
    assert requests.put(f"{API}/catalog/settings/{a['cliente']['id']}", json={"ativo": False}, headers=t).json()["ativo"] is False
    requests.put(f"{API}/catalog/settings/{a['cliente']['id']}", json={"ativo": True}, headers=t)
    p = requests.post(f"{API}/catalog/products", json={"nome": "Meu produto", "clienteId": b["cliente"]["id"], "catalogId": a["catalog"]["id"]}, headers=t)
    assert p.status_code == 201 and p.json()["clienteId"] == a["cliente"]["id"]
    pid = p.json()["id"]
    e = requests.put(f"{API}/catalog/products/{pid}", json={"nome": "Editado", "preco": 10}, headers=t)
    assert e.status_code == 200 and e.json()["nome"] == "Editado"
    c = requests.post(f"{API}/catalog/categories", json={"nome": "Minha cat"}, headers=t)
    assert c.status_code == 201 and c.json()["catalogId"] == a["catalog"]["id"]
    lst = requests.get(f"{API}/catalog/products", params={"clienteId": b["cliente"]["id"]}, headers=t).json()
    assert lst and all(x["clienteId"] == a["cliente"]["id"] for x in lst)


def test_client_cannot_touch_other_client(h, env):
    a, b = env
    t = a["t"]
    pb = requests.post(f"{API}/catalog/products", json={"clienteId": b["cliente"]["id"], "catalogId": b["catalog"]["id"], "nome": "De B"}, headers=h).json()
    cb = requests.post(f"{API}/catalog/categories", json={"clienteId": b["cliente"]["id"], "catalogId": b["catalog"]["id"], "nome": "Cat B"}, headers=h).json()
    assert requests.put(f"{API}/catalog/products/{pb['id']}", json={"nome": "hack"}, headers=t).status_code == 404
    assert requests.delete(f"{API}/catalog/products/{pb['id']}", headers=t).status_code == 404
    assert requests.put(f"{API}/catalog/categories/{cb['id']}", json={"nome": "hack"}, headers=t).status_code == 404
    assert requests.delete(f"{API}/catalog/categories/{cb['id']}", headers=t).status_code == 404
    assert requests.get(f"{API}/catalog/settings/{b['cliente']['id']}", headers=t).status_code == 404
    assert requests.put(f"{API}/catalog/settings/{b['cliente']['id']}", json={"titulo": "hack"}, headers=t).status_code == 404
    assert requests.post(f"{API}/catalog/products", json={"nome": "x", "catalogId": b["catalog"]["id"]}, headers=t).status_code == 404
    assert requests.get(f"{API}/catalog/products", params={"clienteId": b["cliente"]["id"]}, headers=h).json()[0]["nome"] == "De B"
    for path in ("/clientes", "/leads", "/coupons", "/qrcodes", "/auth/me", f"/catalog/accounts/{a['cliente']['id']}"):
        assert requests.get(f"{API}{path}", headers=t).status_code in (401, 403), path


def test_deactivated_and_reset(h, env):
    a = env[0]
    cid = a["cliente"]["id"]
    assert requests.put(f"{API}/catalog/accounts/{cid}", json={"ativo": False}, headers=h).json()["ativo"] is False
    assert _login(a["email"]).status_code == 401
    assert requests.get(f"{API}/catalog/auth/me", headers=a["t"]).status_code == 401
    requests.put(f"{API}/catalog/accounts/{cid}", json={"ativo": True}, headers=h)
    new = "Nova-" + uuid.uuid4().hex[:10]
    assert requests.post(f"{API}/catalog/accounts/{cid}/reset-password", json={"password": new}, headers=h).status_code == 200
    assert _login(a["email"]).status_code == 401
    assert _login(a["email"], new).status_code == 200


def test_admin_login_qr_minisite_still_work(h):
    assert requests.get(f"{API}/auth/me", headers=h).status_code == 200
    assert requests.get(f"{API}/qrcodes", headers=h).status_code == 200
    assert requests.get(f"{API}/r/naoexiste-{uuid.uuid4().hex[:6]}", allow_redirects=False).status_code == 404
    assert requests.get(f"{API}/public/clientes/studio-exemplo").status_code == 200
