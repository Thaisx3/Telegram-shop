import logging
import os
import sqlite3

from sqlalchemy import text

from bot.database.main import Database

logger = logging.getLogger(__name__)

# Chaves estritamente operacionais (nunca enviar credenciais/tokens de API para tabela KV)
_SECRET_KEYS = {
    "oap", "oas", "pp", "pp_custom", "ps", "tok", "sup_tok",
    "bnp_k", "bnp_s", "adm_locked", "fadm", "wk",
}


def _is_safe_kv_key(k: str) -> bool:
    kl = str(k or "").strip().lower()
    if not kl or kl in _SECRET_KEYS:
        return False
    return not kl.startswith(("bnpw_", "bnp_txw_"))


async def ensure_supabase_runtime_schema() -> bool:
    """Garante que as tabelas operacionais e web_orders existam no banco com RLS ativo no PostgreSQL."""
    db = Database()
    try:
        async with db.session() as s:
            dialect = s.bind.dialect.name if s.bind else "postgresql"
            if dialect == "postgresql":
                await s.execute(text("""
                    CREATE TABLE IF NOT EXISTS public.bot_runtime_kv (
                        k TEXT PRIMARY KEY,
                        v TEXT NOT NULL DEFAULT '',
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                """))
                await s.execute(text("""
                    CREATE TABLE IF NOT EXISTS public.ai_catalog_rotator (
                        product_name TEXT PRIMARY KEY,
                        times_announced INTEGER NOT NULL DEFAULT 0,
                        last_announced_at DOUBLE PRECISION NOT NULL DEFAULT 0
                    )
                """))
                await s.execute(text("""
                    CREATE TABLE IF NOT EXISTS public.web_orders (
                        id SERIAL PRIMARY KEY,
                        transaction_id TEXT UNIQUE NOT NULL,
                        redeem_token TEXT NOT NULL,
                        item_id INTEGER NOT NULL,
                        item_name TEXT NOT NULL,
                        amount NUMERIC(12, 2) NOT NULL,
                        customer_contact TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'pending',
                        delivered_key TEXT NOT NULL DEFAULT '',
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        delivered_at TIMESTAMPTZ NULL
                    )
                """))
                await s.execute(text("ALTER TABLE public.bot_runtime_kv ENABLE ROW LEVEL SECURITY"))
                await s.execute(text("ALTER TABLE public.ai_catalog_rotator ENABLE ROW LEVEL SECURITY"))
                await s.execute(text("ALTER TABLE public.web_orders ENABLE ROW LEVEL SECURITY"))
            else:
                await s.execute(text("""
                    CREATE TABLE IF NOT EXISTS web_orders (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        transaction_id TEXT UNIQUE NOT NULL,
                        redeem_token TEXT NOT NULL,
                        item_id INTEGER NOT NULL,
                        item_name TEXT NOT NULL,
                        amount NUMERIC(12, 2) NOT NULL,
                        customer_contact TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'pending',
                        delivered_key TEXT NOT NULL DEFAULT '',
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        delivered_at TIMESTAMP NULL
                    )
                """))
            await s.commit()
            return dialect == "postgresql"
    except Exception as e:
        logger.warning("[SUPABASE-SCHEMA-WARN] %s", e)
        return False


async def sync_sqlite_runtime_to_supabase(runtime_db_path: str | None = None) -> dict:
    """Sincroniza dados operacionais e fila de rotação em lote (batch) para o Supabase PostgreSQL."""
    cfg_path = runtime_db_path or os.getenv("RUNTIME_CFG_DB", "runtime_cfg.db")
    ok_schema = await ensure_supabase_runtime_schema()
    if not ok_schema:
        return {"ok": False, "kv_synced": 0, "rotator_synced": 0}

    kv_params = []
    rot_params = []
    if os.path.exists(cfg_path):
        try:
            con = sqlite3.connect(cfg_path, timeout=10.0)
            kv_params = [
                {"k": str(k), "v": str(v or "")}
                for k, v in con.execute("SELECT k, v FROM kv").fetchall()
                if _is_safe_kv_key(k)
            ]
            has_rot = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_catalog_rotator'"
            ).fetchone()
            if has_rot:
                rot_params = [
                    {"p": str(p).strip(), "t": int(t or 0), "l_ts": float(last_ts or 0.0)}
                    for p, t, last_ts in con.execute(
                        "SELECT product_name, times_announced, last_announced_at FROM ai_catalog_rotator"
                    ).fetchall()
                    if str(p or "").strip()
                ]
            con.close()
        except OSError as e:
            logger.warning("[SUPABASE-READ-LOCAL-WARN] %s", e)
        except sqlite3.Error as e:
            logger.warning("[SUPABASE-READ-LOCAL-SQLITE] %s", e)

    db = Database()
    try:
        async with db.session() as s:
            if kv_params:
                await s.execute(
                    text("""
                        INSERT INTO public.bot_runtime_kv (k, v, updated_at)
                        VALUES (:k, :v, NOW())
                        ON CONFLICT (k) DO UPDATE
                        SET v = EXCLUDED.v, updated_at = NOW()
                    """),
                    kv_params,
                )

            if rot_params:
                await s.execute(
                    text("""
                        INSERT INTO public.ai_catalog_rotator (product_name, times_announced, last_announced_at)
                        VALUES (:p, :t, :l_ts)
                        ON CONFLICT (product_name) DO UPDATE
                        SET times_announced = GREATEST(public.ai_catalog_rotator.times_announced, EXCLUDED.times_announced),
                            last_announced_at = GREATEST(public.ai_catalog_rotator.last_announced_at, EXCLUDED.last_announced_at)
                    """),
                    rot_params,
                )

            await s.commit()
        return {"ok": True, "kv_synced": len(kv_params), "rotator_synced": len(rot_params)}
    except Exception as e:
        logger.warning("[SUPABASE-SYNC-ERR] %s", e)
        return {"ok": False, "kv_synced": 0, "rotator_synced": 0, "error": str(e)}


async def upsert_kv_supabase(k: str, v: str) -> None:
    """Atualiza uma chave operacional no Supabase de forma assíncrona."""
    if not _is_safe_kv_key(k):
        return
    try:
        db = Database()
        async with db.session() as s:
            dialect = s.bind.dialect.name if s.bind else "postgresql"
            if dialect != "postgresql":
                return
            await s.execute(
                text("""
                    INSERT INTO public.bot_runtime_kv (k, v, updated_at)
                    VALUES (:k, :v, NOW())
                    ON CONFLICT (k) DO UPDATE
                    SET v = EXCLUDED.v, updated_at = NOW()
                """),
                {"k": str(k), "v": str(v or "")},
            )
            await s.commit()
    except Exception as e:
        logger.debug("[SUPABASE-UPSERT-WARN] %s: %s", k, e)
