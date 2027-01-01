const { test, expect } = require("@playwright/test");

for (const market of ["lease", "buy"]) {
  const pagePath = market === "lease" ? "/" : "/buy";

  test(`${market} popup links to PropOpen only for a matched parcel`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.route("**/analytics/script.js?*", (route) => route.fulfill({
      contentType: "application/javascript",
      body: "window.analyticsEvents = []; window.rybbit = { event: (...args) => window.analyticsEvents.push(args) };",
    }));
    const events = (name) => page.evaluate((eventName) =>
      window.analyticsEvents.filter(([name]) => name === eventName).map(([, properties]) => properties), name);
    const subtype = market === "lease" ? "Studio" : "Condominium";
    const eventProperties = { page: market, schema_version: 2, property_type: market === "lease" ? "apartment" : "condo" };
    let requests = 0;
    await page.route(`**/api/${market}/listing-details/*`, async (route) => {
      const response = await route.fetch();
      const details = await response.json();
      await route.fulfill({
        json: {
          ...details,
          subtype,
          assessor_ain: ++requests === 1 ? "0123456789" : null,
          lahd_property_summary: { jurisdiction_in_scope: false },
        },
      });
    });
    await page.goto(pagePath, { waitUntil: "domcontentloaded" });
    const rows = page.locator(`[data-results-panel="${market}"] .results-row`);
    await expect(rows.first()).toBeVisible({ timeout: 30_000 });
    await rows.first().click();
    const popup = page.locator(".leaflet-popup");
    const recordsRow = popup.locator(".property-row").filter({ hasText: "Property records" });
    const link = recordsRow.getByRole("link", { name: "View on PropOpen" });
    await expect(recordsRow).toHaveCSS("justify-content", "space-between");
    await expect(recordsRow).toHaveCSS("padding", "8px");
    await expect(link).toHaveAttribute("href", "https://propopen.net/property/0123456789");
    await expect(link).toHaveAttribute("target", "_blank");
    await expect(link).toHaveAttribute("referrerpolicy", "origin");
    await expect.poll(() => events("Property Records Link Shown")).toEqual([eventProperties]);
    await link.evaluate((element) => {
      for (const name of ["click", "auxclick", "contextmenu"]) {
        element.addEventListener(name, (event) => event.preventDefault());
      }
    });
    await link.click({ button: "right" });
    await link.click({ button: "middle" });
    await link.press("Enter");
    await expect.poll(() => events("Property Records Link Clicked")).toEqual([
      { ...eventProperties, activation: "middle" },
      { ...eventProperties, activation: "primary" },
    ]);
    expect(await events("Listing Link Clicked")).toEqual([]);
    await popup.locator(".leaflet-popup-close-button").click();
    await expect(popup).toHaveCount(0);
    await rows.nth(1).click();
    await expect(popup).toContainText("Listing ID (MLS#)");
    await expect(link).toHaveCount(0);
    expect(await events("Property Records Link Shown")).toEqual([eventProperties]);
  });

  test(`${market} popup shows loading, handles failure, and retries on reopen`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    let pending;
    let requests = 0;
    await page.route(`**/api/${market}/listing-details/*`, (route) => {
      requests++;
      if (requests === 1) pending = route;
      else return route.continue();
    });
    await page.goto(pagePath, { waitUntil: "domcontentloaded" });
    const row = page.locator(`[data-results-panel="${market}"] .results-row`).first();
    await expect(row).toBeVisible({ timeout: 30_000 });
    const mls = await row.getAttribute("data-mls");
    await row.click();
    const popup = page.locator(".leaflet-popup");
    await expect(popup).toContainText("Loading listing details...");
    await expect(popup).toContainText(mls);
    await expect.poll(() => Boolean(pending)).toBe(true);
    await pending.fulfill({ status: 503, json: { error: "Temporary test failure" } });
    await expect(popup).toContainText("Could not load listing details right now.");
    await expect(popup).toContainText(mls);
    await popup.locator(".leaflet-popup-close-button").click();
    await expect(popup).toHaveCount(0);
    await row.click();
    await expect(popup).toContainText("Listing ID (MLS#)");
    await expect(popup).not.toContainText("Loading listing details...");
    await expect(popup).not.toContainText("Could not load listing details right now.");
    expect(requests).toBe(2);
  });

  test(`${market} a delayed earlier response does not replace the selected listing`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    let firstRequest;
    let firstResponse;
    await page.route(`**/api/${market}/listing-details/*`, async (route) => {
      const response = await route.fetch();
      const details = await response.json();
      if (!firstRequest) {
        firstRequest = route;
        firstResponse = { ...details, full_street_address: "FIRST DELAYED LISTING" };
      } else {
        await route.fulfill({ json: { ...details, full_street_address: "SECOND SELECTED LISTING" } });
      }
    });
    await page.goto(pagePath, { waitUntil: "domcontentloaded" });
    const rows = page.locator(`[data-results-panel="${market}"] .results-row`);
    await expect(rows.nth(1)).toBeVisible({ timeout: 30_000 });
    await rows.first().click();
    await expect(page.locator(".leaflet-popup")).toContainText("Loading listing details...");
    await expect.poll(() => Boolean(firstRequest)).toBe(true);
    await rows.nth(1).click();
    await expect(page.locator(".leaflet-popup")).toHaveCount(1);
    await expect(page.locator(".leaflet-popup")).toContainText(/second selected listing/i);
    const finished = page.waitForEvent("requestfinished", (request) => request.url() === firstRequest.request().url());
    await firstRequest.fulfill({ json: firstResponse });
    await finished;
    // Let the earlier fetch promise update its popup, if it incorrectly still owns one.
    await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    await expect(page.locator(".leaflet-popup")).toHaveCount(1);
    await expect(page.locator(".leaflet-popup")).toContainText(/second selected listing/i);
    await expect(page.locator(".leaflet-popup")).not.toContainText(/first delayed listing/i);
  });
}

