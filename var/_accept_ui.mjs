// Isolated acceptance driver. Base URL is the acceptance server, never :3001.
import { chromium } from "playwright";
import fs from "node:fs";

const BASE = "http://localhost:3011";
const OUT = "artifacts/approved-purchases";
fs.mkdirSync(OUT, { recursive: true });
const phase = process.argv[2];
const arg = process.argv.slice(3);

const browser = await chromium.launch({ channel: "msedge", headless: true });
const sessions = {};
async function session(name, email) {
  if (sessions[name]) return sessions[name];
  const ctx = await browser.newContext({ viewport: { width: 1360, height: 900 }, locale: "az-AZ" });
  const page = await ctx.newPage();
  await page.goto(`${BASE}/login/`);
  await page.fill('input[name="email"]', email);
  await page.fill('input[name="password"]', "accept123");
  await page.click('button[type="submit"]:has-text("Daxil ol")');
  await page.waitForLoadState("networkidle");
  sessions[name] = page;
  return page;
}
const supplyP = () => session("supply", "supply@accept.az");
const mgmtP = () => session("mgmt", "mgmt@accept.az");
const acct1P = () => session("acct1", "acct1@accept.az");
const acct2P = () => session("acct2", "acct2@accept.az");
const shot = (page, name) => page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true });
const text = async (page) => (await page.locator("main").innerText()).replace(/\s+/g, " ");
const flash = async (page) => (await page.locator(".cp-content ul li").allInnerTexts()).join(" | ");
function log(k, v) { console.log(`## ${k}: ${v}`); }
function expect(cond, msg) { console.log(`${cond ? "PASS" : "FAIL"} ${msg}`); if (!cond) process.exitCode = 1; }

