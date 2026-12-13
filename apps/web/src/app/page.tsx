import { cookies } from "next/headers";
import { Suspense } from "react";
import { AnniversarySummary } from "@/components/anniversary-summary";
import { type CalendarData, CalendarWorkspace } from "@/components/calendar-workspace";
import type { AnniversaryList } from "@/lib/anniversaries";
import { callApi } from "@/lib/api";
import { getAuthConfig } from "@/lib/auth/config";
import { isSupportedDate, seoulToday } from "@/lib/calendar";
import { type HomeRead, section } from "@/lib/page-reads";
import { profileNames } from "@/lib/profiles";

type HomePageProps = {
  searchParams: Promise<{ date?: string }>;
};

export default async function HomePage({ searchParams }: HomePageProps) {
  const auth = getAuthConfig();
  const today = seoulToday();
  const { date } = await searchParams;
  const selectedDate = typeof date === "string" && isSupportedDate(date) ? date : today;
  const data = readCalendar(selectedDate);
  const props = { initialDate: selectedDate, today, site: auth?.site || "" };
  // The cookie only selects the streaming path. The API verifies each request.
  if (auth) {
    const key = `sb-${new URL(auth.url).hostname.split(".")[0]}-auth-token`;
    const cookieStore = await cookies();
    if (cookieStore.has(key) || cookieStore.has(`${key}.0`)) {
      return <CalendarWorkspace key={selectedDate} {...props} pending={data} />;
    }
  }
  return <CalendarWorkspace key={selectedDate} {...props} initial={await data} />;
}

async function readCalendar(selectedDate: string): Promise<CalendarData> {
  const anniversaryRead = callApi<AnniversaryList>("/anniversaries");
  const core = await callApi<HomeRead>(`/bootstrap/home?month=${selectedDate.slice(0, 7)}`);
  const couple = section(core.data?.couple, core.status);
  const status = couple.error
    ? couple.status === 401
      ? "guest"
      : "unavailable"
    : couple.data
      ? "ready"
      : "unlinked";
  const appointments = section(core.data?.appointments, core.status);
  const next = section(core.data?.next, core.status);
  const profiles = core.data?.profiles.data;
  const zones = core.data?.zones.data || null;
  return {
    anniversary:
      status === "ready" ? (
        <div className="home-anniversary-slot">
          <Suspense
            fallback={
              <div
                className="anniversary-summary"
                role="status"
                aria-busy="true"
                aria-label="기념일 불러오는 중"
              >
                <span className="loading-spinner" aria-hidden="true" />
              </div>
            }
          >
            <AnniversaryRead result={anniversaryRead} />
          </Suspense>
        </div>
      ) : null,
    nextAppointment: next?.data || null,
    nextError: next?.error || "",
    userId: core.data?.user_id || null,
    names: profileNames(profiles || null),
    zones,
    status,
    memberCount: couple.data?.member_count,
    participantNames: profiles
      ? [
          profiles.mine?.display_name || "이름 미설정",
          ...(couple.data?.member_count === 2
            ? [profiles.partner?.display_name || "이름 미설정"]
            : []),
        ]
      : [],
    initialEvents: appointments?.data || [],
    initialError: appointments?.error || couple.error,
  };
}

async function AnniversaryRead({
  result,
}: {
  result: ReturnType<typeof callApi<AnniversaryList>>;
}) {
  const value = await result;
  return <AnniversarySummary data={value.data} />;
}
