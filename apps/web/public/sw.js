const CACHE_NAME = 'saintvision-portal-static-v2';
const STATIC_ASSETS = [
  '/manifest.json',
  '/favicon.svg',
];

function isCacheableStaticResponse(pathname, response) {
  if (!response || response.status !== 200 || response.type !== 'basic') {
    return false;
  }
  const cacheControl = (response.headers.get('Cache-Control') || '').toLowerCase();
  if (cacheControl.includes('no-store')) {
    return false;
  }
  return pathname.startsWith('/assets/') || STATIC_ASSETS.includes(pathname);
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return Promise.all(
        STATIC_ASSETS.map((assetPath) =>
          fetch(assetPath).then((response) => {
            if (!response || !response.ok) {
              throw new Error(`Failed to fetch static asset during install: ${assetPath}`);
            }
            if (isCacheableStaticResponse(assetPath, response)) {
              return cache.put(assetPath, response.clone());
            }
            return undefined;
          })
        )
      );
    }).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) => {
      return Promise.all(
        keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))
      );
    }).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);

  // Skip cross-origin, non-GET, API, SSE, WebSocket, auth config, OAuth callback, and health probes
  if (
    url.origin !== self.location.origin ||
    event.request.method !== 'GET' ||
    url.pathname.startsWith('/v1') ||
    ['/auth-config.js', '/callback', '/approval-callback', '/healthz', '/gateway-healthz', '/readyz'].includes(url.pathname)
  ) {
    return;
  }

  // Navigation requests always go directly to network so index.html no-store and rollbacks take effect immediately
  if (event.request.mode === 'navigate') {
    return;
  }

  // Only cache hashed /assets/* bundles and static icon/manifest assets
  if (!url.pathname.startsWith('/assets/') && !STATIC_ASSETS.includes(url.pathname)) {
    return;
  }

  event.respondWith(
    caches.match(event.request).then((cachedResponse) => {
      if (cachedResponse) {
        return cachedResponse;
      }
      return fetch(event.request).then((networkResponse) => {
        if (isCacheableStaticResponse(url.pathname, networkResponse)) {
          const responseToCache = networkResponse.clone();
          caches.open(CACHE_NAME).then((cache) => {
            cache.put(event.request, responseToCache);
          });
        }
        return networkResponse;
      });
    })
  );
});
