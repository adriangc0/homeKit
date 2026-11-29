#!/usr/bin/env bash
# Configuración inicial: secretos, usuarios MQTT, config de Zigbee2MQTT y usuario admin.
set -euo pipefail
cd "$(dirname "$0")/.."

gen() { openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | cut -c1-32; }

if [ ! -f .env ]; then
  read -rp "IP o nombre con el que accederás al panel (ej. 192.168.1.50) [localhost]: " HOST
  cat > .env <<EOF
HOMEKIT_HOST=${HOST:-localhost}
TZ=Europe/Madrid
ZIGBEE_ADAPTER=/dev/ttyUSB0
LATITUDE=40.4168
LONGITUDE=-3.7038
ENERGY_PRICE=0.15
HOMEKIT_MQTT_PASSWORD=$(gen)
Z2M_MQTT_PASSWORD=$(gen)
EOF
  chmod 600 .env
  echo "✔ .env creado (edita ZIGBEE_ADAPTER cuando tengas la antena: ls /dev/serial/by-id/)"
fi
set -a; . ./.env; set +a

echo "→ Generando usuarios de Mosquitto…"
docker run --rm -v "$PWD/mosquitto/config:/mosquitto/config" eclipse-mosquitto:2 sh -c "
  rm -f /mosquitto/config/passwd && touch /mosquitto/config/passwd &&
  mosquitto_passwd -b /mosquitto/config/passwd homekit '$HOMEKIT_MQTT_PASSWORD' &&
  mosquitto_passwd -b /mosquitto/config/passwd zigbee2mqtt '$Z2M_MQTT_PASSWORD' &&
  chown mosquitto:mosquitto /mosquitto/config/passwd /mosquitto/config/acl &&
  chmod 0700 /mosquitto/config/passwd /mosquitto/config/acl"

mkdir -p zigbee2mqtt/data
# El backend corre como uid 1000 sin privilegios y necesita escribir config/ (editor de automatizaciones)
if [ "$(id -u)" != "1000" ]; then sudo chown -R 1000:1000 config; fi
[ -f zigbee2mqtt/data/configuration.yaml ] || cp zigbee2mqtt/configuration.example.yaml zigbee2mqtt/data/configuration.yaml

echo "→ Construyendo backend…"
docker compose build backend

read -rp "Nombre del usuario administrador [admin]: " ADMIN
docker compose run --rm --no-deps backend python -m app.cli create-user "${ADMIN:-admin}" --admin

echo
echo "✔ Listo. Arranca con:"
echo "   docker compose --profile sim up -d      # con dispositivos simulados"
echo "   docker compose --profile zigbee up -d   # con antena Zigbee real"
echo "   Panel: https://${HOMEKIT_HOST}"
