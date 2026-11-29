# 🏠 HomeKit — domótica local, segura y 100 % tuya

Sistema domótico propio que funciona **sin nube**: tus bombillas, enchufes y sensores se controlan desde tu red local, con un panel web y automatizaciones escritas por ti.

## Funcionalidades

| Área | Qué incluye |
|---|---|
| **Control** | Panel web en tiempo real (WebSocket), controles generados automáticamente para cada dispositivo, **habitaciones** y nombres visibles, aviso cuando un dispositivo se desconecta, emparejar y quitar dispositivos Zigbee |
| **Escenas** | Botones de un toque, por ejemplo "Película" o "Apagar todo" |
| **Automatizaciones** | **Editor visual** en el panel o YAML a mano. Disparadores: hora, **amanecer/atardecer** (calculados en local), cambio de **modo** o de un dispositivo (con *durante X s*). Condiciones: franja horaria, días, modo, día/noche, estado de un dispositivo |
| **Modos de casa** | En casa · Fuera · Noche · Vacaciones. Las automatizaciones pueden reaccionar a ellos |
| **Simulación de presencia** | En modo *Vacaciones* enciende y apaga luces al azar desde el atardecer, para que la casa parezca habitada |
| **Histórico y energía** | Gráficas de cualquier sensor (1 h a 30 días), kWh consumidos por enchufe y coste estimado |
| **Avisos** | Campana en el panel y envío al móvil con **ntfy**. Avisa de **intrusión** (movimiento o apertura en modo Fuera/Vacaciones), fuga de agua o humo, desconexiones, batería baja, **inicio de sesión desde una IP nueva** y mensajes de rutinas |
| **Cuentas** | Usuarios con roles, 2FA (TOTP), cambio de contraseña, **sesiones abiertas** con cierre remoto, registro de actividad |
| **App móvil** | Se puede instalar en el móvil (PWA) y se adapta al modo oscuro |

## Diseño

El panel sigue el concepto **"la casa y la luz"**. En la cabecera hay un cielo con un **arco solar** real: marca dónde está el sol entre el amanecer y el atardecer, y se oscurece de noche. El nombre del modo es a la vez el titular y el selector para cambiarlo. Las luces **encendidas brillan en ámbar**, y el resto de la interfaz es sobria.

Usa fuentes del sistema (redondeadas en los titulares), sin recursos externos. Tiene modo claro y oscuro, y en el móvil las pestañas pasan a una barra inferior. El foco del teclado es visible y se respeta la preferencia de reducir animaciones.

Para revisar el diseño hay capturas automáticas: `HK_PASSWORD=... python scripts/ui_screenshots.py salida/`.

## Arquitectura

```
Dispositivos Zigbee ─radio─► Antena USB ─► Zigbee2MQTT ─┐
                                                        ├─► Mosquitto (MQTT, usuarios + ACL) ◄─► Backend HomeKit (Python/FastAPI)
ESPHome / Tasmota / Shelly (Wi-Fi, autodescubrimiento) ─┘                                         │  · API + WebSocket + panel web
                                                                                                  │  · rutinas, modos, presencia
Navegador / móvil ──HTTPS──► Caddy (TLS local) ───────────────────────────────────────────────────┤  · usuarios, 2FA, auditoría
                                                                                                  │  · histórico, energía, copias
App ntfy en el móvil ◄── ntfy propio (opcional) ◄─────────────── avisos ──────────────────────────┘
```

