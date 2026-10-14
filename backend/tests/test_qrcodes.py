"""Backend tests: dynamic QR codes CRUD, validation, public redirect."""
import os
import re
import uuid
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))
BASE_URL = os.environ["REACT_APP_BACKEND_URL"].rstrip("/")
API = f"{BASE_URL}/api"
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "agenciasuportaaitesadm@gmail.com")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "DigitalCards@2026")


@pytest.fixture(scope="module")
def h():
    r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _db():
    return MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]


@pytest.fixture(scope="module")
def created(h):
    counter = _db().counters.find_one({"_id": "qrcodes"})
    ids = []
    yield ids
    for i in ids:
        requests.delete(f"{API}/qrcodes/{i}", headers=h)
    if counter:
        _db().counters.update_one({"_id": "qrcodes"}, {"$set": {"seq": counter["seq"]}})
    else:
        _db().counters.delete_one({"_id": "qrcodes"})


def _create(h, created, **kw):
    body = {"nome": f"TEST_QR {uuid.uuid4().hex[:6]}", "tipo": "url", "targetUrl": "https://example.com/a", **kw}
    r = requests.post(f"{API}/qrcodes", json=body, headers=h)
    if r.status_code == 201:
        created.append(r.json()["id"])
    return r


def test_create_authenticated(h, created):
    r = _create(h, created)
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["ativo"] is True and d["token"] and d["id"] and d["createdAt"]


def test_create_requires_auth():
    r = requests.post(f"{API}/qrcodes", json={"nome": "x", "tipo": "url", "targetUrl": "https://example.com"})
    assert r.status_code in (401, 403)


def test_list_authenticated(h, created):
    qid = _create(h, created).json()["id"]
    r = requests.get(f"{API}/qrcodes", headers=h)
    assert r.status_code == 200
    assert any(q["id"] == qid for q in r.json())
    assert requests.get(f"{API}/qrcodes").status_code in (401, 403)


