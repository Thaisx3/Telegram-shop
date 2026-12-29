import ast
from datetime import datetime
from zoneinfo import ZoneInfo
import importlib.util as _ilu
_spec=_ilu.spec_from_file_location("pt_announcements","bot/misc/services/pt_announcements.py")
_m=_ilu.module_from_spec(_spec); _spec.loader.exec_module(_m)
build_announcement, format_brl, stock_phrase, validate_ai_text = _m.build_announcement, _m.format_brl, _m.stock_phrase, _m.validate_ai_text
marketing_interval_seconds, seconds_until_window = _m.marketing_interval_seconds, _m.seconds_until_window
P={"name":"NordVPN 10 Devices","price":59.99,"stock":1}
def test_format_brl_comma():
    assert format_brl(59.99)=="R$ 59,99" and format_brl(1234.5)=="R$ 1.234,50"
def test_stock_singular_plural():
    assert stock_phrase(1)=="1 unidade disponível"
    assert stock_phrase(3)=="3 unidades disponíveis" and stock_phrase(0)==""
def test_announcement_pt_no_labels_claims():
    t=build_announcement(P)
    assert "R$ 59,99" in t and "1 unidade disponível" in t and "@BrazilKeyStoreBot" in t
    for bad in ["Headline","Stock:","Prova Social","garantia total","clientes satisfeitos","500+"]:
        assert bad not in t
def test_no_stock_no_post():
    assert build_announcement({**P,"stock":0}) is None
    assert build_announcement({**P,"price":0}) is None
    assert build_announcement(None) is None
def test_validator_rejects_bad_ai():
    assert not validate_ai_text("Headline: o melhor produto com garantia total para você",P)
    assert not validate_ai_text("Buy now and get full access with your account today",P)
    assert not validate_ai_text("Apenas 999 reais para você aproveitar esta oferta especial",P)
    assert not validate_ai_text("Mais procuradas, clientes satisfeitos, suporte 24/7 sempre",P)
def test_validator_accepts_pt_intro():
    assert validate_ai_text("Confira este item no catálogo e leia a descrição completa.",P)
def test_interval_and_window():
    assert marketing_interval_seconds({})==4*3600
    assert marketing_interval_seconds({"AI_MARKETING_INTERVAL_HOURS":"2"})==2*3600
    tz=ZoneInfo("America/Sao_Paulo")
    assert seconds_until_window(datetime(2026,12,28,10,tzinfo=tz))==0
    assert seconds_until_window(datetime(2026,12,28,23,tzinfo=tz))>0
    assert seconds_until_window(datetime(2026,12,28,6,tzinfo=tz))==2*3600
def _load_tr_pt():
    src=open("sitecustomize.py",encoding="utf-8").read(); tree=ast.parse(src); keep=[]
    for n in tree.body:
        if isinstance(n,ast.Assign) and any(getattr(t,"id","")=="_TR_PAIRS" for t in n.targets): keep.append(n)
        if isinstance(n,ast.Expr) and isinstance(n.value,ast.Call) and getattr(n.value.func,"attr","")in ("extend","update") and getattr(n.value.func.value,"id","") in ("_TR_PAIRS","_PS_META"): keep.append(n)
        if isinstance(n,ast.FunctionDef) and n.name=="_tr_pt": keep.append(n)
    ns={"json":__import__("json"),"zlib":__import__("zlib"),"base64":__import__("base64"),"_PS_META":{},"_EXACT_59_PT":{}}; exec(compile(ast.Module(body=keep,type_ignores=[]),"sitecustomize.py","exec"),ns); return ns["_tr_pt"]
def test_translation_preserves_numbers_urls():
    tr=_load_tr_pt()
    out=tr("Description: Private Account, Full Access, 10 Devices, 100K Credits. Password: abc123. How to use: https://example.com/login?x=1")
    assert "Descrição" in out and "Conta Privada" in out and "Acesso total" in out
    assert "10" in out and "100K" in out and "https://example.com/login?x=1" in out
    assert "senhaword" not in out.lower()
def test_translation_terms():
    tr=_load_tr_pt()
    out=tr("Product Features: Subscription, Lifetime License, Warranty, Replacement, Refund, Format, Duration")
    for pt in ["Características do produto","Assinatura","Licença vitalícia","Garantia","Substituição","Reembolso","Formato","Duração"]:
        assert pt in out, out

def _load_desc_funcs():
    src=open("sitecustomize.py",encoding="utf-8").read(); tree=ast.parse(src); keep=[]
    for n in tree.body:
        if isinstance(n,ast.Assign) and any(getattr(t,"id","") in ("_TR_PAIRS","_EXACT_59_B64","_EXACT_59","_PS_META_B64","_PS_META","_PS_DESC_SIG") for t in n.targets): keep.append(n)
        if isinstance(n,ast.Expr) and isinstance(n.value,ast.Call) and getattr(n.value.func,"attr","")in ("extend","update") and getattr(n.value.func.value,"id","") in ("_TR_PAIRS","_PS_META"): keep.append(n)
        if isinstance(n,ast.FunctionDef) and n.name in ("_tr_pt","_bk_exact_desc","_bk_mk_desc","_ps_rich_desc"): keep.append(n)
    ns={"json":__import__("json"),"zlib":__import__("zlib"),"base64":__import__("base64"),"_PS_META":{},"_EXACT_59_PT":{}}; exec(compile(ast.Module(body=keep,type_ignores=[]),"sitecustomize.py","exec"),ns); return ns

def test_desc_signatures_accept_two_args():
    # Regressao pos-deploy PR #9: chamadas reais com 2 args nao podem dar TypeError
    ns=_load_desc_funcs()
    assert ns["_ps_rich_desc"]("Produto X", True)
    assert ns["_ps_rich_desc"]("Produto X", True, 5)
    assert ns["_ps_rich_desc"]("Produto X")
    assert isinstance(ns["_bk_exact_desc"]("Produto X", True), str)
    assert isinstance(ns["_bk_exact_desc"]("Produto X"), str)
    assert ns["_bk_mk_desc"]("Produto X")
    assert "Descrição" in ns["_tr_pt"]("Description: Private Account")
    assert "v67-desc-pt" in open("sitecustomize.py",encoding="utf-8").read()


def test_restock_price_and_stock_format():
    assert format_brl(0.35) == "R$ 0,35"
    assert _m.restock_stock_phrase(1) == "1 un."
    assert _m.restock_stock_phrase(50) == "50 un."
    assert _m.restock_stock_phrase(6352) == "mais de 50 un."
    assert _m.restock_stock_phrase(0) == ""


def test_restock_only_from_zero():
    assert _m.is_restock(0, 10)
    assert not _m.is_restock(5, 6352)
    assert not _m.is_restock(None, 10)
    assert not _m.is_restock(0, 0)


def test_restock_decision_cooldown_and_cap():
    now = 1_000_000.0
    assert _m.restock_decision(0, 10, None, now, 0) == (True, "ok")
    assert _m.restock_decision(5, 10, None, now, 0) == (False, "nao_reposicao")
    assert _m.restock_decision(0, 10, now - 3600, now, 0) == (False, "cooldown_item")
    assert _m.restock_decision(0, 10, now - 6 * 3600, now, 0) == (True, "ok")
    assert _m.restock_decision(0, 10, None, now, 3) == (False, "teto_global")
    assert _m.restock_decision(0, 10, None, now, 2) == (True, "ok")
