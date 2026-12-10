import { defineConfig } from "@playwright/test";

// Two local fixtures: one signs out locally only (today's production setting),
// the other continues to the provider (DOCS_AUTH0_LOGOUT_ENABLED=true).
const python = process.env.HARNESS_PYTHON || "python3";
const fixture = (port, idpPort, providerLogout) => ({
  command: `${python} harness.py`,
  cwd: import.meta.dirname,
  url: `https://localhost:${port}/healthz`,
  ignoreHTTPSErrors: true,
  reuseExistingServer: !process.env.CI,
  timeout: 60_000,
  env: {
    HARNESS_PORT: String(port),
    HARNESS_IDP_PORT: String(idpPort),
    HARNESS_PROVIDER_LOGOUT: providerLogout ? "true" : "false",
  },
});

export default defineConfig({
  testDir: ".",
  testMatch: "*.spec.mjs",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  use: { ignoreHTTPSErrors: true, baseURL: "https://localhost:8443", trace: "retain-on-failure" },
  projects: [
    { name: "desktop", use: { browserName: "chromium", viewport: { width: 1440, height: 900 } } },
    { name: "mobile", use: { browserName: "chromium", viewport: { width: 375, height: 812 }, isMobile: true, hasTouch: true } },
  ],
  webServer: [fixture(8443, 8444, false), fixture(8445, 8446, true)],
});
