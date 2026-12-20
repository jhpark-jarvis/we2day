import path from "node:path";
import { expect, type Locator, type Page, type Route, test } from "@playwright/test";

test.use({ serviceWorkers: "block", actionTimeout: 15_000 });

async function open(page: Page, url: string) {
  await page.goto(url);
  await page.waitForLoadState("networkidle");
}

async function geometry(target: Locator) {
  return target.evaluate((element) => {
    const rect = element.getBoundingClientRect();
    return { x: rect.x + scrollX, y: rect.y + scrollY, width: rect.width, height: rect.height };
  });
}

function unchanged(actual: Awaited<ReturnType<typeof geometry>>, expected: typeof actual) {
  for (const key of ["x", "y", "width", "height"] as const)
    expect(Math.abs(actual[key] - expected[key]), key).toBeLessThanOrEqual(1);
}

async function pause(page: Page, pattern: string, reply?: Parameters<Route["fulfill"]>[0]) {
  let release = () => {};
  let observed = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const started = new Promise<void>((resolve) => {
    observed = resolve;
  });
  const handler = async (route: Route) => {
    observed();
    await gate;
    if (reply) await route.fulfill(reply);
    else await route.continue();
  };
  await page.route(pattern, handler);
  return { started, release, remove: () => page.unroute(pattern, handler) };
}

test("calendar month changes show a spinner without a top bar", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, "/login");
  await page.getByLabel("아이디", { exact: true }).fill("member");
  await page.getByLabel("비밀번호", { exact: true }).fill("fixture-password");
  await page.getByRole("button", { name: "로그인", exact: true }).click();
  await expect(page).toHaveURL(/\/account$/);
  await open(page, "/couple");
  await page.getByRole("button", { name: "새 공간 만들기", exact: true }).click();
  await expect(page.getByRole("button", { name: "초대 코드 만들기", exact: true })).toBeVisible();
  const scripts = await pause(page, "**/_next/static/**/*.js*");
  const reads: string[] = [];
  const capture = (request: import("@playwright/test").Request) => {
    const url = new URL(request.url());
    if (url.pathname === "/api/meetings") reads.push(url.search);
  };
  page.on("request", capture);
  try {
    await page.goto("/?date=2026-10-24", { waitUntil: "commit" });
    await scripts.started;
    await expect.poll(() => reads).toEqual(["?month=2026-10"]);
    await expect(page.getByRole("button", { name: "만남 기록", exact: true })).toHaveCount(0);
  } finally {
    scripts.release();
  }
  await page.waitForLoadState("networkidle");
  await expect(page.getByRole("button", { name: "만남 기록", exact: true })).toBeVisible();
  expect(reads).toEqual(["?month=2026-10"]);
  page.off("request", capture);
  await scripts.remove();
  const appointments = await pause(page, "**/api/appointments?*");
  const meetings = await pause(page, "**/api/meetings?*");
  try {
    await page.getByRole("button", { name: "다음 달", exact: true }).click();
    await Promise.all([appointments.started, meetings.started]);
    const veil = page.locator(".loading-veil:visible").first();
    await expect(veil.locator(".loading-spinner")).toBeVisible();
    expect(await veil.evaluate((node) => getComputedStyle(node, "::before").content)).toMatch(
      /^(none|normal)$/,
    );
    const during = await geometry(page.locator(".calendar-workspace"));
    appointments.release();
    meetings.release();
    await expect(page.locator(".loading-veil:visible")).toHaveCount(0);
    unchanged(await geometry(page.locator(".calendar-workspace")), during);
  } finally {
    appointments.release();
    meetings.release();
    await appointments.remove();
    await meetings.remove();
  }
});

