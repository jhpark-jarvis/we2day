import fs from "node:fs/promises";
import path from "node:path";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { confirmPlanAndReopen } from "./plan-confirmation";

const output = path.resolve("../../assets/screenshots");
const date = "2026-10-24";
test.use({ actionTimeout: 15_000 });

async function capture(page: Page, name: string, region?: Locator) {
  await expect(page.locator(".page-loading")).toHaveCount(0, { timeout: 30_000 });
  await expect(
    page.locator("main [aria-busy=true]:visible, main .loading-veil:visible"),
  ).toHaveCount(0, {
    timeout: 30_000,
  });
  await expect(page.locator("main").getByRole("alert")).toHaveCount(0);
  await page.evaluate(() => document.fonts.ready);
  // Inactive theme characters are hidden, lazy-loaded images.
  for (const img of await page.locator("img:visible").all()) {
    await expect
      .poll(() => img.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0))
      .toBe(true);
  }
  await expect(page.locator("main")).not.toContainText("fixture-password");
  await page.evaluate(() => window.scrollTo(0, 0));
  await (region || page).screenshot({
    path: path.join(output, name),
    animations: "disabled",
    caret: "hide",
  });
}

test("generate public screenshots using disposable synthetic records only", async ({
  browser,
  baseURL,
}) => {
  test.setTimeout(360_000);
  if (!baseURL || !["127.0.0.1", "localhost"].includes(new URL(baseURL).hostname)) {
    throw new Error("Screenshots require a local fixture server");
  }
  await fs.mkdir(output, { recursive: true });
  const context = await browser.newContext({
    baseURL,
    viewport: { width: 1280, height: 890 },
    locale: "ko-KR",
    timezoneId: "Asia/Seoul",
  });
  const partner = await browser.newContext({ baseURL });
  try {
    // Even optional browser integrations must not contact a live service for documentation.
    for (const current of [context, partner]) {
      await current.route("**/*", (route) => {
        const url = new URL(route.request().url());
        return ["127.0.0.1", "localhost"].includes(url.hostname) ? route.continue() : route.abort();
      });
    }
    const page = await context.newPage();
    const other = await partner.newPage();
    for (const [current, username] of [
      [page, "member"],
      [other, "partner"],
    ] as const) {
      await current.goto("/login");
      await current.getByLabel("아이디", { exact: true }).fill(username);
      await current.getByLabel("비밀번호", { exact: true }).fill("fixture-password");
      await current.getByRole("button", { name: "로그인", exact: true }).click();
      await expect(current).toHaveURL(/\/account$/, { timeout: 30_000 });
      const name = username === "member" ? "하늘" : "바다";
      await current.getByLabel("사용자 이름", { exact: true }).fill(name);
      await current.getByRole("button", { name: "이름 저장", exact: true }).click();
      await expect(current.locator(".detail-list").getByText(name, { exact: true })).toBeVisible();
    }
    await page.goto("/couple");
    await page.getByRole("button", { name: "새 공간 만들기", exact: true }).click();
    await page.getByRole("button", { name: "초대 코드 만들기", exact: true }).click();
    const code = await page.getByLabel("상대에게 전달할 코드").inputValue();
    await other.goto("/couple");
    await other.getByLabel("받은 초대 코드").fill(code);
    await other.getByRole("button", { name: "초대 수락하기", exact: true }).click();
    await expect(other.getByRole("status")).toContainText("두 사람이 연결되었어요");

    await page.goto("/anniversaries");
    await page.getByRole("button", { name: "기념일 추가하기", exact: true }).click();
    await page.getByLabel("기념일 이름").fill("우리의 시작");
    await page.getByLabel("기준 날짜").fill("2025-10-24");
    await page.getByRole("button", { name: "기념일 저장하기", exact: true }).click();
    await expect(page.getByRole("heading", { name: "우리의 시작", exact: true })).toBeVisible();

    const tomorrow = new Date(Date.now() + 24 * 60 * 60 * 1000);
    const nextDate = tomorrow.toLocaleDateString("sv-SE", { timeZone: "Asia/Seoul" });
    for (const [when, title, time, place] of [
      [nextDate, "퇴근 후 영화 한 편", "19:30", "동네 영화관"],
      ["2026-10-03", "느긋한 오후 산책", "14:00", "강변 산책길"],
      [date, "따뜻한 저녁 약속", "18:30", "동네 작은 식당"],
      ["2026-10-17", "주말 영화", "13:00", "동네 영화관"],
      ["2026-10-31", "단풍 구경", "11:00", "호수 공원"],
      ["2026-10-10", "함께 걸었던 가을 오후", "15:00", "산책길"],
    ]) {
      await page.goto(`/?date=${when}`);
      await page.getByRole("button", { name: "약속 추가하기", exact: true }).click();
      await page.getByLabel("약속 이름").fill(title);
      await page.getByLabel("시간 (선택)").fill(time);
      await page.getByLabel("만날 장소 (선택)").fill(place);
      await page.getByRole("button", { name: "약속 저장하기", exact: true }).click();
      await expect(page.getByRole("button", { name: new RegExp(title) })).toBeVisible();
    }
    await page.getByRole("button", { name: "만남 기록", exact: true }).click();
    await page.getByLabel("이 날 만났어요", { exact: true }).check();
    await page.getByRole("button", { name: "만남 기록 저장", exact: true }).click();
    await expect(
      page.getByRole("status").filter({ hasText: "만남 기록을 저장했어요" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "만남 기록 닫기", exact: true }).click();
    await expect(page.getByRole("dialog", { name: "만남 기록", exact: true })).toHaveCount(0);
    for (const when of ["2026-10-06", "2026-10-15", date]) {
      await page.goto(`/?date=${when}`);
      await page.getByRole("button", { name: "약속 추가하기", exact: true }).click();
      await page.getByRole("radio", { name: "개인 일정", exact: true }).check();
      await page.getByLabel("일정 이름", { exact: true }).fill("아침 수영");
      await page.getByLabel("시간 (선택)").fill("09:00");
      await page.getByRole("button", { name: "일정 저장", exact: true }).click();
      await expect(page.getByRole("button", { name: /아침 수영/ })).toBeVisible();
    }

    console.log("Public capture: plan editor");
    await page.goto("/plans");
    await page.getByRole("button", { name: "플랜 만들기", exact: true }).click();
    await page.getByLabel("플랜 이름").fill("가을, 느긋한 하루");
    await page.getByLabel("플랜 날짜").fill(date);
    await page.getByText("교통수단 (선택)", { exact: true }).filter({ visible: true }).click();
    await page.getByLabel("교통수단 (선택)").fill("도보");
    await page.getByText("예산 (선택)", { exact: true }).click();
    await page.getByLabel("전체 예산 (원, 선택)").fill("50000");
    for (const [index, title, time, place] of [
      [1, "함께 브런치", "12:00", "동네 브런치 가게"],
      [2, "강변 산책", "14:00", "강변 산책길"],
      [3, "카페에서 쉬어가기", "16:00", "창가 있는 카페"],
    ] as const) {
      await page.getByRole("button", { name: "활동 추가", exact: true }).click();
      await page.getByLabel(`활동 ${index} 이름`).fill(title);
      await page.getByLabel(`활동 ${index} 시간`).fill(time);
      await page.getByLabel(`활동 ${index} 장소`, { exact: true }).fill(place);
    }
    await page.getByText("준비물 (선택)", { exact: true }).click();
    await page.getByLabel("준비물 (한 줄에 하나, 최대 30개)").fill("물 한 병\n가벼운 겉옷");
    await page.getByRole("button", { name: "플랜 저장", exact: true }).click();
    console.log("Public capture: saved plan review");
    await page.getByRole("button", { name: "확정 내용 확인", exact: true }).click();
    await expect(
      page.getByRole("button", { name: "이 내용으로 확정하기", exact: true }),
    ).toBeVisible();
    await capture(page, "plan-desktop.png", page.getByRole("region", { name: "플랜 확정 내용" }));
    await confirmPlanAndReopen(page);
    await page.goto(`/?date=${date}`);
    await expect(page.getByRole("button", { name: /가을, 느긋한 하루/ })).toBeVisible();
    await capture(page, "calendar-desktop.png");
    await page.setViewportSize({ width: 390, height: 920 });
    await capture(page, "calendar-mobile.png");
    await context.addCookies([{ name: "we2day-theme", value: "white", url: baseURL }]);
    await page.reload();
    await expect(page.getByRole("button", { name: /가을, 느긋한 하루/ })).toBeVisible();
    await capture(page, "white-mobile.png");
    await context.addCookies([{ name: "we2day-theme", value: "warm", url: baseURL }]);
    const coursePage = await context.newPage();
    await coursePage.setViewportSize({ width: 390, height: 920 });
    await coursePage.goto(`/today?date=${date}`);
    await expect(
      coursePage.getByRole("heading", { name: "가을, 느긋한 하루", exact: true }),
    ).toBeVisible();
    await expect(coursePage.getByRole("link", { name: "WE2DAY 홈", exact: true })).toBeVisible();
    await expect(
      coursePage.getByRole("navigation", { name: "주요 메뉴", exact: true }),
    ).toBeVisible();
    await expect(coursePage.locator(".activity-card")).toHaveCount(3);
    await capture(coursePage, "day-course-mobile.png");
    await coursePage.close();
    console.log("Public capture: photo upload");

    await page.goto("/memories?date=2026-10-10");
    await page.getByRole("button", { name: "사진 업로드", exact: true }).click();
    await expect(page.getByLabel("사진 선택")).toBeEnabled({ timeout: 30_000 });
    await page.getByLabel("사진 선택").setInputFiles(path.resolve("public/demo/autumn.jpg"));
    await expect(page.getByRole("img", { name: "선택한 사진의 압축 미리보기" })).toBeVisible({
      timeout: 30_000,
    });
    await page.getByLabel("이 사진의 한마디").fill("함께 걸었던 가을 오후");
    await page.getByRole("button", { name: "둘의 사진으로 저장", exact: true }).click();
    await expect(page.getByText("1장 저장 완료")).toBeVisible();
    await page.setViewportSize({ width: 390, height: 920 });
    await page.goto("/memories?date=2026-10-10");
    await expect(page.getByRole("button", { name: "사진 업로드", exact: true })).toBeVisible();
    await expect(page.locator(".shared-photo-carousel img")).toHaveCount(1);
    await expect(page.locator(".shared-photo-carousel img")).toBeVisible();
    await expect(page.locator(".album-current")).toContainText("함께 걸었던 가을 오후");
    await capture(page, "memories-mobile.png");
  } finally {
    await context.close();
    await partner.close();
  }
});
