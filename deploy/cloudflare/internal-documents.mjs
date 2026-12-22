const origin = "https://docs.internal.onesa.eu";
// no-transform also stops Cloudflare from rewriting intranet HTML, such as
// injecting the Web Analytics beacon that the service's CSP would block.
const cachePolicy = "private, no-store, no-transform";

const escape = value => value.replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);

// The document mark, inline because the service that serves it is what failed.
// Keep it equal to internal_documents/onesa-docs.svg.
const mark = '<svg xmlns="http://www.w3.org/2000/svg" width="23" height="23" aria-hidden="true" focusable="false" viewBox="0 0 32 32"><g fill="#0a1d31" stroke="#a1b0c6" stroke-width="2"><path d="M3 1H23L31 9V31H3Z"/><path d="M23 1V9H31" fill="none"/></g><path d="M5.43,13.12 5.58,13.12 5.58,12.39 5.72,12.39 5.72,11.67 5.87,11.67 6.01,10.80 6.16,10.80 6.16,10.51 6.30,10.51 6.30,10.22 6.45,10.22 6.74,9.35 7.03,9.21 7.03,8.91 7.32,8.77 7.32,8.48 7.46,8.48 7.46,8.34 7.61,8.34 7.61,8.19 7.75,8.19 7.75,8.04 7.90,8.04 8.62,7.17 8.91,7.17 8.91,7.03 9.06,7.03 9.21,6.74 9.50,6.74 9.64,6.45 9.93,6.45 9.93,6.30 10.22,6.30 10.22,6.16 10.51,6.16 10.51,6.01 10.95,6.01 10.95,5.87 11.81,5.72 11.81,5.58 12.39,5.58 12.39,5.43 16.16,5.43 16.16,5.58 16.74,5.58 16.74,5.72 17.18,5.72 17.18,5.87 18.05,6.01 18.05,6.16 18.34,6.16 18.34,6.30 19.21,6.59 19.50,7.03 19.79,7.03 20.08,7.46 20.37,7.46 20.37,7.61 20.95,8.04 20.95,8.34 21.09,8.34 21.09,8.48 21.53,8.77 21.53,9.06 21.82,9.21 21.82,9.50 21.96,9.50 21.96,9.79 22.11,9.79 22.11,10.07 22.25,10.07 22.25,10.36 22.40,10.36 22.40,10.65 22.54,10.65 22.54,11.09 22.69,11.09 22.69,11.38 22.83,11.38 22.83,11.96 22.98,11.96 22.98,12.54 23.12,12.54 23.12,13.55 23.27,13.55 23.27,16.60 23.12,16.60 23.12,17.61 22.98,17.61 22.98,18.05 22.83,18.05 22.83,18.63 22.69,18.63 22.54,19.50 22.40,19.50 22.40,19.79 22.25,19.79 21.96,20.66 21.67,20.80 21.53,21.38 20.80,21.96 20.80,22.25 20.52,22.25 19.79,23.12 19.21,23.27 19.06,23.56 18.77,23.56 18.77,23.70 18.48,23.70 18.48,23.85 18.20,23.85 18.20,23.99 17.91,23.99 17.91,24.14 17.47,24.14 17.47,24.29 17.03,24.29 17.03,24.43 16.60,24.43 16.60,24.57 15.73,24.57 15.73,24.72 12.97,24.72 12.97,24.57 11.52,24.43 11.52,24.29 10.80,24.14 10.80,23.99 10.51,23.99 10.51,23.85 10.22,23.85 10.22,23.70 9.35,23.41 9.21,23.12 8.91,23.12 8.91,22.98 8.77,22.98 8.04,22.11 7.75,22.11 7.75,21.82 7.17,21.38 7.17,21.09 6.88,20.95 6.74,20.37 6.45,20.23 6.45,19.79 6.30,19.79 6.30,19.50 6.16,19.50 6.16,19.21 6.01,19.21 6.01,18.77 5.87,18.77 5.87,18.34 5.72,18.34 5.58,17.03 5.43,17.03 5.43,13.12ZM8.04,13.26 8.04,17.18 8.19,17.18 8.34,18.34 8.48,18.34 8.48,18.63 8.62,18.63 8.77,19.35 8.91,19.35 9.06,19.79 9.35,19.93 9.35,20.23 9.50,20.23 9.50,20.37 9.64,20.37 9.64,20.52 9.79,20.52 9.79,20.66 9.93,20.66 10.65,21.53 11.23,21.67 11.38,21.96 11.81,21.96 11.81,22.11 12.11,22.11 12.11,22.25 13.12,22.40 13.12,22.54 15.44,22.54 15.44,22.40 16.60,22.25 16.60,22.11 16.89,22.11 16.89,21.96 17.76,21.67 18.05,21.24 18.34,21.24 18.34,21.09 19.06,20.52 19.06,20.23 19.50,19.93 19.50,19.64 19.79,19.50 19.79,19.06 19.93,19.06 19.93,18.77 20.08,18.77 20.08,18.48 20.23,18.48 20.23,17.91 20.37,17.91 20.37,17.47 20.52,17.47 20.52,16.45 20.66,16.45 20.66,13.70 20.52,13.70 20.52,12.68 20.37,12.68 20.37,12.25 20.23,12.25 20.08,11.38 19.93,11.38 19.93,11.09 19.79,11.09 19.50,10.22 19.06,9.93 19.06,9.64 18.92,9.64 18.20,8.77 17.91,8.77 17.76,8.48 17.18,8.34 17.03,8.04 16.60,8.04 16.60,7.90 16.16,7.90 16.16,7.75 15.58,7.75 15.58,7.61 13.12,7.61 13.12,7.75 12.39,7.75 12.39,7.90 12.11,7.90 12.11,8.04 11.67,8.04 11.67,8.19 10.80,8.48 10.80,8.62 10.65,8.62 10.51,8.91 10.22,8.91 10.22,9.06 9.35,9.79 9.35,10.07 9.06,10.22 9.06,10.51 8.91,10.51 8.91,10.80 8.77,10.80 8.77,11.09 8.62,11.09 8.62,11.52 8.48,11.52 8.48,11.81 8.34,11.81 8.34,12.54 8.19,12.54 8.19,13.26 8.04,13.26Z" fill="#4ed6e7" fill-rule="evenodd"/></svg>';

