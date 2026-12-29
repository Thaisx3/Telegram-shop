"""Traducao real EN -> PT-BR das descricoes de produtos via Eden AI.

Modulo testavel e sem efeitos colaterais na importacao: a chave vem so de
EDENAI_API_KEY (ambiente), os modelos sao exatamente os IDs provados do
ai_marketing_agent (reutilizados dele quando possivel) e toda traducao
passa por validacao automatica antes de ser aceita. Transporte: aiohttp,
dependencia real do runtime. Falhas retornam motivo diagnosticavel
(sem_chave/http_XXX/validacao/timeout/excecao:Tipo), sem chave nem texto.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re

EDENAI_URL = "https://api.edenai.run/v3/chat/completions"

# IDs provados do ai_marketing_agent, na mesma ordem. A lista viva e
# reutilizada de la em _models(); esta copia e o fallback se o import falhar.
EDENAI_MODELS = [
    "ovhcloud/Olala-v1.0-mini-7A1B",
    "cloudflare/@cf/mistral/mistral-7b-instruct-v0.2-lora",
    "together_ai/Prism-ML/Ternary-Bonsai-27B",
    "google/gemma-4-26b-a4b-it",
    "google/gemma-4-31b-it",
]

RETRY_COOLDOWN_SECONDS = 600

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


def _models() -> list[str]:
    try:
        from bot.misc.services.ai_marketing_agent import EDENAI_MODELS as live

        models = [str(m) for m in live if m]
        return models or list(EDENAI_MODELS)
    except Exception:
        return list(EDENAI_MODELS)


def cache_key(text: str) -> str:
    """Chave estavel do cache persistente por hash do texto-fonte."""
    digest = hashlib.md5((text or "").strip().encode("utf-8", "ignore")).hexdigest()
    return f"psdescpt_{digest}"


def should_retry(last_attempt, now: float, cooldown: float = RETRY_COOLDOWN_SECONDS) -> bool:
    """True se nunca tentou ou se o cooldown (padrao 10min) ja passou."""
    if last_attempt is None:
        return True
    return (now - float(last_attempt)) >= cooldown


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
    if len(out) < max(10, len(src) * 0.35) or len(out) > len(src) * 3 + 200:
        return False
    for pattern in (_URL_RE, _EMAIL_RE, _HANDLE_RE):
        for token in _tokens(pattern, src):
            if token not in out:
                return False
    out_numbers = normalized_numbers(out)
    for number in normalized_numbers(src):
        if number not in out_numbers:
            return False
    return True


def build_messages(text: str, reinforced: bool = False) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": text + ((chr(10) + chr(10) + "Tokens que devem aparecer literalmente na traducao: " + ", ".join(required_tokens(text))) if reinforced else "")},
    ]


def _extract_content(payload: dict) -> str:
    try:
        return str(payload["choices"][0]["message"]["content"] or "").strip()
    except Exception:
        return ""


async def _aiohttp_post(url: str, headers: dict, body: dict, timeout: float):
    import aiohttp

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
        async with session.post(url, json=body, headers=headers) as resp:
            if resp.status != 200:
                return resp.status, {}
            return resp.status, await resp.json(content_type=None)


async def translate_description_detailed(
    text: str,
    *,
    api_key: str | None = None,
    models: list[str] | None = None,
    post=None,
    timeout: float = 60.0,
) -> tuple[str | None, str, str]:
    """Retorna (traducao|None, motivo, modelo). Motivo '' em caso de sucesso.

    `post` injetavel p/ testes: async (url, headers, body) -> payload dict
    ou (status, payload). Sem `post`, usa aiohttp.
    """
    src = (text or "").strip()
    if not src:
        return None, "validacao", ""
    key = api_key if api_key is not None else os.getenv("EDENAI_API_KEY", "")
    if not key:
        return None, "sem_chave", ""
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    reason, last_model = "validacao", ""
    reinforced = False
    for model in models or _models():
        last_model = model
        body = {"model": model, "messages": build_messages(src, reinforced=reinforced), "temperature": 0}
        try:
            if post is not None:
                result = await post(EDENAI_URL, headers, body)
            else:
                result = await _aiohttp_post(EDENAI_URL, headers, body, timeout)
        except (asyncio.TimeoutError, TimeoutError):
            reason = "timeout"
            continue
        except Exception as exc:
            reason = f"excecao:{type(exc).__name__}"
            continue
        status, payload = result if isinstance(result, tuple) else (200, result)
        if status != 200:
            reason = f"http_{status}"
            continue
        translated = _extract_content(payload if isinstance(payload, dict) else {})
        ok, detail = validate_translation_detailed(src, translated)
        if ok:
            return translated, "", model
        reason = f"validacao:{detail}"
        reinforced = True
    return None, reason, last_model


async def translate_description(text: str, **kwargs) -> str | None:
    translated, _reason, _model = await translate_description_detailed(text, **kwargs)
    return translated


def should_replace_description(existing, new, force=False):
    new_s = str(new or "").strip()
    if not new_s:
        return False
    existing_s = str(existing or "").strip()
    return bool(force or not existing_s or existing_s == new_s)


def runtime_cfg_db_path(env=None):
    import os
    source = os.environ if env is None else env
    return source.get("RUNTIME_CFG_DB") or "runtime_cfg.db"


_NUMBER_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)*(?:\s?[KMBkmb]\b)?%?")
_MODEL_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[-/][A-Za-z0-9]+)+")


def _canonical_number(token: str) -> str:
    raw = str(token or "").strip().replace(" ", "").rstrip("%")
    mult = 1
    if raw and raw[-1] in "KMBkmb":
        mult = {"k": 1000, "m": 1000000, "b": 1000000000}[raw[-1].lower()]
        raw = raw[:-1]
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw):
        value = float(re.sub(r"[.,]", "", raw))
    elif "." in raw and "," in raw:
        value = float(raw.replace(".", "").replace(",", "."))
    else:
        value = float(raw.replace(",", "."))
    value *= mult
    return str(int(value)) if value == int(value) else str(value)


def normalized_numbers(text: str) -> list[str]:
    return [_canonical_number(t) for t in _NUMBER_TOKEN_RE.findall(text or "")]


def required_tokens(source: str) -> list[str]:
    src = source or ""
    found = _URL_RE.findall(src) + _EMAIL_RE.findall(src) + _HANDLE_RE.findall(src) + _MODEL_TOKEN_RE.findall(src) + _NUMBER_TOKEN_RE.findall(src)
    seen = []
    for token in found:
        if token not in seen:
            seen.append(token)
    return seen


def validate_translation_detailed(source: str, translated: str) -> tuple[bool, str]:
    src = (source or "").strip()
    out = (translated or "").strip()
    if not out:
        return False, "vazio"
    if len(out) > max(4000, len(src) * 3 + 500):
        return False, "tamanho"
    if _REASONING_RE.search(out):
        return False, "raciocinio"
    if "E-E-mail" in out or "E-Email" in out:
        return False, "e-email"
    for regex, label in ((_URL_RE, "url"), (_EMAIL_RE, "email"), (_HANDLE_RE, "handle")):
        if any(t not in out for t in regex.findall(src)):
            return False, label
    out_numbers = normalized_numbers(out)
    if any(n not in out_numbers for n in normalized_numbers(src)):
        return False, "numero"
    return True, "ok"
