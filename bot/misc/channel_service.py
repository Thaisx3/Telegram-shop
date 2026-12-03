import os
import sys
import html
import logging
from decimal import Decimal
from typing import Optional, Tuple, Union
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.enums.chat_member_status import ChatMemberStatus
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

logger = logging.getLogger("channel_service")

# Identificadores de Administradores Globais
def _is_admin(user_id: Union[int, str]) -> bool:
    uid_str = str(user_id).strip()
    owner = str(os.getenv("OWNER_ID") or os.getenv("ADMIN_TELEGRAM_ID") or "1560345442").strip()
    return uid_str in {owner, "1560345442"}


def format_channel_url(raw_channel: str) -> str:
    """Normaliza o identificador ou username para uma URL válida do Telegram."""
    if not raw_channel:
        return "https://t.me"
    ch = str(raw_channel).strip()
    if ch.startswith("http://") or ch.startswith("https://"):
        return ch
    if ch.startswith("+"):
        return f"https://t.me/{ch}"
    ch = ch.lstrip("@")
    return f"https://t.me/{ch}"


def format_channel_chat_id(raw_channel: str) -> Union[int, str]:
    """Retorna o identificador de destino para chat_id na API do Telegram."""
    ch = str(raw_channel).strip()
    if not ch:
        return ""
    # Se for numérico (ex: ID de supergrupo/canal -100xxxxxxxxxx)
    if ch.startswith("-100") or (ch.startswith("-") and ch[1:].isdigit()) or ch.isdigit():
        try:
            return int(ch)
        except (ValueError, TypeError):
            pass
    # Se for link do tipo https://t.me/nomedocanal
    if "t.me/" in ch:
        tail = ch.split("t.me/")[-1].strip().split("/")[0].split("?")[0]
        if not tail.startswith("+"):
            return f"@{tail.lstrip('@')}"
    return f"@{ch.lstrip('@')}"


def get_channel_config() -> Tuple[str, Union[int, str]]:
    """
    Retorna (channel_url, channel_chat_id) consultando o runtime_cfg ou variáveis de ambiente.
    """
    m = sys.modules.get("run") or sys.modules.get("__main__")
    cget = getattr(m, "cget", lambda k, d="": "") if m else lambda k, d="": ""
    
    url = cget("channel_url", "") or cget("channel", "") or os.getenv("CHANNEL_URL", "")
    ch_id = cget("channel_id", "") or os.getenv("CHANNEL_ID", "")
    
    if not url and ch_id:
        url = format_channel_url(str(ch_id))
    elif url and not ch_id:
        ch_id = format_channel_chat_id(url)
    elif url and ch_id:
        url = format_channel_url(url)
        ch_id = format_channel_chat_id(str(ch_id))
        
    return url, ch_id


def build_sub_gate_keyboard(channel_url: str, lang: str = "pt") -> InlineKeyboardMarkup:
    """
    Gera o teclado com exatamente os 2 botões exigidos:
    1. Entrar no Canal
    2. Verificar
    """
    pt = str(lang).lower().startswith("pt")
    kb = InlineKeyboardBuilder()
    
    btn_join_text = "📢 Entrar no Canal" if pt else "📢 Join Channel"
    btn_verify_text = "✅ Verificar" if pt else "✅ Verify"
    
    kb.button(text=btn_join_text, url=channel_url)
    kb.button(text=btn_verify_text, callback_data="sub_channel_done")
    kb.adjust(1)
    return kb.as_markup()


