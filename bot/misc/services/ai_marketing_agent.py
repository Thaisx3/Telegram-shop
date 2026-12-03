import asyncio
import datetime
import html
import logging
import os
import re
import sqlite3
import ssl
import time
from typing import Any

import aiohttp
import certifi
from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

logger = logging.getLogger(__name__)

# Configurações do Eden AI
DEFAULT_EDENAI_KEY = os.getenv("EDENAI_API_KEY", "")
EDENAI_BASE_URL = "https://api.edenai.run/v3/chat/completions"
EDENAI_MODELS = [
    "together_ai/Prism-ML/Ternary-Bonsai-27B",
    "google/gemma-4-26b-a4b-it",
    "google/gemma-4-31b-it",
    "ovhcloud/Olala-v1.0-mini-7A1B",
    "cloudflare/@cf/mistral/mistral-7b-instruct-v0.2-lora"
]

# Janelas diárias de pico de conversão (Horário de Brasília UTC-3)
DAILY_SLOTS = {
    "morning": {
        "start_hour": 9,
        "end_hour": 12,
        "theme": "Produtividade, Inteligência Artificial, Ferramentas de Design e Dev",
        "focus_terms": ["gpt", "claude", "canva", "figma", "codex", "adobe", "office"]
    },
    "afternoon": {
        "start_hour": 14,
        "end_hour": 17,
        "theme": "Catálogo Completo, Aplicativo Mobile PWA, Estoque Pronta Entrega e PIX Instantâneo",
        "focus_terms": ["app", "loja", "pix", "entrega", "segurança", "estoque"]
    },
    "evening": {
        "start_hour": 19,
        "end_hour": 22,
        "theme": "Streaming, Lazer, Séries, Músicas, Jogos e VPNs para o descanso",
        "focus_terms": ["prime", "youtube", "spotify", "vpn", "apple", "filmes"]
    }
}

def get_edenai_key() -> str:
    return (os.getenv("EDENAI_API_KEY") or DEFAULT_EDENAI_KEY).strip()

# Intervalo estrito entre postagens: exatamente 20 minutos
POST_INTERVAL_SECONDS = 1200  # 20 minutos = 1200 segundos

def _get_last_post_time() -> float:
    try:
        con = sqlite3.connect("runtime_cfg.db")
        row = con.execute("SELECT v FROM kv WHERE k = 'last_ai_mkt_post_time'").fetchone()
        con.close()
        return float(row[0]) if row and row[0] else 0.0
    except Exception:
        return 0.0

def _set_last_post_time():
    try:
        now = time.time()
        con = sqlite3.connect("runtime_cfg.db")
        con.execute("INSERT OR REPLACE INTO kv (k, v) VALUES ('last_ai_mkt_post_time', ?)", (str(now),))
        con.commit()
        con.close()
    except Exception:
        pass

def _get_current_theme(hour: int) -> str:
    """Seleciona o tema dinâmico com base na hora do dia."""
    if 6 <= hour < 12:
        return "Produtividade, Inteligência Artificial, Ferramentas de Design e Dev"
    elif 12 <= hour < 18:
        return "Catálogo Completo, Aplicativo Mobile PWA, Estoque Pronta Entrega e PIX Instantâneo"
    else:
        return "Streaming, Lazer, Séries, Músicas, Jogos e VPNs para o descanso"

def _init_rotator_db(cur):
    """Cria a tabela de rotação justa do catálogo para garantir variedade total."""
    cur.execute("""
    CREATE TABLE IF NOT EXISTS ai_catalog_rotator (
        product_name TEXT PRIMARY KEY,
        times_announced INTEGER DEFAULT 0,
        last_announced_at REAL DEFAULT 0
    )
    """)

def mark_products_announced(product_names: list[str]):
    """Registra que estes produtos foram anunciados, avançando a fila de rotação."""
    if not product_names:
        return
    try:
        now = datetime.datetime.now().timestamp()
        con = sqlite3.connect("runtime_cfg.db")
        cur = con.cursor()
        _init_rotator_db(cur)
        for name in product_names:
            cur.execute("""
            UPDATE ai_catalog_rotator
            SET times_announced = times_announced + 1, last_announced_at = ?
            WHERE product_name = ?
            """, (now, name))
        con.commit()
        con.close()
    except Exception as e:
        logger.error(f"[AI-MKT-ROTATOR-MARK-ERR] {e}")