def test_edit_target_preserves_token(h, created):
    d = _create(h, created).json()
    r = requests.put(f"{API}/qrcodes/{d['id']}", json={"targetUrl": "https://example.com/b", "token": "hacked"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["targetUrl"] == "https://example.com/b"
    assert r.json()["token"] == d["token"]
    g = requests.get(f"{API}/qrcodes/{d['id']}", headers=h).json()
    assert g["token"] == d["token"]


@pytest.mark.parametrize("bad", ["javascript:alert(1)", "JaVaScRiPt:alert(1)", " javascript:alert(1)"])
def test_reject_javascript(h, created, bad):
    assert _create(h, created, targetUrl=bad).status_code == 400


def test_reject_data(h, created):
    assert _create(h, created, targetUrl="data:text/html,<script>alert(1)</script>").status_code == 400


@pytest.mark.parametrize("bad", ["nao e url", "http://", "vbscript:x", "file:///etc/passwd", "ftp://example.com", "https://exa mple.com"])
def test_reject_invalid(h, created, bad):
    assert _create(h, created, targetUrl=bad).status_code in (400, 422)


def test_reject_invalid_on_put(h, created):
    d = _create(h, created).json()
    r = requests.put(f"{API}/qrcodes/{d['id']}", json={"targetUrl": "javascript:alert(1)"}, headers=h)
    assert r.status_code == 400


@pytest.mark.parametrize("tipo,url,ok", [
    ("whatsapp", "https://wa.me/5511999999999", True),
    ("whatsapp", "https://api.whatsapp.com/send?phone=55", True),
    ("whatsapp", "https://evil.com/wa.me", False),
    ("whatsapp", "http://wa.me/55", False),
    ("instagram", "https://www.instagram.com/perfil", True),
    ("instagram", "https://instagram.com.evil.com/x", False),
    ("facebook", "https://facebook.com/pagina", True),
    ("facebook", "https://example.com", False),
    ("tiktok", "https://www.tiktok.com/@perfil", True),
    ("tiktok", "https://example.com", False),
    ("pix", "https://banco.com.br/pix/abc", True),
    ("pix", "chave@pix.com", False),
    ("google", "https://g.page/r/abc", True),
])
def test_type_rules(h, created, tipo, url, ok):
    r = _create(h, created, tipo=tipo, targetUrl=url)
    assert (r.status_code == 201) == ok, r.text


def test_unique_tokens(h, created):
    tokens = {_create(h, created).json()["token"] for _ in range(5)}
    assert len(tokens) == 5


def test_active_redirects_302_public(h, created):
    d = _create(h, created, targetUrl="https://example.com/destino").json()
    r = requests.get(f"{API}/r/{d['token']}", allow_redirects=False)
    assert r.status_code == 302
    assert r.headers["Location"] == "https://example.com/destino"


def test_unknown_token_404():
    assert requests.get(f"{API}/r/naoexiste{uuid.uuid4().hex[:8]}", allow_redirects=False).status_code == 404


def test_inactive_404(h, created):
    d = _create(h, created).json()
    requests.put(f"{API}/qrcodes/{d['id']}", json={"ativo": False}, headers=h)
    assert requests.get(f"{API}/r/{d['token']}", allow_redirects=False).status_code == 404


def test_delete(h, created):
    d = _create(h, created).json()
    assert requests.delete(f"{API}/qrcodes/{d['id']}", headers=h).status_code == 200
    assert requests.get(f"{API}/r/{d['token']}", allow_redirects=False).status_code == 404


def test_codigo_interno_generated_and_ignored_from_client(h, created):
    a = _create(h, created, codigoInterno="QR-9999").json()
    b = _create(h, created).json()
    assert re.fullmatch(r"QR-\d{4,}", a["codigoInterno"]) and a["codigoInterno"] != "QR-9999"
    assert int(b["codigoInterno"][3:]) == int(a["codigoInterno"][3:]) + 1


def test_edit_keeps_codigo_and_token(h, created):
    d = _create(h, created).json()
    r = requests.put(f"{API}/qrcodes/{d['id']}", json={"nome": "TEST_QR editado", "targetUrl": "https://example.com/n",
                     "codigoInterno": "QR-0000", "token": "x"}, headers=h)
    assert r.status_code == 200
    g = requests.get(f"{API}/qrcodes/{d['id']}", headers=h).json()
    assert g["codigoInterno"] == d["codigoInterno"] and g["token"] == d["token"]


def test_search(h, created):
    d = _create(h, created).json()
    for q in (d["codigoInterno"], d["codigoInterno"].lower(), d["token"], d["nome"]):
        r = requests.get(f"{API}/qrcodes", params={"q": q}, headers=h)
        assert r.status_code == 200 and any(x["id"] == d["id"] for x in r.json()), q
    r = requests.get(f"{API}/qrcodes", params={"q": "zz-nada-" + uuid.uuid4().hex}, headers=h)
    assert r.json() == []


def test_legacy_qr_backfilled_without_data_change(h, created):
    legacy = {"id": str(uuid.uuid4()), "nome": "TEST_QR legado", "token": "legacy" + uuid.uuid4().hex[:8],
              "tipo": "whatsapp", "targetUrl": "https://wa.me/5511999999999", "clienteId": None,
              "ativo": False, "createdAt": "2020-01-01T00:00:00+00:00", "updatedAt": "2020-01-01T00:00:00+00:00"}
    _db().qrcodes.insert_one(dict(legacy))
    created.append(legacy["id"])
    requests.get(f"{API}/qrcodes", headers=h)
    g = requests.get(f"{API}/qrcodes/{legacy['id']}", headers=h).json()
    assert re.fullmatch(r"QR-\d{4,}", g["codigoInterno"])
    for k, v in legacy.items():
        assert g[k] == v, k


def test_qr_without_destination_then_configured(h, created):
    r = _create(h, created, targetUrl=None, tipo="url")
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["targetUrl"] is None and d["clienteId"] is None and d["codigoInterno"]
    assert requests.get(f"{API}/r/{d['token']}", allow_redirects=False).status_code == 404
    assert _create(h, created, targetUrl="").status_code == 201
    requests.put(f"{API}/qrcodes/{d['id']}", json={"tipo": "google", "targetUrl": "https://g.page/r/abc"}, headers=h)
    r = requests.get(f"{API}/r/{d['token']}", allow_redirects=False)
    assert r.status_code == 302 and r.headers["Location"] == "https://g.page/r/abc"
    requests.put(f"{API}/qrcodes/{d['id']}", json={"targetUrl": ""}, headers=h)
    assert requests.get(f"{API}/r/{d['token']}", allow_redirects=False).status_code == 404


def test_qr_does_not_touch_other_collections(h, created):
    db = _db()
    cols = ["clientes", "leads", "coupons", "files"]
    before = {c: db[c].count_documents({}) for c in cols}
    d = _create(h, created).json()
    requests.put(f"{API}/qrcodes/{d['id']}", json={"targetUrl": "https://example.com/z", "ativo": False}, headers=h)
    requests.get(f"{API}/r/{d['token']}", allow_redirects=False)
    requests.delete(f"{API}/qrcodes/{d['id']}", headers=h)
    assert {c: db[c].count_documents({}) for c in cols} == before
