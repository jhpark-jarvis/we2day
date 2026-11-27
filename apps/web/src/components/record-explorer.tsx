"use client";
import dynamic from "next/dynamic";
import { useSearchParams } from "next/navigation";
import { useState } from "react";

function PanelLoading() {
  return (
    <div className="explorer-loading" role="status">
      <span className="loading-spinner" aria-hidden="true" />
      <span className="sr-only">검색 화면 준비 중</span>
    </div>
  );
}
const MonthlyMemories = dynamic(
  () => import("@/components/monthly-memories").then((m) => m.MonthlyMemories),
  { loading: PanelLoading },
);
const PhotoSearch = dynamic(() => import("@/components/photo-search").then((m) => m.PhotoSearch), {
  loading: PanelLoading,
});
const RecordSearch = dynamic(
  () => import("@/components/record-search").then((m) => m.RecordSearch),
  { loading: PanelLoading },
);

const kinds = { photos: "사진", records: "기록", monthly: "월간 추억" } as const;
type Kind = keyof typeof kinds;
export function RecordExplorer({
  today,
  initialType,
  initialMonth,
  names,
  embedded = false,
}: {
  today: string;
  initialType: Kind;
  initialMonth: string;
  names: { mine: string; partner: string };
  embedded?: boolean;
}) {
  const search = useSearchParams();
  const queryKind = search.get("type");
  const [embeddedKind, setEmbeddedKind] = useState(initialType);
  const kind = embedded
    ? embeddedKind
    : queryKind && Object.hasOwn(kinds, queryKind)
      ? (queryKind as Kind)
      : initialType;
  const [visited, setVisited] = useState<Kind[]>([initialType]);
  const select = (next: Kind) => {
    setVisited((previous) => (previous.includes(next) ? previous : [...previous, next]));
    if (embedded) {
      setEmbeddedKind(next);
      return;
    }
    const url = new URL(window.location.href);
    url.search = "";
    url.searchParams.set("type", next);
    if (next === "monthly") url.searchParams.set("month", initialMonth);
    window.history.replaceState(null, "", url);
  };
  return (
    <div className="record-explorer">
      {embedded ? (
        <fieldset className="list-view-toggle record-search-types" aria-label="검색 대상">
          {Object.entries(kinds).map(([value, label]) => (
            <button
              type="button"
              key={value}
              aria-pressed={kind === value}
              onClick={() => select(value as Kind)}
            >
              {label}
            </button>
          ))}
        </fieldset>
      ) : (
        <div className="auth-field explorer-condition">
          <label htmlFor="record-target">검색 대상</label>
          <select
            id="record-target"
            value={kind}
            onChange={(event) => {
              const next = event.target.value as Kind;
              if (Object.hasOwn(kinds, next)) select(next);
            }}
          >
            {Object.entries(kinds).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </div>
      )}
      {[...new Set([...visited, kind])].map((type) => (
        <div className="explorer-panel" key={type} hidden={kind !== type}>
          {type === "photos" ? (
            <PhotoSearch start={`${today.slice(0, 8)}01`} end={today} names={names} />
          ) : type === "records" ? (
            <RecordSearch today={today} />
          ) : (
            <MonthlyMemories initialMonth={initialMonth} />
          )}
        </div>
      ))}
    </div>
  );
}