def build_sub_gate_text(lang: str = "pt") -> str:
    """Mensagem oficial de Force Subscription solicitando a entrada no canal."""
    pt = str(lang).lower().startswith("pt")
    if pt:
        return (
            "📢 <b>Inscrição Obrigatória no Canal Oficial</b>\n\n"
            "Para acessar o <b>Brazil Key Store</b> e utilizar nossos serviços, "
            "é necessário estar inscrito em nosso canal oficial de novidades!\n\n"
            "No canal você acompanha em tempo real:\n"
            "⚡ <i>Anúncios de recargas e depósitos aprovados</i>\n"
            "🛒 <i>Notificações de compras e entregas automáticas</i>\n"
            "📦 <i>Novos abastecimentos e reposições de estoque</i>\n\n"
            "👇 <b>Siga as instruções para liberar seu acesso:</b>\n"
            "1️⃣ Clique em <b>'📢 Entrar no Canal'</b> logo abaixo.\n"
            "2️⃣ Após entrar, clique em <b>'✅ Verificar'</b> para ativar seu menu!"
        )
    return (
        "📢 <b>Official Channel Subscription Required</b>\n\n"
        "To access <b>Brazil Key Store</b> and use all features, "
        "you must join our official news and restocks channel!\n\n"
        "In the channel you'll get instant updates on:\n"
        "⚡ <i>Confirmed top-ups and balance recharges</i>\n"
        "🛒 <i>Real-time automated purchase delivery alerts</i>\n"
        "📦 <i>Fresh restocks and catalog replenishment</i>\n\n"
        "👇 <b>Follow these steps to unlock access:</b>\n"
        "1️⃣ Click <b>'📢 Join Channel'</b> below.\n"
        "2️⃣ Once joined, click <b>'✅ Verify'</b> to activate your menu!"
    )


async def is_user_subscribed(
    bot: Bot, 
    user_id: int, 
    target_chat: Optional[Union[int, str]] = None
) -> bool:
    """
    Verifica se o usuário é participante do canal.
    Se for administrador do bot, sempre retorna True.
    """
    if _is_admin(user_id):
        return True
        
    if not target_chat:
        _, ch_id = get_channel_config()
        target_chat = ch_id
        
    if not target_chat:
        # Se nenhum canal estiver configurado, não bloqueia o usuário
        return True
        
    try:
        member = await bot.get_chat_member(chat_id=target_chat, user_id=user_id)
        # Status aceitos como inscrito:
        if member.status in (
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.CREATOR,
            ChatMemberStatus.RESTRICTED,
        ):
            return True
        return False
    except (TelegramBadRequest, TelegramForbiddenError) as e:
        logger.warning(f"Erro ao verificar subscrição para usuário {user_id} no canal {target_chat}: {e}")
        # Se o canal não existe ou o bot não tem permissão para ler membros
        err_msg = str(e).lower()
        if "chat not found" in err_msg or "bot is not a member" in err_msg or "not an admin" in err_msg:
            logger.error(f"Bot não é admin do canal {target_chat} para checar membros. Liberando temporariamente.")
            return True
        return False
    except Exception as e:
        logger.error(f"Exceção inesperada na verificação de canal: {e}")
        return True


def _mask_username(user_name: str, user_id: int) -> str:
    """Mascara o nome do usuário para preservar a privacidade no canal."""
    if user_name:
        nm = user_name.strip().lstrip("@")
        if len(nm) <= 3:
            return f"{nm}***"
        return f"{nm[:2]}***{nm[-1]}"
    s_id = str(user_id)
    return f"ID {s_id[:3]}***{s_id[-2:]}" if len(s_id) > 5 else "Cliente"


async def post_recharge_announcement(
    bot: Bot,
    target_chat: Union[int, str],
    user_id: int,
    user_name: str,
    amount: Decimal,
    method: str = "PIX"
) -> bool:
    """Envia anúncio de recarga / depósito confirmado para o canal."""
    if not target_chat:
        return False
    try:
        now_str = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
        masked = _mask_username(user_name, user_id)
        
        text = (
            "⚡ <b>Recarga de Saldo Confirmada!</b>\n\n"
            f"👤 <b>Cliente:</b> <code>{html.escape(masked)}</code>\n"
            f"💰 <b>Valor Recarregado:</b> <code>R$ {amount:.2f}</code>\n"
            f"💳 <b>Forma de Pagamento:</b> <code>{html.escape(method)}</code>\n"
            f"📅 <b>Data/Hora:</b> <code>{now_str}</code>\n\n"
            "✨ <i>Saldo disponível imediatamente para compras de chaves e assinaturas!</i>\n"
            "👇 <b>Acesse o bot e aproveite:</b>"
        )
        
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🛍️ Acessar a Loja", url="https://t.me/BrazilKeyStoreBot?start=channel_recharge")
        ]])
        
        await bot.send_message(chat_id=target_chat, text=text, parse_mode="HTML", reply_markup=kb)
        return True
    except Exception as e:
        logger.warning(f"Falha ao postar anúncio de recarga no canal {target_chat}: {e}")
        return False


