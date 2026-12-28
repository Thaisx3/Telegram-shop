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
