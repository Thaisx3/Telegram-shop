"""Anúncios PT-BR honestos: só fatos reais (nome, preço, estoque).

Sem prova social inventada, sem rótulos internos, sem claims genéricos.
Funções puras, testáveis sem Telegram/DB.
"""
from __future__ import annotations
import os, re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Sao_Paulo")
BOT_HANDLE = "@BrazilKeyStoreBot"
FORBIDDEN_LABELS = ("headline", "stock:", "estoque:", "prova social", "sales proof", "social proof")
FORBIDDEN_CLAIMS = (
    "mais procurad", "clientes satisfeitos", "cliente satisfeito", "500+", "garantia total",
    "suporte 24/7", "suporte 24h", "entrega imediata", "entrega instantânea", "entrega instantanea",
    "milhares de clientes", "número 1", "numero 1", "melhor preço", "menor preço",
    "últimas unidades", "ultimas unidades", "corre que acaba", "só hoje", "so hoje",
    "oferta imperdível", "oferta imperdivel", "100% seguro", "risco zero",
)
# Inglês substantivo (não marcas/nomes de produto): palavras-função e termos de anúncio.
EN_WORDS = {
    "the","and","with","for","your","you","this","that","available","buy","now",
    "get","access","account","subscription","lifetime","warranty","delivery","instant",
    "private","full","features","description","price","only","limited","offer","check",
    "out","new","best","deal","shop","store","premium","plus","month","months","year",
    "devices","credits","how","use","receive","steps","note","replacement","refund",
    "format","duration","product","products","in","on","of","to","a","an","is","are",
}
# Marcas/termos que podem aparecer legitimamente em nomes de produto.
ALLOWED_EN = {"premium","plus","pro","max","boost","business","private","full","access","account","lifetime","credits","devices"}

def format_brl(value) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ""
    s = f"{v:,.2f}"  # 1,234.56 -> 1.234,56
    return "R$ " + s.replace(",", "X").replace(".", ",").replace("X", ".")

def stock_phrase(stock) -> str:
    try:
        n = int(stock)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    return "1 unidade disponível" if n == 1 else f"{n} unidades disponíveis"

def valid_product(p) -> bool:
    if not isinstance(p, dict):
        return False
    name = str(p.get("name") or "").strip()
    try:
        price = float(p.get("price") or 0); stock = int(p.get("stock") or 0)
    except (TypeError, ValueError):
        return False
    return bool(name) and price > 0 and stock > 0

def build_announcement(product, intro: str | None = None) -> str | None:
    """Template determinístico com fatos reais; None se sem produto/estoque/preço."""
    if not valid_product(product):
        return None
    name = str(product["name"]).strip()
    lines = []
    if intro and validate_ai_text(intro, product):
        lines.append(intro.strip())
    lines += [f"<b>{name}</b>", f"Preço: <b>{format_brl(product['price'])}</b>", stock_phrase(product["stock"])]
    lines.append(f"Para comprar, abra o catálogo no {BOT_HANDLE} e escolha este item.")
    return "\n".join(lines)

def _numbers(text: str):
    return re.findall(r"\d+(?:[.,]\d+)?", text or "")

def validate_ai_text(text, product) -> bool:
    """Rejeita rótulo, claim proibido, inglês substantivo e número fora dos fatos."""
    if not text or not valid_product(product):
        return False
    t = str(text).strip()
    if not (10 <= len(t) <= 600):
        return False
    low = t.lower()
    if any(x in low for x in FORBIDDEN_LABELS + FORBIDDEN_CLAIMS):
        return False
    if "http" in low or "@" in t:  # CTA/links são do template, não da IA
        return False
    # Números: só os do nome, preço (59,99 / 59.99 / 59) e estoque.
    allowed = set(_numbers(str(product.get("name") or "")))
    price = float(product["price"]); stock = int(product["stock"])
    allowed |= {f"{price:.2f}", f"{price:.2f}".replace(".", ","), str(int(price)) if price == int(price) else "", str(stock)}
    allowed.discard("")
    for n in _numbers(t):
        if n not in allowed and n.replace(",", ".") not in allowed:
            return False
    # Inglês: remove o nome do produto e marcas permitidas antes de contar.
    scrub = low.replace(str(product.get("name") or "").lower(), " ")
    words = re.findall(r"[a-zà-ÿ]+", scrub)
    en = [w for w in words if w in EN_WORDS and w not in ALLOWED_EN]
    if len(en) >= 2:
        return False
    return True

def marketing_interval_seconds(env=None) -> int:
    env = os.environ if env is None else env
    raw = env.get("AI_MARKETING_INTERVAL_HOURS") or env.get("CHANNEL_MARKETING_INTERVAL_HOURS")
    try:
        hours = float(raw) if raw else 4.0
    except ValueError:
        hours = 4.0
    return int(max(0.25, min(hours, 48.0)) * 3600)

def seconds_until_window(now: datetime | None = None, start_h: int = 8, end_h: int = 22) -> int:
    """0 se dentro de 08h–22h America/Sao_Paulo; senão segundos até às 08h."""
    now = (now or datetime.now(TZ)).astimezone(TZ)
    if start_h <= now.hour < end_h:
        return 0
    nxt = now.replace(hour=start_h, minute=0, second=0, microsecond=0)
    if now.hour >= end_h:
        nxt += timedelta(days=1)
    return max(60, int((nxt - now).total_seconds()))


RESTOCK_COOLDOWN_SECONDS = 6 * 3600
RESTOCK_MAX_PER_HOUR = 3


def restock_stock_phrase(stock) -> str:
    """Estoque do aviso de reposicao, sem numero cru gigante."""
    try:
        n = int(stock)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    if n == 1:
        return "1 un."
    if n > 50:
        return "mais de 50 un."
    return f"{n} un."


def is_restock(old_stock, new_stock) -> bool:
    """Reposicao de verdade: saiu de 0 para positivo (aumento comum nao conta)."""
    try:
        old = int(old_stock)
        new = int(new_stock)
    except (TypeError, ValueError):
        return False
    return old == 0 and new > 0


def restock_decision(old_stock, new_stock, last_post_ts, now, posts_last_hour):
    """Decisao pura anti-flood: retorna (postar, motivo)."""
    if not is_restock(old_stock, new_stock):
        return False, "nao_reposicao"
    try:
        last = float(last_post_ts) if last_post_ts not in (None, "") else None
    except (TypeError, ValueError):
        last = None
    if last is not None and (float(now) - last) < RESTOCK_COOLDOWN_SECONDS:
        return False, "cooldown_item"
    try:
        recent = int(posts_last_hour or 0)
    except (TypeError, ValueError):
        recent = 0
    if recent >= RESTOCK_MAX_PER_HOUR:
        return False, "teto_global"
    return True, "ok"