try {
  if (phase === "1") {
    // Accountant before approval: historical purchase listed, main PR absent.
    const a1 = await acct1P();
    await a1.goto(`${BASE}/finance/approved-purchases/`);
    let t = await text(a1);
    expect(!t.includes("PR-1001"), "PR-1001 not listed before Management approval");
    expect(t.includes("PR-1003"), "historical PR-1003 (already issued PO) is listed");
    await shot(a1, "01-accountant-queue-before-approval");

    // Supply submits awards to Management.
    const s = await supplyP();
    await s.goto(`${BASE}/erp/procurement/rfqs/RFQ-1001/`);
    await s.click('button:has-text("Mükafatlardan PO yarat")');
    await s.waitForLoadState("networkidle");
    log("supply flash", await flash(s));
    await shot(s, "02-supply-escalated");

    // Management approves the single 150 AZN commitment.
    const m = await mgmtP();
    await m.goto(`${BASE}/erp/approvals/`);
    await shot(m, "03-management-approvals");
    const row = m.locator("tr", { hasText: "PR-1001" }).first();
    expect((await row.count()) === 1, "Management sees the PR-1001 commitment");
    log("mgmt row", (await row.innerText()).replace(/\s+/g, " "));
    await row.locator('button:has-text("Təsdiq")').first().click();
    await m.waitForLoadState("networkidle");
    log("mgmt flash", await flash(m));
    await shot(m, "04-management-approved");

    // Both Accountants: dashboard card + notification → exact purchase.
    for (const [nm, P] of [["acct1", acct1P], ["acct2", acct2P]]) {
      const p = await P();
      await p.goto(`${BASE}/finance/`);
      const card = p.locator("a.cp-card-link", { hasText: "Təsdiqlənmiş alışlar" });
      log(`${nm} dashboard card`, (await card.innerText()).replace(/\s+/g, " "));
      await shot(p, `05-${nm}-dashboard`);
      const link = p.locator("a", { hasText: "Təsdiqlənmiş alış: PR-1001" }).first();
      expect((await link.count()) === 1, `${nm}: notification links to PR-1001`);
      if (nm === "acct1") {
        await link.click();
        await p.waitForLoadState("networkidle");
        expect(p.url().endsWith("/finance/approved-purchases/PR-1001/"), `${nm}: notification opens the purchase (${p.url()})`);
        t = await text(p);
        expect(t.includes("150,00 AZN"), "approved total 150,00 AZN");
        expect(t.includes("Təchizatçı A") && t.includes("Təchizatçı B"), "both suppliers shown");
        expect(t.includes("Sifariş gözlənilir"), "next action 'Sifariş gözlənilir'");
        expect(t.includes("Faktura yoxdur"), "no invoice yet");
        await shot(p, "06-acct1-detail-before-po");
      }
    }
  }

  if (phase === "2") {
    // Supply issues both POs.
    const s = await supplyP();
    await s.goto(`${BASE}/erp/procurement/rfqs/RFQ-1001/`);
    await s.click('button:has-text("Mükafatlardan PO yarat")');
    await s.waitForLoadState("networkidle");
    log("supply flash", await flash(s));
    await shot(s, "07-supply-pos-issued");
  }

  if (phase === "3") {
    const [poA, lineA] = arg; // PO code of supplier A, its line id
    const s = await supplyP();
    await s.goto(`${BASE}/erp/procurement/pos/${poA}/`);
    await s.fill(`input[name="recv_qty_${lineA}"]`, "6");
    await s.click('button:has-text("Qismən qəbul et")');
    await s.waitForLoadState("networkidle");
    log("receive flash", await flash(s));
    await shot(s, "08-supply-received-6");
    const a1 = await acct1P();
    await a1.goto(`${BASE}/finance/approved-purchases/PR-1001/`);
    const t = await text(a1);
    expect(t.includes("Fakturanı daxil et"), "Accountant sees 'Fakturanı daxil et' after receipt");
    expect(t.includes("Mal qəbulu gözlənilir"), "Supply-owned 'Mal qəbulu gözlənilir' still listed");
    await shot(a1, "09-acct1-after-receipt");
  }

  if (phase === "4") {
    let holdUrl = process.env.HOLD_URL;
    const a1 = await acct1P();
    if (!holdUrl) {
    // Over-quantity invoice (10 of 6 received) → HOLD.
    await a1.goto(`${BASE}/finance/approved-purchases/PR-1001/`);
    await a1.locator('a:has-text("Fakturanı daxil et")').first().click();
    await a1.waitForLoadState("networkidle");
    log("invoice form url", a1.url());
    const sel = await a1.locator('select[name="supplier_party"]').evaluate((e) => e.selectedOptions[0].textContent);
    expect(sel.includes("Təchizatçı A"), `supplier preselected (${sel.trim()})`);
    expect((await a1.locator('input[name="selected_po_line"][checked], input[name="selected_po_line"]:checked').count()) >= 1, "PO line preselected");
    await a1.fill('input[name="supplier_invoice_no"]', "A-OVER-10");
    await a1.fill('input[name="qty_invoiced"]', "10");
    await a1.click('button:has-text("Yadda saxla")');
    await a1.waitForLoadState("networkidle");
    await a1.click('button:has-text("Yoxla / Match")');
    await a1.waitForLoadState("networkidle");
    var t = await text(a1);
    expect(/hold/i.test(t), "invoice is on HOLD");
    log("hold page flash+reason", (await flash(a1)) + " :: " + (await a1.locator(".cp-meta[style*=danger]").allInnerTexts()).join(" "));
    expect(!(await a1.locator('button:has-text("Öhdəlik üzrə ödəniş qeyd et")').count()), "no payment button on HOLD");
    await shot(a1, "10-acct1-hold-invoice");
    holdUrl = a1.url();
    // Queue reflects HOLD with next action 'Uyğunsuzluğu yoxla'.
    await a1.goto(`${BASE}/finance/approved-purchases/PR-1001/`);
    t = await text(a1);
    expect(t.includes("Uyğunsuzluğu yoxla"), "queue shows 'Uyğunsuzluğu yoxla'");
    expect(!t.includes("Ödənişi qeyd et"), "no 'Ödənişi qeyd et' while HOLD");
    await shot(a1, "11-acct1-queue-hold");
    }
    var t = t ?? "";
    // Resolve via supported workflow: void, enter valid 6-unit invoice.
    await a1.goto(holdUrl);
    await a1.click('button:has-text("Ləğv")');
    await a1.waitForLoadState("networkidle");
    log("void", (await text(a1)).slice(0, 120));
    await a1.goto(`${BASE}/finance/approved-purchases/PR-1001/`);
    await a1.locator('a:has-text("Fakturanı daxil et")').first().click();
    await a1.waitForLoadState("networkidle");
    await a1.fill('input[name="supplier_invoice_no"]', "A-OK-6");
    await a1.click('button:has-text("Yadda saxla")');
    await a1.waitForLoadState("networkidle");
    await a1.click('button:has-text("Yoxla / Match")');
    await a1.waitForLoadState("networkidle");
    await a1.click('button:has-text("AP tanı")');
    await a1.waitForLoadState("networkidle");
    t = await text(a1);
    expect(/recognized|tanınıb|Tanınıb/i.test(t), "valid 6-unit invoice recognized");
    log("recognized flash", await flash(a1));
    await shot(a1, "12-acct1-recognized");
    // Pay 40.
    await a1.fill('input[name="amount"]', "40");
    await a1.fill('input[name="paid_at"]', "2026-12-04");
    await a1.fill('input[name="reference"]', "BANK-40");
    await a1.click('button:has-text("Öhdəlik üzrə ödəniş qeyd et")');
    await a1.waitForLoadState("networkidle");
    log("pay flash", await flash(a1));
    await shot(a1, "13-acct1-paid-40");
    const payUrl = a1.url();
    // Retry same payment (same bank reference).
    await a1.fill('input[name="amount"]', "40");
    await a1.fill('input[name="paid_at"]', "2026-12-04");
    await a1.fill('input[name="reference"]', "BANK-40");
    await a1.click('button:has-text("Öhdəlik üzrə ödəniş qeyd et")');
    await a1.waitForLoadState("networkidle");
    log("retry flash", await flash(a1));
    await shot(a1, "14-acct1-payment-retry");
    // Reconcile in the queue.
    await a1.goto(`${BASE}/finance/approved-purchases/PR-1001/`);
    await a1.reload();
    t = await text(a1);
    log("purchase detail (PR-1001)", t.slice(0, 1800));
    await shot(a1, "15-acct1-detail-final");
    await a1.goto(`${BASE}/finance/approved-purchases/`);
    await shot(a1, "16-acct1-queue-final");
    log("queue text", (await text(a1)).slice(0, 900));
    // Notification read does not remove the purchase.
    await a1.goto(`${BASE}/finance/notifications/`);
    await a1.locator('form:has(input[name="id"]) button').first().click();
    await a1.waitForLoadState("networkidle");
    await shot(a1, "17-acct1-notification-read");
    await a1.goto(`${BASE}/finance/approved-purchases/?q=PR-1001`);
    expect((await text(a1)).includes("PR-1001"), "PR-1001 findable after notification read");
    await a1.goto(`${BASE}/finance/`);
    const card = await a1.locator("a.cp-card-link", { hasText: "Təsdiqlənmiş alışlar" }).innerText();
    log("dashboard card", card.replace(/\s+/g, " "));
    await a1.goto(`${BASE}/finance/approved-purchases/?status=open`);
    const rows = await a1.locator("table.cp-table tbody tr a strong").allInnerTexts();
    log("open queue rows", rows.join(","));
  }

  if (phase === "5") {
    // Access control through real sessions.
    const checks = [
      ["supply", "supply@accept.az"],
      ["mgmt", "mgmt@accept.az"],
      ["sales", "sales@accept.az"],
      ["admin", "admin@accept.az"],
    ];
    for (const [nm, email] of checks) {
      const p = await session(nm, email);
      for (const path of ["/finance/approved-purchases/", "/finance/approved-purchases/PR-1001/", "/finance/notifications/"]) {
        await p.goto(`${BASE}${path}`);
        const t = await p.locator("body").innerText();
        const allowed = p.url().includes("/finance/approved-purchases") || p.url().includes("/finance/notifications");
        expect(!allowed && !t.includes("Təsdiqlənən məbləğ"), `${nm} denied ${path} → ${p.url().replace(BASE, "")}`);
      }
    }
    const anon = await (await browser.newContext()).newPage();
    await anon.goto(`${BASE}/finance/approved-purchases/PR-1001/`);
    expect(anon.url().includes("/login"), `anonymous → login (${anon.url().replace(BASE, "")})`);
    const a1 = await acct1P();
    const r404 = await a1.goto(`${BASE}/finance/approved-purchases/PR-1002/`);
    expect(r404.status() === 404, "process-only PR-1002 detail → 404");
    await a1.goto(`${BASE}/finance/approved-purchases/?status=all`);
    const t = await text(a1);
    expect(!t.includes("PR-1002"), "process-only PR-1002 absent from queue");
    await a1.goto(`${BASE}/finance/approved-purchases/PR-1003/`);
    await shot(a1, "18-acct1-historical-detail");
    log("historical detail", (await text(a1)).slice(0, 900));
  }
} finally {
  await browser.close();
}
