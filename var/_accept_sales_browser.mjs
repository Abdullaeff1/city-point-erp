import fs from "node:fs";
import { chromium } from "playwright";

const sec = JSON.parse(
  fs.readFileSync(
    new URL("./_accept_secrets.json", import.meta.url),
    "utf8",
  ),
);
const outDir =
  "c:/Users/saida/OneDrive/Documents/city point system/artifacts/website-crm-e2e";

const browser = await chromium.launch({ headless: true });
const page = await browser.newPage();
await page.goto("http://127.0.0.1:3012/login/");
await page.locator('input[name="username"]').fill("sales-accept");
await page.locator('input[name="password"]').fill(sec.SALES_PASS);
await page.locator('button[type="submit"], input[type="submit"]').first().click();
await page.waitForTimeout(1500);
await page.goto("http://127.0.0.1:3012/erp/alerts/");
await page.waitForTimeout(800);
const link = page.getByRole("link", { name: /Yeni lid: Sintetik/i });
const hasLink = (await link.count()) > 0;
if (hasLink) await link.first().click();
else await page.goto("http://127.0.0.1:3012/erp/crm/leads/1/");
await page.waitForURL(/crm\/leads\/1/);
await page.screenshot({
  path: `${outDir}/11-sales-lead-detail-pass.png`,
  fullPage: true,
});
const body = await page.locator("body").innerText();
const checks = {
  hasLink,
  yeni: /\bYeni\b/i.test(body),
  unreviewed: /Qiymətləndirilməyib/i.test(body),
  team: body.includes("6–15") || body.includes("6-15"),
  owner: /Məsul/i.test(body) && /Satış|Sınaq/i.test(body),
  website: /Vebsayt/i.test(body),
  viewing: /Baxış istəyi \(təsdiqlənməyib\)/i.test(body),
  company: body.includes("Sintetik Qəbul MMC"),
  pipelineHiddenForNew: !/İşlənilir/.test(
    await page.locator(".crm-profile-header").innerText(),
  ),
};
await page.locator('input[name="company_name"]').fill(
  "Sintetik Qəbul MMC — Satış Düzəlişi",
);
await page.locator('select[name="qualification"]').selectOption("potential");
await page.getByRole("button", { name: "Yadda saxla" }).click();
await page.waitForTimeout(1000);
const after = await page.locator('input[name="company_name"]').inputValue();
await page.screenshot({
  path: `${outDir}/12-sales-after-edit.png`,
  fullPage: true,
});
fs.writeFileSync(
  new URL("./_accept_sales_result.json", import.meta.url),
  JSON.stringify({ checks, after }, null, 2),
);
await browser.close();
console.log(JSON.stringify({ checks, after }));
