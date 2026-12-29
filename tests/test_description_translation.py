"""Testes da traducao real de descricoes (sem rede, sem segredos)."""
import ast
import asyncio
from pathlib import Path

from bot.misc.services.description_translation import (
    cache_key,
    translate_description,
    validate_translation,
)

SRC = (
    "Description: Private Account, 30 days, 10 devices. "
    "Format: email|password. See https://example.com/help or mail a@b.com "
    "and @BrazilKeyStoreBot. Warranty: 7 days replacement."
)
PT = (
    "Descricao: Conta privada, 30 dias, 10 dispositivos. "
    "Formato: email|password. Veja https://example.com/help ou envie para "
    "a@b.com e @BrazilKeyStoreBot. Garantia: substituicao em 7 dias."
)


def test_validator_preserves_numbers_and_urls():
    assert validate_translation(SRC, PT)


def test_validator_rejects_lost_number():
    assert not validate_translation(SRC, PT.replace("30", "trinta"))


def test_validator_rejects_lost_url():
    assert not validate_translation(SRC, PT.replace("https://example.com/help", "o site"))


def test_validator_rejects_reasoning():
    assert not validate_translation(SRC, "<think>reasoning</think> " + PT)
    assert not validate_translation(SRC, "Traducao: " + PT)


def test_cache_key_stable():
    assert cache_key(SRC) == cache_key("  " + SRC + "  ")
    assert cache_key(SRC).startswith("psdescpt_")
    assert cache_key(SRC) != cache_key(SRC + "x")


def test_translate_falls_back_across_models():
    calls = []

    async def fake_post(url, headers, body):
        calls.append(body["model"])
        assert body["temperature"] == 0
        if len(calls) == 1:
            return {"choices": [{"message": {"content": "resumo curto"}}]}
        return {"choices": [{"message": {"content": PT}}]}

    out = asyncio.run(
        translate_description(SRC, api_key="test", models=["m1", "m2"], post=fake_post)
    )
    assert out == PT
    assert calls == ["m1", "m2"]


def test_translate_without_key_returns_none():
    assert asyncio.run(translate_description(SRC, api_key="")) is None


def _load_sitecustomize_funcs():
    src = Path("sitecustomize.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    keep = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            getattr(t, "id", "") in ("_TR_PAIRS",) for t in node.targets
        ):
            keep.append(node)
        elif (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and getattr(node.value.func, "attr", "") in ("extend", "update")
            and getattr(node.value.func.value, "id", "") in ("_TR_PAIRS",)
        ):
            keep.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name in ("_tr_pt", "_bk_exact_desc"):
            keep.append(node)
    ns = {"_EXACT_59": {}, "_EXACT_59_PT": {}}
    exec(compile(ast.Module(body=keep, type_ignores=[]), "sitecustomize.py", "exec"), ns)
    return ns


def test_exact_pt_has_priority_over_en():
    ns = _load_sitecustomize_funcs()
    ns["_EXACT_59_PT"] = {"capcut": "Descricao curada em portugues"}
    ns["_EXACT_59"] = {"capcut": "Curated English description"}
    assert ns["_bk_exact_desc"]("CapCut", True) == "Descricao curada em portugues"
    ns["_EXACT_59_PT"] = {}
    out = ns["_bk_exact_desc"]("CapCut", True)
    assert out != "Curated English description"


def test_tr_pt_no_e_e_mail():
    ns = _load_sitecustomize_funcs()
    out = ns["_tr_pt"]("Email and E-mail delivery by mail")
    assert "E-E-mail" not in out
    assert "E-mail" in out


def test_models_are_the_proven_marketing_list():
    from bot.misc.services.ai_marketing_agent import EDENAI_MODELS as marketing_models
    from bot.misc.services.description_translation import EDENAI_MODELS, _models

    assert EDENAI_MODELS == list(marketing_models)
    assert _models() == list(marketing_models)
    assert EDENAI_MODELS[0] == "ovhcloud/Olala-v1.0-mini-7A1B"


