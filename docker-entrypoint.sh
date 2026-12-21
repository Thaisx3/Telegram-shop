#!/bin/sh
set -e

# Instala o sitecustomize.py atualizado sem importar /app/sitecustomize.py durante a detecção (-I)
SITE_PACKAGES=$(python3 -I -c "import site; print(site.getsitepackages()[0])" 2>/dev/null | tail -n 1 || true)
if [ -n "$SITE_PACKAGES" ] && [ -d "$SITE_PACKAGES" ] && [ -f "/app/sitecustomize.py" ]; then
    cp -f /app/sitecustomize.py "$SITE_PACKAGES/sitecustomize.py"
    echo "[DOCKER-ENTRYPOINT] sitecustomize.py instalado em $SITE_PACKAGES/sitecustomize.py"
fi

# Garante escrita do usuário app no volume e nos logs (montados como root)
mkdir -p /app/data /app/logs
chown -R app:app /app/data /app/logs

# Inicia aplicação principal como usuário não-root
exec gosu app "$@"
