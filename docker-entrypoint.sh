#!/bin/sh
set -e

# Instala o sitecustomize.py atualizado do repositório no site-packages do Python
SITE_PACKAGES=$(python3 -c "import site; print(site.getsitepackages()[0])" 2>/dev/null || python3 -c "import sys; print([p for p in sys.path if 'site-packages' in p][0])")
if [ -n "$SITE_PACKAGES" ] && [ -f "/app/sitecustomize.py" ]; then
    cp /app/sitecustomize.py "$SITE_PACKAGES/sitecustomize.py"
    echo "[DOCKER-ENTRYPOINT] sitecustomize.py instalado em $SITE_PACKAGES/sitecustomize.py"
fi

# Inicia aplicação principal
exec "$@"