async def post_purchase_announcement(
    bot: Bot,
    target_chat: Union[int, str],
    user_name: str,
    product_name: str,
    price: Decimal
) -> bool:
    """Envia anúncio de compra entregue com sucesso para o canal."""
    if not target_chat:
        return False
    try:
        now_str = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
        masked = _mask_username(user_name, 0)
        
        text = (
            "🛒 <b>Nova Compra Entregue com Sucesso!</b>\n\n"
            f"👤 <b>Comprador:</b> <code>{html.escape(masked)}</code>\n"
            f"📦 <b>Produto:</b> <b>{html.escape(product_name)}</b>\n"
            f"💵 <b>Valor:</b> <code>R$ {price:.2f}</code>\n"
            "⚡ <b>Entrega:</b> <code>Instantânea (Automática)</code>\n"
            f"📅 <b>Data/Hora:</b> <code>{now_str}</code>\n\n"
            "🎉 <i>Parabéns ao cliente pela nova assinatura com garantia total!</i>\n"
            "👇 <b>Garanta a sua licença antes que o estoque esgote:</b>"
        )
        
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🛍️ Comprar no Bot", url="https://t.me/BrazilKeyStoreBot?start=channel_buy")
        ]])
        
        await bot.send_message(chat_id=target_chat, text=text, parse_mode="HTML", reply_markup=kb)
        return True
    except Exception as e:
        logger.warning(f"Falha ao postar anúncio de compra no canal {target_chat}: {e}")
        return False


async def post_restock_announcement(
    bot: Bot,
    target_chat: Union[int, str],
    product_name: str,
    quantity: int,
    price: Decimal
) -> bool:
    """Envia anúncio de reposição / abastecimento de estoque para o canal."""
    if not target_chat:
        return False
    try:
        now_str = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
        
        text = (
            "📦 <b>Estoque Abastecido — Produto Disponível!</b>\n\n"
            f"🛍️ <b>Produto:</b> <b>{html.escape(product_name)}</b>\n"
            f"🔢 <b>Quantidade Adicionada:</b> <code>+{quantity} chaves</code>\n"
            f"💵 <b>Preço Unitário:</b> <code>R$ {price:.2f}</code>\n"
            f"📅 <b>Data do Abastecimento:</b> <code>{now_str}</code>\n\n"
            "⚡ <i>Entrega 100% digital e automática no seu chat assim que o pagamento for concluído.</i>\n"
            "👇 <b>Toque abaixo para garantir sua chave:</b>"
        )
        
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🛒 Comprar Agora", url="https://t.me/BrazilKeyStoreBot?start=channel_restock")
        ]])
        
        await bot.send_message(chat_id=target_chat, text=text, parse_mode="HTML", reply_markup=kb)
        return True
    except Exception as e:
        logger.warning(f"Falha ao postar anúncio de abastecimento no canal {target_chat}: {e}")
        return False


async def post_new_member_announcement(
    bot: Bot,
    target_chat: Union[int, str],
    user_id: int,
    user_name: str
) -> bool:
    """Envia anúncio de novo membro no canal oficial em tempo real."""
    if not target_chat:
        return False
    try:
        now_str = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
        masked = _mask_username(user_name, user_id)
        
        text = (
            "🎉 <b>Novo Membro na Família Brazil Key Store!</b> 🚀\n\n"
            f"👤 <b>Usuário:</b> <code>{html.escape(masked)}</code>\n"
            f"📅 <b>Entrada:</b> <code>{now_str}</code>\n"
            "🛡️ <b>Status da Conta:</b> <code>Verificado & Ativo</code>\n\n"
            "✨ <i>Seja muito bem-vindo! Aproveite nossas licenças digitais oficiais com entrega automática imediata.</i>\n"
            "👇 <b>Acesse o bot e conheça nosso catálogo:</b>"
        )
        
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🛍️ Conhecer Catálogo no Bot", url="https://t.me/BrazilKeyStoreBot?start=channel_welcome")
        ]])
        
        await bot.send_message(chat_id=target_chat, text=text, parse_mode="HTML", reply_markup=kb)
        return True
    except Exception as e:
        logger.warning(f"Falha ao postar anúncio de novo membro no canal {target_chat}: {e}")
        return False
