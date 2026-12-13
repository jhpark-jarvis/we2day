import { expect, type Page, test } from "@playwright/test";
import { resetCourseFixture } from "./course-fixture";

test.beforeEach(async ({ request }) => resetCourseFixture(request));

test("personal schedules share read access, restrict edits and keep independent day markers", async ({
  page,
  browser,
}, info) => {
  test.setTimeout(180_000);
  const context = await browser.newContext({
    baseURL: "http://127.0.0.1:3100",
    viewport: { width: 393, height: 852 },
    serviceWorkers: "block",
  });
  const open = async (view: Page, path: string) => {
    await view.waitForLoadState("networkidle");
    await view.goto(path);
    await view.waitForLoadState("networkidle");
  };
  const longAuthorName = "예시 작성자 이름이 길어도 전체 이름 보존";
  try {
    const partner = await context.newPage();
    for (const [view, id, name] of [
      [page, "member", "예시 작성자"],
      [partner, "partner", "예시 상대방"],
    ] as const) {
      await open(view, "/login");
      await view.getByLabel("아이디", { exact: true }).fill(id);
      await view.getByLabel("비밀번호", { exact: true }).fill("fixture-password");
      await view.getByRole("button", { name: "로그인", exact: true }).click();
      await expect(view).toHaveURL(/\/account$/);
      await view.getByLabel("사용자 이름", { exact: true }).fill(name);
      await view.getByRole("button", { name: "이름 저장", exact: true }).click();
      await expect(view.locator(".detail-list")).toContainText(name);
    }
    await open(page, "/couple");
    await page.getByRole("button", { name: "새 공간 만들기" }).click();
    await page.getByRole("button", { name: "초대 코드 만들기", exact: true }).click();
    const code = await page.getByLabel("상대에게 전달할 코드").inputValue();
    await open(partner, "/couple");
    await partner.getByLabel("받은 초대 코드").fill(code);
    await partner.getByRole("button", { name: "초대 수락하기" }).click();
    await expect(partner.getByRole("status")).toContainText("두 사람이 연결되었어요");
    await open(page, "/");
    await page.getByRole("button", { name: "약속 추가하기", exact: true }).click();
    await page.getByRole("radio", { name: "개인 일정", exact: true }).check();
    await expect(page.getByRole("button", { name: "장소 검색", exact: true })).toHaveCount(0);
    await expect(page.getByLabel("만날 장소 (선택)")).toHaveCount(0);
    await expect(page.getByRole("link", { name: "코스 등록", exact: true })).toHaveCount(0);
    await page.getByLabel("일정 이름", { exact: true }).fill("개인 일정 합성 예시");
    await page.locator('input[type="time"]').fill("10:00");
    const date = await page.getByLabel("날짜", { exact: true }).inputValue();
    await page.getByRole("button", { name: "일정 저장", exact: true }).click();
    await expect(page.getByRole("button", { name: /개인 일정 합성 예시/ })).toBeVisible();
    const day = page.locator(`.calendar-day[data-date="${date}"]`);
    await expect(day).toHaveClass(/has-personal/);
    expect(
      await day.locator(".day-label").evaluate((el) => getComputedStyle(el).textDecorationLine),
    ).toBe("none");
    await expect(day.locator(".day-personal-dot")).toBeVisible();
    await expect(day).not.toHaveClass(/has-event/);
    await page.getByRole("button", { name: "만남 기록", exact: true }).click();
    await page.getByLabel("이 날 만났어요", { exact: true }).check();
    await page.getByRole("button", { name: "만남 기록 저장", exact: true }).click();
    await expect(day.locator(".day-check")).toBeVisible();
    await expect(page.locator(".agenda-meeting")).toHaveText("만난 날");
    await expect(day).toHaveAttribute("aria-label", /만난 날.*개인 일정 있음/);
    await page.getByRole("button", { name: "만남 기록 닫기", exact: true }).click();
    await page.getByRole("button", { name: "약속 추가하기", exact: true }).click();
    await page.getByLabel("약속 이름", { exact: true }).fill("공동 약속 합성 예시");
    await page.locator('input[type="time"]').fill("14:00");
    await page.getByRole("button", { name: "약속 저장하기", exact: true }).click();
    await expect(day).toHaveClass(/has-event/);
    await expect(day.locator(".day-check")).toBeVisible();
    await expect(day).toHaveClass(/has-personal/);
    await open(partner, `/?date=${date}`);
    await partner.getByRole("button", { name: "약속 추가하기", exact: true }).click();
    await partner.getByRole("radio", { name: "개인 일정", exact: true }).check();
    await partner.getByLabel("일정 이름", { exact: true }).fill("상대방 개인 일정");
    await partner.locator('input[type="time"]').fill("12:00");
    await partner.getByRole("button", { name: "일정 저장", exact: true }).click();
    await expect(partner.getByRole("button", { name: /상대방 개인 일정/ })).toBeVisible();
    await open(page, "/account");
    await page.getByLabel("사용자 이름", { exact: true }).fill(longAuthorName);
    await page.getByRole("button", { name: "이름 저장", exact: true }).click();
    await expect(page.locator(".detail-list")).toContainText(longAuthorName);
    await open(page, `/?date=${date}`);
    for (const width of [320, 393, 1280]) {
      await page.setViewportSize({ width, height: 852 });
      const number = day.locator(".day-number");
      expect(await number.evaluate((el) => getComputedStyle(el).backgroundColor)).not.toBe(
        "rgba(0, 0, 0, 0)",
      );
      await expect(day).toHaveAttribute("aria-current", "date");
      await expect(number).toHaveCSS("border-width", "2px");
      expect(await number.evaluate((el) => getComputedStyle(el).outlineStyle)).toBe("none");
      const circle = await number.boundingBox();
      const dot = await day.locator(".day-personal-dot").boundingBox();
      if (!circle || !dot) throw new Error("calendar markers missing");
      expect(dot.y).toBeGreaterThan(circle.y + circle.height);
      const agenda = page.getByRole("region", { name: "선택한 날짜의 약속", exact: true });
      await expect(agenda.locator(".appointment-kind")).toHaveText(["개인", "개인", "데이트"]);
      await expect(agenda.locator(".appointment-title")).toHaveText([
        "개인 일정 합성 예시",
        "상대방 개인 일정",
        "공동 약속 합성 예시",
      ]);
      await expect(agenda.locator(".appointment-row time")).toHaveText(["10:00", "12:00", "14:00"]);
      await expect(agenda.locator(".appointment-author")).toHaveText([
        `작성자: ${longAuthorName}`,
        "작성자: 예시 상대방",
      ]);
      await expect(agenda.locator(".appointment-author").first()).toHaveAttribute(
        "title",
        longAuthorName,
      );
      await expect(
        agenda.getByRole("button", { name: /공동 약속 합성 예시/ }).locator(".appointment-author"),
      ).toHaveCount(0);
      for (const theme of ["warm", "white", "pongni", "dumung", "sopoo", "kuku"]) {
        await page.evaluate((value) => {
          document.documentElement.dataset.theme = value;
        }, theme);
        const layout = await agenda.locator(".appointment-row").evaluateAll((rows) =>
          rows.map((row) => {
            const box = row.getBoundingClientRect();
            const cells = [...row.children].map((child) => child.getBoundingClientRect());
            return {
              inside: cells.every((cell) => cell.left >= box.left && cell.right <= box.right + 1),
              separated: cells.every(
                (cell, index) => !index || cell.left >= cells[index - 1].right - 1,
              ),
              authorEnd: row.querySelector(".appointment-author")?.getBoundingClientRect().right,
            };
          }),
        );
        expect(layout.every((row) => row.inside && row.separated)).toBe(true);
        expect(Math.abs((layout[0].authorEnd || 0) - (layout[1].authorEnd || 0))).toBeLessThan(1);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(
          true,
        );
      }
      await page.evaluate(() => {
        document.documentElement.dataset.theme = "warm";
      });
      await expect(agenda.getByRole("heading")).toHaveText(/\d+월 \d+일.*요일/);
      await expect(agenda.getByRole("link", { name: /데이트 코스/ })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(
        true,
      );
    }
    await page.setViewportSize({ width: 393, height: 852 });
    await page.screenshot({
      path: info.outputPath("personal-calendar-mobile.png"),
      fullPage: true,
    });
    await open(partner, `/?date=${date}`);
    await partner.getByRole("button", { name: /개인 일정 합성 예시/ }).click();
    await expect(partner.locator(".detail-list")).toContainText(longAuthorName);
    await expect(partner.getByRole("button", { name: "개인 일정 수정", exact: true })).toHaveCount(
      0,
    );
    await expect(partner.getByRole("button", { name: "개인 일정 삭제", exact: true })).toHaveCount(
      0,
    );
    await expect(partner.getByText("장소", { exact: true })).toHaveCount(0);
    await partner.goBack();
    await expect(partner.getByRole("button", { name: /상대방 개인 일정/ })).toBeVisible();
    await partner.getByRole("button", { name: /상대방 개인 일정/ }).click();
    await partner.getByRole("button", { name: "개인 일정 삭제", exact: true }).click();
    await partner
      .getByRole("dialog", { name: "개인 일정 삭제 확인", exact: true })
      .getByRole("button", { name: "삭제", exact: true })
      .click();
    await expect(partner.locator(".month-calendar")).toBeVisible();
    await expect(partner.getByRole("button", { name: /상대방 개인 일정/ })).toHaveCount(0);
    await open(page, `/?date=${date}`);
    await page.getByRole("button", { name: /개인 일정 합성 예시/ }).click();
    await page.getByRole("button", { name: "개인 일정 수정", exact: true }).click();
    await page.getByLabel("일정 이름", { exact: true }).fill("수정한 개인 일정");
    await page.getByRole("button", { name: "일정 저장", exact: true }).click();
    await expect(page.getByRole("button", { name: /수정한 개인 일정/ })).toBeVisible();
    await page.getByRole("button", { name: /수정한 개인 일정/ }).click();
    await page.getByRole("button", { name: "개인 일정 삭제", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "개인 일정 삭제 확인", exact: true });
    await dialog.getByRole("button", { name: "삭제 취소", exact: true }).click();
    await expect(
      page.getByRole("heading", { name: "수정한 개인 일정", exact: true }),
    ).toBeVisible();
    await page.getByRole("button", { name: "개인 일정 삭제", exact: true }).click();
    await dialog.getByRole("button", { name: "삭제", exact: true }).click();
    await expect(page.getByRole("button", { name: /수정한 개인 일정/ })).toHaveCount(0);
    await expect(day).not.toHaveClass(/has-personal/);
    await expect(day.locator(".day-check")).toBeVisible();
    await expect(day).toHaveClass(/has-event/);
    await expect(day.locator(".day-personal-dot")).toHaveCount(0);
    await page.getByRole("button", { name: "만남 기록", exact: true }).click();
    await page.getByLabel("이 날 만났어요", { exact: true }).uncheck();
    await page.getByRole("button", { name: "만남 기록 저장", exact: true }).click();
    await expect(day.locator(".day-check")).toHaveCount(0);
    await expect(page.locator(".agenda-meeting")).toHaveCount(0);
    await expect(day).toHaveClass(/has-event/);
  } finally {
    await context.close();
  }
});
