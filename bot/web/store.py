import asyncio
import datetime
import json
import logging
import os
import re
import secrets
import sqlite3
import ssl
import time
from decimal import Decimal, ROUND_HALF_UP

import aiohttp
import certifi
from sqlalchemy import text
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from bot.database.main import Database
from bot.database.supabase_sync import ensure_supabase_runtime_schema

logger = logging.getLogger(__name__)
TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "templates")

_TID_RE = re.compile(r"^[a-zA-Z0-9\-_]{6,90}$")
_PIX_LOCKS: dict[str, asyncio.Lock] = {}
_CHECKOUT_RATE: dict[str, list[float]] = {}
_MAX_PIX_PER_MIN = 12


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def _web_client_ip(request: Request) -> str:
    cf_ip = request.headers.get("cf-connecting-ip", "").strip()
    if cf_ip:
        return cf_ip
    peer = request.client.host if request.client else ""
    if peer in ("127.0.0.1", "::1"):
        fwd = request.headers.get("x-forwarded-for", "").strip()
        if fwd:
            return fwd.split(",")[0].strip()
    return peer or "unknown"


def _is_checkout_rate_limited(ip: str) -> bool:
    now = time.time()
    hist = [t for t in _CHECKOUT_RATE.get(ip, []) if now - t < 60.0]
    if len(hist) >= _MAX_PIX_PER_MIN:
        _CHECKOUT_RATE[ip] = hist
        return True
    hist.append(now)
    _CHECKOUT_RATE[ip] = hist
    return False


def _read_local_kv_sync(prefix: str = "") -> dict[str, str]:
    db_path = os.getenv("RUNTIME_CFG_DB", "runtime_cfg.db")
    out: dict[str, str] = {}
    if not os.path.exists(db_path):
        return out
    try:
        con = sqlite3.connect(db_path, timeout=8.0)
        if prefix:
            rows = con.execute("SELECT k, v FROM kv WHERE k LIKE ?", (f"{prefix}%",)).fetchall()
        else:
            rows = con.execute("SELECT k, v FROM kv").fetchall()
        for k, v in rows:
            out[str(k)] = str(v or "")
        con.close()
    except (OSError, sqlite3.Error) as e:
        logger.debug("[STORE-KV-READ-WARN] %s", e)
    return out


def _compute_effective_price(price: Decimal, sale_percent: int, sale_until: datetime.datetime | None) -> Decimal:
    p = Decimal(str(price))
    pct = int(sale_percent or 0)
    if pct <= 0 or pct >= 100:
        return p.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if sale_until is not None:
        now = datetime.datetime.now(datetime.timezone.utc)
        until_aware = sale_until if sale_until.tzinfo else sale_until.replace(tzinfo=datetime.timezone.utc)
        if until_aware <= now:
            return p.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    discounted = p * (Decimal("100") - Decimal(pct)) / Decimal("100")
    return max(Decimal("0.50"), discounted).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def _load_stock_map() -> dict[str, int]:
    kv = await asyncio.to_thread(_read_local_kv_sync, "psstk_")
    stk_map: dict[str, int] = {}
    for k, v in kv.items():
        nm = k[6:].strip()
        try:
            stk_map[nm] = int(float(str(v).strip()))
        except ValueError:
            stk_map[nm] = 0
    return stk_map


def _get_kv_secret(key_name: str, env_name: str) -> str:
    kv = _read_local_kv_sync(key_name)
    val = kv.get(key_name, "").strip()
    if val and not (key_name == "pp" and val.startswith("73227")):
        return val
    return os.getenv(env_name, "").strip()


