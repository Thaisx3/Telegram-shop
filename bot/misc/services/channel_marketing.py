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
POSTS_SCHEDULE = {
    0: {  # Segunda-feira às 10:00
        "hour": 10,
        "slot": "monday_ai_work",
        "title": "Produtividade & Inteligência Artificial",
        "text": """💼 <b>COMECE A SEMANA COM AS MELHORES IAs E FERRAMENTAS DO MERCADO!</b> 🚀

Acelere seus projetos, estudos e negócios com acesso premium oficial:

🤖 <b>Inteligência Artificial:</b>
• <b>ChatGPT Plus (GPT-4o & Codex):</b> Raciocínio avançado, geração de imagens e análise de dados.
• <b>Claude 3.5 Sonnet Pro:</b> A IA mais inteligente para código e escrita profissional.
• <b>Perplexity AI Pro:</b> Pesquisas em tempo real com fontes verificadas.

🎨 <b>Design & Produtividade:</b>
• <b>Canva Pro Vitalício / 2 Anos:</b> Design sem limites com Brand Kit liberado.
• <b>Figma Professional:</b> Colaboração em tempo real para designers e devs.
• <b>Microsoft 365 + 1TB OneDrive:</b> Pacote Office completo e nuvem segura.

⚡ <i>Entrega automática imediata 24 horas por dia via PIX.</i>""",
        "btn_text": "🛒 Ver Todas as Ferramentas na Loja"
    },
    2: {  # Quarta-feira às 14:00
        "hour": 14,
        "slot": "wednesday_pwa_app",
        "title": "Instalação do Aplicativo Mobile",
        "text": """📱 <b>VOCÊ JÁ INSTALOU O APLICATIVO DA BRAZIL KEY STORE NO SEU CELULAR?</b> 📲

Agora você não precisa mais abrir o navegador toda vez que quiser comprar ou verificar estoques! Nosso e-commerce funciona como um aplicativo direto na sua tela inicial:

✨ <b>Vantagens de Instalar o App:</b>
• ⚡ <b>Acesso Instantâneo:</b> Abra com 1 toque na tela do seu celular.
• 📦 <b>Catálogo em Tempo Real:</b> 75+ ferramentas sempre atualizadas com preço oficial.
• 💳 <b>Checkout PIX Instantâneo:</b> Pague via Copia e Cola e receba seu acesso na hora.
• 🔒 <b>Ambiente Seguro:</b> Criptografia de ponta a ponta e garantia total.

👇 <b>Toque abaixo para abrir a loja e instalar o app agora mesmo:</b>""",
        "btn_text": "📲 Instalar Aplicativo Agora"
    },
    4: {  # Sexta-feira às 18:00
        "hour": 18,
        "slot": "friday_streaming_weekend",
        "title": "Lazer, Entretenimento & Streaming",
        "text": """🍿 <b>SEXTOU COM ENTRETENIMENTO EM QUALIDADE MÁXIMA!</b> 🎬

Fim de semana chegou e nada melhor do que relaxar curtindo seus filmes, séries e músicas favoritos sem anúncios e sem travar:

📺 <b>Filmes & Séries:</b>
• <b>Prime Video 6 Meses:</b> Apenas R$ 15,66 (Entrega imediata!)
• <b>YouTube Premium:</b> Assista vídeos e ouça música em segundo plano sem propagandas.
• <b>Apple TV 12 Meses:</b> O melhor catálogo de séries exclusivas.

🎵 <b>Músicas & Playlists:</b>
• <b>Spotify Premium:</b> Qualidade máxima de áudio e modo offline.

🛡️ <b>Privacidade & Jogos:</b>
• <b>NordVPN & ExpressVPN:</b> Conexão rápida e protegida para streaming e navegação.

⚡ <i>Compre agora via PIX e receba o acesso em menos de 1 minuto!</i>""",
        "btn_text": "🍿 Escolher Minha Assinatura"
    },
    6: {  # Domingo às 20:00
        "hour": 20,
        "slot": "sunday_guarantee_support",
        "title": "Garantia, Segurança & Suporte Humanizado",
        "text": """🛡️ <b>POR QUE A BRAZIL KEY STORE É A ESCOLHA NÚMERO 1?</b> 💎

Comprar assinaturas e ferramentas digitais exige confiança, procedência e garantia real:

✅ <b>Entrega 100% Automática:</b> O sistema valida seu pagamento via PIX em segundos e entrega a chave na hora.
✅ <b>Garantia Total em Todas as Compras:</b> Suporte direto para reposição ou resolução de qualquer dúvida.
✅ <b>Atendimento Humanizado:</b> Canal exclusivo de suporte com atendimento dedicado.
✅ <b>Mais de 75 Ferramentas:</b> De Inteligência Artificial a Streaming, tudo em um só lugar.

Precisa de algo ou quer tirar alguma dúvida antes de comprar? Estamos online para te atender!""",
        "btn_text": "💬 Falar com Suporte no Telegram"
    }
}

def _is_slot_sent(slot_key: str) -> bool:
    try:
        con = sqlite3.connect("runtime_cfg.db")
        cur = con.cursor()
        cur.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
        row = cur.execute("SELECT v FROM kv WHERE k = ?", (f"mkt_sent_{slot_key}",)).fetchone()
        con.close()
        return bool(row)
    except Exception:
        return False

def _mark_slot_sent(slot_key: str):
    try:
        con = sqlite3.connect("runtime_cfg.db")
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