async def fetch_sample_products() -> dict[str, Any]:
    """Consulta dados reais e seleciona produtos de forma 100% rotativa (Fair Rotation)."""
    selected_prods = []
    selected_names = []
    top_sold_prods = []
    try:
        con = sqlite3.connect("runtime_cfg.db")
        cur = con.cursor()
        _init_rotator_db(cur)
        
        # 1. Mapeia estoques reais de cada produto
        stk_rows = cur.execute("SELECT k, v FROM kv WHERE k LIKE 'psstk_%'").fetchall()
        stk_map = {}
        for k, v in stk_rows:
            p_name = k[6:]
            try:
                stk_map[p_name] = int(float(str(v).strip()))
            except Exception:
                stk_map[p_name] = 0

        # 2. Histórico de vendas reais confirmadas no banco
        try:
            shop_db_path = "brazilkey_shop.db"
            if os.path.exists(shop_db_path):
                scon = sqlite3.connect(shop_db_path)
                srows = scon.execute("SELECT item_name, count(*) FROM bought_goods GROUP BY item_name ORDER BY count(*) DESC LIMIT 5").fetchall()
                scon.close()
                for item, count in srows:
                    if item:
                        top_sold_prods.append(f"{item.strip()} ({count} vendas confirmadas)")
        except Exception:
            pass

        # 3. Identifica todos os produtos com estoque real positivo (> 0) e normaliza whitespace
        all_prods = list(dict.fromkeys([k[5:].strip() for k, _ in cur.execute("SELECT k, v FROM kv WHERE k LIKE 'psid_%'").fetchall()]))
        available_prods = [p for p in all_prods if stk_map.get(p, 0) > 0]

        # 4. Garante que todos os produtos com estoque estejam registrados na fila de rotação
        for p in available_prods:
            cur.execute("INSERT OR IGNORE INTO ai_catalog_rotator (product_name, times_announced, last_announced_at) VALUES (?, 0, 0)", (p,))
        con.commit()

        # 5. Seleciona os 5 produtos com MENOR número de anúncios e mais antigos na fila (FIFO justa)
        if available_prods:
            placeholders = ",".join("?" for _ in available_prods)
            query = f"""
            SELECT product_name, times_announced, last_announced_at 
            FROM ai_catalog_rotator 
            WHERE product_name IN ({placeholders})
            ORDER BY times_announced ASC, last_announced_at ASC
            LIMIT 5
            """
            rows = cur.execute(query, available_prods).fetchall()
            for r in rows:
                p_name = r[0]
                selected_names.append(p_name)
                selected_prods.append({"name": p_name, "stock": stk_map.get(p_name, 1), "times": r[1]})

        con.close()

    except Exception as e:
        logger.error(f"[AI-MKT-SQLITE-ERR] {e}")

    # Fallback seguro
    if not selected_prods:
        selected_prods = [
            {"name": "API CODEX - 100M Token - 3day", "stock": 15, "times": 0},
            {"name": "API CLAUDE - 50M Token - 2day", "stock": 42, "times": 0},
            {"name": "SCRIBD PREMIUM 1M FW", "stock": 9, "times": 0},
            {"name": "ElevenLabs API 131K Credit", "stock": 52, "times": 0}
        ]
        selected_names = [p["name"] for p in selected_prods]

    return {
        "selected_prods": selected_prods,
        "selected_names": selected_names,
        "top_sold": top_sold_prods
    }