async def get_store_products():
    """Retorna catálogo atualizado com preços efetivos e estoque real."""
    db = Database()
    async with db.session() as s:
        query = text("""
            SELECT g.id, g.name, g.price, g.description, c.name as category,
                   COALESCE(g.sale_percent, 0) as sale_percent, g.sale_until
            FROM goods g
            LEFT JOIN categories c ON g.category_id = c.id
            ORDER BY c.name, g.name
        """)
        res = await s.execute(query)
        rows = res.fetchall()

    stk_map = await _load_stock_map()

    products = []
    categories = set()

    for r in rows:
        gid, name, price, desc, cat, sale, sale_until = r
        cat = cat or "Assinaturas"
        categories.add(cat)
        clean_name = str(name or "").strip()
        stk = stk_map.get(clean_name, stk_map.get(name, 0))
        final_price = _compute_effective_price(Decimal(str(price)), int(sale or 0), sale_until)

        nml = clean_name.lower()
        if any(x in nml for x in ["gpt", "claude", "codex", "kimi", "deepseek", "gemini", "ai", "framer"]):
            tag = "Inteligência Artificial"
        elif any(x in nml for x in ["vpn", "proxy", "v2ray"]):
            tag = "VPN & Privacidade"
        elif any(x in nml for x in ["canva", "figma", "capcut", "adobe", "autodesk", "alight"]):
            tag = "Design & Vídeo"
        elif any(x in nml for x in ["office", "microsoft", "notion", "gmail", "outlook", "pdf"]):
            tag = "Produtividade"
        elif any(x in nml for x in ["spotify", "prime", "amazon", "apple", "shahid"]):
            tag = "Streaming & Áudio"
        else:
            tag = cat

        products.append({
            "id": gid,
            "name": clean_name,
            "price": float(final_price),
            "price_formatted": f"R$ {final_price:.2f}",
            "description": desc or "Entrega digital automática imediata.",
            "category": cat,
            "tag": tag,
            "stock": stk,
            "in_stock": stk > 0,
        })

    return products, sorted(list(categories))


async def store_index(request: Request) -> HTMLResponse:
    template_path = os.path.join(TEMPLATES_DIR, "store.html")
    if not os.path.exists(template_path):
        return HTMLResponse("<h1>Loja Brazil Key Store em carregamento...</h1>", status_code=200)

    def _read_tpl():
        with open(template_path, "r", encoding="utf-8") as f:
            return f.read()

    html_content = await asyncio.to_thread(_read_tpl)
    return HTMLResponse(html_content, status_code=200)


async def api_catalog(request: Request) -> JSONResponse:
    products, categories = await get_store_products()
    return JSONResponse({
        "ok": True,
        "store": "Brazil Key Store",
        "total": len(products),
        "categories": categories,
        "products": products,
    })


def _extract_ps_key(d) -> str:
    if isinstance(d, str):
        s = d.strip()
        bad = {"automatic", "manual", "pending", "paid", "processing", "completed", "delivered", "created", "true", "false", "none", "null"}
        if s and not s.startswith("JIT-API:") and s.lower() not in bad:
            return s
        return ""
    if isinstance(d, list):
        parts = [_extract_ps_key(i) for i in d]
        return "\n".join([x for x in parts if x])
    if isinstance(d, dict):
        for k in (
            "deliveredKey", "deliveredKeys", "key", "keys", "code", "codes",
            "redeemLink", "redeemUrl", "redeem_link", "link", "url",
            "credentials", "account", "accounts", "content", "value", "secret",
            "deliveryData", "token", "pin", "activationInstructions",
            "data", "order", "result", "delivery", "items", "orderItems", "products",
        ):
            if d.get(k):
                res = _extract_ps_key(d.get(k))
                if res:
                    return res
    return ""


async def _deliver_web_prodseller(item_name: str, tid: str) -> tuple[bool, str, str]:
    """Solicita entrega real do produto digital na ProdSeller usando Idempotency-Key e TLS."""
    ps_key = _get_kv_secret("ps", "PRODSELLER_API_KEY")
    if not ps_key:
        return False, "", "Chave do fornecedor não configurada."

    kv_ids = await asyncio.to_thread(_read_local_kv_sync, "psid_")
    pid = kv_ids.get(f"psid_{item_name}", "").strip()
    if not pid:
        for k, v in kv_ids.items():
            if k[5:].strip().lower() == item_name.strip().lower() and v:
                pid = v.strip()
                break
    if not pid:
        return False, "", "Produto sem vínculo de fornecedor."

    headers = {
        "X-API-Key": ps_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Idempotency-Key": f"web-{tid}"[:95],
    }
    connector = aiohttp.TCPConnector(ssl=_ssl_context())
    try:
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.post(
                "https://prodseller.com/v1/orders",
                headers=headers,
                json={"productId": pid, "quantity": 1},
                timeout=aiohttp.ClientTimeout(total=25),
            ) as r:
                raw_txt = await r.text()
                data = json.loads(raw_txt) if raw_txt.strip().startswith("{") else {}
                if r.status in (200, 201):
                    key = _extract_ps_key(data)
                    if key:
                        return True, key, ""
                    oid = str(data.get("orderId") or data.get("id") or (data.get("data") or {}).get("id") or "").strip()
                    if oid:
                        # Poll curto para pedidos instantâneos
                        for _ in range(2):
                            await asyncio.sleep(1.5)
                            async with session.get(
                                f"https://prodseller.com/v1/orders/{oid}",
                                headers={"X-API-Key": ps_key, "Accept": "application/json"},
                                timeout=aiohttp.ClientTimeout(total=12),
                            ) as pr:
                                ptxt = await pr.text()
                                pdata = json.loads(ptxt) if ptxt.strip().startswith("{") else {}
                                k2 = _extract_ps_key(pdata)
                                if k2:
                                    return True, k2, ""
                        return True, f"PEDIDO-EM-ATIVACAO:{oid}", "pending"
                err = str(data.get("message") or data.get("error") or f"HTTP {r.status}")
                return False, "", err
    except Exception as e:
        logger.warning("[WEB-PRODSELLER-ERR] %s", e)
        return False, "", "Erro de comunicação com o fornecedor."


