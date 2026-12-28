import asyncio
import datetime
import os
import sqlite3
import logging
from typing import Optional
from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

logger = logging.getLogger(__name__)

# Horários e temas da programação semanal (Horário de Brasília UTC-3)
# 0 = Segunda, 2 = Quarta, 4 = Sexta, 6 = Domingo
# Conteudo fixo honesto: sem precos/produtos/contagens/claims nao validados.
# Loop nao e iniciado em nenhum entrypoint atual (verificado por grep); se for
# ativado, estes textos nao inventam fatos e apontam para o catalogo real.
POSTS_SCHEDULE = {
    0: {"hour": 10, "slot": "monday_catalog", "title": "Catálogo da semana", "text": "Confira o catálogo atualizado no @BrazilKeyStoreBot: preços e estoque são os exibidos em cada item.", "btn_text": "Ver catálogo"},
    2: {"hour": 14, "slot": "wednesday_how", "title": "Como comprar", "text": "Para comprar, abra o @BrazilKeyStoreBot, escolha a categoria e leia a descrição do item antes de pagar.", "btn_text": "Abrir a loja"},
    4: {"hour": 18, "slot": "friday_catalog", "title": "Itens em estoque", "text": "Veja no @BrazilKeyStoreBot quais itens estão em estoque agora, com preço e descrição de cada um.", "btn_text": "Ver itens"},
    6: {"hour": 20, "slot": "sunday_support", "title": "Dúvidas", "text": "Dúvidas sobre um item? Leia a descrição no @BrazilKeyStoreBot e fale com o suporte pelo próprio bot.", "btn_text": "Falar com suporte"},
}

def _is_slot_sent(slot_key: str) -> bool:
    try:
        con = sqlite3.connect(os.getenv("RUNTIME_CFG_DB", "runtime_cfg.db"))
        cur = con.cursor()
        cur.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
        row = cur.execute("SELECT v FROM kv WHERE k = ?", (f"mkt_sent_{slot_key}",)).fetchone()
        con.close()
        return bool(row)
    except Exception:
        return False

def _mark_slot_sent(slot_key: str):
    try:
        con = sqlite3.connect(os.getenv("RUNTIME_CFG_DB", "runtime_cfg.db"))
        con.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?, ?)", (f"mkt_sent_{slot_key}", datetime.datetime.now().isoformat()))
        con.commit()
        con.close()
    except Exception:
        pass

async def send_scheduled_marketing_post(bot: Bot) -> bool:
    """Verifica e dispara a postagem semanal programada para o canal oficial se for o horário."""
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    # Fuso Horário de Brasília (UTC-3)
    now_brt = now_utc - datetime.timedelta(hours=3)
    weekday = now_brt.weekday() # 0 = Segunda, ..., 6 = Domingo
    hour = now_brt.hour

    if weekday not in POSTS_SCHEDULE:
        return False

    sched = POSTS_SCHEDULE[weekday]
    # Janela de envio: no horário agendado até 2 horas depois
    if hour < sched["hour"] or hour > (sched["hour"] + 2):
        return False

    date_str = now_brt.strftime("%Y-%m-%d")
    slot_key = f"{date_str}_{sched['slot']}"

    if _is_slot_sent(slot_key):
        return False

    ch = os.getenv("CHANNEL_ID", "-1005854458683")
    site_url = os.getenv("SITE_URL") or "https://successfully-kai-baker-faster.trycloudflare.com"

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=sched["btn_text"], url=site_url)],
        [
            InlineKeyboardButton(text="🤖 Abrir Bot de Compras", url="https://t.me/BrazilKeyStoreBot"),
            InlineKeyboardButton(text="🆘 Suporte Oficial", url="https://t.me/Unkiorra_bot")
        ]
    ])

    try:
        await bot.send_message(
            chat_id=ch,
            text=sched["text"],
            parse_mode="HTML",
            reply_markup=kb,
            disable_web_page_preview=False
        )
        _mark_slot_sent(slot_key)
        logger.info(f"[CHANNEL-MARKETING] Post agendado enviado com sucesso: {sched['title']} ({slot_key})")
        return True
    except Exception as e:
        logger.error(f"[CHANNEL-MARKETING] Erro ao enviar post agendado: {e}")
        return False

async def channel_marketing_loop(bot: Bot):
    """Loop contínuo em background que roda a cada 15 minutos checando o calendário de postagens."""
    logger.info("[CHANNEL-MARKETING] Agendador automático de marketing do canal iniciado!")
    while True:
        try:
            await send_scheduled_marketing_post(bot)
        except Exception as e:
            logger.error(f"[CHANNEL-MARKETING-LOOP-ERR] {e}")
        await asyncio.sleep(900) # Checa a cada 15 minutos
