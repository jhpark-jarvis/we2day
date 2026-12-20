"use client";

import {
  CalendarDays,
  Check,
  ChevronLeft,
  ChevronRight,
  Download,
  Ellipsis,
  Images,
  ListTodo,
  MapPin,
  NotebookPen,
  Pencil,
  Plus,
  RefreshCw,
  Route,
  Trash2,
  X,
} from "lucide-react";
import dynamic from "next/dynamic";
import Image from "next/image";
import { useRouter } from "next/navigation";
import {
  type KeyboardEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { deletePersonalAppointment } from "@/app/actions/appointments";
import { LoadingRegion } from "@/components/loading-region";
import { LocalAppointmentTime } from "@/components/local-appointment-time";
import { NextAppointment } from "@/components/next-appointment";
import { PageHeading } from "@/components/page-heading";
import { PhotoStory } from "@/components/photo-story";
import Link from "@/components/progress-link";
import { We2AiIcon } from "@/components/we2-ai-icon";
import { Wordmark } from "@/components/wordmark";
import { calendarDate, daysInMonth, isSupportedDate, parseDate } from "@/lib/calendar";
import type { MeetingDay } from "@/lib/meetings";
import { usePageHistory } from "@/lib/page-history";
import type { Appointment } from "@/lib/shared-calendar";
import type { TimezoneView } from "@/lib/timezones";
import type { NextAppointment as Upcoming } from "@/lib/upcoming";

const AppointmentCourse = dynamic(() =>
  import("@/components/appointment-course").then((module) => module.AppointmentCourse),
);
const AppointmentForm = dynamic(
  () => import("@/components/appointment-form").then((module) => module.AppointmentForm),
  {
    loading: () => (
      <p className="appointment-editor" role="status">
        일정 입력 화면을 불러오는 중
      </p>
    ),
  },
);
const MeetingDayEditor = dynamic(() =>
  import("@/components/meeting-day").then((module) => module.MeetingDayEditor),
);
const PlaceSearch = dynamic(() =>
  import("@/components/place-search").then((module) => module.PlaceSearch),
);

const weekdays = ["일", "월", "화", "수", "목", "금", "토"];
// Cached scripts can hydrate only after the streamed month finishes in WebKit.
// This static, grid-local listener handles only date buttons until React takes over.
const earlySelection = `(() => {
  const root = document.currentScript.parentElement;
  const grid = root.querySelector(".calendar-days");
  const heading = root.querySelector(".agenda-date-heading h2");
  const weekdays = root.querySelector(".weekdays").children;
  function select(event) {
    const day = event.target.closest("button[data-date]");
    if (!day || !grid.contains(day)) return;
    const previous = grid.querySelector('[aria-pressed="true"]');
    grid.earlyDate = day.dataset.date;
    if (previous === day) return;
    day.setAttribute("aria-describedby", previous.getAttribute("aria-describedby"));
    previous.removeAttribute("aria-describedby");
    previous.setAttribute("aria-pressed", "false");
    previous.tabIndex = -1;
    day.setAttribute("aria-pressed", "true");
    day.tabIndex = 0;
    heading.firstChild.nodeValue = day.getAttribute("aria-label") + " ";
    heading.lastElementChild.textContent = weekdays[new Date(grid.earlyDate).getUTCDay()].textContent + "요일";
  }
  grid.addEventListener("click", select);
  grid.endEarlySelection = () => grid.removeEventListener("click", select);
  // WebKit can defer hydration until after the home response. Start only the
  // current grid's authenticated read here. React alone renders the result.
  const month = grid.querySelector("button[data-date]")?.dataset.date.slice(0, 7);
  if (month && /^(20[0-9]{2}|2100)-(0[1-9]|1[0-2])$/.test(month) && AbortSignal.timeout) {
    const request = fetch("/api/meetings?month=" + month, {
      cache: "no-store", signal: AbortSignal.timeout(15000)
    }).catch(() => null);
    grid.meetingRead = { month, request };
  }
})();`;

type CalendarGrid = HTMLDivElement & {
  earlyDate?: string;
  endEarlySelection?: () => void;
  meetingRead?: { month: string; request: Promise<Response | null> };
};

const examples = [
  {
    id: "walk",
    date: "2026-10-10",
    time: "15:00",
    title: "가을 산책",
    note: "걷다가 잠깐 쉬고, 서로의 한 주 이야기하기.",
    photo: true,
  },
  {
    id: "coffee",
    date: "2026-10-10",
    time: "18:30",
    title: "카페에서 쉬어가기",
    note: "따뜻한 커피 한 잔과 긴 수다.",
    photo: false,
  },
  {
    id: "weekend",
    date: "2026-10-24",
    time: "14:00",
    title: "느긋한 오후 데이트",
    note: "시간만 정했어요. 장소는 함께 골라요.",
    photo: false,
  },
  {
    id: "dinner",
    date: "2026-10-24",
    time: "18:30",
    title: "저녁 약속",
    note: "먹고 싶은 메뉴 같이 고르기.",
    photo: false,
  },
];
type CalendarEvent = (typeof examples)[number] & {
  place?: string;
  kind?: "shared" | "personal";
  created_by?: string;
};

export type CalendarData = {
  anniversary?: ReactNode;
  nextAppointment?: Upcoming | null;
  nextError?: string;
  status: "ready" | "guest" | "unlinked" | "unavailable";
  memberCount?: number;
  initialEvents?: Appointment[];
  initialError?: string;
  zones?: TimezoneView | null;
  participantNames?: string[];
  userId?: string | null;
  names?: Record<string, string>;
};

export function CalendarWorkspace({
  today,
  initialDate,
  preview = false,
  site = "",
  initial,
  pending,
}: {
  today: string;
  initialDate?: string;
  preview?: boolean;
  site?: string;
  initial?: CalendarData;
  pending?: Promise<CalendarData>;
}) {
  // Keep date selection, keyboard focus and history alive while the month streams in.
  const [resolved, setResolved] = useState<CalendarData>();
  useEffect(() => {
    if (!pending) return;
    let active = true;
    pending.then(
      (result) => {
        if (active) setResolved(result);
      },
      () => {
        if (active)
          setResolved({
            status: "unavailable",
            initialError: "일정을 불러오지 못했어요. 다시 시도해 주세요.",
          });
      },
    );
    return () => {
      active = false;
    };
  }, [pending]);
  const {
    anniversary,
    nextAppointment,
    nextError,
    memberCount,
    initialEvents = [],
    initialError = "",
    zones = null,
    participantNames = [],
    userId = null,
    names = {},
    status = "guest",
  } = (pending ? resolved : initial) ?? {};
  const waiting = !!pending && !resolved;
  const [view, pushView, replaceView, backView] = usePageHistory(
    "calendar",
    {
      date: preview ? "2026-10-24" : initialDate || today,
      detail: "",
      edit: "",
      request: "",
    },
    (v) => isSupportedDate(v.date),
  );
  const router = useRouter();
  // Match the server DOM if it already reflects a tap. History is restored by
  // usePageHistory first, then the most recent explicit selection takes priority.
  const [earlyDate, setEarlyDate] = useState(() => {
    if (!pending || typeof document === "undefined") return;
    const day = document.querySelector<CalendarGrid>(".calendar-days")?.earlyDate;
    if (day && isSupportedDate(day) && day.slice(0, 7) === initialDate?.slice(0, 7)) return day;
  });
  const selected = earlyDate ?? view.date;
  const setSelected = useCallback(
    (date: string) => replaceView((v) => ({ ...v, date })),
    [replaceView],
  );
  const setDetail = useCallback(
    (event: CalendarEvent | null) => {
      const next = (v: typeof view) => ({ ...v, detail: event?.id || "", edit: "", request: "" });
      if (event) pushView(next);
      else replaceView(next);
    },
    [pushView, replaceView],
  );
  const setEditing = useCallback(
    (editing: { appointment?: Appointment; requestId: string } | null) => {
      const next = (v: typeof view) => ({
        ...v,
        edit: editing ? editing.appointment?.id || "new" : "",
        request: editing?.requestId || "",
      });
      if (editing) pushView(next);
      else replaceView(next);
    },
    [pushView, replaceView],
  );
  const [localEvents, setSavedEvents] = useState<Appointment[]>();
  const [localError, setError] = useState<string>();
  const savedEvents = status === "ready" ? (localEvents ?? initialEvents) : [];
  const error = status === "ready" ? (localError ?? initialError) : initialError;
  const [loading, setLoading] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [meetingRetry, setMeetingRetry] = useState(0);
  const [meetings, setMeetings] = useState<MeetingDay[]>([]);
  const [meetingError, setMeetingError] = useState("");
  const [meetingLoading, setMeetingLoading] = useState(true);
  const [meetingNotice, setMeetingNotice] = useState("");
  const firstLoad = useRef(true);
  const calendarElement = useRef<CalendarGrid>(null);
  useEffect(() => {
    const grid = calendarElement.current;
    if (!grid?.endEarlySelection) return;
    grid.endEarlySelection();
    const date = grid.earlyDate;
    delete grid.endEarlySelection;
    delete grid.earlyDate;
    if (date && isSupportedDate(date) && date.slice(0, 7) === initialDate?.slice(0, 7)) {
      replaceView({ date, detail: "", edit: "", request: "" });
    }
    setEarlyDate(undefined);
  }, [initialDate, replaceView]);
  const keyboardFocus = useRef(false);
  const keyboardHelpId = useId();
  const scheduleTools = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const dismiss = (event: PointerEvent) => {
      if (event.target instanceof Node && !scheduleTools.current?.contains(event.target))
        scheduleTools.current?.removeAttribute("open");
    };
    window.addEventListener("pointerdown", dismiss);
    return () => window.removeEventListener("pointerdown", dismiss);
  }, []);
  useEffect(() => {
    const reset = () => {
      setDetail(null);
      setEditing(null);
    };
    window.addEventListener("we2day:calendar-home", reset);
    return () => window.removeEventListener("we2day:calendar-home", reset);
  }, [setDetail, setEditing]);
  const [year, month, day] = parseDate(selected);
  // Detail and editor share the calendar URL. Never leave the new view below the fold.
  useEffect(() => {
    if (view.edit || (view.detail && view.detail !== "meeting")) window.scrollTo(0, 0);
  }, [view.edit, view.detail]);
  const events: CalendarEvent[] = preview
    ? examples
    : savedEvents.map((event) => ({
        ...event,
        time: event.time?.slice(0, 5) || "시간 미정",
        photo: false,
      }));
  const detail = events.find((event) => event.id === view.detail) || null;
  const savedEditing = savedEvents.find((event) => event.id === view.edit);
  const editing =
    view.edit === "new" || savedEditing
      ? { appointment: savedEditing, requestId: view.request }
      : null;
  const monthKey = selected.slice(0, 7);
  const dayEvents = events
    .filter((event) => event.date === selected)
    .sort((a, b) => a.time.localeCompare(b.time, "en"));
  const sharedDates = new Set<string>();
  const personalDates = new Set<string>();
  const metDates = new Set<string>();
  for (const event of events) {
    (event.kind === "personal" ? personalDates : sharedDates).add(event.date);
  }
  if (!preview && status === "ready" && !waiting)
    for (const record of meetings) if (record.met) metDates.add(record.date);
  const leading = new Date(Date.UTC(year, month, 1)).getUTCDay();
  const weekday = weekdays[new Date(Date.UTC(year, month, day)).getUTCDay()];

  useEffect(() => {
    if (!keyboardFocus.current || loading) return;
    calendarElement.current?.querySelector<HTMLButtonElement>(`[data-date="${selected}"]`)?.focus();
    keyboardFocus.current = false;
  }, [selected, loading]);

  function moveDate(event: KeyboardEvent<HTMLButtonElement>) {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const next = new Date(Date.UTC(year, month, day));
    const offsets: Record<string, number> = {
      ArrowLeft: -1,
      ArrowRight: 1,
      ArrowUp: -7,
      ArrowDown: 7,
    };
    const offset = offsets[event.key];
    if (offset !== undefined) next.setUTCDate(day + offset);
    else if (event.key === "Home") next.setUTCDate(day - next.getUTCDay());
    else if (event.key === "End") next.setUTCDate(day + 6 - next.getUTCDay());
    else if (event.key === "PageUp" || event.key === "PageDown") {
      const direction = event.key === "PageUp" ? -1 : 1;
      next.setUTCDate(1);
      next.setUTCMonth(month + direction * (event.shiftKey ? 12 : 1));
      next.setUTCDate(Math.min(day, daysInMonth(next.getUTCFullYear(), next.getUTCMonth())));
    } else return;
    event.preventDefault();
    const nextYear = next.getUTCFullYear();
    if (nextYear < 2000 || nextYear > 2100) return;
    const nextSelected = calendarDate(nextYear, next.getUTCMonth(), next.getUTCDate());
    if (nextSelected === selected) return;
    keyboardFocus.current = true;
    if (!preview && status === "ready" && nextSelected.slice(0, 7) !== monthKey) setLoading(true);
    setSelected(nextSelected);
    setMeetingNotice("");
  }

  // Start the separately authenticated read while the signed-in shell is streaming.
  // Keep one request across the transition to ready. Never render it before then.
  const readMeetings = !preview && (waiting || status === "ready");
  useEffect(() => {
    void refresh;
    void meetingRetry;
    const grid = calendarElement.current;
    const early = grid?.meetingRead;
    if (grid) delete grid.meetingRead;
    if (!readMeetings) return;
    const controller = new AbortController();
    setMeetingLoading(true);
    setMeetingNotice("");
    const request =
      early?.month === monthKey && !refresh && !meetingRetry
        ? early.request
        : fetch(`/api/meetings?month=${monthKey}`, {
            cache: "no-store",
            signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]),
          });
    request
      .then(async (response) => {
        if (controller.signal.aborted) return;
        if (!response) throw new Error("만난 날을 불러오지 못했어요.");
        const body = await response.json();
        if (!response.ok || !Array.isArray(body)) throw new Error("만난 날을 불러오지 못했어요.");
        if (!controller.signal.aborted) {
          setMeetingError("");
          setMeetings(body);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setMeetingError("만난 날을 불러오지 못했어요.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setMeetingLoading(false);
      });
    return () => controller.abort();
  }, [monthKey, readMeetings, refresh, meetingRetry]);

  const onMeetingSaved = useCallback((meeting: MeetingDay) => {
    setMeetings((current) => [...current.filter((item) => item.date !== meeting.date), meeting]);
    setMeetingNotice("만남 기록을 저장했어요.");
  }, []);

  useEffect(() => {
    // A manual refresh reruns this request even when the selected month is unchanged.
    void refresh;
    if (preview || status !== "ready") return;
    if (firstLoad.current) {
      firstLoad.current = false;
      if (monthKey === (initialDate || today).slice(0, 7)) return;
    }
    const controller = new AbortController();
    setLoading(true);
    fetch(`/api/appointments?month=${monthKey}`, {
      cache: "no-store",
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]),
    })
      .then(async (response) => {
        const body = await response.json();
        if (!response.ok || !Array.isArray(body)) {
          if (!controller.signal.aborted)
            setError(
              typeof body?.error === "string" && body.error
                ? body.error
                : "일정을 불러오지 못했어요.",
            );
          return;
        }
        if (!controller.signal.aborted) {
          setError("");
          setSavedEvents(body);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted)
          setError("일정을 불러오지 못했어요. 연결을 확인하고 다시 시도해 주세요.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [monthKey, preview, status, refresh, initialDate, today]);

  const onSaved = useCallback(
    (appointment: Appointment) => {
      setSavedEvents((current) =>
        [
          ...(current ?? initialEvents).filter((event) => event.id !== appointment.id),
          appointment,
        ].sort((a, b) => `${a.date}${a.time || "99"}`.localeCompare(`${b.date}${b.time || "99"}`)),
      );
      replaceView({ date: appointment.date, detail: "", edit: "", request: "" });
      if (appointment.kind !== "personal") router.refresh();
      setError("");
    },
    [replaceView, router, initialEvents],
  );

  if (editing && (preview || status === "ready"))
    return (
      <AppointmentForm
        date={selected}
        {...editing}
        onSaved={onSaved}
        onCancel={() => backView((v) => ({ ...v, edit: "", request: "" }))}
        onReload={() => {
          setEditing(null);
          setDetail(null);
          setRefresh((value) => value + 1);
        }}
      />
    );

  function changeMonth(direction: number) {
    const date = new Date(Date.UTC(year, month + direction, 1));
    const nextYear = date.getUTCFullYear(),
      nextMonth = date.getUTCMonth();
    if (nextYear < 2000 || nextYear > 2100) return;
    setSelected(calendarDate(nextYear, nextMonth, Math.min(day, daysInMonth(nextYear, nextMonth))));
  }

  if (detail)
    return (
      <section className="appointment-detail">
        <button
          type="button"
          className="icon-button detail-back"
          aria-label="일정으로 돌아가기"
          onClick={() => backView((v) => ({ ...v, detail: "" }))}
        >
          <ChevronLeft size={20} aria-hidden="true" />
        </button>
        <PageHeading>
          <p className="eyebrow">{detail.photo ? "OUR LITTLE MEMORY" : "OUR NEXT PLAN"}</p>
          <h1>{detail.kind === "personal" || preview ? detail.title : "약속"}</h1>
          {(detail.kind === "personal" || preview) && (
            <p className="muted">
              {detail.date.replaceAll("-", ".")} · {detail.time}
            </p>
          )}
        </PageHeading>
        {!preview && <LocalAppointmentTime date={detail.date} time={detail.time} zones={zones} />}
        {detail.photo && (
          <Image
            className="detail-photo"
            src="/demo/autumn.jpg"
            alt="생성된 가을 산책 예시 사진"
            width={960}
            height={640}
          />
        )}
        <section className="appointment-information" aria-label="약속 정보">
          <header className="section-heading">
            {detail.kind === "personal" || preview ? (
              <h2>{detail.kind === "personal" ? "개인 일정" : "약속 정보"}</h2>
            ) : (
              <div>
                <p className="appointment-date">
                  {detail.date.replaceAll("-", ".")} · {detail.time}
                </p>
                <h2>{detail.title}</h2>
              </div>
            )}
            {!preview && (detail.kind !== "personal" || detail.created_by === userId) && (
              <div className="section-actions">
                <button
                  type="button"
                  className="icon-button"
                  aria-label={detail.kind === "personal" ? "개인 일정 수정" : "약속 수정하기"}
                  title={detail.kind === "personal" ? "개인 일정 수정" : "약속 수정하기"}
                  onClick={() =>
                    setEditing({
                      appointment: savedEvents.find((event) => event.id === detail.id),
                      requestId: crypto.randomUUID(),
                    })
                  }
                >
                  <Pencil size={18} aria-hidden="true" />
                </button>
                {detail.kind === "personal" && (
                  <DeletePersonal
                    appointment={savedEvents.find((event) => event.id === detail.id)}
                    onDeleted={() => {
                      setSavedEvents((current) =>
                        (current ?? initialEvents).filter((event) => event.id !== detail.id),
                      );
                      setDetail(null);
                    }}
                  />
                )}
              </div>
            )}
          </header>
          <dl className="detail-list">
            <div>
              <dt>{detail.kind === "personal" ? "작성자" : "함께"}</dt>
              <dd>
                {detail.kind === "personal"
                  ? names[detail.created_by || ""] || "이름 미설정"
                  : preview
                    ? "가상 사용자 1 · 가상 사용자 2"
                    : participantNames.join(" · ") || "이름을 불러오지 못했어요"}
              </dd>
            </div>
            {detail.kind !== "personal" && (
              <div>
                <dt>장소</dt>
                <dd>
                  {preview ? (
                    <span className="appointment-place">
                      <MapPin size={14} aria-hidden="true" />
                      <span>
                        {detail.photo
                          ? "강변 산책길 (예시)"
                          : detail.place || "아직 정하지 않았어요"}
                      </span>
                    </span>
                  ) : (
                    <PlaceSearch initialQuery={detail.place || ""} compact>
                      <span className="appointment-place">
                        <MapPin size={14} aria-hidden="true" />
                        <span>{detail.place || "아직 정하지 않았어요"}</span>
                      </span>
                    </PlaceSearch>
                  )}
                </dd>
              </div>
            )}
          </dl>
          {detail.note && <p className="note-panel">{detail.note}</p>}
        </section>
        {!preview && detail.kind !== "personal" && (
          <AppointmentCourse
            key={detail.id}
            id={detail.id}
            date={detail.date}
            today={today}
            site={site}
            zones={zones}
          />
        )}
        {!preview && detail.kind !== "personal" && (
          <div className="detail-records">
            <button
              className="text-button"
              type="button"
              onClick={() => {
                setMeetingNotice("");
                pushView((v) => ({ ...v, detail: "meeting" }));
              }}
            >
              <NotebookPen size={18} aria-hidden="true" />
              만남 기록
            </button>
            <Link className="text-button" href={`/memories?date=${detail.date}`} prefetch={false}>
              <Images size={18} aria-hidden="true" />
              이날의 사진
            </Link>
          </div>
        )}
        {detail.photo && (
          <details className="photo-metadata">
            <summary>사진 정보</summary>
            <dl className="detail-list">
              <div>
                <dt>올린 사람</dt>
                <dd>가상 사용자 1 (예시)</dd>
              </div>
              <div>
                <dt>업로드</dt>
                <dd>2026.10.10 21:12</dd>
              </div>
              <div>
                <dt>촬영 정보</dt>
                <dd>iPhone 15 · 15:42 (예시)</dd>
              </div>
            </dl>
          </details>
        )}
        {preview && <p className="preview-label">화면 미리보기 · 저장되지 않는 예시 데이터</p>}
      </section>
    );

  return (
    <>
      <PageHeading>
        <div>
          <p className="eyebrow">OUR LITTLE PLANS</p>
          <h1>함께할 날들</h1>
          <p className="muted">사소한 약속도 놓치지 않도록.</p>
        </div>
        {preview && <span className="preview-badge">미리보기</span>}
      </PageHeading>
      {!preview && (
        <div
          className={
            waiting || status === "ready"
              ? "home-overview"
              : "calendar-toolbar home-calendar-toolbar"
          }
        >
          {waiting ? (
            <>
              <div className="home-quickbar">
                <Wordmark />
                <div className="home-anniversary-slot" aria-hidden="true" />
              </div>
              <div className="home-upcoming next-appointment calendar-pending" role="status">
                <p>일정을 불러오는 중</p>
                <span className="loading-spinner" aria-hidden="true" />
              </div>
            </>
          ) : status === "ready" ? (
            <>
              <div className="home-quickbar">
                <Wordmark />
                {anniversary}
                {memberCount === 1 && (
                  <Link className="text-button calendar-invite" href="/couple" prefetch={false}>
                    초대
                  </Link>
                )}
                <Link
                  href="/plans/ai"
                  prefetch={false}
                  className="icon-button home-ai-entry"
                  aria-label="위투 AI"
                  title="위투 AI"
                >
                  <We2AiIcon size={20} />
                </Link>
                <details
                  className="schedule-tools"
                  ref={scheduleTools}
                  onKeyDown={(event) => {
                    if (event.key === "Escape" && event.currentTarget.open) {
                      event.preventDefault();
                      event.currentTarget.open = false;
                      event.currentTarget.querySelector("summary")?.focus();
                    }
                  }}
                >
                  <summary className="icon-button" aria-label="일정 도구" title="일정 도구">
                    <Ellipsis size={20} aria-hidden="true" />
                  </summary>
                  <nav aria-label="일정 도구">
                    <Link
                      href={`/plans?date=${selected}`}
                      onClick={() => scheduleTools.current?.removeAttribute("open")}
                    >
                      <ListTodo size={18} aria-hidden="true" />
                      플랜
                    </Link>
                    <Link
                      href={`/today?date=${selected}`}
                      onClick={() => scheduleTools.current?.removeAttribute("open")}
                    >
                      <Route size={18} aria-hidden="true" />
                      코스
                    </Link>
                    <Link
                      href="/reminders"
                      onClick={() => scheduleTools.current?.removeAttribute("open")}
                    >
                      <CalendarDays size={18} aria-hidden="true" />
                      다가오는 일정
                    </Link>
                    <Link
                      href="/calendar/export"
                      onClick={() => scheduleTools.current?.removeAttribute("open")}
                    >
                      <Download size={18} aria-hidden="true" />
                      캘린더 내보내기
                    </Link>
                    <Link
                      href="/anniversaries"
                      onClick={() => scheduleTools.current?.removeAttribute("open")}
                    >
                      <CalendarDays size={18} aria-hidden="true" />
                      기념일
                    </Link>
                    <button
                      type="button"
                      className="calendar-refresh"
                      aria-label="일정 새로고침"
                      aria-busy={loading}
                      disabled={loading}
                      onClick={() => {
                        setRefresh((n) => n + 1);
                        router.refresh();
                        scheduleTools.current?.removeAttribute("open");
                      }}
                    >
                      <RefreshCw size={18} aria-hidden="true" />
                      일정 새로고침
                    </button>
                  </nav>
                </details>
              </div>
              <NextAppointment
                data={nextAppointment || null}
                error={nextError || ""}
                zones={zones}
                onOpen={(item) => pushView((v) => ({ ...v, date: item.date, detail: item.id }))}
              />
            </>
          ) : (
            <Link
              className="text-button"
              href={status === "guest" ? "/login" : "/couple"}
              prefetch={false}
            >
              {status === "guest"
                ? "로그인하고 약속 함께 보기"
                : status === "unlinked"
                  ? "둘의 공간 연결하기"
                  : "공간 연결 확인하기"}
            </Link>
          )}
        </div>
      )}
      {!preview && error && status !== "guest" && (
        <p className="error-message" role="alert">
          {error}
        </p>
      )}
      <LoadingRegion busy={loading} label="일정을 불러오는 중">
        <div className="calendar-workspace">
          <section className="month-calendar" aria-label="월 달력">
            <div className="month-heading">
              <h2 aria-live="polite" aria-atomic="true">
                {year}년 {month + 1}월
              </h2>
              <div className="month-actions">
                <button className="today-button" type="button" onClick={() => setSelected(today)}>
                  오늘
                </button>
                <button
                  className="icon-button"
                  type="button"
                  onClick={() => changeMonth(-1)}
                  aria-label="이전 달"
                >
                  <ChevronLeft size={18} />
                </button>
                <button
                  className="icon-button"
                  type="button"
                  onClick={() => changeMonth(1)}
                  aria-label="다음 달"
                >
                  <ChevronRight size={18} />
                </button>
              </div>
            </div>
            <div className="weekdays" aria-hidden="true">
              {weekdays.map((label) => (
                <span key={label}>{label}</span>
              ))}
            </div>
            <p id={keyboardHelpId} className="sr-only">
              방향키로 날짜와 주를 이동하고, Home·End로 주의 처음과 끝, Page Up·Down으로 월을
              이동해요. Shift와 Page Up·Down은 연도를 이동해요.
            </p>
            <div className="calendar-days" ref={calendarElement}>
              {weekdays.slice(0, leading).map((weekday) => (
                <span key={`blank-${weekday}`} aria-hidden="true" />
              ))}
              {Array.from({ length: daysInMonth(year, month) }, (_, i) => {
                const value = i + 1,
                  key = calendarDate(year, month, value),
                  hasEvent = sharedDates.has(key),
                  hasPersonal = personalDates.has(key),
                  hasMet = metDates.has(key);
                return (
                  <button
                    className={`calendar-day${(leading + i) % 7 === 0 ? " sunday" : ""}${hasEvent ? " has-event" : ""}${hasMet ? " has-meeting" : ""}${hasPersonal ? " has-personal" : ""}`}
                    key={key}
                    type="button"
                    aria-label={`${month + 1}월 ${value}일${hasEvent ? ", 약속 있음" : ""}${hasMet ? ", 만난 날" : ""}${hasPersonal ? ", 개인 일정 있음" : ""}`}
                    aria-pressed={key === selected}
                    aria-current={key === today ? "date" : undefined}
                    aria-describedby={key === selected ? keyboardHelpId : undefined}
                    data-date={key}
                    tabIndex={key === selected ? 0 : -1}
                    onKeyDown={moveDate}
                    onClick={() => {
                      setSelected(key);
                      setMeetingNotice("");
                    }}
                  >
                    <span className="day-number">
                      <span className="day-label">{value}</span>
                      {hasMet && (
                        <Check className="day-check" size={12} strokeWidth={3} aria-hidden="true" />
                      )}
                    </span>
                    <span className="day-indicators" aria-hidden="true">
                      {hasPersonal && <span className="day-personal-dot" />}
                    </span>
                  </button>
                );
              })}
            </div>
            <ul className="calendar-caption calendar-legend" aria-label="달력 표시">
              <li>
                <span className="calendar-legend-date" aria-hidden="true" />
                데이트
              </li>
              <li>
                <span className="day-personal-dot" aria-hidden="true" />
                개인
              </li>
              <li>
                <Check size={13} aria-hidden="true" />
                만난 날
              </li>
            </ul>
          </section>
          <div className="day-workspace">
            <section
              className="agenda"
              aria-label="선택한 날짜의 약속"
              aria-busy={waiting || loading}
            >
              <header className="agenda-heading">
                <div className="agenda-date-heading">
                  <h2 aria-live="polite">
                    {`${month + 1}월 ${day}일 `}
                    <small>{`${weekday}요일`}</small>
                  </h2>
                  {metDates.has(selected) && (
                    <span className="agenda-meeting">
                      <Check size={14} aria-hidden="true" />
                      만난 날
                    </span>
                  )}
                </div>
                <div className="agenda-header-actions" data-pending={waiting || undefined}>
                  {!preview && status === "ready" && (
                    <>
                      <Link
                        className="icon-button"
                        href={`/today?date=${selected}`}
                        prefetch={false}
                        aria-label={selected === today ? "오늘의 데이트 코스" : "데이트 코스"}
                        title={selected === today ? "오늘의 데이트 코스" : "데이트 코스"}
                      >
                        <Route size={18} aria-hidden="true" />
                      </Link>
                      <Link
                        className="icon-button"
                        href={`/memories?date=${selected}`}
                        prefetch={false}
                        aria-label="이 날짜의 사진"
                        title={`${month + 1}월 ${day}일 사진`}
                      >
                        <Images size={18} aria-hidden="true" />
                      </Link>
                      <button
                        type="button"
                        className="icon-button agenda-record-trigger"
                        aria-label="만남 기록"
                        title={`${month + 1}월 ${day}일 만남 기록`}
                        aria-haspopup="dialog"
                        aria-expanded={view.detail === "meeting"}
                        onClick={() => {
                          setMeetingNotice("");
                          pushView((v) => ({ ...v, detail: "meeting", edit: "", request: "" }));
                        }}
                      >
                        <NotebookPen size={18} aria-hidden="true" />
                      </button>
                      <button
                        className="icon-button day-add"
                        type="button"
                        aria-label="약속 추가하기"
                        title="약속 추가하기"
                        onClick={() => setEditing({ requestId: crypto.randomUUID() })}
                      >
                        <Plus size={21} aria-hidden="true" />
                      </button>
                    </>
                  )}
                </div>
              </header>
              {waiting ? (
                <div className="empty-state agenda-loading" aria-hidden="true">
                  <CalendarDays size={24} />
                  <h3>일정 확인 중</h3>
                  <p>약속을 불러오고 있어요.</p>
                </div>
              ) : dayEvents.length ? (
                dayEvents.map((event) => (
                  <button
                    className={`appointment-row${event.kind === "personal" ? " has-author" : ""}`}
                    type="button"
                    key={event.id}
                    onClick={() => setDetail(event)}
                  >
                    <span
                      className={`appointment-kind${event.kind === "personal" ? " personal" : ""}`}
                    >
                      {event.kind === "personal" ? "개인" : "데이트"}
                    </span>
                    <time>{event.time}</time>
                    <strong className="appointment-title">{event.title}</strong>
                    {event.kind === "personal" && (
                      <span
                        className="appointment-author"
                        title={names[event.created_by || ""] || "이름 미설정"}
                      >
                        <span className="sr-only">작성자: </span>
                        {names[event.created_by || ""] || "이름 미설정"}
                      </span>
                    )}
                    <ChevronRight size={16} aria-hidden="true" />
                  </button>
                ))
              ) : (
                <div className="empty-state">
                  <CalendarDays size={24} aria-hidden="true" />
                  <h3>아직 약속이 없어요</h3>
                  <p>함께할 시간을 담아갈 공간이에요.</p>
                </div>
              )}
            </section>
            {preview && (
              <section className="memory-section" aria-label="지난 기록">
                <h2>지난 기록</h2>
                <PhotoStory onOpen={() => setDetail(examples[0])} />
                <p className="preview-label">생성된 예시 사진 · 실제 사진이 아닙니다</p>
              </section>
            )}
          </div>
          {waiting && <script>{earlySelection}</script>}
        </div>
      </LoadingRegion>
      {!preview && status === "ready" && view.detail === "meeting" && (
        <MeetingRecordDialog
          dateLabel={`${year}년 ${month + 1}월 ${day}일`}
          onClose={() => backView((v) => ({ ...v, detail: "", edit: "", request: "" }))}
        >
          {meetingError && (
            <p className="error-message" role="alert">
              만남 기록을 불러오지 못했어요. 다시 불러온 뒤 수정해 주세요.
              <button
                type="button"
                className="text-button"
                onClick={() => setMeetingRetry((v) => v + 1)}
                disabled={meetingLoading}
              >
                다시 불러오기
              </button>
            </p>
          )}
          <LoadingRegion
            busy={meetingLoading}
            disabled={Boolean(meetingError)}
            label="만남 기록을 불러오는 중"
          >
            <MeetingDayEditor
              key={`${selected}:${meetings.find((item) => item.date === selected)?.version || 0}`}
              date={selected}
              today={today}
              record={meetings.find((item) => item.date === selected)}
              onSaved={onMeetingSaved}
              onReload={() => setMeetingRetry((value) => value + 1)}
            />
          </LoadingRegion>
          {meetingNotice && (
            <p className="settings-hint" role="status">
              {meetingNotice}
            </p>
          )}
        </MeetingRecordDialog>
      )}
      {preview && <p className="preview-label">화면 미리보기 · 저장되지 않는 예시 일정</p>}
    </>
  );
}

function MeetingRecordDialog({
  dateLabel,
  onClose,
  children,
}: {
  dateLabel: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const dialog = ref.current;
    const trigger = document.querySelector<HTMLButtonElement>(".agenda-record-trigger");
    dialog?.showModal();
    return () => {
      dialog?.close();
      queueMicrotask(() => {
        if (trigger?.isConnected) trigger.focus({ preventScroll: true });
      });
    };
  }, []);
  return (
    <dialog
      ref={ref}
      className="meeting-record-dialog"
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
    >
      <header className="section-heading">
        <h2 id={titleId}>만남 기록</h2>
        <button
          type="button"
          className="icon-button"
          aria-label="만남 기록 닫기"
          title="닫기"
          onClick={onClose}
        >
          <X size={20} aria-hidden="true" />
        </button>
      </header>
      <p className="muted">{dateLabel}</p>
      {children}
    </dialog>
  );
}

function DeletePersonal({
  appointment,
  onDeleted,
}: {
  appointment: Appointment | undefined;
  onDeleted: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  if (!appointment) return null;
  async function remove() {
    if (!appointment || pending) return;
    setPending(true);
    setError("");
    try {
      const result = await deletePersonalAppointment(appointment.id, appointment.version);
      if (result.error) setError(result.error);
      else {
        dialog.current?.close();
        onDeleted();
      }
    } catch {
      setError("일정을 삭제하지 못했어요. 다시 시도해 주세요.");
    } finally {
      setPending(false);
    }
  }
  return (
    <>
      <button
        type="button"
        className="icon-button"
        aria-label="개인 일정 삭제"
        title="개인 일정 삭제"
        onClick={() => dialog.current?.showModal()}
      >
        <Trash2 size={18} aria-hidden="true" />
      </button>
      <dialog
        ref={dialog}
        className="appointment-delete-dialog"
        aria-label="개인 일정 삭제 확인"
        onCancel={(event) => {
          if (pending) event.preventDefault();
        }}
      >
        <div className="section-heading">
          <h2>개인 일정 삭제</h2>
          <button
            type="button"
            className="icon-button"
            aria-label="삭제 취소"
            title="취소"
            disabled={pending}
            onClick={() => dialog.current?.close()}
          >
            <X size={20} aria-hidden="true" />
          </button>
        </div>
        <p>‘{appointment.title}’ 일정을 삭제할까요? 삭제한 일정은 되돌릴 수 없어요.</p>
        {error && (
          <p className="error-message" role="alert">
            {error}
          </p>
        )}
        <div className="place-search-actions">
          <button
            type="button"
            className="primary-button"
            disabled={pending}
            aria-busy={pending}
            onClick={() => void remove()}
          >
            삭제
          </button>
        </div>
      </dialog>
    </>
  );
}
