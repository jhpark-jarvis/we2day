"use client";
import { Check, ListRestart, Route } from "lucide-react";
import { useRouter } from "next/navigation";
import { type ReactNode, useEffect, useState, useTransition } from "react";
import { LoadingRegion } from "@/components/loading-region";
import { LocalAppointmentTime } from "@/components/local-appointment-time";
import { NaverAppHandoff } from "@/components/naver-app-handoff";
import { RefreshButton } from "@/components/workspace-controls";
import type { DatePlan } from "@/lib/plans";
import type { TimezoneView } from "@/lib/timezones";
import { changeVisit, readVisits } from "@/lib/visit-requests";
import { type VisitChange, type VisitProgress, type VisitState, visitLabels } from "@/lib/visits";

export function VisitProgressPanel({
  plan,
  today,
  selectedActivity = 0,
  onSelectActivity,
  selectedContent,
  expanded = false,
  site = "",
  zones = null,
  onRefreshPlan,
  extraActions,
}: {
  plan: DatePlan;
  today: string;
  selectedActivity?: number;
  onSelectActivity?: (index: number) => void;
  selectedContent?: ReactNode;
  expanded?: boolean;
  site?: string;
  zones?: TimezoneView | null;
  onRefreshPlan?: () => void;
  extraActions?: ReactNode;
}) {
  const router = useRouter();
  const [current, setCurrent] = useState<VisitProgress | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [attempt, setAttempt] = useState<VisitChange | null>(null);
  const [changing, run] = useTransition();
  const [refreshing, refreshPlan] = useTransition();
  const pending = changing || refreshing;
  const content = plan.published_content;
  const states = current?.states || content?.activities.map(() => "planned" as const) || [];
  const writable = loaded && !!content && content.date <= today && !plan.archived;
  useEffect(() => {
    let active = true;
    readVisits(plan.id)
      .then((response) => {
        if (!active) return;
        if (response.data) {
          setCurrent(
            response.data.find((record) => record.publication === plan.published_revision) || null,
          );
          setLoaded(true);
        } else setError(response.error);
      })
      .catch(() => {
        if (active) setError("방문 진행을 불러오지 못했어요. 연결을 확인해 주세요.");
      });
    return () => {
      active = false;
    };
  }, [plan.id, plan.published_revision]);
  function load() {
    run(async () => {
      try {
        const response = await readVisits(plan.id);
        if (!response.data) {
          setError(response.error);
          return;
        }
        setCurrent(
          response.data.find((record) => record.publication === plan.published_revision) || null,
        );
        setLoaded(true);
        setError("");
        setAttempt(null);
        setNotice("");
      } catch {
        setError("방문 진행을 불러오지 못했어요. 연결을 확인해 주세요.");
      }
    });
  }
  function save(change: VisitChange) {
    setAttempt(change);
    setError("");
    setNotice("");
    run(async () => {
      try {
        const response = await changeVisit(plan.id, change);
        if (!response.data) {
          setError(response.error);
          return;
        }
        const saved = response.data;
        setCurrent(saved);
        setAttempt(null);
        setNotice("방문 상태를 저장했어요.");
      } catch {
        setError(
          "저장 결과를 확인하지 못했어요. 같은 변경을 다시 시도하거나 최신 진행을 확인해 주세요.",
        );
      }
    });
  }
  function choose(index: number, state: VisitState) {
    save({
      publication: plan.published_revision,
      activity: index,
      state,
      expected_version: current?.version || 0,
      request_id: crypto.randomUUID(),
    });
  }
  return (
    <LoadingRegion busy={pending || (!loaded && !error)} label="방문 상태를 불러오는 중">
      <section
        className={expanded ? "visit-progress expanded-course" : "visit-progress"}
        aria-label={expanded ? "코스" : "데이트 활동"}
        aria-busy={pending}
      >
        <div className="section-heading">
          <h2>
            {expanded ? (
              <>
                <Route size={18} aria-hidden="true" /> 코스
              </>
            ) : (
              "데이트 활동"
            )}
          </h2>
          <div className="section-actions">
            {extraActions}
            <button
              className="icon-button"
              aria-label="최신 방문 진행 불러오기"
              title="방문 상태 새로고침"
              type="button"
              disabled={pending || (!loaded && !error)}
              onClick={() => load()}
            >
              <ListRestart size={19} aria-hidden="true" />
            </button>
            <RefreshButton
              label="확정 플랜 새로고침"
              pending={pending}
              onClick={() =>
                refreshPlan(() => (onRefreshPlan ? onRefreshPlan() : router.refresh()))
              }
            />
          </div>
        </div>
        {content && content.date > today && (
          <p className="settings-hint">방문 상태는 플랜 당일부터 표시할 수 있어요.</p>
        )}
        {error && (
          <p role="alert" className="error-message">
            {error}
          </p>
        )}
        {notice && (
          <p role="status" className="sr-only">
            {notice}
          </p>
        )}
        {attempt && error && (
          <button
            type="button"
            className="text-button"
            disabled={pending}
            onClick={() => save(attempt)}
          >
            같은 변경 다시 시도
          </button>
        )}
        {!expanded && content && selectedContent && (
          <div className="active-stop">
            <div className="active-stop-meta">
              <span>
                {selectedActivity + 1} / {content.activities.length} ·{" "}
                {content.activities[selectedActivity]?.time || "시간 미정"}
              </span>
              {loaded && <strong>{visitLabels[states[selectedActivity]]}</strong>}
            </div>
            <h3>{content.activities[selectedActivity]?.title}</h3>
            <p>{content.activities[selectedActivity]?.place}</p>
            {selectedContent}
          </div>
        )}
        {!expanded && (
          <div className="stop-count">
            <strong>방문 순서</strong>
            {loaded && (
              <span>
                완료 {states.filter((v) => v === "visited").length} / {states.length}
              </span>
            )}
          </div>
        )}
        <ol className={expanded ? "course-timeline" : "day-timeline"}>
          {content?.activities.map((activity, index) => (
            <li
              className={expanded ? "course-stop" : "activity-card"}
              // biome-ignore lint/suspicious/noArrayIndexKey: A publication freezes activity order.
              key={`${plan.published_revision}:${index}`}
              data-selected={!expanded && selectedActivity === index}
            >
              {expanded && (
                <div className="course-track">
                  <time>{activity.time || "시간 미정"}</time>
                  <span className="course-number">
                    {loaded && states[index] === "visited" ? (
                      <Check size={14} aria-hidden="true" />
                    ) : (
                      index + 1
                    )}
                  </span>
                </div>
              )}
              <div className={expanded ? "course-stop-card" : "activity-card-content"}>
                {expanded ? (
                  <>
                    <header className="course-stop-heading">
                      <h3>{activity.title}</h3>
                      <NaverAppHandoff
                        iconOnly
                        site={site}
                        place={activity.place}
                        mapUrl={activity.map_url}
                      />
                    </header>
                    <p className="course-stop-place">
                      {activity.place || "장소 없는 활동"}
                      {!!activity.cost && ` · ${activity.cost.toLocaleString()}원`}
                    </p>
                    <LocalAppointmentTime
                      date={content?.date || ""}
                      time={activity.time}
                      zones={zones}
                    />
                    {activity.note && (
                      <p className="course-stop-note preserve-lines">{activity.note}</p>
                    )}
                  </>
                ) : (
                  <button
                    className="timeline-item"
                    type="button"
                    aria-pressed={selectedActivity === index}
                    onClick={() => onSelectActivity?.(index)}
                  >
                    <span>{activity.time || "시간 미정"}</span>
                    <strong>{activity.title}</strong>
                    <small>
                      {activity.place || "장소 없는 활동"}
                      {!!activity.cost && ` · ${activity.cost.toLocaleString()}원`}
                    </small>
                  </button>
                )}

                <label className="visit-choice">
                  <span className="sr-only">{activity.title} 방문 상태</span>
                  <select
                    aria-label={`${activity.title} 방문 상태`}
                    value={loaded ? states[index] : ""}
                    data-state={loaded ? states[index] : ""}
                    disabled={!loaded || pending || !writable || !!attempt}
                    onChange={(e) => choose(index, e.currentTarget.value as VisitState)}
                  >
                    {!loaded && <option value="">{error ? "확인 필요" : "확인 중"}</option>}
                    {(["planned", "visited", "skipped"] as const).map((state) => (
                      <option key={state} value={state}>
                        {visitLabels[state]}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
            </li>
          ))}
        </ol>
        <p className="settings-hint">방문 상태는 예정으로 되돌릴 수 있어요.</p>
      </section>
    </LoadingRegion>
  );
}
