import { expect, type Page, test } from "@playwright/test";

// Keep page.route in control of simulated pagination and network failures.
test.use({ serviceWorkers: "block" });

test("photo reference search shares active photos and preserves conditions after network failure", async ({
  page,
  browser,
}, testInfo) => {
  test.setTimeout(180_000);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const partnerContext = await browser.newContext({
    serviceWorkers: "block",
    baseURL: "http://127.0.0.1:3100",
    viewport: { width: 390, height: 844 },
  });
  try {
    const partner = await partnerContext.newPage();
    for (const [view, username] of [
      [page, "member"],
      [partner, "partner"],
    ] as const) {
      await open(view, "/login");
      await view.getByLabel("아이디", { exact: true }).fill(username);
      await view.getByLabel("비밀번호", { exact: true }).fill("fixture-password");
      await view.getByRole("button", { name: "로그인", exact: true }).click();
      await expect(view).toHaveURL(/\/account$/);
      const name = username === "member" ? "가상 사진 작성자 가" : "가상 사진 작성자 나";
      await view.getByLabel("사용자 이름", { exact: true }).fill(name);
      await view.getByRole("button", { name: "이름 저장", exact: true }).click();
      await expect(view.locator(".detail-list").getByText(name, { exact: true })).toBeVisible();
    }
    await open(page, "/couple");
    await page.getByRole("button", { name: "새 공간 만들기", exact: true }).click();
    await page.getByRole("button", { name: "초대 코드 만들기", exact: true }).click();
    const code = await page.getByLabel("상대에게 전달할 코드").inputValue();
    await open(partner, "/couple");
    await partner.getByLabel("받은 초대 코드").fill(code);
    await partner.getByRole("button", { name: "초대 수락하기", exact: true }).click();
    await expect(partner.getByRole("status")).toContainText("두 사람이 연결되었어요");
    await open(page, "/memories");
    await page.getByRole("button", { name: "사진 업로드", exact: true }).click();
    const image = await page.evaluate(() => {
      const canvas = document.createElement("canvas");
      canvas.width = 1600;
      canvas.height = 1600;
      const context = canvas.getContext("2d");
      if (!context) throw new Error("Canvas unavailable");
      context.fillStyle = "#c9b095";
      context.fillRect(0, 0, 1600, 1600);
      context.fillStyle = "#a4553f";
      context.fillRect(80, 90, 160, 150);
      return canvas.toDataURL("image/jpeg").split(",")[1];
    });
    await page.getByLabel("만난 날짜").fill("2026-10-24");
    await page.getByLabel("사진 선택").setInputFiles(
      Array.from({ length: 6 }, (_, index) => ({
        name: index === 0 ? "synthetic-search.jpg" : `synthetic-extra-${index}.jpg`,
        mimeType: "image/jpeg",
        buffer: Buffer.from(image, "base64"),
      })),
    );
    for (let index = 1; index <= 6; index++) {
      await page
        .getByLabel(`${index}번째 사진`, { exact: true })
        .getByText("사진 정보·한마디", { exact: true })
        .click();
      await page
        .getByLabel(`${index}번째 사진의 한마디`)
        .fill(index === 1 ? "합성 산책 100%" : `추억 예시 ${index}`);
    }
    await page.getByRole("button", { name: "6장 함께 저장", exact: true }).click();
    await expect(page.getByText("6장 저장 완료")).toBeVisible({ timeout: 30_000 });
    const day = "/api/photos?date=2026-10-24";
    const first = await (await page.request.get(day)).json();
    const target = first.items[3].id;
    const link = `${day}&target=${target}`;
    const result = await partner.request.get(link);
    expect(result.status()).toBe(200);
    const located = await result.json();
    expect(located.offset).toBe(0);
    expect(located.total).toBe(6);
    expect(located.items.map((p: { id: string }) => p.id)).toEqual(
      first.items.map((p: { id: string }) => p.id),
    );
    expect((await page.request.get(link.replace("10-24", "10-23"))).status()).toBe(404);
    for (const bad of [`${link}&trash=true`, `${link}&after=${target}`, `${day}&target=bad`]) {
      expect((await page.request.get(bad)).status()).toBe(422);
    }
    await checkLaterPage(page);
    await checkLaterPage(page, true);
    for (const view of [page, partner]) {
      await open(view, "/memories/search");
      await view.getByText("상세 필터", { exact: true }).click();
      await view.getByLabel("시작 날짜", { exact: true }).fill("2026-10-01");
      await view.getByLabel("마지막 날짜", { exact: true }).fill("2026-10-31");
      await view.getByLabel("사진 한마디 검색어 (선택)").fill("100%");
      await view.getByRole("button", { name: "사진 검색", exact: true }).click();
      await expect(view.getByRole("region", { name: "사진 검색 결과" })).toContainText(
        "합성 산책 100%",
      );
      await expect(view.getByRole("img", { name: "합성 산책 100%" })).toBeVisible();
      expect(view.url()).toBe("http://127.0.0.1:3100/memories/search");
    }
    await expect
      .poll(() =>
        page
          .getByRole("img", { name: "합성 산책 100%" })
          .evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0),
      )
      .toBe(true);
    await page.getByText("상세 필터", { exact: true }).click();
    await page.getByLabel("사진 검색 항목", { exact: true }).selectOption("filename");
    await page.getByLabel("원래 파일명 검색어 (선택)").fill("SYNTHETIC-SEARCH");
    await page.getByLabel("올린 사람", { exact: true }).selectOption("mine");
    await page.getByRole("button", { name: "사진 검색", exact: true }).click();
    await expect(page.getByRole("region", { name: "사진 검색 결과" })).toContainText(
      "합성 산책 100%",
    );
    await page.getByText("휴대폰에서 원본 찾기", { exact: true }).click();
    await expect(page.locator(".photo-reference")).toContainText("가상 사진 작성자 가");
    await expect(page.locator(".photo-reference")).toContainText("synthetic-search.jpg");
    await expect(page.locator(".photo-reference")).toContainText("제공된 정보 없음");
    await partner.getByText("상세 필터", { exact: true }).click();
    await partner.getByLabel("올린 사람", { exact: true }).selectOption("mine");
    await partner.getByRole("button", { name: "사진 검색", exact: true }).click();
    await expect(partner.getByText("이 조건에 맞는 사진이 없어요.", { exact: true })).toBeVisible();
    await partner.getByText("상세 필터", { exact: true }).click();
    await partner.getByLabel("올린 사람", { exact: true }).selectOption("partner");
    await partner.getByRole("button", { name: "사진 검색", exact: true }).click();
    await expect(partner.getByRole("region", { name: "사진 검색 결과" })).toContainText(
      "합성 산책 100%",
    );
    await page.getByText("상세 필터", { exact: true }).click();
    await page.getByLabel("사진 검색 항목", { exact: true }).selectOption("caption");
    await page.getByLabel("사진 한마디 검색어 (선택)").fill("연결 실패 중 작성한 조건");
    await page.context().setOffline(true);
    await page.getByRole("button", { name: "사진 검색", exact: true }).click();
    await expect(
      page.getByRole("alert").filter({ hasText: "입력한 조건은 유지돼요" }),
    ).toBeVisible();
    await expect(page.getByLabel("사진 한마디 검색어 (선택)")).toHaveValue(
      "연결 실패 중 작성한 조건",
    );
    await expect(page.getByRole("region", { name: "사진 검색 결과" })).toContainText(
      "이전에 검색한 결과",
    );
    await page.context().setOffline(false);
    await page.getByRole("button", { name: "사진 검색", exact: true }).click();
    await expect(page.getByText("이 조건에 맞는 사진이 없어요.", { exact: true })).toBeVisible();
    await page.getByLabel("사진 한마디 검색어 (선택)").fill("%");
    await page.getByRole("button", { name: "사진 검색", exact: true }).click();
    await expect(page.getByRole("region", { name: "사진 검색 결과" })).toContainText(
      "합성 산책 100%",
    );
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true);
    await page.screenshot({
      path: testInfo.outputPath("photo-search-mobile.png"),
      fullPage: true,
      caret: "initial",
    });
    await page.getByLabel("사진 한마디 검색어 (선택)").fill("");
    await page.getByRole("button", { name: "사진 검색", exact: true }).click();
    await expect(page.locator(".photo-search-card img")).toHaveCount(6);
    for (const image of await page.locator(".photo-search-card img").all())
      await image.scrollIntoViewIfNeeded();
    await expect
      .poll(() =>
        page
          .locator(".photo-search-card img")
          .evaluateAll((images: HTMLImageElement[]) =>
            images.every((img) => img.complete && img.naturalWidth === 640),
          ),
      )
      .toBe(true);
    await page
      .getByRole("group", { name: "검색 대상" })
      .getByRole("button", { name: "월간 추억", exact: true })
      .click();
    await page.getByLabel("돌아볼 월", { exact: true }).fill("2026-10");
    await page.getByRole("button", { name: "이 달 보기", exact: true }).click();
    await expect(page.locator(".monthly-day-photos img")).toHaveCount(6);
    for (const image of await page.locator(".monthly-day-photos img").all())
      await image.scrollIntoViewIfNeeded();
    await expect
      .poll(() =>
        page
          .locator(".monthly-day-photos img")
          .evaluateAll((images: HTMLImageElement[]) =>
            images.every((img) => img.complete && img.naturalWidth === 640),
          ),
      )
      .toBe(true);
    await page.screenshot({
      path: testInfo.outputPath("monthly-thumbnails-mobile.png"),
      fullPage: true,
    });
    await page
      .getByRole("group", { name: "검색 대상" })
      .getByRole("button", { name: "사진", exact: true })
      .click();
    await page.getByRole("link", { name: "2026-10-24 앨범 보기", exact: true }).first().click();
    await expect(page).toHaveURL(/\/memories\?date=2026-10-24$/);
    await expect(page.getByRole("button", { name: "앨범 날짜", exact: true })).toContainText(
      "2026년 10월 24일",
    );
    await expect
      .poll(() =>
        page
          .locator(".shared-photo-card .photo-image-frame img")
          .first()
          .evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth === 640),
      )
      .toBe(true);
    const active = page.locator(".photo-slide:not([inert]) .album-photo-open img");
    const thumbnails = "**/api/photos/*/image?thumbnail=true";
    await page.route(thumbnails, (request) => request.fulfill({ status: 503 }));
    await page.reload();
    const retry = page
      .locator(".photo-slide:not([inert])")
      .getByRole("button", { name: "사진 다시 불러오기" });
    await expect(retry).toBeVisible();
    const src = await active.getAttribute("src");
    if (!src) throw new Error("Missing active thumbnail");
    const imageUrl = new URL(src, page.url()).href;
    await page.unroute(thumbnails);
    const success = page.waitForResponse(
      (response) => response.url() === imageUrl && response.ok(),
    );
    await retry.click();
    await success;
    await expect(retry).not.toBeVisible();
    await expect(active).toHaveAttribute("src", src);
    await expect
      .poll(() => active.evaluate((node: HTMLImageElement) => node.naturalWidth))
      .toBe(640);
    expect(errors).toEqual([]);
  } finally {
    await page.context().setOffline(false);
    await partnerContext.close();
  }
});

