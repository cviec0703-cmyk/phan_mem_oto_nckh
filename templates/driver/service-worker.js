{% load static %}
const CACHE_NAME = 'vehicle-driver-pwa-v27';
const OFFLINE_URL = '/driver/offline/';
const PRECACHE_URLS = [
    OFFLINE_URL,
    '{% static "css/driver.css" %}',
    '{% static "css/driver-p1.css" %}',
    '{% static "js/driver-pwa.js" %}',
    '{% static "js/driver-gps.js" %}',
    '{% static "js/driver-p1.js" %}',
    '{% static "icons/driver-app.svg" %}',
    '{% static "manifest/driver.webmanifest" %}',
];

self.addEventListener('install', (event) => {
    event.waitUntil(
        caches.open(CACHE_NAME)
            .then((cache) => cache.addAll(PRECACHE_URLS))
            .then(() => self.skipWaiting()),
    );
});

self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys()
            .then((keys) => Promise.all(
                keys
                    .filter((key) => key.startsWith('vehicle-driver-pwa-') && key !== CACHE_NAME)
                    .map((key) => caches.delete(key)),
            ))
            .then(() => self.clients.claim()),
    );
});

self.addEventListener('fetch', (event) => {
    const request = event.request;
    const requestUrl = new URL(request.url);
    if (request.method !== 'GET' || requestUrl.origin !== self.location.origin) {
        return;
    }

    if (request.mode === 'navigate') {
        event.respondWith(
            fetch(request).catch(async () => {
                const offlinePage = await caches.match(OFFLINE_URL);
                return offlinePage || new Response(
                    'Không có trang ngoại tuyến đã lưu. Hãy kết nối mạng rồi tải lại ứng dụng.',
                    { status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8' } },
                );
            }),
        );
        return;
    }

    if (requestUrl.pathname.startsWith('/static/')) {
        event.respondWith(
            caches.open(CACHE_NAME).then(async (cache) => {
                const cached = await cache.match(request);
                try {
                    const response = await fetch(request);
                    if (response.ok) {
                        await cache.put(request, response.clone());
                    }
                    return response;
                } catch (error) {
                    if (cached) {
                        return cached;
                    }
                    throw error;
                }
            }),
        );
    }
});
