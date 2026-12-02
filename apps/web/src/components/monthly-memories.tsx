"use client";
import { CalendarDays, ChevronRight, Search } from "lucide-react";
import Image from "next/image";
import { useCallback, useEffect, useRef, useState } from "react";
import { LoadingRegion } from "@/components/loading-region";
import { RecordPhotoPreview } from "@/components/photo-card";
import Link from "@/components/progress-link";
import type { MonthlyMemories as MonthData } from "@/lib/monthly";

export function MonthlyMemories({ initialMonth }: { initialMonth: string }) {
  const [month, setMonth] = useState(initialMonth);
  const [data, setData] = useState<MonthData | null>(null);
  const [loaded, setLoaded] = useState("");
  const [pending, setPending] = useState(true);
  const [error, setError] = useState("");
  const active = useRef<AbortController | null>(null);
  const load = useCallback(async (value: string) => {
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    setPending(true);
    try {
      const response = await fetch(`/api/records/search?month=${value}`, {
        cache: "no-store",
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error || "월간 추억을 불러오지 못했어요.");
      if (controller.signal.aborted) return;
      setData(body);
      setLoaded(value);
      setError("");
    } catch {
      if (!controller.signal.aborted)
        setError(
          "월간 추억을 불러오지 못했어요. 선택한 월과 이전 결과는 유지돼요. 다시 조회해 주세요.",
        );
    } finally {
      if (!controller.signal.aborted) setPending(false);
    }
  }, []);
  useEffect(() => {
    void load(initialMonth);
    return () => active.current?.abort();
  }, [initialMonth, load]);
  return (
    <section aria-label="월간 추억">
      <form
        className="search-query-row monthly-picker"
        onSubmit={(event) => {
          event.preventDefault();
          void load(month);
        }}
      >
        <div className="auth-field">
          <label htmlFor="memory-month">돌아볼 월</label>
          <input
            id="memory-month"
            type="month"
            min="2000-01"
            max="2100-12"
            value={month}
            onChange={(event) => setMonth(event.target.value)}
            required
          />
        </div>
        <button
          type="submit"
          className="icon-button"
          aria-label="이 달 보기"
          title="월간 추억 검색"
          disabled={pending}
        >
          <Search size={20} aria-hidden="true" />
        </button>
      </form>
      {loaded && loaded !== month && (
        <p className="settings-hint" role="status">
          {loaded}의 결과 · 바꾼 월을 보려면 조회해 주세요.
        </p>
      )}
      <LoadingRegion busy={pending} label="월간 추억을 불러오는 중" className="loading-results">
        {error && (
          <p role="alert" className="error-message">
            {error}
          </p>
        )}
        {data && (
          <>
            <dl className="memory-counts" aria-label="선택한 달의 기록 합계">
              <div>
                <dt>만난 날</dt>
                <dd>{data.meeting_count}일</dd>
              </div>
              <div>
                <dt>남긴 사진</dt>
                <dd>{data.photo_count}장</dd>
              </div>
            </dl>
            {data.photo_count > 6 && (
              <p className="settings-hint">
                날짜별 카드에 최근 사진 6장을 나눠 보여요. 해당 날짜의 앨범에서 나머지도 볼 수
                있어요.
              </p>
            )}
            <ul className="memory-day-list">
              {data.days
                .filter((day) => day.met || day.photo_count > 0)
                .map((day) => (
                  <li key={day.date}>
                    <div className="monthly-day-heading">
                      <Link
                        className="record-result-link"
                        href={`/memories?date=${day.date}`}
                        aria-label={`${day.date} 이 날짜의 사진`}
                      >
                        <span>
                          <strong>
                            {Number(day.date.slice(5, 7))}월 {Number(day.date.slice(8))}일
                          </strong>
                          <small>
                            {day.met && "만난 날 · "}사진 {day.photo_count}장
                          </small>
                        </span>
                        <ChevronRight size={18} aria-hidden="true" />
                      </Link>
                      <Link
                        className="icon-button"
                        aria-label={`${day.date} 일정 보기`}
                        title="일정 보기"
                        href={`/?date=${day.date}`}
                      >
                        <CalendarDays size={17} aria-hidden="true" />
                      </Link>
                    </div>
                    <div className="monthly-day-photos">
                      {(data?.photos || [])
                        .filter((photo) => photo.date === day.date)
                        .map((photo) => (
                          <RecordPhotoPreview
                            className="monthly-photo"
                            photo={photo}
                            key={photo.id}
                          >
                            <Image
                              src={`/api/photos/${photo.id}/image?thumbnail=true`}
                              alt={photo.caption || `${photo.date}에 남긴 사진`}
                              width={600}
                              height={450}
                              unoptimized
                            />
                          </RecordPhotoPreview>
                        ))}
                    </div>
                  </li>
                ))}
            </ul>
            {!data.days.some((day) => day.met || day.photo_count > 0) && (
              <p className="empty-state">이 달에는 아직 남긴 기록이 없어요.</p>
            )}
            <details className="compact-help">
              <summary>집계 기준</summary>
              <p className="settings-hint">
                직접 만난 날로 표시한 날짜만 세어요. 휴지통·저장 미완료 사진은 제외해요.
              </p>
            </details>
          </>
        )}
      </LoadingRegion>
    </section>
  );
}