| Pieza | Qué hace |
|---|---|
| **Zigbee2MQTT** | Traduce Zigbee a MQTT. Es compatible con más de 4.000 dispositivos. |
| **Autodescubrimiento MQTT** | Incorpora dispositivos Wi-Fi (ESPHome, Tasmota, Shelly) sin código específico para cada marca. |
| **ntfy** (opcional) | Servidor propio de avisos para la app del móvil. |
| **Mosquitto** | Bus de mensajes. Sin acceso anónimo; cada cliente tiene su usuario y sus topics permitidos (ACL). |
| **backend/** | Nuestro código: registro de dispositivos, validación de comandos, automatizaciones, usuarios y panel web. |
| **Caddy** | HTTPS con una autoridad certificadora local (`tls internal`). Es el único servicio con puertos abiertos. |
| **simulator** | Dispositivos falsos para desarrollar sin hardware. |

## Seguridad incluida

- **Sin nube ni internet**: la red Docker `iot` es `internal`, así que Mosquitto, Zigbee2MQTT y el backend no tienen salida a internet.
- **Zigbee cifrado** con una clave de red única que se genera en el primer arranque.
- **MQTT** con autenticación y ACL por cliente. Las contraseñas se generan aleatoriamente en `.env` (permisos 600).
- **Panel web**:
  - Contraseñas con Argon2.
  - **Verificación en dos pasos (TOTP)** opcional por usuario, con QR para Aegis o Google Authenticator. Los códigos ya usados se rechazan.
  - Cambio de contraseña desde el panel, que cierra todas las sesiones abiertas.
  - Lista de sesiones abiertas con cierre individual o de todas las demás. Los WebSocket de sesiones revocadas se cierran solos.
  - Límite de intentos por IP (5) y por usuario (20), que frena también los ataques distribuidos desde muchas IP.
  - Siempre queda al menos un administrador.
  - Sesiones en una cookie `HttpOnly`, `Secure` y `SameSite=Strict`, guardadas como hash.
  - Bloqueo tras 5 intentos fallidos.
  - Protección contra CSRF (cabecera obligatoria) y comprobación de `Origin` en el WebSocket.
  - Cabeceras CSP, anti-clickjacking, etc.
  - Sin `innerHTML`: no hay XSS a través de nombres de dispositivos.
- **Comandos validados**: el backend solo envía propiedades escribibles y con valores dentro de rango, según la descripción del dispositivo. No acepta MQTT arbitrario desde la web.
- **Roles** (`admin` / `user`) y **registro de auditoría** de cada acción.
- **Contenedores endurecidos**: usuario no root, sistema de archivos de solo lectura, `cap_drop: ALL` y `no-new-privileges`.

## Puesta en marcha (PC con Linux)

Requisitos: Docker y Docker Compose (`curl -fsSL https://get.docker.com | sh`), `openssl`.

```bash
./scripts/setup.sh                       # genera secretos, usuarios MQTT y te pide el usuario admin
docker compose --profile sim up -d       # arranca con dispositivos SIMULADOS
```

Abre `https://<HOMEKIT_HOST>`. El navegador avisará del certificado local; acéptalo o instala la CA de Caddy (ver más abajo).

### Con hardware real
1. Conecta la antena y localízala: `ls /dev/serial/by-id/`. Pon esa ruta en `ZIGBEE_ADAPTER` dentro de `.env`.
2. Si tu antena es la ZBDongle-**P**, cambia `adapter: ember` por `zstack` en `zigbee2mqtt/data/configuration.yaml`.
3. `docker compose --profile sim down && docker compose --profile zigbee up -d`
4. En el panel: **Administración → Permitir emparejar** y pon el dispositivo en modo emparejamiento. El nombre que asigna Zigbee2MQTT se puede cambiar después. Usa nombres sencillos como `luz_salon`, porque son los que aparecen en las automatizaciones.

### Lista de compra recomendada
| Qué | Ejemplo | ≈ € |
|---|---|---|
| Antena Zigbee | Sonoff ZBDongle-E (con cable alargador USB, para alejarla del PC) | 25 |
| Bombillas | IKEA TRÅDFRI / Aqara | 8–15 |
| Enchufes con medición | Sonoff S26R2ZB, Nous A1Z | 10–15 |
| Sensores | Aqara movimiento / puerta / temperatura | 10–20 |

Evita los aparatos "Wi-Fi + app" baratos (Tuya/Smart Life): dependen de la nube.

## Histórico y gráficas

Cada valor numérico (temperatura, consumo, brillo…) y binario (encendido/apagado, movimiento) se guarda en SQLite cuando cambia, con un punto mínimo cada 5 min si no cambia. El botón 📈 de cada dispositivo abre la gráfica (1 h, 24 h, 7 o 30 días) con tooltip y vista en tabla. Los datos se conservan `HISTORY_DAYS` días (30 por defecto).

## Automatizaciones

Se definen en [`config/automations.yaml`](config/automations.yaml), que está comentado y trae ejemplos. Tras editarlo, pulsa **Recargar archivo** en el panel; si hay errores, te los muestra.

```yaml
- id: pasillo_apagar
  trigger: {device: sensor_pasillo, property: occupancy, to: false, for: 60}
  actions:
    - {device: luz_pasillo, set: {state: "OFF"}}
```

## Operación

```bash
docker compose logs -f backend                                    # ver logs
docker compose run --rm --no-deps backend python -m app.cli set-password admin   # restablecer contraseña
docker compose run --rm --no-deps backend python -m app.cli reset-2fa admin      # quitar 2FA (móvil perdido)
docker compose pull && docker compose up -d --build                # actualizar
```

**Copias de seguridad**
- **Automáticas:** cada día se guarda en el servidor una copia completa de la base de datos (con usuarios) y de `automations.yaml`, en `/data/backups` (volumen `homekit_backend-data`). Se conservan las 7 últimas (`BACKUP_KEEP`).
- **Desde el panel** (Admin, Copias de seguridad): descargar o restaurar la configuración (rutinas, habitaciones, modo y avisos) en JSON. No incluye usuarios, contraseñas ni el token de ntfy. Antes de aplicar nada se valida todo, y si algo falla no queda nada a medias.
- **Guarda además fuera del servidor:** `.env` y `zigbee2mqtt/data/`. Este último contiene la clave de red Zigbee: si la pierdes, tendrás que volver a emparejar todo.

**Confiar en el certificado local**: `docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt .` e instálalo en tus dispositivos.

## Usarlo con un Home Assistant que ya tienes

Si tus dispositivos ya funcionan en Home Assistant (con ZHA, Zigbee2MQTT o Wi-Fi), HomeKit puede usarlos **sin desemparejar nada**. Se conecta a la API WebSocket local de Home Assistant e importa luces, enchufes, interruptores, sensores y sensores binarios, agrupados por dispositivo y con las **áreas como habitaciones**. Las órdenes viajan como llamadas de servicio.

1. En Home Assistant: **Perfil → Seguridad → Tokens de acceso de larga duración → Crear token**. Para agrupar por dispositivo y área, el token debe ser de un usuario administrador.
2. Arranca HomeKit con estas variables:
   ```bash
   HA_URL=http://IP-DE-HOME-ASSISTANT:8123  HA_TOKEN=el_token  READ_ONLY=1  SIM=0  python ../scripts/dev.py
   ```
   - `READ_ONLY=1`: HomeKit ve todo pero **no envía ninguna orden**. Así puedes probar sin riesgo sobre una casa en uso. Quítalo cuando quieras controlar.
   - `SIM=0`: desactiva los dispositivos simulados.
   - En Docker, pon `HA_URL`, `HA_TOKEN` y `READ_ONLY` en `.env` y en el `environment` del backend. Como el backend no tiene salida de su red interna, añade también `docker-compose.egress.yml` o una red que llegue a Home Assistant.

## Notificaciones al móvil

Los avisos siempre aparecen en la **campana del panel**. Para recibirlos también en el móvil se usa la app **ntfy** (Android/iOS, código abierto). Se configura en **Admin, Notificaciones al móvil**, donde también eliges qué avisar.

**Opción A: ntfy propio (recomendada, nada sale de casa)**
```bash
docker compose --profile ntfy up -d
docker compose exec ntfy ntfy user add --role=admin homekit       # te pide una contraseña
docker compose exec ntfy ntfy token add homekit                    # copia el token tk_...
```
En el panel: servidor `http://ntfy` (es la red interna de Docker), tema `casa` y el token. En la app del móvil: añade el servidor `http://<IP-del-servidor>:2586`, inicia sesión con el usuario `homekit` y suscríbete al tema `casa`. Funciona en tu Wi-Fi; fuera de casa, con una VPN (WireGuard o Tailscale).

**Opción B: ntfy.sh (llega en cualquier sitio, pero el texto pasa por su servidor)**
Usa un tema largo y difícil de adivinar. El backend no tiene internet por defecto, así que hay que dársela a propósito:
`docker compose -f docker-compose.yml -f docker-compose.egress.yml up -d`

Los avisos repetidos se agrupan (5 minutos para intrusión, 30 para desconexiones y un día para batería baja). Las rutinas pueden enviar avisos propios con la acción **Enviar aviso**.

## Recomendaciones de red (fuera del código)

- **Acceso desde fuera de casa solo por VPN** (WireGuard o Tailscale). No abras puertos en el router.
- Cuando añadas dispositivos Wi-Fi, ponlos en una **VLAN o red de invitados sin internet**.

### Dispositivos Wi-Fi (ESPHome / Tasmota / Shelly)
HomeKit los detecta solos mediante el **autodescubrimiento MQTT** (formato `homeassistant/…/config`), que estos firmwares ya publican. Admite interruptores, luces (en formato JSON de ESPHome y en el clásico de Tasmota, con brillo), sensores y sensores binarios (movimiento, puerta, fuga de agua, humo).
1. En `docker-compose.yml`, añade `edge` a las redes de `mosquitto` y descomenta el puerto `1883`.
2. Crea un usuario MQTT por dispositivo: `docker compose exec mosquitto mosquitto_passwd /mosquitto/config/passwd enchufe-cocina`.
3. En `mosquitto/config/acl`, da a ese usuario acceso solo a su prefijo y añade el prefijo también al usuario `homekit` (hay ejemplos comentados en el archivo).
4. Configura el dispositivo:
   - **ESPHome:** bloque `mqtt:` con `discovery: true`.
   - **Tasmota:** `SetOption19 1`.
   - **Shelly Gen2:** activa MQTT y la publicación de descubrimiento.
5. Los dispositivos Wi-Fi se mezclan con los Zigbee en el panel. Las órdenes que se les envían pasan la misma validación de propiedades y rangos.

Ponlos en una **red Wi-Fi o VLAN sin internet**.

## Calidad y seguridad del código

```bash
cd backend && pip install -r requirements-dev.txt
python -m pytest                               # tests + cobertura (falla si la cobertura baja del 90 %)
python -m bandit -r app -c pyproject.toml      # análisis estático de seguridad
python -m pip_audit -r requirements.txt        # vulnerabilidades conocidas en dependencias
```
Estado actual: **98 tests**, **≈98 % de cobertura** (contando ramas), `bandit` sin incidencias y `pip-audit` sin vulnerabilidades conocidas.

## Desarrollo

```bash
cd backend && pip install -r requirements-dev.txt && python -m pytest
```

**Probar en tu PC sin Docker** (broker MQTT `amqtt` + backend + simulador en un único proceso; solo `127.0.0.1`, sin HTTPS):
```bash
cd backend && pip install -r requirements.txt amqtt
python ../scripts/dev.py     # http://localhost:8000 — la primera vez imprime la contraseña de admin
```

## Próximos pasos
- [x] Dispositivos Wi-Fi (ESPHome/Tasmota/Shelly) por autodescubrimiento MQTT
- [ ] Matter
- [ ] TLS en MQTT (8883) para dispositivos Wi-Fi
- [x] Editor de automatizaciones y escenas en el panel
- [x] Modos de casa, simulación de presencia, amanecer/atardecer, energía, sesiones, PWA
- [x] Histórico de sensores y consumo eléctrico (gráficas)
- [x] 2FA (TOTP)
- [x] Notificaciones (bandeja + ntfy propio u ntfy.sh)
- [x] Copias de seguridad automáticas y exportar/restaurar
