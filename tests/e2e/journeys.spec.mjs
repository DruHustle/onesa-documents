import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

const PROVIDER_LOGOUT = "https://localhost:8445";
const FARMER = "/docs/smart-farmer/architecture/SYSTEM_OVERVIEW";
const LAPTOP = "/docs/operations/it/laptop-setup";
const FLIGHT = "/docs/drone/architecture/flight-control.mmd";

async function signIn(page, person, path = "/") {
  await page.goto(path);
  if (new URL(page.url()).port === "8443" || new URL(page.url()).port === "8445") {
    const link = page.getByRole("link", { name: "Sign in", exact: true });
    if (await link.count()) await link.click();
  }
  await page.getByRole("link", { name: new RegExp("^Continue as " + person) }).click();
  await page.waitForURL(url => url.port === "8443" || url.port === "8445");
}

// WCAG 2.2 AA, plus no sideways scrolling down to 375 px.
async function check(page) {
  const { violations } = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
  expect(violations.map(v => `${v.id}: ${v.nodes.map(n => n.target).join(", ")}`)).toEqual([]);
  // clientWidth, not innerWidth: mobile Chrome zooms out to fit overflow, which hides it from innerWidth.
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
}

test("first visit explains Internal Documents and offers sign-in", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1, name: "Your team’s know-how, on hand" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Sign in", exact: true })).toBeVisible();
  await check(page);
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
  await page.getByRole("link", { name: "How access works" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Help" })).toBeVisible();
  await expect(page.getByRole("heading", { level: 2, name: "Getting access" })).toBeVisible();
  await check(page);
});

test("a reader returns to a bookmark, searches in plain words and downloads a file", async ({ page }) => {
  await signIn(page, "reader", FARMER);
  await expect(page).toHaveURL(new RegExp(FARMER + "$"));
  await expect(page.getByRole("heading", { level: 1, name: "Smart Farmer system overview" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Breadcrumb" })).toHaveText(/Documents.*Engineering.*Smart Farmer/);
  // Markdown reads as a document: headings, tables and code, not raw symbols.
  await expect(page.getByRole("heading", { level: 2, name: "Components" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "Android 10 and later" })).toBeVisible();
  await expect(page.getByText("## Components")).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Edit", exact: true })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Attachments" })).toBeVisible();
  const download = page.waitForEvent("download");
  await page.getByRole("link", { name: "Smart Farmer context diagram.pdf" }).click();
  expect((await download).suggestedFilename()).toBe("Smart Farmer context diagram.pdf");
  await check(page);
  await page.getByRole("link", { name: "View plain text" }).click();
  await expect(page.getByText("## Components")).toBeVisible();
  await page.getByRole("link", { name: "View formatted" }).click();

  await page.goto("/docs/smart-logistics/architecture/DATA_MODEL");
  const outline = page.getByRole("navigation", { name: "On this page" });
  await outline.getByRole("link", { name: "Proof of delivery" }).click();
  await expect(page).toHaveURL(/#proof-of-delivery$/);
  await check(page);
  await page.goto("/docs/ai-platform/api/openapi.json");
  await expect(page.getByRole("navigation", { name: "Breadcrumb" })).toContainText("Onesa AI");
  await expect(page.getByText("JSON data")).toBeVisible();
  await check(page);

  await page.getByRole("navigation", { name: "Breadcrumb" }).getByRole("link", { name: "Engineering" }).click();
  await expect(page.getByRole("link", { name: "Engineering 5" })).toHaveAttribute("aria-current", "page");
  await expect(page.getByText("5 documents in Engineering shared with you")).toBeVisible();
  await page.getByRole("link", { name: "HR 2" }).click();
  await expect(page.getByRole("link", { name: "Remote work policy" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Smart Farmer system overview" })).toHaveCount(0);
  await check(page);
  await page.getByRole("link", { name: "Onesa Documents", exact: true }).click();
  await expect(page.getByText(/documents? shared with you/)).toBeVisible();
  await expect(page.getByRole("heading", { level: 2, name: "Engineering" })).toBeVisible();
  await check(page);
  // Long file names wrap instead of widening the page, in the list and on the document.
  await expect(page.getByRole("link", { name: "DOCUMENTATION_SECURITY_VERIFICATION.json" })).toBeVisible();
  await page.goto("/docs/operations/it/DOCUMENTATION_SECURITY_VERIFICATION.json");
  await expect(page.getByRole("heading", { level: 1, name: "DOCUMENTATION_SECURITY_VERIFICATION.json" })).toBeVisible();
  await check(page);
  await page.goBack();
  await page.getByRole("searchbox", { name: "Search documents" }).fill("restart line");
  await page.getByRole("button", { name: "Search" }).click();
  await expect(page.getByRole("status")).toHaveText(/1 document matches “restart line”/);
  await expect(page.getByRole("link", { name: "Production line restart runbook" })).toBeVisible();
  await page.getByRole("searchbox", { name: "Search documents" }).fill("receipt number");
  await page.getByRole("button", { name: "Search" }).click();
  await expect(page.getByRole("link", { name: "Smart Farmer system overview" })).toBeVisible();
  await page.getByRole("searchbox", { name: "Search documents" }).fill("submarine");
  await page.getByRole("button", { name: "Search" }).click();
  await expect(page.getByRole("status")).toHaveText("No matching documents for “submarine”.");
  await check(page);
  await page.getByRole("link", { name: "Show all documents" }).click();
  await expect(page.getByRole("link", { name: "Laptop setup checklist" })).toBeVisible();
});

test("an editor saves a draft, sees it confirmed and can continue it", async ({ page }) => {
  await signIn(page, "editor", LAPTOP);
  await page.getByRole("link", { name: "Edit", exact: true }).click();
  await expect(page).toHaveURL(/\/edit\/it-laptop$/);
  await expect(page.getByRole("heading", { level: 1, name: "Edit “Laptop setup checklist”" })).toBeVisible();
  await check(page);
  await page.getByRole("link", { name: "Cancel" }).click();
  await expect(page).toHaveURL(new RegExp(LAPTOP + "$"));
  await page.getByRole("link", { name: "Edit", exact: true }).click();
  const marker = "Saved by the e2e suite " + Date.now();
  await page.getByLabel("Document text").fill(marker);
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page).toHaveURL(new RegExp(LAPTOP + "\\?draft=saved$"));
  await expect(page.getByRole("status")).toContainText("Draft saved.");
  await check(page);
  await page.reload();
  await expect(page.getByRole("status")).toContainText("Draft saved.");
  await page.getByRole("link", { name: "Continue editing" }).click();
  await expect(page.getByLabel("Document text")).toHaveValue(marker);
  await page.getByRole("link", { name: "Start again from the published version" }).click();
  await expect(page.getByLabel("Document text")).toHaveValue(/# Laptop setup checklist/);
});

test("saving after the 5-minute session lapses renews sign-in and keeps every word", async ({ page, context }) => {
  // A 4-second token stands in for the production 300 seconds.
  await context.addCookies([{ name: "idp-ttl", value: "4", domain: "localhost", path: "/", secure: true }]);
  await signIn(page, "editor", FARMER);
  await page.getByRole("link", { name: "Edit", exact: true }).click();
  const marker = "Written slowly " + Date.now();
  await page.getByLabel("Document text").fill(marker);
  await page.waitForTimeout(5_000);
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page).toHaveURL(new RegExp(FARMER + "\\?draft=saved$"));
  await expect(page.getByRole("status")).toContainText("Draft saved.");
  await page.getByRole("link", { name: "Continue editing" }).click();
  await expect(page.getByLabel("Document text")).toHaveValue(marker);
  // Home renews too instead of looking signed out.
  await page.waitForTimeout(5_000);
  await page.goto("/");
  await expect(page.getByRole("searchbox", { name: "Search documents" })).toBeVisible();
});

test("access problems explain the next step", async ({ page, browser }) => {
  await page.goto("/no-such-page");
  await expect(page.getByRole("heading", { level: 1, name: "Page not found" })).toBeVisible();
  await check(page);

  await signIn(page, "newcomer");
  await expect(page.getByText("No documents are shared with you yet.")).toBeVisible();
  await check(page);
  await page.goto(FARMER);
  await expect(page.getByRole("heading", { level: 1, name: "Document unavailable" })).toBeVisible();
  await check(page);

  const waiting = await browser.newContext({ ignoreHTTPSErrors: true, viewport: page.viewportSize() });
  const pending = await waiting.newPage();
  await signIn(pending, "pending", "https://localhost:8443/");
  await expect(pending.getByRole("heading", { level: 1, name: "Internal Documents access requires approval" })).toBeVisible();
  await check(pending);
  await waiting.close();
});

for (const [name, origin, expected] of [
  ["local", "https://localhost:8443", "Other Onesa apps in this browser may still be signed in."],
  ["provider", PROVIDER_LOGOUT, null],
]) {
  test(`sign-out (${name}) lands on the signed-out page and asks for credentials again`, async ({ page }) => {
    await signIn(page, "reader", origin + "/");
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page).toHaveURL(origin + "/signed-out");
    await expect(page.getByRole("heading", { level: 1, name: "Signed out of Internal Documents" })).toBeVisible();
    if (expected) await expect(page.getByText(expected)).toBeVisible();
    else await expect(page.getByText("may still be signed in")).toHaveCount(0);
    await check(page);
    await page.goto(origin + "/api/documents");
    await expect(page.locator("body")).toContainText("Sign in");
    await page.goto(origin + "/signed-out");
    await page.getByRole("link", { name: "Sign in again" }).click();
    await expect(page.getByRole("heading", { name: "Choose a test person" })).toBeVisible();
  });
}

test("an administrator shares a document, then reviews and publishes a draft", async ({ page, browser }) => {
  // A colleague is found by email once they have signed in.
  const other = await browser.newContext({ ignoreHTTPSErrors: true });
  await signIn(await other.newPage(), "newcomer", "https://localhost:8443/");
  await other.close();

  await signIn(page, "admin", FLIGHT);
  await page.getByLabel("Colleague's work email").fill("newcomer@example.test");
  await page.getByLabel("Access").selectOption("read");
  await page.getByRole("button", { name: "Share", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Shared.");
  await expect(page.locator(".people")).toContainText("Nico Newcomer");
  await check(page);
  await page.getByRole("button", { name: "Remove Nico Newcomer" }).click();
  await expect(page.getByRole("status")).toContainText("Access removed.");
  await expect(page.locator(".people")).not.toContainText("Nico Newcomer");

  await page.getByRole("link", { name: "Edit", exact: true }).click();
  const marker = "%% reviewed " + Date.now();
  const text = await page.getByLabel("Document text").inputValue();
  await page.getByLabel("Document text").fill(text + "\n" + marker);
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page.getByRole("status")).toContainText("Draft saved.");
  await expect(page.getByText("1 draft of this document is waiting for review")).toBeVisible();

  await page.getByRole("link", { name: "Review drafts" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Drafts to review" })).toBeVisible();
  await check(page);
  await page.getByRole("link", { name: "Flight control sequence" }).click();
  await expect(page.locator(".diff")).toContainText(marker);
  await check(page);
  await page.getByRole("button", { name: "Publish this draft" }).click();
  await expect(page.getByRole("status")).toContainText("Published.");
  await page.goto(FLIGHT);
  await expect(page.locator("article")).toContainText(marker);
});
