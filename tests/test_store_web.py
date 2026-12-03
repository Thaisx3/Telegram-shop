from decimal import Decimal
from unittest.mock import AsyncMock, patch

from starlette.testclient import TestClient

from bot.web.admin import create_admin_app
from bot.database.supabase_sync import _is_safe_kv_key, ensure_supabase_runtime_schema


def test_is_safe_kv_key_blocks_secrets():
    assert _is_safe_kv_key("site_url") is True
    assert _is_safe_kv_key("psstk_Canva") is True
    assert _is_safe_kv_key("last_ai_mkt_post_time") is True
    assert _is_safe_kv_key("pp") is False
    assert _is_safe_kv_key("oap") is False
    assert _is_safe_kv_key("oas") is False
    assert _is_safe_kv_key("ps") is False
    assert _is_safe_kv_key("sup_tok") is False
    assert _is_safe_kv_key("bnp_k") is False
    assert _is_safe_kv_key("bnpw_123") is False


async def test_ensure_web_orders_schema_sqlite():
    # Em ambiente SQLite de teste retorna False para dialect postgres, mas cria web_orders
    res = await ensure_supabase_runtime_schema()
    assert res is False


def test_admin_blocked_over_public_proxy_and_store_allowed():
    app = create_admin_app()
    client = TestClient(app)

    # Loja pública continua acessível mesmo via Cloudflare proxy
    r_store = client.get("/", headers={"cf-connecting-ip": "1.2.3.4", "host": "demo.trycloudflare.com"})
    assert r_store.status_code == 200
    assert r_store.headers.get("x-content-type-options") == "nosniff"
    assert r_store.headers.get("x-frame-options") == "SAMEORIGIN"

    # Painel admin e export devem ser bloqueados quando acessados via proxy público
    r_adm_proxy = client.get("/admin", headers={"cf-connecting-ip": "1.2.3.4", "host": "demo.trycloudflare.com"})
    assert r_adm_proxy.status_code == 403

    r_exp_proxy = client.get("/export/users", headers={"x-forwarded-for": "8.8.8.8"})
    assert r_exp_proxy.status_code == 403


async def test_web_checkout_validation_and_token_guard(item_factory):
    await item_factory(name="Canva Pro Web Test", price=25, category="Design", values=[("JIT-API:p1", True)])
    app = create_admin_app()
    client = TestClient(app)

    # Sem estoque carregado retorna 400 (nunca fallback cego para 1)
    with patch("bot.web.store._load_stock_map", new=AsyncMock(return_value={"Canva Pro Web Test": 0})):
        res_empty = client.post("/api/checkout/pix", json={"item_id": 1})
        assert res_empty.status_code == 400

    # tid inválido é bloqueado por regex antes de bater no gateway
    res_bad_tid = client.get("/api/checkout/check/invalid..path")
    assert res_bad_tid.status_code == 400
