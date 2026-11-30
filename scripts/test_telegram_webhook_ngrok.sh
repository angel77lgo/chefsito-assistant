#!/usr/bin/env bash
set -euo pipefail

PORT="8000"
KEEP_WEBHOOK="false"

for arg in "$@"; do
  case "$arg" in
    --keep-webhook)
      KEEP_WEBHOOK="true"
      ;;
    -h|--help)
      cat <<'EOF'
Uso: ./scripts/test_telegram_webhook_ngrok.sh [PUERTO] [--keep-webhook]

Levanta un túnel ngrok hacia el puerto local (por defecto 8000),
registra el webhook de Telegram apuntando a /api/v1/telegram/webhook/
con TELEGRAM_WEBHOOK_SECRET y lo limpia al salir (Ctrl+C), salvo que
se pase --keep-webhook.
EOF
      exit 0
      ;;
    *)
      if [[ "$arg" =~ ^[0-9]+$ ]]; then
        PORT="$arg"
      else
        echo "Argumento no reconocido: $arg" >&2
        exit 1
      fi
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
ENV_FILE="${PROJECT_DIR}/.env"

for cmd in ngrok curl python3; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Error: '$cmd' no está instalado o no está en PATH." >&2
    exit 1
  fi
done

if [[ -f "$ENV_FILE" ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
    key="${line%%=*}"
    val="${line#*=}"
    key="${key%"${key##*[![:space:]]}"}"
    val="${val#"${val%%[![:space:]]*}"}"
    if [[ "$key" == "TELEGRAM_BOT_TOKEN" && -z "${TELEGRAM_BOT_TOKEN:-}" ]]; then
      export TELEGRAM_BOT_TOKEN="$val"
    elif [[ "$key" == "TELEGRAM_WEBHOOK_SECRET" && -z "${TELEGRAM_WEBHOOK_SECRET:-}" ]]; then
      export TELEGRAM_WEBHOOK_SECRET="$val"
    fi
  done < "$ENV_FILE"
fi

if [[ -z "${TELEGRAM_BOT_TOKEN:-}" ]]; then
  echo "Error: TELEGRAM_BOT_TOKEN no está definido en .env ni en el entorno." >&2
  exit 1
fi

NGROK_PID=""
cleanup() {
  local exit_code=$?
  if [[ "$KEEP_WEBHOOK" == "false" && -n "${TELEGRAM_BOT_TOKEN:-}" ]]; then
    echo ""
    echo "Eliminando webhook de Telegram (deleteWebhook)..."
    curl -fsS -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/deleteWebhook" >/dev/null 2>&1 || true
  fi
  if [[ -n "$NGROK_PID" ]] && kill -0 "$NGROK_PID" >/dev/null 2>&1; then
    echo "Deteniendo ngrok (PID ${NGROK_PID})..."
    kill "$NGROK_PID" >/dev/null 2>&1 || true
    wait "$NGROK_PID" 2>/dev/null || true
  fi
  exit "$exit_code"
}
trap cleanup INT TERM EXIT

LOCAL_SERVER_UP="false"
if curl -fsS -o /dev/null --max-time 2 "http://127.0.0.1:${PORT}/api/v1/docs" 2>/dev/null || \
   curl -sS -o /dev/null --max-time 2 "http://127.0.0.1:${PORT}/" 2>/dev/null; then
  LOCAL_SERVER_UP="true"
else
  echo "Aviso: no se detectó servidor escuchando en http://127.0.0.1:${PORT}."
  echo "En otra terminal ejecuta:"
  echo "  cd \"${PROJECT_DIR}\" && TELEGRAM_USE_WEBHOOK=true ./venv/bin/python manage.py runserver 0.0.0.0:${PORT}"
  echo ""
fi

echo "Iniciando ngrok http ${PORT}..."
ngrok http "$PORT" --log=stdout >/tmp/chefsito-ngrok.log 2>&1 &
NGROK_PID=$!

PUBLIC_URL=""
for _ in $(seq 1 30); do
  if ! kill -0 "$NGROK_PID" >/dev/null 2>&1; then
    echo "Error: ngrok terminó inesperadamente. Revisa /tmp/chefsito-ngrok.log" >&2
    exit 1
  fi
  PUBLIC_URL="$(curl -fsS http://127.0.0.1:4040/api/tunnels 2>/dev/null | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
    for t in data.get("tunnels", []):
        u = t.get("public_url", "")
        if u.startswith("https://"):
            print(u)
            break
except Exception:
    pass
' || true)"
  if [[ -n "$PUBLIC_URL" ]]; then
    break
  fi
  sleep 0.5
done

if [[ -z "$PUBLIC_URL" ]]; then
  echo "Error: no se pudo obtener la URL HTTPS de ngrok en 15s. Revisa /tmp/chefsito-ngrok.log" >&2
  exit 1
fi

WEBHOOK_URL="${PUBLIC_URL}/api/v1/telegram/webhook/"
echo "URL pública ngrok: ${PUBLIC_URL}"
echo "Registrando webhook en Telegram: ${WEBHOOK_URL}"

SET_PAYLOAD="$(python3 -c '
import json, os, sys
payload = {"url": sys.argv[1]}
secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip()
if secret:
    payload["secret_token"] = secret
print(json.dumps(payload))
' "$WEBHOOK_URL")"

SET_RESP="$(curl -fsS -X POST \
  -H "Content-Type: application/json" \
  -d "$SET_PAYLOAD" \
  "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/setWebhook")"

echo "Respuesta setWebhook: ${SET_RESP}"

echo "Consultando getWebhookInfo..."
curl -fsS "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/getWebhookInfo" | python3 -c '
import json, sys
info = json.load(sys.stdin).get("result", {})
print("  url:", info.get("url"))
print("  pending_update_count:", info.get("pending_update_count"))
print("  last_error_message:", info.get("last_error_message") or "ninguno")
'

if [[ "$LOCAL_SERVER_UP" == "true" && -n "${TELEGRAM_WEBHOOK_SECRET:-}" ]]; then
  HTTP_CODE="$(curl -sS -o /dev/null -w "%{http_code}" -X POST \
    -H "Content-Type: application/json" \
    -H "X-Telegram-Bot-Api-Secret-Token: invalid-secret" \
    -d '{"update_id":1}' \
    "$WEBHOOK_URL" || true)"
  echo "Prueba de seguridad (secret inválido): HTTP ${HTTP_CODE} (esperado: 403)"
fi

echo ""
echo "Webhook activo. Envía un mensaje a tu bot en Telegram para probar."
echo "Presiona Ctrl+C para detener ngrok y limpiar el webhook."

while kill -0 "$NGROK_PID" >/dev/null 2>&1; do
  sleep 2
done