for (const market of ["lease", "buy"]) {
  test(`${market} cold marker popup survives source removal during detail autopan`, async ({ page }) => {
    await page.setViewportSize({ width: 1680, height: 1050 });
    let pending;
    await page.route(`**/api/${market}/listing-details/*`, route => { pending = route; });
    await page.goto(market === "lease" ? "/" : "/buy", { waitUntil: "domcontentloaded" });
    await expect(page.locator('.results-row').first()).toBeVisible({ timeout: 30_000 });
    await page.waitForFunction(() => window.larentals?.map && window.dash_props?.module?.on_each_feature);
    await page.evaluate(() => {
      const map = window.larentals.map;
      map.stop();
      const point = map.getCenter();
      const marker = L.marker(point, { zIndexOffset: 10000, icon: L.divIcon({ html: '<button id="cold-marker">Cold listing</button>' }) }).addTo(map);
      window.dash_props.module.on_each_feature({ properties: { mls_number: "COLD-MLS", subtype: "Condominium", list_price: 1695 } }, marker);
      window.coldMarker = marker;
    });
    await page.locator("#cold-marker").click();
    await expect(page.locator(".leaflet-popup")).toContainText("Loading listing details...");
    await expect.poll(() => Boolean(pending)).toBe(true);
    await page.evaluate(() => {
      const map = window.larentals.map;
      // Clustering can replace the clicked marker when the larger popup pans the map.
      map.once("autopanstart", () => map.removeLayer(window.coldMarker));
    });
    await pending.fulfill({ json: { mls_number: "COLD-MLS", full_street_address: "Cold listing survives", list_price: 1695 } });
    await expect(page.locator(".leaflet-popup")).toContainText("Cold Listing Survives");
    await expect.poll(() => page.evaluate(() => !window.larentals.map.hasLayer(window.coldMarker))).toBe(true);
    await expect.poll(() => page.evaluate(() => {
      const map = window.larentals.map;
      return !!map._popup && map.hasLayer(map._popup);
    })).toBe(true);
    await expect(page.locator(".leaflet-popup")).toBeVisible();
  });
}

for (const market of ["lease", "buy"]) {
  test(`${market} cluster clicks zoom without opening an unknown listing popup`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const detailRequests = [];
    page.on("request", request => {
      if (request.url().includes("/listing-details/")) detailRequests.push(request.url());
    });
    await page.goto(market === "lease" ? "/" : "/buy", { waitUntil: "domcontentloaded" });
    await expect(page.locator(".results-row").first()).toBeVisible({ timeout: 30_000 });
    const clusters = page.locator(".marker-cluster [data-cluster-id]");
    await expect(clusters.first()).toBeVisible();
    for (let click = 0; click < 3; click++) {
      const zoom = await page.evaluate(() => window.larentals.map.getZoom());
      // Pick a cluster whose center is exposed; panning can put the first DOM
      // marker behind a map control even though Leaflet still renders it.
      await page.waitForFunction(() => {
        const map = window.larentals.map;
        if (map._animatingZoom || map._panAnim?._inProgress) return false;
        const cluster = [...document.querySelectorAll('.marker-cluster [data-cluster-id]')]
          .find(element => {
            const box = element.getBoundingClientRect();
            return document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2)
              ?.closest('[data-cluster-id]') === element;
          });
        if (!cluster) return false;
        cluster.click();
        return true;
      });
      await expect.poll(() => page.evaluate(() => window.larentals.map.getZoom())).toBeGreaterThan(zoom);
      await expect(page.locator(".leaflet-popup")).toHaveCount(0);
      expect(detailRequests).toHaveLength(0);
    }
  });
}

test("LAHD case rows survive tab switches and drawer reopening", async ({ page }) => {
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.locator(".results-row").first()).toBeVisible({ timeout: 30000 });
  const drawer = page.locator("#lahd-records-drawer-content");
  for (let attempt = 0; attempt < 2; attempt++) {
    await page.evaluate(() => document.dispatchEvent(new CustomEvent("lahdrecordrequest", {
      detail: { apn: "2004010015", requestedAt: Date.now() },
    })));
    await expect(drawer.getByRole("tab", { name: /Cases/ })).toHaveAttribute("aria-selected", "true");
    await expect(drawer.locator(".ag-row:visible").first()).toBeVisible();
    await drawer.getByRole("tab", { name: /Code Violations/ }).click();
    await drawer.getByRole("tab", { name: /Cases/ }).click();
    await expect(drawer.locator(".ag-row:visible").first()).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(drawer).toBeHidden();
  }
});
