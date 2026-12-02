#!/bin/sh
set -eu

python - <<'PY'
import os
import time

import pymysql

host = os.environ.get("MYSQL_HOST", "mysql")
port = int(os.environ.get("MYSQL_PORT", "3306"))
user = os.environ.get("MYSQL_USER", "app")
password = os.environ.get("MYSQL_PASSWORD", "")
database = os.environ.get("MYSQL_DATABASE", "ai_batch_image")
last_error = None
for _ in range(60):
    try:
        connection = pymysql.connect(
            host=host,
            port=port,
            user=user,
            password=password,
            database=database,
            connect_timeout=3,
        )
        connection.close()
        break
    except Exception as exc:
        last_error = exc
        time.sleep(2)
else:
    raise SystemExit(f"数据库还没准备好: {last_error}")
PY

role="${1:-web}"

if [ "$role" = "web" ]; then
    python manage.py migrate --noinput
    exec gunicorn ai_batch_image.wsgi:application \
        --bind 0.0.0.0:8000 \
        --workers "${WEB_WORKERS:-2}" \
        --threads "${WEB_THREADS:-4}" \
        --timeout "${WEB_TIMEOUT:-300}" \
        --access-logfile - \
        --error-logfile -
fi

if [ "$role" = "worker" ]; then
    until python manage.py migrate --check >/dev/null 2>&1; do
        sleep 2
    done
    exec python manage.py run_worker
fi

echo "未知启动命令: $role" >&2
exit 1