test("slow reads preserve content geometry, block stale edits and recover in both themes", async ({
  page,
}, info) => {
  test.setTimeout(300_000);
  await open(page, "/login");
  await page.getByLabel("아이디", { exact: true }).fill("audit");
  await page.getByLabel("비밀번호", { exact: true }).fill("fixture-password");
  await page.getByRole("button", { name: "로그인", exact: true }).click();
  await expect(page).toHaveURL(/\/account$/);
  await open(page, "/couple");
  await page.getByRole("button", { name: "새 공간 만들기", exact: true }).click();
  await expect(page.getByRole("button", { name: "초대 코드 만들기", exact: true })).toBeVisible();
  await open(page, "/memories");
  await page.getByRole("button", { name: "사진 업로드", exact: true }).click();
  await page.getByLabel("사진 선택").setInputFiles(path.resolve("public/demo/autumn.jpg"));
  await expect(page.getByRole("img", { name: "선택한 사진의 압축 미리보기" })).toBeVisible();
  await page.getByRole("button", { name: "둘의 사진으로 저장", exact: true }).click();
  await expect(page.getByText("1장 저장 완료")).toBeVisible();

  await page.setViewportSize({ width: 320, height: 640 });
  for (const theme of ["warm", "white", "pongni", "dumung", "sopoo", "kuku"]) {
    await page
      .context()
      .addCookies([{ name: "we2day-theme", value: theme, domain: "127.0.0.1", path: "/" }]);
    await open(page, "/memories");
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    await page.getByRole("button", { name: "기록 검색", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "기록 검색" });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("button", { name: "기록 검색 닫기" })).toBeInViewport();
    expect(
      await dialog.evaluate((node) => node.scrollWidth - node.clientWidth),
    ).toBeLessThanOrEqual(1);
    await page.goBack();
    await expect(dialog).not.toBeVisible();
    await expect(page).toHaveURL(/\/memories(?:\?|$)/);
    await page.goForward();
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "기록 검색 닫기" }).click();
    await expect(dialog).not.toBeVisible();
    await expect(page.getByRole("button", { name: "기록 검색", exact: true })).toBeFocused();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth - innerWidth),
    ).toBeLessThanOrEqual(1);
  }

  for (const [width, theme] of [
    [390, "warm"],
    [1280, "white"],
    [320, "white"],
  ] as const) {
    await page.setViewportSize({ width, height: 844 });
    await page
      .context()
      .addCookies([{ name: "we2day-theme", value: theme, domain: "127.0.0.1", path: "/" }]);
    await open(page, "/");
    const calendar = page.locator(".calendar-workspace");
    const agenda = page.getByRole("region", { name: "선택한 날짜의 약속" });
    const original = await geometry(calendar),
      agendaOriginal = await geometry(agenda);
    const flow = () =>
      page.locator("main > *").evaluateAll((nodes) =>
        nodes.map((n) => ({
          tag: n.tagName,
          cls: n.className,
          y: n.getBoundingClientRect().y + scrollY,
          h: n.getBoundingClientRect().height,
        })),
      );
    const flowBefore = await flow();
    const appointments = await pause(page, "**/api/appointments?*");
    const meetings = await pause(page, "**/api/meetings?*");
    try {
      await page.locator(".schedule-tools > summary").click();
      await page.getByRole("button", { name: "일정 새로고침", exact: true }).click();
      await Promise.all([appointments.started, meetings.started]);
      await expect(page.locator(".loading-veil:visible").first()).toBeVisible();
      expect(
        await page
          .locator(".loading-veil:visible")
          .first()
          .evaluate((node) => !!node.closest('[inert], [aria-busy="true"]')),
      ).toBe(false);
      await info.attach(`calendar-geometry-${width}`, {
        body: JSON.stringify({
          before: flowBefore,
          after: await flow(),
          original,
          current: await geometry(calendar),
        }),
        contentType: "application/json",
      });
      unchanged(await geometry(calendar), original);
      unchanged(await geometry(agenda), agendaOriginal);
      await page.screenshot({
        path: info.outputPath(`calendar-pending-${width}.png`),
        fullPage: true,
      });
    } finally {
      appointments.release();
      meetings.release();
    }
    await expect(page.locator(".loading-veil")).toHaveCount(0);
    unchanged(await geometry(calendar), original);
    unchanged(await geometry(agenda), agendaOriginal);
    await appointments.remove();
    await meetings.remove();

    if (width === 390) {
      await page.route("**/api/meetings?*", (request) =>
        request.fulfill({ status: 503, json: { error: "합성 만남 조회 실패" } }),
      );
      await page.locator(".schedule-tools > summary").click();
      await page.getByRole("button", { name: "일정 새로고침", exact: true }).click();
      await expect(page.locator(".loading-veil")).toHaveCount(0);
      await page.getByRole("button", { name: "만남 기록", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "만남 기록", exact: true });
      const meeting = dialog.locator(".meeting-day-editor");
      await expect(dialog.getByRole("alert")).toBeVisible();
      await expect(meeting.locator("xpath=ancestor::*[@inert]")).toHaveCount(1);
      await page.unroute("**/api/meetings?*");
      const unrelatedReads: string[] = [];
      const watchAppointments = (request: import("@playwright/test").Request) => {
        if (new URL(request.url()).pathname === "/api/appointments")
          unrelatedReads.push(request.url());
      };
      page.on("request", watchAppointments);
      const meetingRetry = await pause(page, "**/api/meetings?*");
      try {
        await dialog.getByRole("button", { name: "다시 불러오기" }).click();
        await meetingRetry.started;
        await expect(dialog.locator(".loading-veil")).toBeVisible();
        await expect(meeting.locator("xpath=ancestor::*[@inert]")).toHaveCount(1);
      } finally {
        meetingRetry.release();
      }
      await expect(dialog.locator(".loading-veil")).toHaveCount(0);
      await expect(dialog.getByRole("alert")).toHaveCount(0);
      await expect(meeting.locator("xpath=ancestor::*[@inert]")).toHaveCount(0);
      await meetingRetry.remove();
      page.off("request", watchAppointments);
      expect(unrelatedReads).toHaveLength(0);
      await dialog.getByRole("button", { name: "만남 기록 닫기" }).click();
      await expect(page.getByRole("button", { name: "만남 기록", exact: true })).toBeFocused();

      await page.route("**/api/appointments?*", (request) =>
        request.fulfill({ status: 503, json: { error: "합성 일정 조회 실패" } }),
      );
      await page.locator(".schedule-tools > summary").click();
      await page.getByRole("button", { name: "일정 새로고침", exact: true }).click();
      await expect(
        page.getByRole("alert").filter({ hasText: "합성 일정 조회 실패" }),
      ).toBeVisible();
      await expect(page.locator(".loading-veil")).toHaveCount(0);
      await page.unroute("**/api/appointments?*");
      const retryBox = await geometry(calendar);
      const retry = await pause(page, "**/api/appointments?*");
      try {
        await page.locator(".schedule-tools > summary").click();
        await page.getByRole("button", { name: "일정 새로고침", exact: true }).click();
        await retry.started;
        unchanged(await geometry(calendar), retryBox);
      } finally {
        retry.release();
      }
      await expect(page.getByRole("alert").filter({ hasText: "합성 일정 조회 실패" })).toHaveCount(
        0,
      );
      await expect(page.locator(".loading-veil")).toHaveCount(0);
      await retry.remove();
      await page.route("**/api/appointments?*", (route) => route.abort("failed"));
      const reloadMonth = async () => {
        await page.locator(".schedule-tools > summary").click();
        await page.getByRole("button", { name: "일정 새로고침", exact: true }).click();
      };
      await reloadMonth();
      const disconnected = page.getByRole("alert").filter({ hasText: "연결을 확인하고" });
      await expect(disconnected).toBeVisible();
      await page.unroute("**/api/appointments?*");
      await reloadMonth();
      await expect(disconnected).toHaveCount(0);
      await expect(page.locator(".loading-veil")).toHaveCount(0);
    }

    const monthReads: string[] = [];
    const countMonthReads = (request: import("@playwright/test").Request) => {
      const url = new URL(request.url());
      if (url.pathname === "/api/photos" && url.searchParams.has("month"))
        monthReads.push(url.search);
    };
    page.on("request", countMonthReads);
    await open(page, "/memories");
    const album = page.getByRole("region", { name: "날짜별 사진 앨범" });
    await expect(album.locator(".shared-photo-carousel article")).toHaveCount(1);
    if (width < 841) expect(monthReads).toHaveLength(0);
    else expect(monthReads.length).toBeGreaterThan(0);
    page.off("request", countMonthReads);
    const albumBox = await geometry(album);
    const photos = await pause(page, "**/api/photos?*");
    try {
      await album.getByLabel("사진 도구", { exact: true }).click();
      await album.getByRole("button", { name: "사진 새로고침", exact: true }).click();
      await photos.started;
      await expect(album.locator(".loading-results > .loading-veil")).toBeVisible();
      const spinner = await album
        .locator(".loading-results > .loading-veil > .loading-spinner")
        .boundingBox();
      expect(spinner).not.toBeNull();
      expect(spinner?.y).toBeGreaterThanOrEqual(0);
      expect((spinner?.y ?? 0) + (spinner?.height ?? 0)).toBeLessThanOrEqual(844);
      await expect(album.locator(".shared-photo-carousel article")).toHaveCount(1);
      unchanged(await geometry(album), albumBox);
      await page.screenshot({
        path: info.outputPath(`album-pending-${width}.png`),
        fullPage: true,
      });
    } finally {
      photos.release();
    }
    await expect(album.locator(".loading-results > .loading-veil")).toHaveCount(0);
    unchanged(await geometry(album), albumBox);
    await photos.remove();
    if (width === 390) {
      const refreshAlbum = async () => {
        await album.getByLabel("사진 도구", { exact: true }).click();
        await album.getByRole("button", { name: "사진 새로고침", exact: true }).click();
      };
      await page.route("**/api/photos?*", (route) =>
        route.fulfill({ json: { items: [{ id: "wrong-date", date: "1999-01-01" }] } }),
      );
      await refreshAlbum();
      await expect(album.getByRole("alert")).toContainText("목록을 새로고침");
      await page.unroute("**/api/photos?*");
      await refreshAlbum();
      await expect(album.getByRole("alert")).toHaveCount(0);
      await expect(album.locator(".shared-photo-carousel article")).toHaveCount(1);
    }

    // Changing date may replace actual results, but failed reads must never expose the old album as editable.
    await page.route("**/api/photos?month=2025-01", (route) =>
      route.fulfill({
        json: { month: "2025-01", days: [{ date: "2025-01-01", count: 1 }] },
      }),
    );
    await page.getByRole("button", { name: "앨범 날짜", exact: true }).click();
    await page.getByLabel("앨범 월", { exact: true }).fill("2025-01");
    await expect(
      page.getByRole("button", { name: "2025-01-01 · 사진 1장", exact: true }),
    ).toBeEnabled();
    const failure = await pause(page, "**/api/photos?date=2025-01-01", {
      status: 503,
      json: { error: "합성 조회 실패" },
    });
    try {
      await page.getByRole("button", { name: "2025-01-01 · 사진 1장", exact: true }).click();
      await failure.started;
      expect(
        await album.locator(".shared-photo-carousel").evaluate((node) => !!node.closest("[inert]")),
      ).toBe(true);
    } finally {
      failure.release();
    }
    await expect(album.getByRole("alert")).toHaveText("합성 조회 실패");
    await expect(album.locator(".loading-results > .loading-veil")).toHaveCount(0);
    await expect(album.locator(".shared-photo-carousel")).toBeHidden();
    await failure.remove();
    await page.unroute("**/api/photos?month=2025-01");
    await album.getByLabel("사진 도구", { exact: true }).click();
    await album.getByRole("button", { name: "사진 새로고침", exact: true }).click();
    await expect(album.getByText("아직 이 날의 사진이 없어요.", { exact: true })).toBeVisible();

    for (const [url, label, pattern] of [
      ["/questions/search", "질문 검색", "**/questions/search*"],
      ["/memories/search", "사진 검색", "**/memories/search*"],
      ["/memories/records", "기록 검색", "**/api/records/search"],
    ]) {
      await open(page, url);
      const selectStyles = await page.locator("main select").evaluateAll((nodes) =>
        nodes.map((node) => {
          const style = getComputedStyle(node);
          return {
            id: node.id,
            border: style.border,
            width: style.borderTopWidth,
            appearance: style.appearance,
            image: style.backgroundImage,
            parent: node.parentElement?.className,
            line: style.getPropertyValue("--line"),
            rootLine: getComputedStyle(document.documentElement).getPropertyValue("--line"),
            html: node.outerHTML,
          };
        }),
      );
      expect(
        selectStyles.every((style) => parseFloat(style.width) > 0),
        JSON.stringify(selectStyles),
      ).toBe(true);
      await page.getByRole("button", { name: label, exact: true }).click();
      await expect(page.locator(".loading-veil")).toHaveCount(0);
      await page.waitForLoadState("networkidle");
      const form = page.locator("main form"),
        formBox = await geometry(form);
      const region = page.locator("main .loading-region").first(),
        regionBox = await geometry(region);
      const query = await pause(page, pattern);
      try {
        await page.getByRole("button", { name: label, exact: true }).click();
        await query.started;
        await expect(region.locator(".loading-veil")).toBeVisible();
        unchanged(await geometry(form), formBox);
        unchanged(await geometry(region), regionBox);
      } finally {
        query.release();
      }
      await expect(region.locator(".loading-veil")).toHaveCount(0);
      unchanged(await geometry(form), formBox);
      await query.remove();
    }

    const config = await pause(page, "**/api/push/config", {
      json: { configured: false, public_key: null },
    });
    let settingsBox: Awaited<ReturnType<typeof geometry>>;
    try {
      await page.goto("/settings");
      await page.locator("summary").filter({ hasText: "푸시 알림" }).click();
      await config.started;
      const panel = page.getByRole("region", { name: "이 기기의 알림" });
      await expect(panel.locator(".loading-veil")).toBeVisible();
      settingsBox = await geometry(panel);
    } finally {
      config.release();
    }
    const panel = page.getByRole("region", { name: "이 기기의 알림" });
    await expect(panel.locator(".loading-veil")).toHaveCount(0);
    unchanged(await geometry(panel), settingsBox);
    await config.remove();
    await page.emulateMedia({ reducedMotion: "reduce" });
    const refreshConfig = await pause(page, "**/api/push/config", {
      json: { configured: false, public_key: null },
    });
    try {
      await panel.getByRole("button", { name: "알림 상태 다시 확인" }).click();
      await refreshConfig.started;
      expect(
        await panel
          .locator(".loading-spinner")
          .evaluate((node) => getComputedStyle(node).animationName),
      ).toBe("none");
      unchanged(await geometry(panel), settingsBox);
    } finally {
      refreshConfig.release();
    }
    await expect(panel.locator(".loading-veil")).toHaveCount(0);
    await refreshConfig.remove();
    await page.emulateMedia({ reducedMotion: "no-preference" });
  }
});
