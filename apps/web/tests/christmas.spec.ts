import { expect, type Page, test } from "@playwright/test";
import { themes } from "../src/lib/theme";

test.use({ viewport: { width: 390, height: 844 }, reducedMotion: "no-preference" });

async function installed(page: Page) {
  await page.clock.install({ time: new Date("2026-12-31T14:59:00Z") });
  await page.addInitScript(() => Object.defineProperty(navigator, "standalone", { value: true }));
}

test("The greeting closes on its own and leaves the calendar usable", async ({ page }) => {
  await installed(page);
  await page.goto("/preview");
  await expect(page.locator(".winter-intro")).toBeVisible();
  await expect(page.locator(".winter-intro")).toHaveCount(0);
  await expect(page.locator(".winter-visit canvas")).toBeVisible();
  const day = page.locator('[data-date="2026-10-25"]');
  await day.click();
  await expect(day).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator(".winter-intro")).toHaveCount(0);
});

test("The menu and snow stay at the viewport bottom during a bottom pull", async ({ page }) => {
  await installed(page);
  await page.goto("/preview");
  const bar = page.locator(".app-navigation");
  const canvas = page.locator(".winter-visit canvas");
  await expect(canvas).toBeVisible({ timeout: 10000 });
  await expect(page.locator(".winter-intro")).toHaveCount(0);

  // Move the document past its normal end without relying on OS rubber-banding.
  await page.addStyleTag({ content: ".app-main{min-height:150vh} .app-shell{margin-bottom:72px}" });
  const gaps = () =>
    canvas.evaluate((el) => {
      const edge = el.closest(".winter-visit")?.getBoundingClientRect();
      const nav = el.closest("nav")?.getBoundingClientRect();
      if (!edge || !nav) throw new Error("Missing navigation edge");
      const field = el.getBoundingClientRect();
      return Math.max(
        Math.abs(innerHeight - nav.bottom),
        Math.abs(field.bottom - edge.bottom),
        field.top,
      );
    });
  for (const [width, height] of [
    [390, 844],
    [740, 360],
    [390, 844],
  ]) {
    await page.setViewportSize({ width, height });
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    await expect.poll(() => page.evaluate(() => scrollY)).toBeGreaterThan(0);
    await expect.poll(gaps).toBeLessThan(1);
    await bar.locator("a").first().click({ trial: true });
    await page.evaluate(() => window.scrollTo(0, 0));
    await expect.poll(gaps).toBeLessThan(1);
  }
});

test("The mobile menu reserves its full height for the last control", async ({ page }) => {
  await page.goto("/preview");
  const bar = page.locator(".app-navigation");
  await page.addStyleTag({
    content:
      ".app-navigation{padding-bottom:34px!important} .app-navigation a{font-size:20px!important}",
  });
  // Wait for the client to measure the menu before adding a synthetic field to the page.
  await expect
    .poll(
      () =>
        page.evaluate(() => document.documentElement.style.getPropertyValue("--mobile-nav-height")),
      { timeout: 10000 },
    )
    .not.toBe("");
  await page.locator("main").evaluate((el) => {
    const field = document.createElement("input");
    field.id = "last-field";
    field.style.display = "block";
    el.append(field);
  });
  const field = page.locator("#last-field");
  await field.focus();
  for (const width of [320, 840]) {
    await page.setViewportSize({ width, height: 568 });
    await expect(bar).toHaveCSS("position", "fixed");
    await expect
      .poll(() =>
        page.evaluate(() => {
          window.scrollTo(0, document.documentElement.scrollHeight);
          const last = document.querySelector("#last-field")?.getBoundingClientRect();
          const menu = document.querySelector(".app-navigation")?.getBoundingClientRect();
          return last && menu && menu.top >= last.bottom && Math.abs(menu.bottom - innerHeight) < 1;
        }),
      )
      .toBe(true);
    await field.click({ trial: true });
    await bar.locator("a").last().click({ trial: true });
  }
  await page.setViewportSize({ width: 1100, height: 820 });
  await expect(bar).toHaveCSS("position", "static");
});

test("Seasonal themes respect the page width, touch targets and device theme", async ({
  page,
  context,
  baseURL,
}) => {
  await installed(page);
  const colors = new Set<string>();
  for (const [i, theme] of themes.entries()) {
    const [width, height] = [
      [320, 568],
      [390, 844],
      [430, 932],
      [360, 740],
      [375, 812],
      [740, 360],
    ][i];
    await page.setViewportSize({ width, height });
    await context.addCookies([
      { name: "we2day-theme", value: theme.value, url: baseURL as string },
    ]);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto("/preview");
    const bounds = () =>
      page
        .locator(".calendar-day, .month-heading, .calendar-legend, .app-navigation a")
        .evaluateAll((els) =>
          els.map((el) => {
            const { x, y, width, height } = el.getBoundingClientRect();
            return [x, y, width, height];
          }),
        );
    await expect(page.locator(".calendar-day")).toHaveCount(31);
    await expect(page.locator(".winter-visit")).toHaveAttribute("data-paused", "true");
    const plain = await bounds();
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme.value);
    await expect(page.locator(".winter-visit")).toHaveAttribute("data-active", "true");
    expect(await bounds(), theme.value).toEqual(plain);
    await expect(page.locator(".winter-intro")).toHaveCount(0);
    await expect(page.locator(".app-navigation a")).toHaveCount(4);
    colors.add(await page.locator("body").evaluate((el) => getComputedStyle(el).backgroundColor));
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(
      true,
    );
    const snow = await page.locator(".winter-visit").boundingBox();
    const nav = await page.locator(".app-navigation").boundingBox();
    const link = await page.locator(".app-navigation a").first().boundingBox();
    expect(snow?.y).toBeGreaterThanOrEqual(nav?.y ?? 0);
    expect((snow?.y ?? 0) + (snow?.height ?? 0)).toBeLessThanOrEqual((link?.y ?? 0) + 0.5);
    await page.locator(".app-navigation a").last().click({ trial: true });
  }
  expect(colors.size).toBe(themes.length);
});

