const origin = "https://docs.internal.onesa.eu";
// no-transform also stops Cloudflare from rewriting intranet HTML, such as
// injecting the Web Analytics beacon that the service's CSP would block.
const cachePolicy = "private, no-store, no-transform";

const escape = value => value.replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);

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
  const retry = saving ? "/" : url.pathname + url.search;
  const body = '<!doctype html><html lang="en"><meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width,initial-scale=1">' +
    "<title>Internal Documents is temporarily unavailable</title><style>" +
    "body{margin:0;font:1rem/1.6 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;background:#f5f7fa;color:#14191f}" +
    "main{max-width:40rem;margin:3rem auto;padding:0 1.25rem}a{color:#1d5bd6}" +
    "a:focus-visible{outline:3px solid currentColor;outline-offset:2px}" +
    "@media (prefers-color-scheme:dark){body{background:#0e1217;color:#e7ebf0}a{color:#82acff}}" +
    "</style><main><h1>Internal Documents is temporarily unavailable</h1>" +
    "<p>The document service didn't respond. Try again in a few minutes.</p>" +
    (saving ? "<p>If you were saving a draft, it wasn't saved. Use your browser's Back button to return " +
      "to your text, copy it somewhere safe, and save again once the service is back.</p>" : "") +
    '<p><a href="' + escape(retry) + '">Try again</a></p></main></html>';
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
