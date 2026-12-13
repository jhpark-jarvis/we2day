"use client";
import { ChevronRight, RefreshCw } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useState, useTransition } from "react";
import { LocalAppointmentTime } from "@/components/local-appointment-time";
import Link from "@/components/progress-link";
import type { TimezoneView } from "@/lib/timezones";
import { type NextAppointment as Data, remainingAppointment } from "@/lib/upcoming";
export function NextAppointment({
  data,
  error,
  zones,
  onOpen,
}: {
  data: Data | null;
  error: string;
  zones: TimezoneView | null;
  onOpen?: (item: NonNullable<Data["item"]>) => void;
}) {
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  const [now, setNow] = useState(() => (data ? Date.parse(data.as_of) : 0));
  useEffect(() => {
    if (!data) return;
    const baseline = Date.parse(data.as_of),
      start = performance.now();
    setNow(baseline);
    const id = setInterval(() => setNow(baseline + performance.now() - start), 30000);
    return () => clearInterval(id);
  }, [data]);
  const item = data?.item;
  if (onOpen) {
    const remaining = item ? remainingAppointment(item.date, item.time, now) : "";
    return (
      <aside className="next-appointment home-upcoming" aria-label="다음 약속">
        {error ? (
          <p role="alert">{error}</p>
        ) : item ? (
          <button type="button" className="upcoming-open" onClick={() => onOpen(item)}>
            <span className="upcoming-date">
              <b>{Number(item.date.slice(8))}</b>
              {
                ["일", "월", "화", "수", "목", "금", "토"][
                  new Date(`${item.date}T00:00:00Z`).getUTCDay()
                ]
              }
              요일
            </span>
            <span className="upcoming-copy">
              <span>
                다음 약속 · {Number(item.date.slice(5, 7))}월 · {remaining.split(" · ")[0]}
              </span>
              <strong>{item.title}</strong>
              <span>
                {item.time?.slice(0, 5) || "시간 미정"} · {item.place || "장소 미정"}
              </span>
            </span>
            <ChevronRight size={18} aria-hidden="true" />
          </button>
        ) : (
          <p>
            <strong>다음 약속</strong> · 앞으로 예정된 약속이 없어요.
          </p>
        )}
        {(!item || error) && (
          <button
            className="icon-button next-appointment-refresh"
            type="button"
            aria-label="다음 약속 새로고침"
            title="다음 약속 새로고침"
            aria-busy={pending}
            disabled={pending}
            onClick={() => startTransition(() => router.refresh())}
          >
            <RefreshCw size={18} aria-hidden="true" />
          </button>
        )}
        {item && !error && <LocalAppointmentTime date={item.date} time={item.time} zones={zones} />}
      </aside>
    );
  }
  return (
    <aside className="plan-review next-appointment" aria-label="다음 약속">
      <header className="next-appointment-header">
        <h2 className="next-appointment-chip">다음 약속</h2>
        <button
          className="icon-button next-appointment-refresh"
          type="button"
          aria-label="다음 약속 새로고침"
          title="다음 약속 새로고침"
          aria-busy={pending}
          disabled={pending}
          onClick={() => startTransition(() => router.refresh())}
        >
          <RefreshCw size={18} aria-hidden="true" />
        </button>
      </header>
      {error ? (
        <p role="alert">{error}</p>
      ) : item ? (
        <>
          <h3>{item.title}</h3>
          <p>
            {item.date} · {item.time?.slice(0, 5) || "시간 미정"} · 한국 기준
          </p>
          <p className="next-remaining">{remainingAppointment(item.date, item.time, now)}</p>
          <p>{item.place || "장소 미정"}</p>
          <LocalAppointmentTime date={item.date} time={item.time} zones={zones} />
          <Link className="text-button" href={`/today?date=${item.date}`} prefetch={false}>
            데이트 코스
          </Link>
          <Link className="text-button" href={`/?date=${item.date}`} prefetch={false}>
            달력에서 약속 보기
          </Link>
        </>
      ) : (
        <p>앞으로 예정된 약속이 없어요. 달력에서 다음 약속을 정해 보세요.</p>
      )}
    </aside>
  );
}
