// Keeps only an offline notice. Staff data is never stored on the device.
const C = 'timeoff-1';
addEventListener('install', e => { e.waitUntil(caches.open(C).then(c => c.add('/static/offline.html'))); skipWaiting(); });
addEventListener('activate', e => e.waitUntil(clients.claim()));
addEventListener('fetch', e => { if (e.request.mode === 'navigate') e.respondWith(fetch(e.request).catch(() => caches.match('/static/offline.html'))); });
