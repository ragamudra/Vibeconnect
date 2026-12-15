"""Published site: allowlisted public API, read-only database, no admin."""
import sqlite3

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.config import get_settings
from app.db import make_engine
from app.main import app
from app.public_api import PublicOnlyMiddleware, allowed
from app.services.access import key_is_valid
from conftest import DEMO


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/health"), ("GET", "/api/persons"), (f"GET", f"/api/persons/{DEMO}"),
    ("GET", f"/api/persons/{DEMO}/graph"), ("GET", f"/api/persons/{DEMO}/sources"),
    ("GET", f"/api/persons/{DEMO}/entities/abc"), ("POST", f"/api/persons/{DEMO}/chat"),
    ("POST", f"/api/persons/{DEMO}/chat/stream"), ("GET", f"/api/persons/{DEMO}/chat/starters"),
    ("POST", "/api/visit"), ("GET", "/"), ("GET", f"/p/{DEMO}/sources"), ("GET", "/assets/index.js"), ("HEAD", "/"),
])
def test_public_routes_allowed(method, path):
    assert allowed(method, path)


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/admin/profiles"), ("GET", "/api/admin/check"), ("GET", "/api/admin/usage"),
    ("POST", "/api/admin/usage/sync"), ("GET", "/api/visit"), ("PUT", f"/api/admin/persons/{DEMO}/aliases"),
    ("POST", f"/api/persons/{DEMO}/research"), ("GET", f"/api/persons/{DEMO}/research/latest"),
    ("POST", f"/api/persons/{DEMO}/sources"), ("POST", f"/api/persons/{DEMO}/uploads"),
    ("PATCH", f"/api/persons/{DEMO}/visibility"), ("POST", f"/api/persons/{DEMO}/evidence/x/review"),
    ("POST", "/api/identity/search"), ("POST", "/api/identity/confirm"),
    ("GET", f"/api/persons/{DEMO}/chat/history"),
    ("GET", f"/api/persons/{DEMO}/chat/stream"), ("POST", f"/api/persons/{DEMO}/chat/starters"), ("GET", "/docs"), ("GET", "/openapi.json"),
    ("DELETE", f"/api/persons/{DEMO}"), ("POST", "/"), ("GET", "/api/unknown"),
])
def test_everything_else_is_hidden(method, path):
    assert not allowed(method, path)


def test_middleware_blocks_before_the_app(client):
    c = TestClient(PublicOnlyMiddleware(app))
    assert c.get(f"/api/persons/{DEMO}").status_code == 200
    h = {"X-Admin-Key": "test-admin-key"}
    assert c.get("/api/admin/profiles", headers=h).status_code == 404       # even with the right key
    assert c.post(f"/api/persons/{DEMO}/research", headers=h).status_code == 404


def test_read_only_engine_refuses_writes(tmp_path):
    f = tmp_path / "snap.db"
    con = sqlite3.connect(f)
    con.execute("create table t (x int)"); con.execute("insert into t values (1)"); con.commit(); con.close()
    eng = make_engine(f"sqlite:///{f}", read_only=True)
    with eng.connect() as c:
        assert c.execute(text("select x from t")).scalar() == 1
        with pytest.raises(OperationalError, match="readonly"):
            c.execute(text("insert into t values (2)"))
    with pytest.raises(RuntimeError):
        make_engine(f"sqlite:///{tmp_path}/missing.db", read_only=True)


def test_admin_key_ignored_when_read_only(monkeypatch):
    s = get_settings()
    assert key_is_valid("test-admin-key")
    monkeypatch.setattr(s, "read_only", True)
    assert not key_is_valid("test-admin-key")


def test_site_link_is_optional_and_http_only(client, monkeypatch):
    s = get_settings()
    assert client.get("/api/meta").json()["site_link"] is None
    monkeypatch.setattr(s, "site_link_url", "https://example.com/apps")
    monkeypatch.setattr(s, "site_link_label", "Apps")
    assert client.get("/api/meta").json()["site_link"] == {"url": "https://example.com/apps", "label": "Apps"}
    monkeypatch.setattr(s, "site_link_url", "javascript:alert(1)")
    assert client.get("/api/meta").json()["site_link"] is None


def test_unknown_api_address_is_a_404_not_the_website(client):
    r = client.get("/api/no-such-thing")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")