async function open(page: Page, url: string) {
  await page.waitForLoadState("networkidle");
  await page.goto(url);
  await page.waitForLoadState("networkidle");
}

// Use the real search result and its image, behind ten pages of other photos.
// No intermediate pages should cross the browser boundary.
async function checkLaterPage(page: Page, repeatCursor = false) {
  const url = "/api/photos?date=2026-10-24";
  const album = await (await page.request.get(url)).json();
  const target = album.items.find((p: { caption: string }) => p.caption === "합성 산책 100%");
  expect(target).toBeTruthy();
  const photos = Array.from({ length: 500 }, (_, i) => ({
    ...target,
    id: `33333333-3333-4333-8333-${String(i).padStart(12, "0")}`,
    caption: `앞 페이지 ${i}`,
  }));
  const previous = photos[475].id;
  const route = `**${url}*`;
  const calls: (string | null)[] = [];
  await open(page, "/memories?date=2026-10-23");
  const images = "**/api/photos/33333333-3333-4333-8333-*/image*";
  const thumb = await page.request.get(`/api/photos/${target.id}/image?thumbnail=true`);
  expect(thumb.ok()).toBeTruthy();
  await page.route(images, (request) => request.fulfill({ response: thumb }));
  await page.route(route, async (request) => {
    const query = new URL(request.request().url()).searchParams;
    const id = query.get("target");
    calls.push(id ?? query.get("after"));
    if (id === previous) {
      await request.fulfill({
        json: {
          items: photos.slice(451),
          offset: 451,
          total: 501,
          previous: photos[450].id,
          next_after: photos[499].id,
        },
      });
    } else if (id === target.id) {
      await request.fulfill({
        json: {
          items: [...photos.slice(476), target],
          offset: 476,
          total: 501,
          previous,
          next_after: repeatCursor ? target.id : null,
        },
      });
    } else {
      await request.fulfill({ json: { items: [target], next_after: target.id } });
    }
  });
  try {
    await page.getByRole("button", { name: "기록 검색", exact: true }).click();
    const search = page.getByRole("dialog", { name: "기록 검색" });
    await search.getByText("상세 필터", { exact: true }).click();
    await search.getByLabel("시작 날짜", { exact: true }).fill("2026-10-01");
    await search.getByLabel("마지막 날짜", { exact: true }).fill("2026-10-31");
    const query = search.getByLabel("사진 한마디 검색어 (선택)");
    await query.fill("100%");
    await search.getByRole("button", { name: "사진 검색", exact: true }).click();
    await search.locator(`[data-photo="${target.id}"]`).click();
    if (repeatCursor) {
      await page.getByRole("button", { name: "사진 더 보기", exact: true }).click();
      await expect(page.getByText("사진 목록이 변경됐어요. 새로고침해 주세요.")).toBeVisible();
      expect(calls).toEqual([target.id, target.id]);
      return;
    }
    await expect(page.locator(".album-current")).toContainText("501 / 501", { timeout: 15000 });
    const openPhoto = page
      .getByRole("button", { name: "사진 크게 보기", exact: true })
      .and(page.getByTitle(target.caption, { exact: true }));
    await expect(openPhoto).toBeFocused();
    await expect(openPhoto.locator("img")).toHaveAttribute("loading", "eager");
    await expect(openPhoto.locator("img")).toHaveAttribute("fetchpriority", "high");
    await expect(page.locator('.photo-slide[inert] img[fetchpriority="high"]')).toHaveCount(0);
    await openPhoto.click();
    await page.getByRole("button", { name: "사진 크게 보기 닫기" }).click();
    await expect(page.locator(".album-current")).toContainText(target.caption);
    await expect(openPhoto).toBeFocused();
    expect(calls).toEqual([target.id]);
    await page.getByRole("button", { name: "이전 사진 더 보기", exact: true }).click();
    await expect(page.locator(".album-current")).toContainText("476 / 501");
    expect(calls).toEqual([target.id, previous]);
    await page.goBack();
    await expect(search).toBeVisible();
    await expect(query).toHaveValue("100%");
    await search.getByRole("button", { name: "기록 검색 닫기" }).click();
    await expect(search).not.toBeVisible();
  } finally {
    await page.unroute(route);
    await page.unroute(images);
  }
}