async def api_create_pix(request: Request) -> JSONResponse:
    ip = _web_client_ip(request)
    if _is_checkout_rate_limited(ip):
        return JSONResponse({"ok": False, "error": "Muitas solicitações. Aguarde 1 minuto."}, status_code=429)

    try:
        body = await request.json()
        item_id = int(body.get("item_id", 0))
        customer_contact = str(body.get("contact") or body.get("name") or "Cliente Web").strip()[:120]
    except (ValueError, TypeError, json.JSONDecodeError):
        return JSONResponse({"ok": False, "error": "Parâmetros inválidos"}, status_code=400)

    if item_id <= 0:
        return JSONResponse({"ok": False, "error": "Produto inválido"}, status_code=400)

    await ensure_supabase_runtime_schema()

    db = Database()
    async with db.session() as s:
        res = await s.execute(
            text("SELECT name, price, COALESCE(sale_percent, 0), sale_until FROM goods WHERE id = :id"),
            {"id": item_id},
        )
        item = res.fetchone()

    if not item:
        return JSONResponse({"ok": False, "error": "Produto não encontrado"}, status_code=404)

    raw_name, raw_price, sale_pct, sale_until = item
    name = str(raw_name).strip()
    stk_map = await _load_stock_map()
    stk = stk_map.get(name, stk_map.get(raw_name, 0))
    if stk <= 0:
        return JSONResponse({"ok": False, "error": "Produto temporariamente esgotado no estoque."}, status_code=400)

    final_price = _compute_effective_price(Decimal(str(raw_price)), int(sale_pct or 0), sale_until)
    amt_cents = max(50, int((final_price * 100).to_integral_exact()))

    pp_token = _get_kv_secret("pp", "PUSHINPAY_API_TOKEN")
    if not pp_token:
        return JSONResponse({"ok": False, "error": "Gateway PIX indisponível no momento"}, status_code=500)

    connector = aiohttp.TCPConnector(ssl=_ssl_context())
    headers = {
        "Authorization": f"Bearer {pp_token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    payload = {"value": amt_cents, "split_rules": []}

    try:
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.post(
                "https://api.pushinpay.com.br/api/pix/cashIn",
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as r:
                data = await r.json(content_type=None)
                if r.status in (200, 201) and data.get("qr_code"):
                    tid = str(data.get("id") or "").strip()
                    if not _TID_RE.fullmatch(tid):
                        return JSONResponse({"ok": False, "error": "ID de transação inválido retornado pelo gateway."}, status_code=502)

                    redeem_token = secrets.token_urlsafe(24)
                    async with db.session() as s:
                        await s.execute(
                            text("""
                                INSERT INTO web_orders (transaction_id, redeem_token, item_id, item_name, amount, customer_contact, status)
                                VALUES (:tid, :tok, :iid, :inm, :amt, :ctc, 'pending')
                            """),
                            {
                                "tid": tid,
                                "tok": redeem_token,
                                "iid": item_id,
                                "inm": name,
                                "amt": final_price,
                                "ctc": customer_contact,
                            },
                        )
                        await s.execute(
                            text("""
                                INSERT INTO payments (provider, external_id, user_id, amount, currency, status)
                                VALUES ('web_pushinpay', :tid, NULL, :amt, 'BRL', 'pending')
                            """),
                            {"tid": tid, "amt": final_price},
                        )
                        await s.commit()

                    return JSONResponse({
                        "ok": True,
                        "transaction_id": tid,
                        "redeem_token": redeem_token,
                        "qr_code": data.get("qr_code"),
                        "qr_code_image": data.get("qr_code_base64") or "",
                        "item_name": name,
                        "amount_formatted": f"R$ {final_price:.2f}",
                    })
                return JSONResponse({"ok": False, "error": "Falha ao gerar cobrança PIX"}, status_code=502)
    except Exception as e:
        logger.warning("[WEB-PIX-CREATE-ERR] %s", e)
        return JSONResponse({"ok": False, "error": "Erro interno ao gerar PIX."}, status_code=500)


async def api_check_pix(request: Request) -> JSONResponse:
    tid = str(request.path_params.get("tid", "")).strip()
    token = str(request.query_params.get("token", "")).strip()

    if not _TID_RE.fullmatch(tid):
        return JSONResponse({"ok": False, "error": "Transação inválida"}, status_code=400)

    await ensure_supabase_runtime_schema()
    lock = _PIX_LOCKS.setdefault(tid, asyncio.Lock())

    async with lock:
        db = Database()
        async with db.session() as s:
            row = (await s.execute(
                text("SELECT redeem_token, item_name, amount, status, delivered_key FROM web_orders WHERE transaction_id = :tid"),
                {"tid": tid},
            )).fetchone()

        if not row:
            return JSONResponse({"ok": False, "error": "Pedido não encontrado"}, status_code=404)

        db_token, item_name, expected_amt, status, delivered_key = row
        if not token or not secrets.compare_digest(token, str(db_token)):
            return JSONResponse({"ok": False, "error": "Token de resgate inválido"}, status_code=403)

        if status == "delivered" and delivered_key:
            return JSONResponse({
                "ok": True,
                "paid": True,
                "delivered": True,
                "status": "DELIVERED",
                "item_name": item_name,
                "key": delivered_key,
            })

        pp_token = _get_kv_secret("pp", "PUSHINPAY_API_TOKEN")
        if not pp_token:
            return JSONResponse({"ok": False, "paid": False, "status": "PENDING"})

        connector = aiohttp.TCPConnector(ssl=_ssl_context())
        headers = {"Authorization": f"Bearer {pp_token}", "Accept": "application/json"}
        try:
            async with aiohttp.ClientSession(connector=connector) as session:
                async with session.get(
                    f"https://api.pushinpay.com.br/api/transactions/{tid}",
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as r:
                    data = await r.json(content_type=None)
                    st = str(data.get("status") or "").upper()
                    paid = st in ("PAID", "COMPLETED", "APPROVED", "PAGO")
                    if not paid:
                        return JSONResponse({"ok": True, "paid": False, "delivered": False, "status": st or "PENDING"})

                    # Validação estrita do valor pago retornado pelo gateway (centavos)
                    expected_cents = max(50, int((Decimal(str(expected_amt)) * 100).to_integral_exact()))
                    paid_val = data.get("value")
                    if paid_val is not None:
                        try:
                            if int(paid_val) < expected_cents:
                                return JSONResponse({"ok": False, "paid": False, "error": "Valor pago inferior ao do pedido."}, status_code=400)
                        except (ValueError, TypeError):
                            pass
        except Exception as e:
            logger.warning("[WEB-PIX-CHECK-ERR] %s", e)
            return JSONResponse({"ok": False, "paid": False, "status": "ERROR"})

        # Pagamento confirmado: realiza entrega atômica com idempotência
        ok_deliv, deliv_key, deliv_err = await _deliver_web_prodseller(item_name, tid)
        async with db.session() as s:
            await s.execute(
                text("UPDATE payments SET status = 'paid' WHERE provider = 'web_pushinpay' AND external_id = :tid"),
                {"tid": tid},
            )
            if ok_deliv and deliv_key:
                await s.execute(
                    text("""
                        UPDATE web_orders
                        SET status = 'delivered', delivered_key = :k, delivered_at = CURRENT_TIMESTAMP
                        WHERE transaction_id = :tid
                    """),
                    {"k": deliv_key, "tid": tid},
                )
            else:
                await s.execute(
                    text("UPDATE web_orders SET status = 'paid_pending' WHERE transaction_id = :tid"),
                    {"tid": tid},
                )
            await s.commit()

        if ok_deliv and deliv_key and not deliv_key.startswith("PEDIDO-EM-ATIVACAO:"):
            # Anuncia a compra web no canal oficial se bot disponível
            try:
                from bot.web.admin import get_notifier_bot
                from bot.misc.channel_service import get_channel_config, post_purchase_announcement
                nbot = get_notifier_bot()
                _, ch_id = get_channel_config()
                if nbot and ch_id:
                    asyncio.create_task(post_purchase_announcement(nbot, ch_id, "Cliente Web", item_name, Decimal(str(expected_amt))))
            except Exception as exc:
                logger.debug("[WEB-CHANNEL-NOTIFY-SKIP] %s", exc)

            return JSONResponse({
                "ok": True,
                "paid": True,
                "delivered": True,
                "status": "DELIVERED",
                "item_name": item_name,
                "key": deliv_key,
            })

        return JSONResponse({
            "ok": True,
            "paid": True,
            "delivered": bool(ok_deliv),
            "status": "PAID_PENDING",
            "item_name": item_name,
            "key": deliv_key or "",
            "message": deliv_err or "Pagamento confirmado! Acione o suporte com o ID da transação.",
        })


async def manifest_handler(request: Request) -> Response:
    manifest = {
        "id": "/",
        "name": "Brazil Key Store — Catálogo Oficial",
        "short_name": "Brazil Key",
        "description": "Compre licenças, ferramentas de IA e assinaturas com entrega digital automática.",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#090d16",
        "theme_color": "#090d16",
        "orientation": "portrait",
        "icons": [
            {
                "src": "/icon.svg",
                "sizes": "192x192 512x512",
                "type": "image/svg+xml",
                "purpose": "any maskable",
            }
        ],
    }
    return Response(json.dumps(manifest, ensure_ascii=False), media_type="application/manifest+json")


async def sw_handler(request: Request) -> Response:
    sw_code = """
const CACHE_NAME = 'brazilkey-v2';
const STATIC_ASSETS = ['/manifest.json', '/icon.svg'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS)));
  self.skipWaiting();
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
  );
  self.clients.claim();
});

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.pathname.startsWith('/api/checkout/')) {
    return;
  }
  if (url.pathname === '/api/catalog') {
    e.respondWith(
      fetch(e.request).then((res) => {
        const clone = res.clone();
        caches.open(CACHE_NAME).then((c) => c.put(e.request, clone));
        return res;
      }).catch(() => caches.match(e.request))
    );
    return;
  }
  if (url.pathname === '/' || e.request.mode === 'navigate') {
    e.respondWith(
      fetch(e.request).then((res) => {
        const clone = res.clone();
        caches.open(CACHE_NAME).then((c) => c.put(e.request, clone));
        return res;
      }).catch(() => caches.match(e.request))
    );
    return;
  }
  e.respondWith(caches.match(e.request).then((res) => res || fetch(e.request)));
});
"""
    return Response(sw_code.strip(), media_type="application/javascript")


async def icon_handler(request: Request) -> Response:
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <defs>
    <linearGradient id="bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#0f172a"/>
      <stop offset="50%" stop-color="#1e293b"/>
      <stop offset="100%" stop-color="#0284c7"/>
    </linearGradient>
    <linearGradient id="gold" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#fbbf24"/>
      <stop offset="100%" stop-color="#d97706"/>
    </linearGradient>
  </defs>
  <rect width="512" height="512" rx="110" fill="url(#bg)"/>
  <circle cx="256" cy="256" r="180" fill="none" stroke="rgba(255,255,255,0.08)" stroke-width="8"/>
  <path d="M220 130 C165 130 120 175 120 230 C120 275 150 312 192 325 L192 375 L222 405 L260 405 L270 395 L250 375 L270 355 L250 335 L280 305 L258 283 C280 270 295 246 295 218 C295 169 261 130 220 130 Z M200 185 C213 185 224 196 224 209 C224 222 213 233 200 233 C187 233 176 222 176 209 C176 196 187 185 200 185 Z" fill="url(#gold)" filter="drop-shadow(0 10px 15px rgba(0,0,0,0.5))"/>
  <text x="256" y="460" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif" font-size="34" font-weight="900" fill="#38bdf8" text-anchor="middle" letter-spacing="3">BRAZIL KEY</text>
</svg>"""
    return Response(svg.strip(), media_type="image/svg+xml")


store_routes = [
    Route("/", store_index),
    Route("/manifest.json", manifest_handler),
    Route("/sw.js", sw_handler),
    Route("/icon.svg", icon_handler),
    Route("/api/catalog", api_catalog),
    Route("/api/checkout/pix", api_create_pix, methods=["POST"]),
    Route("/api/checkout/check/{tid}", api_check_pix),
]