def _sanitize_telegram_html(raw_html: str) -> str:
    """Higieniza, normaliza e balanceia tags HTML para conformidade estrita com o parser do Telegram."""
    if not raw_html:
        return ""

    text = raw_html

    # 1. Normalização de tags geradas por LLMs
    text = re.sub(r"(?i)</?bold>", lambda m: "</b>" if "/" in m.group(0) else "<b>", text)
    text = re.sub(r"(?i)</?strong>", lambda m: "</b>" if "/" in m.group(0) else "<b>", text)
    text = re.sub(r"(?i)</?em>", lambda m: "</i>" if "/" in m.group(0) else "<i>", text)
    text = re.sub(r"(?i)</?p>", lambda m: "\n" if "/" in m.group(0) else "\n\n", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)<h[1-6][^>]*>", "\n<b>", text)
    text = re.sub(r"(?i)</h[1-6]>", "</b>\n", text)

    # 2. Remoção de blocos indesejados
    text = re.sub(r"<!DOCTYPE[^>]*>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<html[^>]*>|</html>|<body[^>]*>|</body>|<head[^>]*>.*?</head>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style[^>]*>.*?</style>|<script[^>]*>.*?</script>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<div[^>]*>|</div>|<span(?! class=[\"']tg-spoiler[\"'])[^>]*>", "", text, flags=re.IGNORECASE)

    # 3. Mapeamento de tags suportadas pelo Telegram
    supported_tags = {"b", "i", "u", "s", "strike", "del", "code", "pre", "blockquote", "tg-spoiler", "span", "a"}

    # 4. Tokenização e balanceamento rigoroso com pilha
    tag_pattern = re.compile(r"<(/)?([a-zA-Z0-9_\-]+|[^\s<>]+)([^>]*)>")
    tokens = []
    last_idx = 0
    tag_stack = []

    def _escape_plain(chunk: str) -> str:
        # Evita duplo escape de entidades HTML já válidas e escapa '<', '>', '&' soltos
        return html.escape(html.unescape(chunk), quote=False)

    for m in tag_pattern.finditer(text):
        start, end = m.span()
        # Adiciona texto plano antes da tag devidamente escapado
        if start > last_idx:
            tokens.append(_escape_plain(text[last_idx:start]))
        last_idx = end

        is_closing = bool(m.group(1))
        tag_name = m.group(2).lower()
        tag_attrs = m.group(3)

        if tag_name not in supported_tags:
            continue

        if not is_closing:
            # Tag de abertura
            if tag_name == "a":
                # Preserva href
                href_match = re.search(r'href=[\'"]([^\'"]+)[\'"]', tag_attrs, re.IGNORECASE)
                if href_match:
                    href = href_match.group(1).replace('"', '&quot;')
                    tokens.append(f'<a href="{href}">')
                    tag_stack.append("a")
            elif tag_name == "span":
                if "tg-spoiler" in tag_attrs:
                    tokens.append('<span class="tg-spoiler">')
                    tag_stack.append("span")
            else:
                tokens.append(f"<{tag_name}>")
                tag_stack.append(tag_name)
        else:
            # Tag de fechamento
            # Procura a tag correspondente mais próxima na pilha
            if tag_name in tag_stack:
                # Fecha todas as tags abertas até a correspondente
                while tag_stack:
                    top = tag_stack.pop()
                    tokens.append(f"</{top}>")
                    if top == tag_name:
                        break

    # Adiciona o texto restante após a última tag
    if last_idx < len(text):
        tokens.append(_escape_plain(text[last_idx:]))

    # Fecha quaisquer tags abertas que restaram na pilha
    while tag_stack:
        top = tag_stack.pop()
        tokens.append(f"</{top}>")

    cleaned = "".join(tokens)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()

