/* Service worker de la PWA de aprobaciones: guarda solo el cascarón estático.
   Las llamadas a /api/ siempre van a la red (nunca se cachean). */
const CACHE = "aprobaciones-v5";
const SHELL = [
  "./",
  "./index.html",
  "./app.js",
  "./estilos.css",
  "./manifest.webmanifest",
  "./icon-192.png",
  "./icon-512.png",
];

self.addEventListener("install", (evento) => {
  evento.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (evento) => {
  evento.waitUntil(
    caches.keys()
      .then((claves) => Promise.all(claves.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (evento) => {
  const req = evento.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin || !url.pathname.startsWith("/aprobaciones/")) return;
  evento.respondWith(
    caches.match(req, { ignoreSearch: true }).then((guardada) => {
      const red = fetch(req)
        .then((resp) => {
          if (resp && resp.ok) {
            const copia = resp.clone();
            caches.open(CACHE).then((cache) => cache.put(req, copia));
          }
          return resp;
        })
        .catch(() => guardada || caches.match("./index.html"));
      return guardada || red;
    })
  );
});

// Al tocar una notificación de solicitud de acceso, vuelve a la PWA (o la abre).
self.addEventListener("notificationclick", (evento) => {
  evento.notification.close();
  evento.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clientes) => {
      for (const cliente of clientes) {
        if ("focus" in cliente) return cliente.focus();
      }
      return self.clients.openWindow("./");
    })
  );
});
