// Service worker minimal: permite instalarea aplicației pe ecranul principal.
// Nu păstrează în cache fișierele video (totul vine direct de la server).
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