def test_failure_reasons():
    from bot.misc.services.description_translation import translate_description_detailed

    async def http_post(url, headers, body):
        return 500, {}

    out, reason, model = asyncio.run(
        translate_description_detailed(SRC, api_key="test", models=["m1"], post=http_post)
    )
    assert (out, reason, model) == (None, "http_500", "m1")

    async def bad_post(url, headers, body):
        return {"choices": [{"message": {"content": "resumo"}}]}

    out, reason, _ = asyncio.run(
        translate_description_detailed(SRC, api_key="test", models=["m1"], post=bad_post)
    )
    assert out is None and reason.startswith("validacao:")

    async def timeout_post(url, headers, body):
        raise asyncio.TimeoutError()

    out, reason, _ = asyncio.run(
        translate_description_detailed(SRC, api_key="test", models=["m1"], post=timeout_post)
    )
    assert (out, reason) == (None, "timeout")

    out, reason, _ = asyncio.run(translate_description_detailed(SRC, api_key=""))
    assert (out, reason) == (None, "sem_chave")


def test_retry_cooldown():
    from bot.misc.services.description_translation import should_retry

    assert should_retry(None, 1000.0)
    assert not should_retry(1000.0, 1000.0 + 599)
    assert should_retry(1000.0, 1000.0 + 600)


def test_desc_nao_rebaixa_sem_force():
    from bot.misc.services.description_translation import should_replace_description
    assert not should_replace_description("Traducao boa PT", "Fallback dicionario")
    assert should_replace_description("Traducao boa PT", "Nova traducao Eden", force=True)
    assert should_replace_description("", "Fallback item novo")
    assert should_replace_description(None, "Fallback item novo")
    assert not should_replace_description("Traducao boa PT", "")


def test_runtime_cfg_db_path_env():
    from bot.misc.services.description_translation import runtime_cfg_db_path
    assert runtime_cfg_db_path({"RUNTIME_CFG_DB": "/app/data/runtime_cfg.db"}) == "/app/data/runtime_cfg.db"
    assert runtime_cfg_db_path({}) == "runtime_cfg.db"
    assert "RUNTIME_CFG_DB" in Path("fly.toml").read_text()
    assert "/app/data/runtime_cfg.db" in Path("fly.toml").read_text()


def test_validador_numeros_normalizados():
    from bot.misc.services.description_translation import validate_translation, validate_translation_detailed
    assert validate_translation("1,000 credits, 300K tokens, 50M limit, 50% off, 2day access", "1000 creditos, 300000 tokens, 50000000 limite, 50 por cento, 2 dias")
    assert validate_translation("1.000 credits and 1,5 hours", "1,000 creditos e 1.5 horas")
    assert not validate_translation("300K tokens https://example.com/setup", "300000 tokens")
    assert validate_translation_detailed("300K tokens", "sem numero") == (False, "numero")
    assert validate_translation_detailed("see https://example.com/setup", "veja") == (False, "url")


def test_prompt_reforcado_lista_tokens():
    from bot.misc.services.description_translation import build_messages, required_tokens
    src = "API CODEX-50M setup https://example.com/setup 300K @suporte"
    assert "CODEX-50M" in required_tokens(src)
    normal = build_messages(src)[1]["content"]
    reforcado = build_messages(src, reinforced=True)[1]["content"]
    assert "Tokens que devem aparecer literalmente" not in normal
    assert "CODEX-50M" in reforcado and "https://example.com/setup" in reforcado and "300K" in reforcado


def test_curadas_api_exatas_sem_en():
    import ast
    tree = ast.parse(Path("sitecustomize.py").read_text(encoding="utf-8"))
    ns = {"_EXACT_59_PT": {}}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "_bk_curada_api":
            exec(compile(ast.Module([node], []), "sitecustomize.py", "exec"), ns)
        elif isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in ("_MODELOS_CODEX", "_DOC_CODEX", "_DOC_CLAUDE"):
            exec(compile(ast.Module([node], []), "sitecustomize.py", "exec"), ns)
        elif isinstance(node, ast.Expr) and "api codex-50m" in ast.dump(node):
            exec(compile(ast.Module([node], []), "sitecustomize.py", "exec"), ns)
    nomes = ["API CODEX-50M Token-2Day", "API CODEX - 100M Token - 3day", "API CLAUDE -10M Token- 1Day", "API CLAUDE - 500M Token - 6day"]
    for nome in nomes:
        desc = ns["_EXACT_59_PT"][nome.lower()]
        for frase_en in ("Genuine", "Validity", "Quick Setup", "Step 1"):
            assert frase_en not in desc
        assert "https://miraiapi.com/usage/#redeem" in desc
    assert "Validade: 2 dias" in ns["_EXACT_59_PT"]["api codex - 100m token - 3day"]
