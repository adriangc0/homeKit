// Service worker mínimo: permite instalar la app (PWA). No cachea datos: todo va siempre a la red local.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', () => {});
