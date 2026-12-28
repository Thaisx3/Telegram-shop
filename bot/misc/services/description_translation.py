"""Traducao real EN -> PT-BR das descricoes de produtos via Eden AI.

Modulo testavel e sem efeitos colaterais na importacao: a chave vem so de
EDENAI_API_KEY (ambiente), os modelos seguem a mesma ordem ja usada em
ai_marketing_agent e toda traducao passa por validacao automatica antes de
ser aceita. Se todos os modelos falharem ou forem rejeitados, quem chama
decide o fallback (no sync, o dicionario _tr_pt, sem inventar nada).
"""
from __future__ import annotations

import hashlib
import os
import re

EDENAI_URL = "https://api.edenai.run/v3/chat/completions"

# Mesma ordem de fallback ja usada no projeto (ai_marketing_agent).
EDENAI_MODELS = [
    "openai/gpt-5.5",
    "openai/gpt-5.4",
    "openai/gpt-5.4-mini",
    "google/gemini-3.1-pro-preview",
    "google/gemini-3-flash-preview",
    "google/gemini-2.5-pro",
    "google/gemini-2.5-flash",
    "anthropic/claude-opus-4-8",
    "anthropic/claude-opus-4-7",
    "anthropic/claude-sonnet-4-6",
    "anthropic/claude-haiku-4-5",
    "xai/grok-4.3",
    "xai/grok-4-1-fast-reasoning",
    "xai/grok-4-1-fast-non-reasoning",
    "deepseek/deepseek-v4-pro",
    "deepseek/deepseek-v4-flash",
    "meta-llama/llama-4-maverick",
    "meta-llama/llama-4-scout",
]

_URL_RE = re.compile(r"https?://[^\s<>\"']+|www\.[^\s<>\"']+")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_HANDLE_RE = re.compile(r"(?<![\w.])@[A-Za-z0-9_]{3,}")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")
_REASONING_RE = re.compile(
    r"<think>|</think>|reasoning|chain.of.thought|vou traduzir|aqui esta a traducao|"
    r"^\s*(traducao|translation)\s*:",
    re.IGNORECASE | re.MULTILINE,
)

SYSTEM_PROMPT = (
    "Voce e um tradutor profissional de descricoes de produtos digitais. "
    "Traduza o texto do usuario do ingles para portugues brasileiro (PT-BR), "
    "de forma fiel e completa, sem resumir e sem omitir nenhuma linha. "
    "Preserve exatamente: marcas e nomes de produtos, numeros, duracoes, "
    "precos, URLs, e-mails, @handles, formatos de entrega como "
    "email|password, emojis e quebras de linha. Nao acrescente garantia, "
    "suporte, beneficio ou qualquer informacao que nao esteja no texto "
    "original. Nao explique nada: responda somente com a traducao."
)


def cache_key(text: str) -> str:
    """Chave estavel do cache persistente por hash do texto-fonte."""
    digest = hashlib.md5((text or "").strip().encode("utf-8", "ignore")).hexdigest()
    return f"psdescpt_{digest}"


def _tokens(pattern: re.Pattern, text: str) -> list[str]:
    return [t.rstrip(".,;:)") for t in pattern.findall(text or "")]


def validate_translation(source: str, translated: str) -> bool:
    """Aceita so traducao que preserva URLs/e-mails/handles/numeros da fonte."""
    src = (source or "").strip()
    out = (translated or "").strip()
    if not src or not out:
        return False
    if _REASONING_RE.search(out) or "E-E-mail" in out or "E-E-Mail" in out:
        return False
    # Comprimento saneado: traducao fiel nao some nem explode.
    if len(out) < max(10, len(src) * 0.35) or len(out) > len(src) * 3 + 200:
        return False
    for pattern in (_URL_RE, _EMAIL_RE, _HANDLE_RE):
        for token in _tokens(pattern, src):
            if token not in out:
                return False
    src_numbers = _tokens(_NUMBER_RE, src)
    out_numbers = _tokens(_NUMBER_RE, out)
    for number in src_numbers:
        if number not in out_numbers:
            return False
    return True


def build_messages(text: str) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": text},
    ]


def _extract_content(payload: dict) -> str:
    try:
        return str(payload["choices"][0]["message"]["content"] or "").strip()
    except Exception:
        return ""


async def translate_description(
    text: str,
    *,
    api_key: str | None = None,
    models: list[str] | None = None,
    post=None,
    timeout: float = 60.0,
) -> str | None:
    """Traduz via Eden AI com fallback de modelos; None se tudo falhar.

    `post` e injetavel para testes: async (url, headers, json) -> payload dict.
    Sem `post`, usa httpx (import tardio, sem custo na importacao do modulo).
    """
    src = (text or "").strip()
    if not src:
        return None
    key = api_key if api_key is not None else os.getenv("EDENAI_API_KEY", "")
    if not key:
        return None
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    for model in models or EDENAI_MODELS:
        body = {
            "model": model,
            "messages": build_messages(src),
            "temperature": 0,
        }
        try:
            if post is not None:
                payload = await post(EDENAI_URL, headers, body)
            else:
                import httpx

                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.post(EDENAI_URL, headers=headers, json=body)
                    if resp.status_code != 200:
                        continue
                    payload = resp.json()
        except Exception:
            continue
        translated = _extract_content(payload if isinstance(payload, dict) else {})
        if validate_translation(src, translated):
            return translated
    return None
