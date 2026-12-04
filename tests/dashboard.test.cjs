/* Optional real-browser regressions. Runtime application dependencies remain Python's stdlib. */
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const path = require("node:path");
const { chromium } = require(process.env.FINANCE_PLAYWRIGHT_PATH || "playwright");

async function run() {
  const fixture = spawn(process.env.FINANCE_TEST_PYTHON || "python", ["-u", "tests/browser_fixture.py"],
    { cwd: path.join(__dirname, ".."), stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
  let fixtureError = "";
  fixture.stderr.on("data", chunk => { fixtureError += chunk; });
  const lines = createInterface({ input: fixture.stdout });
  const address = await Promise.race([
    once(lines, "line").then(([line]) => line),
    once(fixture, "exit").then(() => { throw new Error("Fixture exited: " + fixtureError); }),
  ]);
  let browser;
  try {
    browser = await chromium.launch({ headless: true,
      ...(process.env.FINANCE_BROWSER_CHANNEL ? { channel: process.env.FINANCE_BROWSER_CHANNEL } : {}) });
    const page = await browser.newPage({ viewport: { width: 1200, height: 900 } });
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.goto(address + "/#settings");
    const token = page.getByLabel("SimpleFIN setup token");
    await token.fill("synthetic-not-a-real-token");
    await page.setViewportSize({ width: 900, height: 700 });
    await page.waitForTimeout(200);
    assert.equal(await token.inputValue(), "synthetic-not-a-real-token", "resizing must retain the unsent token");
    assert.equal(await token.evaluate(node => node === document.activeElement), true, "resizing must retain input focus");

    const balance = page.locator('#balances input[name="chk"]');
    await balance.fill("987.65");
    await page.getByRole("tab", { name: "Budget", exact: true }).click();
    await page.locator("#settings-btn").click();
    assert.equal(await balance.inputValue(), "987.65", "tab changes must retain balance edits");
    assert.equal(await token.inputValue(), "synthetic-not-a-real-token", "token drafts stay in memory across tabs");
    assert.equal(await page.evaluate(() => JSON.stringify(localStorage).includes("synthetic-not-a-real-token")), false);
    await page.route("**/api/balances", route => route.fulfill({ status: 400, contentType: "application/json", body: '{"error":"Synthetic save failure"}' }));
    await page.getByRole("button", { name: "Save balances", exact: true }).click();
    await page.getByText("That did not save: Synthetic save failure", { exact: true }).waitFor();
    assert.equal(await balance.inputValue(), "987.65", "failed save must retain balance edits");
    await page.unroute("**/api/balances");

    await page.getByRole("tab", { name: "Budget", exact: true }).click();
    const limit = page.getByLabel("Monthly limit for Groceries", { exact: true });
    await limit.fill("250");
    await page.route("**/api/budget", route => route.fulfill({ status: 400, contentType: "application/json", body: '{"error":"Synthetic budget failure"}' }));
    await page.getByRole("button", { name: "Save limits", exact: true }).click();
    await page.getByText("That did not save: Synthetic budget failure", { exact: true }).waitFor();
    assert.equal(await limit.inputValue(), "250", "failed save must retain budget edits");
    assert.equal(await page.getByRole("button", { name: "Save limits", exact: true }).isEnabled(), true);
    await page.unroute("**/api/budget");

    // A configuration failure during POST must invalidate old data, without losing the unsaved draft.
    const invalidBudget = { status: 422, contentType: "application/json", body: JSON.stringify({
      code: "invalid_config", error: "Configuration error: budget.json: synthetic invalid limit" }) };
    await page.route("**/api/budget", route => route.fulfill(invalidBudget));
    await page.route("**/api/data", route => route.fulfill(invalidBudget));
    await page.getByRole("button", { name: "Save limits", exact: true }).click();
    await page.locator("#load-error").waitFor();
    assert.equal(await page.locator("#app").isVisible(), false, "POST configuration failure must hide stale financial data");
    assert.match(await page.locator("#load-error").innerText(), /Configuration error: budget\.json/);
    await page.unroute("**/api/budget");
    await page.unroute("**/api/data");
    await page.getByRole("button", { name: "Try again", exact: true }).click();
    await page.locator("#app").waitFor();
    assert.equal(await limit.inputValue(), "250", "configuration recovery must retain unsaved budget edits");
    await page.getByRole("button", { name: "Save limits", exact: true }).click();
    await page.waitForFunction(() => document.querySelector("#app").getAttribute("aria-busy") === "false");

    // An invalid configuration during a reload must remove the previous dashboard, including its verdict.
    await page.route("**/api/data", route => route.fulfill({ status: 422, contentType: "application/json",
      body: JSON.stringify({ code: "invalid_config", error: "Configuration error: balances.json: synthetic invalid balance" }) }));
    await page.locator("#settings-btn").click();
    await page.getByRole("button", { name: "Save balances", exact: true }).click();
    await page.locator("#load-error").waitFor();
    assert.equal(await page.locator("#app").isVisible(), false);
    assert.match(await page.locator("#load-error").innerText(), /Configuration error: balances\.json/);
    await page.unroute("**/api/data");
    await page.getByRole("button", { name: "Try again", exact: true }).click();
    await page.locator("#app").waitFor();

    // Incomplete-data and reserve fields remain compatible with the financial/configuration batches.
    const data = await page.evaluate(async () => (await fetch("/api/data")).json());
    data.health.data_quality = { status: "unknown", warnings: ["Synthetic missing card statement"] };
    data.health.actions = [];
    data.health.spend.periods[0].reserved_cents = 10000;
    data.health.spend.periods[0].available_cents -= 10000;
    await page.route("**/api/data", route => route.fulfill({ json: data }));
    await page.reload();
    await page.getByRole("tab", { name: "Today", exact: true }).click();
    await page.getByText("Synthetic missing card statement", { exact: false }).waitFor();
    assert.match(await page.locator("#avail-main").innerText(), /\$100\.00 reserved for unconfirmed card payments/);
    assert.doesNotMatch(await page.locator("#actions").innerText(), /You're caught up/);

    // Exercise the optional global forecast banner contract without requiring that feature.
    if (!await page.locator("#financial-warnings").count()) {
      assert.match(await page.locator("#bank-alert").innerText(), /Synthetic missing card statement/);
      await page.evaluate(() => {
        window.financialWarnings = () => ["Synthetic missing card statement"];
        const banner = document.createElement("div");
        banner.id = "financial-warnings";
        banner.textContent = "Synthetic missing card statement";
        document.getElementById("app").prepend(banner);
      });
    }
    await page.getByRole("tab", { name: "Budget", exact: true }).click();
    await page.getByRole("tab", { name: "Today", exact: true }).click();
    assert.equal(await page.getByText("Synthetic missing card statement", { exact: false }).count(), 1,
      "a warning displayed in the global banner must not be repeated in the Today bank notice");
    assert.deepEqual(errors, [], "the dashboard must not throw browser exceptions");
    console.log("Browser regressions passed: drafts, focus, failed saves, configuration recovery, warnings, reserves.");
  } finally {
    if (browser) await browser.close();
    lines.close();
    fixture.stdin.end("\n");
    await once(fixture, "exit");
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
