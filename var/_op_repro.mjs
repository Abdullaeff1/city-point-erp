import { chromium } from "playwright";
import fs from "node:fs";
const BASE = "http://localhost:3001";
const OUT = "artifacts/accountant-3001";
fs.mkdirSync(OUT, { recursive: true });
const mode = process.argv[2] || "repro";
const pw = process.env.ACCT_PW;
// Azerbaijani literals as escapes (shell-encoding safe).
const T_DASH = "Maliyy\u0259 paneli";
const T_QUEUE = "T\u0259sdiql\u0259nmi\u015f al\u0131\u015flar";
const T_NOTIF = "Bildiri\u015fl\u0259r";
const T_HOME = "\u018fsas";
const browser = await chromium.launch({ channel: "msedge", headless: true });
const ctx = await browser.newContext({ viewport: { width: 1360, height: 900 }, locale: "az-AZ" });
const page = await ctx.newPage();
const chain = [];
page.on("response", (r) => {
  if (r.request().resourceType() === "document") chain.push(`${r.status()} ${r.url().replace(BASE, "")}`);
});
const cons = [];
page.on("console", (m) => { if (["error", "warning"].includes(m.type())) cons.push(`${m.type()}: ${m.text().slice(0, 160)}`); });
page.on("pageerror", (e) => cons.push("pageerror: " + String(e).slice(0, 160)));
const heading = async () => (await page.locator("h1").first().innerText().catch(() => "(h1 yoxdur)")).trim();
const shot = (n) => page.screenshot({ path: `${OUT}/${n}.png`, fullPage: false });
const rep = async (label) => {
  const nav = (await page.locator(".cp-nav").count()) ? "nav var" : "nav yoxdur";
  const body = (await page.locator("body").innerText()).replace(/\s+/g, " ").slice(0, 120);
  console.log(`## ${label}: url=${page.url().replace(BASE, "")} h1="${await heading()}" ${nav} body="${body}"`);
};
const ok = (c, m) => { console.log(`${c ? "PASS" : "FAIL"} ${m}`); if (!c) process.exitCode = 1; };
try {
  await page.goto(`${BASE}/login/`);
  await page.fill('input[name="email"]', "accountant@citypoint.az");
  await page.fill('input[name="password"]', pw);
  await page.click('button[type="submit"]');
  await page.waitForLoadState("networkidle");
  console.log("## redirect chain:", chain.join(" -> "));
  await rep("after login");
  if (mode === "repro") {
    chain.length = 0;
    await page.goto(`${BASE}/finance/`);
    console.log("## /finance/ chain:", chain.join(" -> "));
    await rep("/finance/ direct");
  } else {
    ok(page.url() === `${BASE}/finance/`, `landing is /finance/ (${page.url()})`);
    ok((await heading()) === T_DASH, `heading ${await heading()}`);
    ok((await page.locator(".cp-nav").count()) === 1, "Accountant navigation visible");
    ok((await page.locator("a.cp-card-link").count()) > 0, "dashboard cards rendered");
    await shot("01-dashboard");
    await page.locator("a.cp-card-link", { hasText: T_QUEUE }).click();
    await page.waitForLoadState("networkidle");
    ok(page.url().includes("/finance/approved-purchases/"), `queue opened (${page.url().replace(BASE, "")})`);
    ok((await heading()) === T_QUEUE, "queue heading");
    const first = page.locator("table.cp-table tbody tr a strong").first();
    const hasPurchase = (await first.count()) > 0;
    console.log(`## queue rows=${await page.locator("table.cp-table tbody tr").count()} hasPurchase=${hasPurchase}`);
    await shot("02-queue");
    if (hasPurchase) {
      await first.click();
      await page.waitForLoadState("networkidle");
      console.log("## detail url", page.url().replace(BASE, ""), "h1", await heading());
      await page.locator("a.cp-portal-back").first().click();
      await page.waitForLoadState("networkidle");
      console.log("## after Geri url", page.url().replace(BASE, ""));
      ok(page.url().includes("/finance/approved-purchases/") && !/approved-purchases\/PR-/.test(page.url()), "Geri returned to queue");
    }
    await page.locator(".cp-nav a", { hasText: T_NOTIF }).click();
    await page.waitForLoadState("networkidle");
    ok(page.url().includes("/finance/notifications/"), `notifications opened (${page.url().replace(BASE, "")})`);
    ok((await heading()) === T_NOTIF, "notifications heading");
    await shot("03-notifications");
    await page.locator(".cp-nav a", { hasText: T_HOME }).first().click();
    await page.waitForLoadState("networkidle");
    await page.reload();
    await page.waitForLoadState("networkidle");
    ok(page.url() === `${BASE}/finance/` && (await heading()) === T_DASH, `dashboard after refresh (${page.url()})`);
    ok((await page.locator(".cp-nav").count()) === 1, "navigation still visible after refresh");
  }
  console.log("## console:", cons.join(" | ") || "(bo\u015f)");
} finally {
  await browser.close();
}
