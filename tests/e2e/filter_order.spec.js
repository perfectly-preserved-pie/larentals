const { test, expect } = require("@playwright/test");

test("desktop filters support keyboard, drag, and saved order", async ({ page }) => {
  await page.goto("/");
  const items = page.locator("#lease-options-accordion > .accordion-item");
  const grip = items.first().locator(".filter-order-grip");
  await expect(grip).toBeVisible();
  const firstId = await items.first().getAttribute("id");
  const first = page.locator("#" + firstId);
  const title = first.locator(".accordion-button");
  const expanded = await title.getAttribute("aria-expanded");

  await grip.press("Enter");
  await expect(first.getByRole("button", { name: "Move down" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(items.nth(1)).toHaveAttribute("id", firstId);
  await expect(title).toHaveAttribute("aria-expanded", expanded);

  await page.reload();
  await expect(items.nth(1)).toHaveAttribute("id", firstId);
  const reset = page.getByRole("button", { name: "Reset filter order" });
  await expect(page.locator(".listing-filters__heading")).toContainText("Search filtersReset filter order");
  await reset.click();
  await expect(reset).toBeDisabled();
  await expect(items.first()).toHaveAttribute("id", firstId);

  if (await title.getAttribute("aria-expanded") === "true") await title.click();
  const nextTitle = items.nth(1).locator(".accordion-button");
  await nextTitle.scrollIntoViewIfNeeded();
  const origin = await grip.boundingBox();
  const destination = await nextTitle.boundingBox();
  await page.mouse.move(origin.x + origin.width / 2, origin.y + origin.height / 2);
  await page.mouse.down();
  await page.mouse.move(destination.x + destination.width / 2, destination.y + destination.height / 2, { steps: 8 });
  await expect(page.locator(".filter-order-preview")).toContainText(await title.innerText());
  await expect(page.locator(".filter-order-drop-hint")).toHaveText("Drop after " + await nextTitle.innerText());
  await expect(items.nth(1)).toHaveClass(/filter-order-after/);
  await page.mouse.up();
  await expect(page.locator(".filter-order-preview")).toHaveCount(0);
  await expect(items.nth(1)).toHaveAttribute("id", firstId);
});

test.describe("phone filters", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, colorScheme: "dark" });

  test("the drawer supports tap controls for reordering", async ({ page }) => {
    await page.goto("/buy");
    await expect(page.locator("html")).toHaveAttribute("data-mantine-color-scheme", "dark");
    await page.locator("#buy-filter-open-button").tap();
    const items = page.locator("#buy-options-accordion > .accordion-item");
    const grip = items.first().locator(".filter-order-grip");
    await expect(grip).toBeVisible();
    const firstId = await items.first().getAttribute("id");
    await grip.tap();
    await items.first().getByRole("button", { name: "Move down" }).tap();
    await expect(items.nth(1)).toHaveAttribute("id", firstId);
    await page.getByRole("button", { name: "Reset filter order" }).tap();
    await expect(items.first()).toHaveAttribute("id", firstId);
  });
});