async def generate_ai_copy(theme: str, insights: dict[str, Any], lang: str = "bilingual") -> str:
    """Invoca o melhor modelo da Eden AI para criar um post profissional, 100% verdadeiro, bilíngue (PT-BR / EN-US) ou no idioma escolhido, ricamente formatado com emoticons de alta conversão."""
    api_key = get_edenai_key()
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json"
    }

    selected_prods = insights.get("selected_prods", [])
    top_sold = insights.get("top_sold", [])
    stock_summary_pt = "\n".join([f"  🔹 <b>{html.escape(p['name'])}</b> — <code>{p['stock']} un disponíveis</code>" for p in selected_prods])
    sold_summary_pt = "\n".join([f"  ✅ <i>{html.escape(ts)}</i>" for ts in top_sold]) if top_sold else "  ✅ <i>Licenças mais procuradas da semana</i>"

    stock_summary_en = "\n".join([f"  🔹 <b>{html.escape(p['name'])}</b> — <code>{p['stock']} units available</code>" for p in selected_prods])

    if lang == "pt":
        lang_instruction = "IDIOMA: 100% Português do Brasil (pt-BR). Natural, persuasivo, vibrante e sem termos em inglês."
    elif lang == "en":
        lang_instruction = "LANGUAGE: 100% English (en-US). Professional, clear, engaging, and action-oriented."
    else: # bilingual
        lang_instruction = (
            "ESTRUTURA BILÍNGUE OBRIGATÓRIA (PT-BR + EN-US):\n"
            "Gere o anúncio dividido harmoniosamente em duas partes:\n"
            "1ª PARTE [🇧🇷 Português]: Headline atrativa, lista de estoque, prova social de vendas e chamada de entrega via PIX.\n"
            "SEPARADOR: '────────────────────'\n"
            "2ª PARTE [🇺🇸 English]: Catchy headline, stock list, verified sales proof and instant digital delivery call to action."
        )

    system_prompt = (
        "Você é o Diretor de Marketing & Conversion Copywriter da 'Brazil Key Store', plataforma de elite para assinaturas e licenças digitais.\n"
        f"{lang_instruction}\n\n"
        "DIRETRIZES DE FORMATAÇÃO E TELEGRAM (CRÍTICO):\n"
        "1. NUNCA use tags de páginas web como <html>, <body>, <div>, <p>, <style>, <h1>. O Telegram NÃO suporta essas tags e causará erro.\n"
        "2. Use APENAS: <b>negrito</b>, <i>itálico</i>, <code>código</code>. Quebras de linha normais com Enter.\n"
        "3. NUNCA use Markdown (*, #, _, [link]). Use apenas as tags HTML permitidas do Telegram.\n"
        "4. ZERO FAKE E ZERO MENTIRAS: Anuncie EXATAMENTE os produtos reais fornecidos e suas quantidades em estoque.\n"
        "5. DESIGN VISUAL RICO COM EMOTICONS: Use emojis vibrantes (✨, 🚀, ⚡, 💎, 📦, 🛡️, 🌐, 📲, 🛒) para tornar o texto magnético e visualmente impecável.\n"
        "6. Destaque: Entrega Imediata após o PIX, Garantia Total do Suporte e Loja Web/App."
    )

    user_prompt = (
        f"Crie um anúncio de alta conversão para o canal oficial da Brazil Key Store.\n"
        f"Foco deste momento: {theme}.\n\n"
        f"DADOS REAIS DE ESTOQUE (PT-BR):\n{stock_summary_pt}\n\n"
        f"DADOS REAIS DE ESTOQUE (EN-US):\n{stock_summary_en}\n\n"
        f"COMPRAS CONFIRMADAS RECENTES:\n{sold_summary_pt}\n\n"
        f"Escreva diretamente o texto final em HTML sem preâmbulos e sem explicações."
    )

    timeout = aiohttp.ClientTimeout(total=25)

    for model in EDENAI_MODELS:
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            "max_tokens": 1200,
            "temperature": 0.65
        }
        try:
            connector = aiohttp.TCPConnector(ssl=ssl.create_default_context(cafile=certifi.where()))
            async with aiohttp.ClientSession(connector=connector) as session:
                async with session.post(EDENAI_BASE_URL, json=payload, headers=headers, timeout=timeout) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        msg = data.get("choices", [{}])[0].get("message", {})
                        content = msg.get("content") or msg.get("reasoning_content") or ""
                        if "<!doctype" in content.lower() or "<html" in content.lower():
                            # Se o modelo gerou uma página web inteira por engano, descarta para acionar o próximo modelo ou fallback
                            continue
                        content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL)
                        if "thinking process" in content.lower():
                            parts = re.split(r"(?i)\n\n(?=<b>|⚡|🚀|🛍️|✨|🔥|📱|[A-Z0-9\s]{4,}:)", content)
                            if len(parts) > 1:
                                content = parts[-1].strip()
                        content = re.sub(r"(?i)^.*?(here is|aqui est[aá]|segue a sugest[aã]o|com certeza).*?:\s*", "", content, flags=re.DOTALL)
                        content = content.replace("```html", "").replace("```", "").strip()
                        content = _sanitize_telegram_html(content)
                        if len(content) > 60:
                            logger.info(f"[AI-MKT] Copy gerada e sanitizada com sucesso via modelo Eden AI: {model} (Idioma: {lang})")
                            return content
                    else:
                        err_text = await resp.text()
                        logger.warning(f"[AI-MKT] Modelo {model} retornou status {resp.status}: {err_text[:120]}")
        except Exception as e:
            logger.warning(f"[AI-MKT] Falha ao consultar {model}: {e}")

    # Fallback bilíngue elegante e confiável:
    return (
        "🚀 <b>BRAZIL KEY STORE — CATÁLOGO OFICIAL & PRONTA ENTREGA!</b> ✨\n\n"
        "🇧🇷 <b>Português:</b>\n"
        "Garanta suas licenças e assinaturas com entrega digital automática imediata!\n\n"
        "📦 <b>Estoque Disponível Agora:</b>\n"
        f"{stock_summary_pt}\n\n"
        "⚡ <b>Pagou no PIX, recebeu na hora!</b> Suporte 24/7 garantido.\n\n"
        "────────────────────\n\n"
        "🇺🇸 <b>English:</b>\n"
        "Get your verified digital licenses & subscriptions with instant automatic delivery!\n\n"
        "📦 <b>Ready Stock Available:</b>\n"
        f"{stock_summary_en}\n\n"
        "⚡ <b>Instant Delivery & 100% Warranty.</b> 24/7 Official Support."
    )

