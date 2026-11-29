# LÉEME — ¿Qué es HomeKit y por qué existe?

> Instalación, arquitectura y uso técnico: [README.md](README.md).

## La idea en una frase

**HomeKit** es un sistema para hacer mi casa inteligente (luces, enchufes, sensores…) que **funciona solo dentro de casa**, sin depender de ninguna empresa, y que puedo adaptar a lo que yo quiera.

## El problema que resuelve

Las soluciones domóticas comerciales (Alexa, Google Home, Tuya/Smart Life, apps de cada fabricante…) son cómodas, pero tienen problemas de fondo:

| Problema de las soluciones comerciales | Cómo lo resuelve HomeKit |
|---|---|
| **Todo pasa por la nube del fabricante.** Si se cae internet o su servidor, no puedes encender una luz. | Todo funciona en local. Sin internet la casa sigue funcionando igual. |
| **Privacidad.** Saben cuándo entras, sales, duermes o ves la tele. | Los datos no salen de casa. Los servicios ni siquiera tienen acceso a internet. |
| **Seguridad débil.** Los aparatos baratos con Wi-Fi suelen tener fallos de seguridad y una puerta abierta a internet. | Los aparatos Zigbee no tienen dirección IP ni salida a internet. Todo va cifrado y con contraseña. |
| **Dependencia.** Si la empresa cierra el servicio o cambia las condiciones, tus aparatos se quedan inútiles. | Todo es software abierto. Nadie puede "apagarte" la casa. |
| **Poco personalizable.** Solo puedes hacer lo que la app permite. | El código es mío: las automatizaciones, el panel y las reglas se adaptan a lo que necesite. |
| **Una app por marca.** | Un único panel para todos los aparatos, sean de la marca que sean. |

## Objetivos del proyecto

1. **Local primero**: nada esencial depende de internet.
2. **Seguro por diseño**: usuarios con contraseña, permisos por rol, conexiones cifradas, registro de quién hace qué, y sin puertos abiertos al exterior.
3. **Personalizable**: código propio y sencillo de entender y ampliar.
4. **Independiente del fabricante**: compatible con miles de aparatos Zigbee de cualquier marca (IKEA, Aqara, Philips Hue, Sonoff…).
5. **Aprender**: es un proyecto personal para entender cómo funciona la domótica por dentro, no solo para usarla.

## ¿Qué se puede hacer con él?

- Encender, apagar y regular luces y enchufes desde el móvil o el ordenador, dentro de casa.
- Ver el estado de los sensores en tiempo real: movimiento, temperatura, batería, consumo…
- Crear automatizaciones, por ejemplo:
  - *"Si hay movimiento en el pasillo por la noche, enciende la luz al 50 % y apágala al minuto sin movimiento."*
  - *"Entre semana, corta la corriente de la tele a la 1:00."*
  - *"Escena película: baja la luz del salón y apaga el pasillo."*
- Organizar los aparatos por **habitaciones** y lanzar **escenas** con un toque.
- Crear automatizaciones desde el propio panel, sin escribir código: *"al atardecer, enciende el salón"*.
- Cambiar el **modo de la casa** (en casa, fuera, noche, vacaciones). En **vacaciones**, la casa **simula que hay alguien** encendiendo luces al azar por la noche.
- Ver cuánta **electricidad** gasta cada enchufe y cuánto cuesta.
- Recibir **avisos en el móvil** si detecta movimiento estando fuera de casa, una fuga de agua, humo o un inicio de sesión sospechoso.
- Instalarla en el móvil como una app más.
- Dar acceso a otras personas de casa con su propio usuario, sin permisos de administración.
- Saber qué ha pasado y quién lo ha hecho, gracias al registro de actividad.

## ¿Qué NO es (por ahora)?

- No es un producto comercial ni pretende sustituir a Home Assistant: es un proyecto personal, hecho a medida.
- No tiene asistente de voz ni control desde fuera de casa por defecto. Para acceder desde fuera, la idea es usar una VPN propia, nunca abrir la casa a internet.
- No es compatible con aparatos que solo funcionan con la nube de su fabricante. Los Wi-Fi sirven si llevan firmware abierto (ESPHome, Tasmota) o MQTT local (Shelly).

## ¿Cómo funciona, a grandes rasgos?

```
 Bombillas, enchufes, sensores (Zigbee)
            │  radio cifrada
            ▼
 Antena USB en un PC de casa  ──►  "traductor" Zigbee2MQTT
                                         │
                                         ▼
                         Centralita de mensajes (MQTT)
                                         │
                                         ▼
          Cerebro de HomeKit: reglas, usuarios, seguridad
                                         │
                                         ▼
             Panel web en el móvil / ordenador (HTTPS)
```

Un pequeño ordenador con Linux, siempre encendido en casa, ejecuta todas las piezas. Los aparatos hablan con él por radio (Zigbee), y yo hablo con él desde el navegador.

## ¿Qué hace falta?

- **Un PC con Linux** siempre encendido: un mini PC o una Raspberry Pi bastan.
- **Una antena Zigbee USB** (unos 25 €).
- **Los aparatos Zigbee** que quieras (desde unos 8 € cada uno).
- Nada más: no hay suscripciones ni cuentas en ningún servicio.

Para probarlo sin comprar nada, el proyecto incluye un **simulador** con aparatos de mentira.

## Estado del proyecto

🟢 **Versión 0.5 funcional**: control de dispositivos Zigbee y Wi-Fi (ESPHome, Tasmota, Shelly), escenas, rutinas con editor visual, modos de casa, simulación de presencia, avisos al móvil, energía, histórico, copias de seguridad, 2FA y sesiones. Probada con el simulador y con integración continua en GitHub; falta probarla con hardware real. Los próximos pasos están en la sección *Próximos pasos* del [README](README.md).