test("The regular browser, reduced motion and desktop skip both effects", async ({ page }) => {
  const layer = page.locator(".winter-visit");
  await page.goto("/preview");
  await expect(layer).toBeHidden();
  await page.emulateMedia({ reducedMotion: "reduce" });
  await installed(page);
  await page.goto("/preview");
  await expect(layer).toHaveAttribute("data-paused", "true");
  await expect(layer).toBeHidden();
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await expect(layer).toBeVisible();
  await expect(page.locator(".winter-intro")).toHaveCount(0);
  await page.setViewportSize({ width: 1200, height: 900 });
  await expect(layer).toBeHidden();
});

test("Navigation keeps the same snowfall without restarting the greeting", async ({
  page,
  baseURL,
}) => {
  await installed(page);
  await page
    .context()
    .addCookies([{ name: "we2day-theme", value: "pongni", url: baseURL as string }]);
  await page.goto("/preview");
  await expect(page.locator(".winter-visit")).toHaveAttribute("data-active", "true");
  await page.getByRole("button", { name: "크리스마스 인사 건너뛰기" }).click();
  await page.getByRole("link", { name: "함께", exact: true }).click();
  await expect(page).toHaveURL(/\/together$/);
  await expect(page.locator(".winter-visit canvas")).toBeVisible();
  await expect(page.locator(".winter-intro")).toHaveCount(0);
  await expect(page.locator("html")).toHaveAttribute("data-theme", "pongni");
  // Simulate the input and dialog states without submitting any application data.
  await page.evaluate(() => {
    const input = document.createElement("input");
    input.id = "winter-test";
    document.body.append(input);
    input.focus();
  });
  await expect(page.locator(".winter-visit")).toBeHidden();
  await page.locator("#winter-test").blur();
  await expect(page.locator(".winter-visit")).toBeVisible();
  await page.evaluate(() => {
    const dialog = document.createElement("dialog");
    document.body.append(dialog);
    dialog.showModal();
  });
  await expect(page.locator(".winter-visit")).toBeHidden();
  await page.keyboard.press("Escape");
  await expect(page.locator(".winter-visit")).toBeVisible();
});

test("Standalone cold start respects the KST end of the season", async ({ page }) => {
  await installed(page);
  await page.goto("/together");
  const layer = page.locator(".winter-visit");
  await expect(layer).toHaveAttribute("data-active", "true");
  await expect(layer).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator(".winter-intro")).toHaveCount(0);
  const palette = () => page.locator("body").evaluate((el) => getComputedStyle(el).backgroundColor);
  const festive = await palette();
  await page.clock.fastForward(61_000);
  await expect(layer).toHaveCount(0);
  expect(await palette()).not.toBe(festive);
  await expect(page.locator("html")).toHaveAttribute("data-theme", "warm");
  await page.clock.setFixedTime(new Date("2027-12-24T11:00:00Z"));
  await page.reload();
  await expect(layer).toHaveCount(0);
});

test("The installed app follows each saved theme through midnight without replacing the cookie", async ({
  browser,
  baseURL,
}) => {
  test.setTimeout(90000);
  const distinct = new Set<string>();
  for (const { value } of themes) {
    const context = await browser.newContext({
      baseURL,
      viewport: { width: 390, height: 844 },
      reducedMotion: "no-preference",
    });
    try {
      await context.addCookies([
        { name: "we2day-theme", value, url: baseURL as string, httpOnly: true },
      ]);
      const page = await context.newPage();
      await installed(page);
      await page.goto("/together");
      const html = page.locator("html");
      const layer = page.locator(".winter-visit");
      const color = () =>
        page.locator("body").evaluate((el) => getComputedStyle(el).backgroundColor);
      await expect(html).toHaveAttribute("data-theme", value);
      await expect(layer).toHaveAttribute("data-active", "true");
      distinct.add(await color());
      await page.clock.fastForward(61_000);
      await expect(layer).toHaveCount(0);
      const restored = await color();
      await expect(html).toHaveAttribute("data-theme", value);
      expect((await context.cookies()).find((c) => c.name === "we2day-theme")?.value).toBe(value);
      await page.reload();
      await expect(layer).toHaveCount(0);
      expect(await color()).toBe(restored);
      expect(distinct.has(restored)).toBe(false);
    } finally {
      await context.close();
    }
  }
  expect(distinct.size).toBe(themes.length);
});