// Browsers get a readable page with a next step; API clients keep plain text.
function unavailable(request) {
  const headers = { "Cache-Control": cachePolicy, "Retry-After": "60", "X-Robots-Tag": "noindex, nofollow" };
  if (!request || !(request.headers.get("Accept") || "").toLowerCase().includes("text/html") ||
      new URL(request.url).pathname.startsWith("/api/")) {
    return new Response("Internal Documents is unavailable.\n", {
      status: 503, headers: { ...headers, "Content-Type": "text/plain; charset=utf-8" },
    });
  }
  const url = new URL(request.url);
  const saving = request.method !== "GET" && request.method !== "HEAD";
  // Extra leading slashes would make the link point at another host.
  const retry = saving ? "/" : url.pathname.replace(/^\/+/, "/") + url.search;
  const body = '<!doctype html><html lang="en"><meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width,initial-scale=1">' +
    "<title>Internal Documents is temporarily unavailable</title><style>" +
    // The same colours and lockup as the service's own pages.
    ":root{color-scheme:light dark;--bg:#f5f7fa;--fg:#10263e;--card:#fff;--line:#dae1e9;--accent:#1d4ed8;" +
    "--on-accent:#fff;--brand-ink:#10263e;--brand-tint:#4a66c4}" +
    "@media (prefers-color-scheme:dark){:root{--bg:#0b1523;--fg:#e5edf6;--card:#14243a;--line:#2a3f5a;" +
    "--accent:#9bc8ff;--on-accent:#0b1523;--brand-ink:#f3f7fb;--brand-tint:#a9cbff}}" +
    "*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);" +
    "font:1rem/1.6 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}" +
    "header{background:var(--card);border-bottom:1px solid var(--line)}" +
    ".brand{max-width:72rem;margin:0 auto;padding:.85rem 1.25rem;display:flex;align-items:center;gap:.5rem;" +
    "font:800 1.75rem/1 system-ui,-apple-system,'Segoe UI',Roboto,Arial,sans-serif;letter-spacing:-.03em;color:var(--brand-ink)}" +
    ".brand small{font-size:.43em;font-weight:400;letter-spacing:0;color:var(--brand-tint)}" +
    "main{max-width:72rem;margin:2rem auto 3rem;padding:0 1.25rem}p{max-width:50rem}" +
    "h1{line-height:1.2;margin:.25rem 0 1rem;font-size:2rem}" +
    ".button{display:inline-flex;align-items:center;min-height:2.75rem;padding:.5rem 1rem;border-radius:.5rem;" +
    "background:var(--accent);color:var(--on-accent);line-height:1.2;text-decoration:none}" +
    ".button:focus-visible{outline:3px solid var(--accent);outline-offset:2px}" +
    "</style><header><div class=\"brand\">" + mark + "<span>onesa <small>documents</small></span></div></header>" +
    "<main><h1>Internal Documents is temporarily unavailable</h1>" +
    "<p>The document service didn't respond. Try again in a few minutes.</p>" +
    (saving ? "<p>If you were saving a draft, it wasn't saved. Use your browser's Back button to return " +
      "to your text, copy it somewhere safe, and save again once the service is back.</p>" : "") +
    '<p><a class="button" href="' + escape(retry) + '">Try again</a></p></main></html>';
  return new Response(body, {
    status: 503,
    headers: {
      ...headers,
      "Content-Type": "text/html; charset=utf-8",
      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

// The service's own 503 pages explain the problem and can hold an editor's
// unsaved text. Every other 5xx (crashes, connector errors) stays opaque.
function servicePage(upstream) {
  return upstream.status === 503 &&
    (upstream.headers.get("Content-Type") || "").startsWith("text/html") &&
    (upstream.headers.get("Content-Security-Policy") || "").startsWith("default-src 'none';");
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.origin !== origin) {
      return new Response(null, { status: 404, headers: { "Cache-Control": cachePolicy } });
    }
    if (!env.DOCUMENTS_SERVICE) return unavailable(request);

    const headers = new Headers();
    for (const name of ["Accept", "Accept-Language", "Authorization", "Content-Type", "Origin", "Range"]) {
      if (request.headers.has(name)) headers.set(name, request.headers.get(name));
    }
    const cookies = (request.headers.get("Cookie") || "").split(";").map(value => value.trim())
      .filter(value => /^__Host-docs-(session|challenge|registration)=/.test(value));
    if (cookies.length) headers.set("Cookie", cookies.join("; "));
    headers.set("X-Forwarded-Proto", "https");

    // The service binding fixes the destination and port. The URL supplies the
    // canonical Host header and selects HTTP on the connector's loopback hop.
    url.protocol = "http:";
    try {
      const upstream = await env.DOCUMENTS_SERVICE.fetch(url.href, {
        method: request.method, headers, body: request.body, duplex: "half", redirect: "manual",
      });
      if (upstream.status >= 500 && !servicePage(upstream)) return unavailable(request);
      // Copy the response's header list as-is, including each separate Set-Cookie.
      const response = new Response(upstream.body, upstream);
      response.headers.set("Cache-Control", cachePolicy);
      const location = response.headers.get("Location");
      if (location && response.status >= 300 && response.status < 400) {
        const destination = new URL(location, request.url);
        if (destination.origin === url.origin) destination.protocol = "https:";
        if (request.method === "POST" && url.pathname === "/logout" &&
            destination.origin === "https://auth.onesa.eu" && destination.pathname === "/oidc/logout" &&
            !destination.username && !destination.password && !destination.hash &&
            destination.searchParams.size === 2 && destination.searchParams.get("client_id") &&
            destination.searchParams.get("post_logout_redirect_uri") === origin + "/signed-out") {
          response.headers.set("Location", destination.href);
          return response;
        }
        const login = destination.origin === "https://auth.onesa.eu" && destination.pathname === "/authorize";
        const registration = request.method === "GET" && url.pathname === "/register" &&
          destination.origin === "https://account.onesa.eu" && destination.pathname === "/register" &&
          !destination.hash && destination.searchParams.size === 3 &&
          destination.searchParams.get("product") === "internal-documents" &&
          destination.searchParams.get("platform") === "web" &&
          ["user", "admin"].includes(destination.searchParams.get("audience"));
        if (destination.username || destination.password ||
            (destination.origin !== origin && !login && !registration)) {
          return unavailable(request);
        }
        response.headers.set("Location", destination.href);
      }
      return response;
    } catch {
      return unavailable(request);
    }
  },
};
