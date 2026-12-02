"use client";
import { ChevronRight, Search } from "lucide-react";

import { useRef, useState } from "react";
import { LoadingRegion } from "@/components/loading-region";
import Link from "@/components/progress-link";
import {
  type RecordKind,
  type RecordPage,
  recordHref,
  recordKinds,
  recordStates,
  recordVisibility,
} from "@/lib/records";

export function RecordSearch({ today }: { today: string }) {
  const [kind, setKind] = useState<RecordKind>("appointment");
  const [start, setStart] = useState(`${today.slice(0, 7)}-01`),
    [end, setEnd] = useState(today);
  const [query, setQuery] = useState(""),
    [archived, setArchived] = useState(false);
  const [result, setResult] = useState<
    (RecordPage & { kind: RecordKind; signature: string }) | null
  >(null);
  const [error, setError] = useState(""),
    [pending, setPending] = useState(false);
  const filters = useRef<HTMLDetailsElement>(null);
  const signature = JSON.stringify({
    kind,
    start_date: start,
    end_date: end,
    query,
    include_archived: archived,
  });
  async function search(offset = 0) {
    if (pending) return;
    setPending(true);
    try {
      const response = await fetch("/api/records/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...JSON.parse(signature), offset }),
        cache: "no-store",
        signal: AbortSignal.timeout(15000),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "검색하지 못했어요.");
      setError("");
      setResult({
        items:
          offset && result?.signature === signature ? [...result.items, ...data.items] : data.items,
        next_offset: data.next_offset,
        kind,
        signature,
      });
      if (filters.current) filters.current.open = false;
    } catch (cause) {
      setError(
        cause instanceof Error && cause.name !== "TimeoutError" && cause.name !== "TypeError"
          ? cause.message
          : "연결하지 못했어요. 조건과 이전 결과를 유지했으니 다시 검색해 주세요.",
      );
    } finally {
      setPending(false);
    }
  }
  return (
    <LoadingRegion busy={pending} label="기록을 찾는 중">
      <section className="record-results-workspace">
        <form
          aria-label="기록 검색 조건"
          onInvalidCapture={(event) => {
            if (event.target instanceof Node && filters.current?.contains(event.target))
              filters.current.open = true;
          }}
          onSubmit={(event) => {
            event.preventDefault();
            void search();
          }}
        >
          <fieldset className="search-fields record-search-fields" disabled={pending}>
            <div className="search-query-row">
              <label className="auth-field">
                기록 검색어
                <input
                  type="search"
                  maxLength={100}
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                />
              </label>
              <button
                className="primary-button"
                type="submit"
                aria-label="기록 검색"
                aria-busy={pending}
              >
                <Search size={17} aria-hidden="true" /> 찾기
              </button>
            </div>
            <fieldset className="list-view-toggle" aria-label="기록 종류">
              {Object.entries(recordKinds).map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  aria-pressed={kind === value}
                  onClick={() => setKind(value as RecordKind)}
                >
                  {label}
                </button>
              ))}
            </fieldset>
            <details ref={filters} className="search-filter">
              <summary>
                <span>상세 필터</span>
                <small>
                  {start} – {end}
                </small>
              </summary>
              <div className="plan-basics">
                <label className="auth-field">
                  검색 시작일
                  <input
                    type="date"
                    required
                    min="2000-01-01"
                    max="2100-12-31"
                    value={start}
                    onChange={(event) => setStart(event.target.value)}
                  />
                </label>
                <label className="auth-field">
                  검색 종료일
                  <input
                    type="date"
                    required
                    min="2000-01-01"
                    max="2100-12-31"
                    value={end}
                    onChange={(event) => setEnd(event.target.value)}
                  />
                </label>
              </div>
              {(kind === "plan" || kind === "wish") && (
                <label className="annual-option">
                  <input
                    type="checkbox"
                    checked={archived}
                    onChange={(event) => setArchived(event.target.checked)}
                  />
                  보관한 기록 포함
                </label>
              )}
              <p className="settings-hint">
                최대 366일 ·{" "}
                {
                  {
                    appointment: "약속 날짜",
                    plan: "현재 초안 날짜",
                    report: "회고에 보존한 확정 날짜",
                    wish: "위시를 만든 한국 날짜",
                  }[kind]
                }{" "}
                기준
              </p>
              <p className="settings-hint">회고는 내 원문과 상대가 공유한 내용만 보여요.</p>
            </details>
          </fieldset>
        </form>
        {error && <p role="alert">{error}</p>}
        {result && (
          <section aria-label="기록 검색 결과" aria-busy={pending}>
            <h2>{recordKinds[result.kind]} 검색 결과</h2>
            {result.signature !== signature && (
              <p role="status">검색 조건이 바뀌었어요. 기록 검색을 눌러 갱신해 주세요.</p>
            )}
            {!result.items.length && <p>조건에 맞는 기록이 없어요.</p>}
            {result.items.map((item) => (
              <article className="record-result-row" key={`${item.id}:${item.visibility || ""}`}>
                <Link
                  className="record-result-link"
                  href={recordHref(result.kind, item)}
                  aria-label={`원본 열기 · ${item.title}`}
                >
                  <span>
                    <strong>{item.title}</strong>
                    <small>
                      {item.date} · {recordStates[item.state] || item.state}
                      {item.visibility ? ` · ${recordVisibility[item.visibility]}` : ""}
                    </small>
                  </span>
                  <ChevronRight size={18} aria-hidden="true" />
                </Link>
                {item.excerpt && <p className="record-result-excerpt">{item.excerpt}</p>}
              </article>
            ))}
            {result.next_offset !== null && (
              <button
                className="text-button"
                disabled={pending || result.signature !== signature}
                type="button"
                onClick={() => void search(result.next_offset || 0)}
              >
                기록 더 보기
              </button>
            )}
          </section>
        )}
      </section>
    </LoadingRegion>
  );
}