def _get_site_url() -> str:
    try:
        con = sqlite3.connect("runtime_cfg.db", timeout=10.0)
        row = con.execute("SELECT v FROM kv WHERE k = 'site_url'").fetchone()
        con.close()
        if row and row[0] and str(row[0]).startswith("http"):
            return str(row[0]).strip()
    except Exception:
        pass
    return os.getenv("SITE_URL") or "https://successfully-kai-baker-faster.trycloudflare.com"

async def dispatch_ai_marketing_post(bot: Bot, force: bool = False) -> bool:
    """Executa a análise do momento e dispara a postagem autônoma no canal oficial respeitando rigorosamente o intervalo de 20 minutos."""
    now_ts = time.time()
    last_ts = _get_last_post_time()

    # Validação rigorosa do intervalo de 20 minutos (1200s)
    if not force and (now_ts - last_ts) < POST_INTERVAL_SECONDS:
        remaining = int(POST_INTERVAL_SECONDS - (now_ts - last_ts))
        logger.info(f"[AI-MKT-AGENT] Intervalo ativo: aguardando mais {remaining}s para completar os 20 minutos.")
        return False

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_brt = now_utc - datetime.timedelta(hours=3) # Horário de Brasília
    theme = _get_current_theme(now_brt.hour)

    insights = await fetch_sample_products()
    copy_text = await generate_ai_copy(theme, insights, lang="bilingual")

    try:
        from bot.misc.channel_service import get_channel_config
        _, ch_cfg = get_channel_config()
    except Exception:
        ch_cfg = None
    ch = ch_cfg or os.getenv("CHANNEL_ID", "-1005854458683")
    site_url = _get_site_url()

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🌐 Loja Web & App Mobile / Store ↗", url=site_url)],
        [
            InlineKeyboardButton(text="🛍️ Comprar / Buy (Bot)", url="https://t.me/BrazilKeyStoreBot"),
            InlineKeyboardButton(text="🆘 Suporte / Support 24/7", url="https://t.me/Unkiorra_bot")
        ]
    ])

    try:
        await bot.send_message(
            chat_id=ch,
            text=copy_text,
            parse_mode="HTML",
            reply_markup=kb,
            disable_web_page_preview=False
        )
        _set_last_post_time()
        mark_products_announced(insights.get("selected_names", []))
        try:
            from bot.database.supabase_sync import sync_sqlite_runtime_to_supabase
            asyncio.create_task(sync_sqlite_runtime_to_supabase())
        except Exception:
            pass
        logger.info(f"[AI-MKT-AGENT] Post publicado no canal com sucesso! Produtos anunciados: {insights.get('selected_names')}")
        return True
    except Exception as e:
        logger.error(f"[AI-MKT-AGENT-POST-ERR] {e}")
        # Tenta enviar com escape de HTML caso a IA tenha gerado alguma tag não suportada
        try:
            clean_text = html.escape(re.sub(r"<[^>]+>", "", copy_text))
            await bot.send_message(chat_id=ch, text=clean_text, reply_markup=kb)
            _set_last_post_time()
            mark_products_announced(insights.get("selected_names", []))
            return True
        except Exception:
            return False

async def ai_marketing_agent_loop(bot: Bot):
    """Loop autônomo do Agente de IA rodando rigorosamente a cada 20 minutos."""
    logger.info("[AI-MKT-AGENT] Agente de IA Autônomo iniciado com cadência de 20 em 20 minutos!")
    while True:
        sleep_next = POST_INTERVAL_SECONDS
        try:
            now_ts = time.time()
            last_ts = _get_last_post_time()
            elapsed = now_ts - last_ts
            if elapsed < POST_INTERVAL_SECONDS:
                wait_sec = POST_INTERVAL_SECONDS - elapsed
                logger.info(f"[AI-MKT-AGENT] Aguardando {int(wait_sec)}s para atingir o intervalo de 20 minutos.")
                await asyncio.sleep(wait_sec)

            ok = await dispatch_ai_marketing_post(bot)
            if not ok:
                # Verifica se falhou por rede ou se só não tinha dado o tempo ainda
                remaining = POST_INTERVAL_SECONDS - (time.time() - _get_last_post_time())
                sleep_next = max(30, min(60, remaining)) if remaining <= 0 else min(POST_INTERVAL_SECONDS, remaining + 1)
                logger.warning(f"[AI-MKT-AGENT] Reagendando tentativa de postagem em {int(sleep_next)}s.")
        except Exception as e:
            logger.error(f"[AI-MKT-LOOP-ERR] {e}")
            sleep_next = 60

        await asyncio.sleep(sleep_next)
