import os
import sys
import re
import time
import sqlite3
import threading
import subprocess
import logging
from logging.handlers import RotatingFileHandler

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LOGS_DIR = os.path.join(SCRIPT_DIR, "logs")
os.makedirs(LOGS_DIR, exist_ok=True)

LOG_FILE = os.path.join(LOGS_DIR, "guardian.log")
PID_FILE = os.path.join(SCRIPT_DIR, "guardian.pid")
CLOUDFLARED_EXE = r"C:\Users\Leo Souza\.gemini\antigravity\bin\cloudflared.exe"
RUNTIME_DB = os.path.join(SCRIPT_DIR, "runtime_cfg.db")

logger = logging.getLogger("guardian")
logger.setLevel(logging.INFO)
_fmt = logging.Formatter("%(asctime)s [%(levelname)s] [GUARDIAN] %(message)s")

_fh = RotatingFileHandler(LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
_fh.setFormatter(_fmt)
_sh = logging.StreamHandler(sys.stdout)
_sh.setFormatter(_fmt)
logger.addHandler(_fh)
logger.addHandler(_sh)


def enable_windows_anti_sleep():
    """Impede que o Windows suspenda o processador e desconecte a rede."""
    if sys.platform == "win32":
        try:
            import ctypes
            ES_CONTINUOUS = 0x80000000
            ES_SYSTEM_REQUIRED = 0x00000001
            ES_AWAYMODE_REQUIRED = 0x00000040
            ctypes.windll.kernel32.SetThreadExecutionState(
                ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED
            )
        except Exception as e:
            logger.warning(f"Falha ao chamar SetThreadExecutionState: {e}")


def update_site_url(url: str):
    """Atualiza site_url no runtime_cfg.db sempre que o túnel Cloudflare iniciar."""
    try:
        con = sqlite3.connect(RUNTIME_DB, timeout=15.0)
        con.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
        con.execute("INSERT OR REPLACE INTO kv (k, v) VALUES ('site_url', ?)", (url,))
        con.commit()
        con.close()
        os.environ["SITE_URL"] = url
        logger.info(f"URL pública da Loja Web atualizada automaticamente: {url}")
    except Exception as e:
        logger.error(f"Erro ao atualizar site_url no runtime_cfg.db: {e}")


def tunnel_supervisor(stop_event: threading.Event):
    """Supervisiona o túnel Cloudflare 24/7 com auto-restart e atualização automática da URL."""
    if not os.path.exists(CLOUDFLARED_EXE):
        logger.warning(f"cloudflared não encontrado em {CLOUDFLARED_EXE}. Túnel desabilitado.")
        return

    backoff = 10
    while not stop_event.is_set():
        logger.info("Iniciando túnel Cloudflare (http://127.0.0.1:10000)...")
        try:
            proc = subprocess.Popen(
                [CLOUDFLARED_EXE, "tunnel", "--url", "http://127.0.0.1:10000"],
                cwd=SCRIPT_DIR,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace"
            )
            url_found = False
            start_ts = time.time()
            while not stop_event.is_set():
                line = proc.stdout.readline() if proc.stdout else ""
                if not line:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.2)
                    continue
                m = re.search(r"(https://[a-zA-Z0-9-]+\.trycloudflare\.com)", line)
                if m and not url_found:
                    url_found = True
                    backoff = 10
                    update_site_url(m.group(1))
                if "429" in line and "Tunnelstore" in line:
                    backoff = min(90, backoff + 20)
                    logger.warning(f"Cloudflare rate limit (429). Tentando novamente em {backoff}s...")

            if stop_event.is_set():
                if proc.poll() is None:
                    proc.terminate()
                break

            code = proc.poll()
            uptime = int(time.time() - start_ts)
            logger.warning(f"Túnel Cloudflare encerrou (código {code}, uptime {uptime}s). Reiniciando em {backoff}s...")
        except Exception as e:
            logger.error(f"Erro no supervisor do túnel: {e}")

        for _ in range(backoff):
            if stop_event.is_set():
                break
            time.sleep(1)


def is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return bool(ok and code.value == 259)  # STILL_ACTIVE = 259
        else:
            os.kill(pid, 0)
            return True
    except Exception:
        return False


def main():
    if os.path.exists(PID_FILE):
        try:
            old_pid = int(open(PID_FILE, "r").read().strip())
            if old_pid != os.getpid() and is_pid_running(old_pid):
                logger.warning(f"Já existe outro Guardião ativo (PID {old_pid}). Encerrando duplicata.")
                return
        except Exception:
            pass

    with open(PID_FILE, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))

    logger.info("=== GUARDIÃO DE ALTA DISPONIBILIDADE 24/7 INICIADO ===")
    enable_windows_anti_sleep()
    logger.info("Windows Anti-Sleep ativado: CPU e Rede mantidos ativos 24/7.")

    stop_event = threading.Event()
    tun_thread = threading.Thread(target=tunnel_supervisor, args=(stop_event,), daemon=True)
    tun_thread.start()

    run_py = os.path.join(SCRIPT_DIR, "run.py")
    restart_count = 0

    try:
        while True:
            enable_windows_anti_sleep()
            start_time = time.time()
            logger.info(f"Iniciando processo do bot (Instância #{restart_count + 1})...")

            bot_stdout_path = os.path.join(LOGS_DIR, "bot_stdout.log")
            bot_out = open(bot_stdout_path, "a", encoding="utf-8", errors="replace")

            proc = subprocess.Popen(
                [sys.executable, run_py],
                cwd=SCRIPT_DIR,
                stdout=bot_out,
                stderr=subprocess.STDOUT
            )

            while proc.poll() is None:
                enable_windows_anti_sleep()
                time.sleep(15)

            exit_code = proc.returncode
            bot_out.close()
            elapsed = time.time() - start_time
            logger.warning(
                f"Processo do bot terminou com código {exit_code} após {int(elapsed)}s de execução."
            )

            restart_count += 1
            logger.info("Auto-recuperação: Reiniciando bot em 2 segundos...")
            time.sleep(2)
    except KeyboardInterrupt:
        logger.info("Encerramento solicitado pelo operador. Finalizando guardião...")
        stop_event.set()
        if "proc" in locals() and proc.poll() is None:
            proc.terminate()
    finally:
        stop_event.set()
        try:
            if os.path.exists(PID_FILE) and open(PID_FILE).read().strip() == str(os.getpid()):
                os.remove(PID_FILE)
        except Exception:
            pass


if __name__ == "__main__":
    main()
