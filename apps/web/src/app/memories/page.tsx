import { CalendarDays, Images } from "lucide-react";
import type { Metadata } from "next";
import { Suspense } from "react";
import { PageHeading } from "@/components/page-heading";
import { PhotoWorkspace } from "@/components/photo-workspace";
import Link from "@/components/progress-link";
import { callApi } from "@/lib/api";
import { isSupportedDate, previousYearDate, seoulToday } from "@/lib/calendar";
import type { ContextRead } from "@/lib/page-reads";
import type { PhotoPage } from "@/lib/photos";
import { profileNames } from "@/lib/profiles";

export const metadata: Metadata = { title: "기록" };

export default async function MemoriesPage({
  searchParams,
}: {
  searchParams: Promise<{ date?: string }>;
}) {
  const { date } = await searchParams;
  const today = seoulToday();
  const selectedDate = typeof date === "string" && isSupportedDate(date) ? date : today;
  return (
    <>
      <PageHeading>
        <div>
          <p className="eyebrow">OUR LITTLE MOMENTS</p>
          <h1>함께한 날들</h1>
          <p className="muted">약속으로 시작해, 기억으로 남는 날들.</p>
        </div>
      </PageHeading>
      <Suspense
        key={selectedDate}
        fallback={
          <section className="shared-photo-section record-album" role="status">
            <p className="muted">사진 앨범을 불러오는 중이에요.</p>
          </section>
        }
      >
        <MemoryAlbum selectedDate={selectedDate} today={today} />
      </Suspense>
    </>
  );
}

async function MemoryAlbum({ selectedDate, today }: { selectedDate: string; today: string }) {
  const lastYear = previousYearDate(today);
  // Both reads independently enforce membership. Only expose the album once
  // the context also confirms the signed-in user's shared space.
  const photos = callApi<PhotoPage>(`/photos?date=${selectedDate}`);
  const context = await callApi<ContextRead>("/bootstrap/context");
  const userId = context.data?.user_id || null;
  const canSave = !!context.data?.couple.data && !!userId;
  const initialAlbum = canSave ? await photos : undefined;
  return (
    <PhotoWorkspace
      key={selectedDate}
      today={selectedDate}
      browseHref="/memories/search"
      searchToday={today}
      searchNames={{
        mine: context.data?.profiles.data?.mine?.display_name || "",
        partner: context.data?.profiles.data?.partner?.display_name || "",
      }}
      afterAlbum={
        <section className="memory-return" aria-label="작년 오늘 돌아보기">
          <div>
            <h2>작년 오늘</h2>
            {lastYear && (
              <p className="muted">
                {lastYear.slice(0, 4)}년 {lastYear.slice(5, 7)}월 {lastYear.slice(8, 10)}일
              </p>
            )}
          </div>
          {lastYear ? (
            <div className="memory-return-actions">
              <Link
                className="text-button"
                href={`/memories?date=${lastYear}`}
                prefetch={false}
                aria-label="작년 오늘의 사진 보기"
              >
                <Images size={16} aria-hidden="true" /> 사진
              </Link>
              <Link
                className="text-button"
                href={`/?date=${lastYear}`}
                prefetch={false}
                aria-label="작년 오늘의 일정·만남 보기"
              >
                <CalendarDays size={16} aria-hidden="true" /> 일정·만남
              </Link>
            </div>
          ) : (
            <p className="muted">작년에 같은 날짜가 없어요.</p>
          )}
        </section>
      }
      userId={userId}
      canSave={canSave}
      initialAlbum={initialAlbum && { data: initialAlbum.data, error: initialAlbum.error }}
      names={profileNames(context.data?.profiles.data || null)}
    />
  );
}
