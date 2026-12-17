// Bump on any change to this file or its caching strategy so existing
// clients pick up the new behavior. v2 stops intercepting /api/*
// because the SW-rewrapped fetch was dropping the session cookie on
// some browsers, producing spurious 401s right after login. v3 makes
// the HTML shell network-first: v2 served "/" cache-first, so a browser
// that had visited before kept running the *old* single-file frontend
// after a server upgrade (the server's no-cache headers never got a
// say). For a study that is a correctness problem, not a nicety — a
// returning participant must get the current interface. v4 gives up on
// the server after NAVIGATION_TIMEOUT_MS and says it could not be reached,
// instead of falling back to a saved copy of the page: a phone that could
// not reach the server waited minutes on that copy and was then shown a
// sign-in page that could not work.
const CACHE_NAME = "elenchus-v4";
const NAVIGATION_TIMEOUT_MS = 15000;

const SHELL_URLS = [
  "/static/manifest.json",
  "/static/icon.svg",
  "/static/icon-192.png",
  "/static/icon-512.png",
  "https://cdnjs.cloudflare.com/ajax/libs/react/18.2.0/umd/react.production.min.js",
  "https://cdnjs.cloudflare.com/ajax/libs/react-dom/18.2.0/umd/react-dom.production.min.js",
  "https://cdnjs.cloudflare.com/ajax/libs/babel-standalone/7.23.9/babel.min.js",
  "https://cdnjs.cloudflare.com/ajax/libs/marked/12.0.1/marked.min.js",
];

// Install: pre-cache the app shell
self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_URLS))
  );
  self.skipWaiting();
});

// Activate: clean up old caches
self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

// Fetch: cache-first for the shell, untouched for everything else.
self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);

  // Hands-off for /api/*. The v1 SW intercepted these and re-issued
  // `fetch(event.request)`, but some browsers don't carry the session
  // cookie cleanly through that round-trip — producing 401s that look
  // like "I just logged in and got bounced". Letting the page-side
  // fetch hit the network natively preserves the cookie reliably.
  if (url.pathname.startsWith("/api/")) {
    return;
  }

  // The partner strip's config and logos are edited in place (same URL,
  // new content). Cache-first would pin a returning browser to the old
  // ones, so leave them to the browser's revalidating HTTP cache.
  if (url.pathname === "/static/partners.json" || url.pathname.startsWith("/static/logos/")) {
    return;
  }

  // POST / PUT / DELETE never read from the cache. Only handle GETs.
  if (event.request.method !== "GET") {
    return;
  }

  // The HTML shell: always from the server, so a deploy reaches every
  // browser on its next load. A saved copy is no use without the server
  // (every view asks it for something), so when the server does not answer
  // within NAVIGATION_TIMEOUT_MS — the time to the first byte of its
  // answer, not to the end of a slow download — the page says so instead.
  if (event.request.mode === "navigate" || url.pathname === "/") {
    const unreachable = () =>
      new Response(OFFLINE_HTML, { status: 503, headers: { "Content-Type": "text/html" } });
    const timeout = new Promise((resolve) =>
      setTimeout(() => resolve(unreachable()), NAVIGATION_TIMEOUT_MS)
    );
    event.respondWith(
      Promise.race([fetch(event.request).catch(unreachable), timeout])
    );
    return;
  }

  // Other shell resources (icons, versioned CDN libraries) don't change
  // under a given URL: cache first, then network, then offline fallback.
  event.respondWith(
    caches.match(event.request).then((cached) => {
      if (cached) return cached;
      return fetch(event.request)
        .then((response) => {
          // Cache successful responses for shell resources
          if (response.ok && (url.origin === self.location.origin || url.origin.includes("cdnjs"))) {
            const clone = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
          }
          return response;
        })
        .catch(() => {
          // Offline fallback for navigation requests
          if (event.request.mode === "navigate") {
            return new Response(OFFLINE_HTML, {
              status: 503,
              headers: { "Content-Type": "text/html" },
            });
          }
          return new Response("", { status: 503 });
        });
    })
  );
});

const OFFLINE_HTML = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Elenchus</title>
<style>
  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    background: #f4f4f7; color: #1c1c28;
    display: flex; align-items: center; justify-content: center;
    min-height: 100vh; padding: 2rem;
  }
  @media (prefers-color-scheme: dark) {
    body { background: #0a0a12; color: #e0e0f0; }
    p { color: #a0a0b8 !important; }
  }
  .card { max-width: 420px; text-align: center; }
  .mark { font-size: 0.7rem; letter-spacing: 0.5em; color: #8888a0; margin-bottom: 1rem; }
  h1 { font-size: 1.6rem; font-weight: 300; margin-bottom: 1.5rem; }
  p { font-size: 0.85rem; color: #55556a; line-height: 1.7; margin-bottom: 1.2rem; }
  button {
    padding: 0.7rem 1.5rem; background: #818cf8; color: #111;
    border: none; border-radius: 6px; letter-spacing: 0.08em;
    font-family: inherit; font-size: 0.8rem; font-weight: 500; cursor: pointer;
  }
</style>
</head>
<body>
<div class="card">
  <div class="mark">\u1F1C\u039B\u0395\u0393\u03A7\u039F\u03A3</div>
  <h1>Elenchus</h1>
  <p>Elenchus could not be reached just now. Please check your internet
  connection and try again. If it keeps happening, contact the person who
  sent you the link.</p>
  <button onclick="location.reload()">TRY AGAIN</button>
</div>
</body>
</html>`;
