"use client";
import {
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  Download,
  Ellipsis,
  Images,
  ImageUp,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import dynamic from "next/dynamic";
import {
  type KeyboardEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { LoadingRegion } from "@/components/loading-region";
import { PhotoCard } from "@/components/photo-card";
import Link from "@/components/progress-link";
import { RefreshButton } from "@/components/workspace-controls";
import { takeAlbumTarget } from "@/lib/album-target";
import { calendarDate, daysInMonth, isSupportedDate, parseDate } from "@/lib/calendar";
import { usePageHistory } from "@/lib/page-history";
import type { PhotoPage, SharedPhoto } from "@/lib/photos";

const PhotoPreparation = dynamic(
  () => import("@/components/photo-preparation").then((m) => m.PhotoPreparation),
  {
    loading: () => (
      <div className="empty-state" role="status">
        사진 업로드 준비 중…
      </div>
    ),
  },
);
const RecordExplorer = dynamic(
  () => import("@/components/record-explorer").then((m) => m.RecordExplorer),
  { loading: () => <p role="status">검색 화면 준비 중…</p> },
);
type AlbumDates = { month: string; days: { date: string; count: number }[] };

export function PhotoWorkspace({
  today,
  userId,
  canSave,
  names = {},
  trash = false,
  browseHref,
  searchToday = today,
  searchNames = { mine: "", partner: "" },
  afterAlbum,
  initialAlbum,
}: {
  today: string;
  userId: string | null;
  canSave: boolean;
  names?: Record<string, string>;
  trash?: boolean;
  browseHref?: string;
  searchToday?: string;
  searchNames?: { mine: string; partner: string };
  afterAlbum?: ReactNode;
  initialAlbum?: { data: PhotoPage | null; error: string };
}) {
  const [date, setDate] = useState(trash ? "" : today);
  const [availability, setAvailability] = useState<AlbumDates>();
  const [previousAvailability, setPreviousAvailability] = useState<AlbumDates>();
  const uploadDialog = useRef<HTMLDialogElement>(null);
  const uploadTrigger = useRef<HTMLButtonElement>(null);
  const uploadOpener = useRef<HTMLButtonElement | null>(null);
  const [uploadOpened, setUploadOpened] = useState(false);
  const openUpload = (opener: HTMLButtonElement) => {
    uploadOpener.current = opener;
    setUploadOpened(true);
    uploadDialog.current?.showModal();
  };
  const [selecting, setSelecting] = useState(false);
  const [recordId, setRecordId] = useState("");
  const [items, setItems] = useState<SharedPhoto[]>(initialAlbum?.data?.items ?? []);
  const [loadedAlbum, setLoadedAlbum] = useState(initialAlbum?.data ? today : "");
  const [after, setAfter] = useState(initialAlbum?.data?.next_after ?? null);
  const [loading, setLoading] = useState(canSave && !initialAlbum);
  const [error, setError] = useState(initialAlbum?.error ?? "");
  const [refresh, setRefresh] = useState(0);
  const usingInitialAlbum = useRef(!!initialAlbum);
  const album = trash ? `trash:${date}` : date;
  const [notice, setNotice] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");
  const exportRequest = useRef<AbortController | null>(null);
  const downloadUrl = useRef("");
  useEffect(
    () => () => {
      exportRequest.current?.abort();
      if (downloadUrl.current) URL.revokeObjectURL(downloadUrl.current);
    },
    [],
  );
  const exportSelected = async () => {
    if (!selected.length || exporting) return;
    const controller = new AbortController();
    exportRequest.current = controller;
    setExporting(true);
    setExportError("");
    setNotice("");
    try {
      const response = await fetch("/api/photos/export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids: selected }),
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(70_000)]),
      });
      if (!response.ok) {
        const result = await response.json();
        throw new Error(result.error || "내보내지 못했어요.");
      }
      const blob = await response.blob();
      if (controller.signal.aborted) return;
      if (downloadUrl.current) URL.revokeObjectURL(downloadUrl.current);
      const url = URL.createObjectURL(blob);
      downloadUrl.current = url;
      const link = document.createElement("a");
      link.href = url;
      link.download = `we2day-photos-${date}.zip`;
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => {
        URL.revokeObjectURL(url);
        if (downloadUrl.current === url) downloadUrl.current = "";
      }, 30_000);
      setNotice("선택한 압축본과 참고 정보의 ZIP 다운로드를 시작했어요.");
    } catch (failure) {
      if (!controller.signal.aborted)
        setExportError(failure instanceof Error ? failure.message : "사진을 내보내지 못했어요.");
    } finally {
      if (!controller.signal.aborted) setExporting(false);
    }
  };
  const changed = useCallback(
    (message: string, nextDate?: string) => {
      if (!trash && nextDate) setDate(nextDate);
      setNotice(message);
      setRecordId("");
      setRefresh((value) => value + 1);
    },
    [trash],
  );
  const active = useRef<AbortController | null>(null);
  const loadedCursors = useRef(new Set<string>());
  const [windowInfo, setWindowInfo] = useState<{
    offset: number;
    total?: number;
    previous?: string | null;
  }>({ offset: 0 });
  const requestedDay = useRef<{ day: string; id: string } | null>(null);
  const [targetPhoto, setTargetPhoto] = useState("");
  useEffect(() => {
    if (trash || !browseHref || !canSave) return;
    const target = takeAlbumTarget(today);
    if (target) setTargetPhoto(target);
  }, [trash, browseHref, canSave, today]);
  const selectDate = (day: string, target = "") => {
    setTargetPhoto(target);
    if (day === date) {
      if (target) setError("");
      return;
    }
    requestedDay.current = target ? { day, id: target } : null;
    active.current?.abort();
    setLoading(true);
    setItems([]);
    setAfter(null);
    setWindowInfo({ offset: 0 });
    setNotice("");
    setSelecting(false);
    setDate(day);
  };
  const albumMonth = date.slice(0, 7);
  const monthDays = availability?.month === albumMonth ? availability.days : [];
  const recentDays = [...monthDays]
    .sort(
      (a, b) => Number(b.date === date) - Number(a.date === date) || b.date.localeCompare(a.date),
    )
    .slice(0, 4);
  const emptyAlbum = !trash && !loading && !error && loadedAlbum === album && !items.length;
  const [year, month] = parseDate(date);
  const previousMonth =
    !trash && isSupportedDate(date) && albumMonth !== "2000-01"
      ? calendarDate(month === 0 ? year - 1 : year, (month + 11) % 12, 1).slice(0, 7)
      : "";
  useEffect(() => {
    if (
      !browseHref ||
      !emptyAlbum ||
      availability?.month !== albumMonth ||
      monthDays.length ||
      !previousMonth
    )
      return;
    const request = new AbortController();
    void fetch(`/api/photos?month=${previousMonth}`, {
      cache: "no-store",
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(15_000)]),
    })
      .then(async (response) => {
        if (response.ok && !request.signal.aborted) {
          const data = (await response.json()) as AlbumDates;
          if (!request.signal.aborted) setPreviousAvailability(data);
        }
      })
      .catch(() => {});
    return () => request.abort();
  }, [albumMonth, availability?.month, browseHref, emptyAlbum, monthDays.length, previousMonth]);
  const emptyRecent =
    recentDays[0] ||
    (previousAvailability?.month === previousMonth
      ? [...previousAvailability.days].sort((a, b) => b.date.localeCompare(a.date))[0]
      : undefined);
  const load = useCallback(
    async (day: string, cursor: string | null = null, target = "") => {
      active.current?.abort();
      const controller = new AbortController();
      active.current = controller;
      setLoading(true);
      if (!cursor) {
        loadedCursors.current.clear();
        exportRequest.current?.abort();
        setExporting(false);
      }
      try {
        const query = new URLSearchParams();
        if (trash) query.set("trash", "true");
        if (day) query.set("date", day);
        if (cursor) query.set("after", cursor);
        if (target && !trash) query.set("target", target);
        const response = await fetch(`/api/photos?${query}`, {
          cache: "no-store",
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]),
        });
        const body: PhotoPage & { error?: string } = await response.json();
        if (controller.signal.aborted) return;
        if (
          !response.ok ||
          !Array.isArray(body?.items) ||
          body.items.some((photo) => !photo?.id || (day && photo.date !== day)) ||
          (target && !body.items.some((photo) => photo.id === target))
        ) {
          setError(
            typeof body?.error === "string" && body.error
              ? body.error
              : "사진을 찾지 못했어요. 목록을 새로고침해 주세요.",
          );
          if (target) setTargetPhoto("");
          return;
        }
        setExportError("");
        if (!cursor) {
          setWindowInfo({ offset: body.offset ?? 0, total: body.total, previous: body.previous });
          setSelected([]);
          setRecordId((current) =>
            body.items.some((photo) => photo.id === current) ? current : "",
          );
        } else loadedCursors.current.add(cursor);
        setLoadedAlbum(trash ? `trash:${day}` : day);
        setItems((previous) => {
          if (!cursor) return body.items;
          const result = [...previous];
          const seen = new Set(previous.map((photo) => photo.id));
          for (const photo of body.items) {
            if (seen.has(photo.id)) continue;
            seen.add(photo.id);
            result.push(photo);
          }
          return result;
        });
        const repeated = body.next_after && loadedCursors.current.has(body.next_after);
        setError(repeated ? "사진 목록이 변경됐어요. 새로고침해 주세요." : "");
        setAfter(repeated ? null : body.next_after);
      } catch {
        if (!controller.signal.aborted) {
          setError("사진을 불러오지 못했어요. 다시 시도해 주세요.");
          if (target) setTargetPhoto("");
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    },
    [trash],
  );
  useEffect(() => {
    if (
      !targetPhoto ||
      loading ||
      error ||
      loadedAlbum !== album ||
      trash ||
      items.some((p) => p.id === targetPhoto)
    )
      return;
    void load(date, null, targetPhoto);
  }, [targetPhoto, loading, error, loadedAlbum, album, trash, items, date, load]);
  // The request is owned by the selected date; abort old responses on date changes/unmount.
  useEffect(() => {
    if (usingInitialAlbum.current && date === today && refresh === 0 && canSave && !trash)
      return () => active.current?.abort();
    usingInitialAlbum.current = false;
    if (canSave && (trash || isSupportedDate(date))) {
      const pending = requestedDay.current;
      requestedDay.current = null;
      void load(date, null, pending?.day === date ? pending.id : "");
    } else {
      setItems([]);
      setAfter(null);
      setLoading(false);
      setError("");
    }
    return () => active.current?.abort();
  }, [date, refresh, canSave, trash, today, load]);
  return (
    <>
      {!canSave && (
        <p className="photo-local-notice">
          {browseHref && (
            <Link
              className="icon-button"
              href={browseHref}
              aria-label="기록 검색"
              title="기록 검색"
            >
              <Search size={20} aria-hidden="true" />
            </Link>
          )}
          {trash ? "사진 휴지통을 보려면 " : "사진 준비는 바로 할 수 있어요. 함께 저장하려면 "}
          <Link className="inline-link" href={userId ? "/couple" : "/login"}>
            {userId ? "둘의 공간을 연결해 주세요" : "로그인해 주세요"}
          </Link>
          .
        </p>
      )}
      {canSave && (
        <section
          className={`shared-photo-section${trash ? " photo-trash" : browseHref ? " record-album" : ""}`}
          aria-label={trash ? "둘의 사진 휴지통" : "날짜별 사진 앨범"}
        >
          <div className="calendar-toolbar album-heading">
            <div className="album-heading-date">
              {!trash && (
                <AlbumDatePicker
                  date={date || today}
                  refresh={refresh}
                  onChange={selectDate}
                  onAvailability={setAvailability}
                  showDate={!!browseHref}
                  needsRecentDates={emptyAlbum}
                />
              )}
              {!browseHref && (
                <h2>
                  {trash
                    ? "둘의 사진 휴지통"
                    : isSupportedDate(date)
                      ? `${date.slice(0, 4)}년 ${date.slice(5, 7)}월 ${date.slice(8, 10)}일`
                      : "사진을 볼 날짜를 선택해 주세요"}
                </h2>
              )}
            </div>
            <div className="photo-album-actions">
              {trash && (
                <RefreshButton
                  label="사진 새로고침"
                  pending={loading}
                  onClick={() => setRefresh((value) => value + 1)}
                />
              )}
              {!trash && browseHref && (
                <RecordSearchDialog onPhoto={selectDate} today={searchToday} names={searchNames} />
              )}
              {!trash && (
                <button
                  ref={uploadTrigger}
                  type="button"
                  className="icon-button"
                  aria-label="사진 업로드"
                  title="사진 업로드"
                  aria-haspopup="dialog"
                  onClick={(event) => openUpload(event.currentTarget)}
                >
                  <ImageUp size={21} aria-hidden="true" />
                </button>
              )}
              {!trash && (
                <AlbumTools
                  pending={loading}
                  selecting={selecting}
                  exportDisabled={
                    loading || exporting || loadedAlbum !== album || items.length === 0 || !!error
                  }
                  onRefresh={() => setRefresh((value) => value + 1)}
                  onExport={() => {
                    setSelecting(!selecting);
                    setSelected([]);
                    setExportError("");
                  }}
                />
              )}
            </div>
          </div>
          {trash && (
            <div className="trash-filters">
              <div className="auth-field">
                <label htmlFor="trash-date">기록 날짜 (선택)</label>
                <input
                  id="trash-date"
                  type="date"
                  min="2000-01-01"
                  max="2100-12-31"
                  value={date}
                  onChange={(e) => {
                    active.current?.abort();
                    setLoading(true);
                    setDate(e.target.value);
                    setRecordId("");
                    setNotice("");
                  }}
                />
              </div>
              <button
                className="text-button"
                type="button"
                onClick={() => {
                  setDate("");
                  setRecordId("");
                }}
              >
                전체 날짜
              </button>
              <div className="auth-field">
                <label htmlFor="trash-record">사진 기록</label>
                <select
                  id="trash-record"
                  value={recordId}
                  disabled={loading}
                  onChange={(e) => setRecordId(e.target.value)}
                >
                  <option value="">불러온 기록 전체</option>
                  {items.map((photo) => (
                    <option key={photo.id} value={photo.id}>
                      {photo.date} · {photo.caption || photo.filename}
                    </option>
                  ))}
                </select>
              </div>
              <p className="settings-hint">
                사진에 지정한 기록 날짜로 찾아요. 추가 기록이 있으면 ‘사진 더 보기’로 불러올 수
                있어요.
              </p>
            </div>
          )}
          <div className={browseHref ? "record-album-layout" : undefined}>
            {browseHref && !trash && (
              <aside className="record-album-dates" aria-label="앨범 날짜 목록">
                <h3>앨범 날짜</h3>
                {recentDays.length ? (
                  recentDays.map(({ date: day, count }) => (
                    <button
                      type="button"
                      key={day}
                      aria-pressed={day === date}
                      onClick={() => selectDate(day)}
                    >
                      <span>
                        {Number(day.slice(5, 7))}월 {Number(day.slice(8, 10))}일
                      </span>
                      <small>{count}장</small>
                    </button>
                  ))
                ) : (
                  <p className="muted">
                    {availability?.month === date.slice(0, 7)
                      ? "이 달에는 사진이 없어요."
                      : "달력에서 날짜를 고를 수 있어요."}
                  </p>
                )}
              </aside>
            )}
            <div className={browseHref ? "record-album-content" : undefined}>
              {notice && <p role="status">{notice}</p>}
              {trash && (
                <p className="settings-hint">
                  둘 다 사진을 복구할 수 있어요. 최소30일 보관 후 별도 확인으로 영구 삭제하며 자동
                  삭제는 하지 않아요.
                </p>
              )}
              <LoadingRegion busy={loading} label="사진을 불러오는 중" className="loading-results">
                {error && (
                  <p className="error-message" role="alert">
                    {error}
                  </p>
                )}
                <div
                  inert={loadedAlbum !== album}
                  style={{
                    visibility: loadedAlbum && loadedAlbum !== album ? "hidden" : undefined,
                  }}
                >
                  {emptyAlbum && (
                    <div className="record-album-empty">
                      <Images size={24} aria-hidden="true" />
                      <p>아직 이 날의 사진이 없어요.</p>
                      <button
                        className="primary-button"
                        type="button"
                        aria-haspopup="dialog"
                        onClick={(event) => openUpload(event.currentTarget)}
                      >
                        <ImageUp size={17} aria-hidden="true" /> 사진 올리기
                      </button>
                      {emptyRecent && (
                        <button
                          type="button"
                          className="album-recent-link"
                          onClick={() => selectDate(emptyRecent.date)}
                        >
                          <span>
                            최근 앨범 · {Number(emptyRecent.date.slice(5, 7))}월{" "}
                            {Number(emptyRecent.date.slice(8, 10))}일
                          </span>
                          <span>
                            {emptyRecent.count}장 <ChevronRight size={16} aria-hidden="true" />
                          </span>
                        </button>
                      )}
                    </div>
                  )}
                  {trash && !error && !items.length && (
                    <p className="muted">휴지통이 비어 있어요.</p>
                  )}
                  {!trash && items.length > 0 && (
                    <p className="album-photo-count">
                      {selecting
                        ? "최대 20장 · 압축본과 원본 찾기 정보"
                        : `사진 ${windowInfo.total ?? items.length}${after && !windowInfo.total ? "+" : ""}장`}
                    </p>
                  )}
                  {windowInfo.previous && !trash && (
                    <button
                      type="button"
                      className="auth-button"
                      disabled={loading}
                      onClick={() => {
                        setError("");
                        setTargetPhoto(windowInfo.previous || "");
                      }}
                    >
                      이전 사진 더 보기
                    </button>
                  )}
                  <PhotoCollection
                    offset={windowInfo.offset}
                    total={windowInfo.total}
                    key={album}
                    carousel={!trash}
                    items={recordId ? items.filter((photo) => photo.id === recordId) : items}
                    target={loadedAlbum === album ? targetPhoto : ""}
                    onLocated={setTargetPhoto}
                  >
                    {(photo, visible) => (
                      <PhotoCard
                        authorName={names[photo.created_by]}
                        key={`${photo.id}:${photo.lifecycle_version}`}
                        photo={photo}
                        priority={visible}
                        userId={userId}
                        trash={trash}
                        onChanged={changed}
                        albumPhotos={trash ? undefined : items}
                        albumOffset={windowInfo.offset}
                        albumTotal={windowInfo.total}
                        albumNames={names}
                        onViewerReturn={setTargetPhoto}
                        selected={selected.includes(photo.id)}
                        selectingDisabled={exporting}
                        onSelect={
                          selecting
                            ? () => {
                                if (!selected.includes(photo.id) && selected.length >= 20) {
                                  setExportError("한 번에 최대20장까지 선택해 주세요.");
                                  return;
                                }
                                setExportError("");
                                setSelected((current) =>
                                  current.includes(photo.id)
                                    ? current.filter((id) => id !== photo.id)
                                    : [...current, photo.id],
                                );
                              }
                            : undefined
                        }
                      />
                    )}
                  </PhotoCollection>
                  {after && (
                    <button
                      className="auth-button"
                      type="button"
                      disabled={loading}
                      onClick={() => void load(date, after)}
                    >
                      사진 더 보기
                    </button>
                  )}
                </div>
              </LoadingRegion>
              {!trash && selecting && items.length > 0 && (
                <div className="photo-export-toolbar">
                  {exportError && (
                    <p className="error-message" role="alert">
                      {exportError}
                    </p>
                  )}
                  <div className="photo-export-actions">
                    <button
                      type="button"
                      className="text-button"
                      disabled={exporting}
                      onClick={() => {
                        setSelecting(false);
                        setSelected([]);
                        setExportError("");
                      }}
                    >
                      취소
                    </button>
                    <button
                      aria-busy={exporting}
                      className="primary-button"
                      type="button"
                      aria-label={`선택한 사진 ${selected.length}장 ZIP 내보내기`}
                      disabled={exporting || !selected.length}
                      onClick={() => void exportSelected()}
                    >
                      <Download size={17} aria-hidden="true" /> {selected.length}장 ZIP 받기
                    </button>
                  </div>
                </div>
              )}
              {browseHref && (
                <Link className="album-day-link" href={`/?date=${date}`} prefetch={false}>
                  <CalendarDays size={18} aria-hidden="true" />
                  이날의 일정
                  <ChevronRight size={16} aria-hidden="true" />
                </Link>
              )}
              {afterAlbum}
            </div>
          </div>
        </section>
      )}{" "}
      {!trash && !canSave && (
        <>
          <div className="calendar-toolbar">
            <button
              ref={uploadTrigger}
              type="button"
              className="icon-button"
              aria-label="사진 업로드"
              title="사진 업로드"
              aria-haspopup="dialog"
              onClick={(event) => openUpload(event.currentTarget)}
            >
              <ImageUp size={21} aria-hidden="true" />
            </button>
          </div>
          {afterAlbum}
        </>
      )}
      {!trash && (
        <PhotoUploadDialog
          dialog={uploadDialog}
          opened={uploadOpened}
          today={date || today}
          canSave={canSave}
          onClose={() =>
            (uploadOpener.current?.isConnected
              ? uploadOpener.current
              : uploadTrigger.current
            )?.focus({ preventScroll: true })
          }
          onSaved={(day) => {
            setDate(day);
            setRefresh((value) => value + 1);
          }}
        />
      )}
    </>
  );
}

function RecordSearchDialog({
  onPhoto,
  today,
  names,
}: {
  today: string;
  names: { mine: string; partner: string };
  onPhoto: (date: string, id: string) => void;
}) {
  const [opened, setOpened] = useState(false);
  const [view, push, , back] = usePageHistory("album-search", { mode: "" });
  const dialog = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const heading = useId();
  useEffect(() => {
    if (view.mode === "search") {
      setOpened(true);
      if (!dialog.current?.open) dialog.current?.showModal();
    } else dialog.current?.close();
  }, [view.mode]);
  return (
    <>
      <button
        ref={trigger}
        type="button"
        className="icon-button"
        aria-label="기록 검색"
        title="기록 검색"
        aria-haspopup="dialog"
        onClick={() => {
          push({ mode: "search" });
        }}
      >
        <Search size={20} aria-hidden="true" />
      </button>
      <dialog
        ref={dialog}
        className="record-search-dialog"
        aria-labelledby={heading}
        onCancel={(event) => {
          if (event.target !== event.currentTarget) return;
          event.preventDefault();
          back({ mode: "" });
        }}
        onClose={(event) => {
          // Native close events can arrive after a rapid Back → Forward traversal.
          if (event.target !== event.currentTarget || event.currentTarget.open) return;
          if (!view.mode) trigger.current?.focus({ preventScroll: true });
        }}
        onClickCapture={(event) => {
          const link = event.target instanceof Element ? event.target.closest("a[href]") : null;
          if (
            link?.getAttribute("href")?.startsWith("/") &&
            !link.hasAttribute("download") &&
            !event.metaKey &&
            !event.ctrlKey &&
            !event.shiftKey &&
            !event.altKey
          ) {
            const day = link.getAttribute("data-album-date");
            const id = link.getAttribute("data-photo");
            if (day && id && isSupportedDate(day)) {
              event.preventDefault();
              push({ mode: "album" });
              onPhoto(day, id);
            }
          }
        }}
      >
        <div className="section-heading">
          <h2 id={heading}>기록 검색</h2>
          <button
            type="button"
            className="icon-button"
            aria-label="기록 검색 닫기"
            onClick={() => back({ mode: "" })}
          >
            <X size={20} aria-hidden="true" />
          </button>
        </div>
        {opened && (
          <RecordExplorer
            today={today}
            initialType="photos"
            initialMonth={today.slice(0, 7)}
            names={names}
            embedded
          />
        )}
      </dialog>
    </>
  );
}

function PhotoCollection({
  offset,
  total,
  children,
  carousel,
  items,
  target,
  onLocated,
}: {
  offset: number;
  total?: number;
  children: (photo: SharedPhoto, visible: boolean) => ReactNode;
  carousel: boolean;
  items: SharedPhoto[];
  target: string;
  onLocated: (id: string) => void;
}) {
  const count = items.length;
  const id = useId();
  const strip = useRef<HTMLElement>(null);
  const [slideIndex, setIndex] = useState(0);
  const lastIndex = Math.max(0, count - 1);
  // A search may open the very end of a window. Mount only that neighbourhood
  // on the first render, before the browser starts fetching other thumbnails.
  const requested = target ? items.findIndex((photo) => photo.id === target) : -1;
  const index = requested >= 0 ? requested : Math.min(slideIndex, lastIndex);
  const selectedPhoto = items[index];
  const pendingFocus = useRef<string>("");
  useLayoutEffect(() => {
    if (requested < 0 || !strip.current) return;
    const el = strip.current;
    const node = el.children[requested];
    if (!node) return;
    el.scrollTo({
      left: el.scrollLeft + node.getBoundingClientRect().left - el.getBoundingClientRect().left,
      behavior: "instant",
    });
    pendingFocus.current = target;
    setIndex(requested);
    onLocated("");
  }, [requested, target, onLocated]);
  // Only focus after React has mounted the target and cleared its inert attribute.
  useEffect(() => {
    if (target || !pendingFocus.current || pendingFocus.current !== selectedPhoto?.id) return;
    pendingFocus.current = "";
    if (!document.querySelector("dialog[open]")) {
      strip.current?.children[index]
        ?.querySelector<HTMLElement>(".album-photo-open")
        ?.focus({ preventScroll: true });
    }
  }, [index, selectedPhoto?.id, target]);
  useEffect(() => {
    setIndex((current) => Math.min(current, lastIndex));
  }, [lastIndex]);
  function move(next: number) {
    const element = strip.current;
    if (!element) return;
    const target = element.children[Math.max(0, Math.min(lastIndex, next))] as
      | HTMLElement
      | undefined;
    if (target)
      element.scrollTo({
        left:
          target.getBoundingClientRect().left -
          element.getBoundingClientRect().left +
          element.scrollLeft,
        behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
      });
  }
  function keydown(event: KeyboardEvent<HTMLElement>) {
    if (event.target !== event.currentTarget || !["ArrowLeft", "ArrowRight"].includes(event.key))
      return;
    event.preventDefault();
    move(index + (event.key === "ArrowRight" ? 1 : -1));
  }
  if (!carousel)
    return <div className="shared-photo-grid">{items.map((photo) => children(photo, false))}</div>;
  return (
    <>
      <section
        id={id}
        ref={strip}
        className="shared-photo-carousel"
        data-single={count === 1}
        data-scrollable={lastIndex > 0}
        aria-label="사진 슬라이드"
        tabIndex={count ? 0 : -1}
        onKeyDown={keydown}
        onScroll={() => {
          const el = strip.current;
          if (!el || el.children.length < 2) return;
          const step =
            el.children[1].getBoundingClientRect().left -
            el.children[0].getBoundingClientRect().left;
          if (step > 0)
            setIndex(Math.max(0, Math.min(lastIndex, Math.round(el.scrollLeft / step))));
        }}
      >
        {items.map((photo, position) => (
          <div key={photo.id} className="photo-slide" inert={position !== index}>
            {Math.abs(position - index) <= 1 ? children(photo, position === index) : null}
          </div>
        ))}
      </section>
      {selectedPhoto && (
        <div className="album-current">
          <strong>{selectedPhoto.caption || "함께한 하루의 한 장면"}</strong>
          <span aria-live="polite">
            {offset + index + 1} / {total ?? count}
          </span>
        </div>
      )}
      {count > 1 && (
        <nav className="photo-slide-navigation" aria-label="사진 이동">
          <button
            className="icon-button"
            type="button"
            aria-label="이전 사진"
            title="이전 사진"
            aria-controls={id}
            disabled={index === 0}
            onClick={() => move(index - 1)}
          >
            <ChevronLeft size={20} aria-hidden="true" />
          </button>
          <div className="album-previews">
            {items.map(
              (photo, i) =>
                Math.abs(index - i) <= 2 && (
                  <button
                    key={photo.id}
                    type="button"
                    aria-label={`${offset + i + 1}번째 사진`}
                    aria-current={i === index ? "true" : undefined}
                    onClick={() => move(i)}
                  >
                    {/* biome-ignore lint/performance/noImgElement: session-protected thumbnail */}
                    <img
                      alt=""
                      width={48}
                      height={48}
                      loading="lazy"
                      fetchPriority="low"
                      src={`/api/photos/${photo.id}/image?thumbnail=true`}
                    />
                  </button>
                ),
            )}
          </div>
          <button
            className="icon-button"
            type="button"
            aria-label="다음 사진"
            title="다음 사진"
            aria-controls={id}
            disabled={index >= lastIndex}
            onClick={() => move(index + 1)}
          >
            <ChevronRight size={20} aria-hidden="true" />
          </button>
        </nav>
      )}
    </>
  );
}

function PhotoUploadDialog({
  dialog,
  opened,
  today,
  canSave,
  onSaved,
  onClose,
}: {
  dialog: React.RefObject<HTMLDialogElement | null>;
  opened: boolean;
  today: string;
  canSave: boolean;
  onSaved: (date: string) => void;
  onClose: () => void;
}) {
  return (
    <dialog
      ref={dialog}
      className="photo-upload-dialog record-photo-panel photo-upload-workspace"
      aria-labelledby="photo-upload-title"
      onClose={onClose}
    >
      <div className="section-heading">
        <h2 id="photo-upload-title">사진 업로드</h2>
        <button
          type="button"
          className="icon-button"
          aria-label="사진 업로드 닫기"
          title="닫기"
          onClick={() => dialog.current?.close()}
        >
          <X size={20} aria-hidden="true" />
        </button>
      </div>
      {opened && (
        <PhotoPreparation
          today={today}
          canSave={canSave}
          onSaved={onSaved}
          onViewAlbum={() => dialog.current?.close()}
        />
      )}
    </dialog>
  );
}

function AlbumDatePicker({
  date,
  refresh,
  onChange,
  onAvailability,
  showDate = false,
  needsRecentDates,
}: {
  date: string;
  refresh: number;
  onChange: (date: string) => void;
  onAvailability: (availability: AlbumDates) => void;
  showDate?: boolean;
  needsRecentDates: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const dateLabel = useId();
  const [month, setMonth] = useState(date.slice(0, 7));
  const [days, setDays] = useState<{ date: string; count: number }[]>([]);
  const [loadedMonth, setLoadedMonth] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [opened, setOpened] = useState(false);
  const [showDateSidebar, setShowDateSidebar] = useState(false);
  useEffect(() => {
    // Match the desktop breakpoint for .record-album-dates.
    const media = window.matchMedia("(min-width: 841px)");
    const update = () => setShowDateSidebar(media.matches);
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  const shouldReadDates = opened || (showDate && (showDateSidebar || needsRecentDates));
  useEffect(() => {
    setMonth(date.slice(0, 7));
  }, [date]);
  // biome-ignore lint/correctness/useExhaustiveDependencies: refresh/retry invalidate the same month's availability
  useEffect(() => {
    if (!shouldReadDates) return;
    const controller = new AbortController();
    setLoading(true);
    void (async () => {
      try {
        const response = await fetch(`/api/photos?month=${month}`, {
          cache: "no-store",
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]),
        });
        const body = await response.json();
        if (controller.signal.aborted) return;
        if (!response.ok) {
          setError(body.error || "앨범 날짜를 불러오지 못했어요.");
          return;
        }
        setDays(body.days);
        onAvailability({ month, days: body.days });
        setLoadedMonth(month);
        setError("");
      } catch {
        if (!controller.signal.aborted)
          setError("앨범 날짜를 불러오지 못했어요. 다시 시도해 주세요.");
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    })();
    return () => controller.abort();
  }, [month, refresh, retry, onAvailability, shouldReadDates]);
  const [year, monthIndex] = parseDate(`${month}-01`);
  const start = new Date(Date.UTC(year, monthIndex, 1)).getUTCDay();
  const count = daysInMonth(year, monthIndex);
  const available = new Map(days.map((day) => [day.date, day.count]));
  function shift(delta: number) {
    const next = new Date(Date.UTC(year, monthIndex + delta, 1));
    setMonth(calendarDate(next.getUTCFullYear(), next.getUTCMonth(), 1).slice(0, 7));
  }
  return (
    <div className="album-date">
      <button
        ref={trigger}
        type="button"
        className={
          showDate ? "album-date-trigger album-date-label" : "icon-button album-date-trigger"
        }
        title="앨범 날짜"
        aria-label="앨범 날짜"
        aria-describedby={showDate ? dateLabel : undefined}
        aria-haspopup="dialog"
        onClick={() => {
          setOpened(true);
          setLoading(true);
          setRetry((value) => value + 1);
          dialog.current?.showModal();
        }}
      >
        <CalendarDays size={20} aria-hidden="true" />
        {showDate && (
          <span id={dateLabel}>
            {date.slice(0, 4)}년 {date.slice(5, 7)}월 {date.slice(8, 10)}일
          </span>
        )}
      </button>
      <dialog
        ref={dialog}
        className="photo-album-dialog"
        aria-labelledby="album-picker-title"
        onClose={() => {
          setOpened(false);
          setMonth(date.slice(0, 7));
          trigger.current?.focus();
        }}
      >
        <div className="section-heading">
          <h2 id="album-picker-title">앨범 날짜</h2>
          <button
            type="button"
            className="icon-button"
            aria-label="앨범 날짜 닫기"
            title="닫기"
            onClick={() => dialog.current?.close()}
          >
            <X size={20} aria-hidden="true" />
          </button>
        </div>
        <div className="album-month-heading">
          <button
            type="button"
            className="icon-button"
            aria-label="이전 앨범 월"
            title="이전 달"
            disabled={month === "2000-01"}
            onClick={() => shift(-1)}
          >
            <ChevronLeft size={20} aria-hidden="true" />
          </button>
          <input
            id="album-month"
            aria-label="앨범 월"
            type="month"
            min="2000-01"
            max="2100-12"
            value={month}
            onChange={(event) => {
              if (/^(20\d{2}|2100)-(0[1-9]|1[0-2])$/.test(event.target.value))
                setMonth(event.target.value);
            }}
          />
          <button
            type="button"
            className="icon-button"
            aria-label="다음 앨범 월"
            title="다음 달"
            disabled={month === "2100-12"}
            onClick={() => shift(1)}
          >
            <ChevronRight size={20} aria-hidden="true" />
          </button>
        </div>
        <LoadingRegion busy={loading} label="앨범 날짜를 불러오는 중">
          {!loading && !error && loadedMonth === month && days.length > 0 && (
            <section className="album-picker-recent" aria-label="최근 사진 날짜">
              <h3>최근 사진 날짜</h3>
              {[...days]
                .sort((a, b) => b.date.localeCompare(a.date))
                .slice(0, 3)
                .map(({ date: day, count: photos }) => (
                  <button
                    type="button"
                    key={day}
                    className="album-recent-link"
                    aria-pressed={day === date}
                    onClick={() => {
                      onChange(day);
                      dialog.current?.close();
                    }}
                  >
                    <span>
                      {Number(day.slice(5, 7))}월 {Number(day.slice(8, 10))}일
                    </span>
                    <span>
                      {photos}장 <ChevronRight size={16} aria-hidden="true" />
                    </span>
                  </button>
                ))}
            </section>
          )}
          <p className="settings-hint">사진이 있는 날짜만 선택할 수 있어요.</p>
          <section
            className="album-calendar"
            aria-label={`${year}년 ${monthIndex + 1}월 사진 날짜`}
          >
            {["일", "월", "화", "수", "목", "금", "토"].map((name) => (
              <span className="album-weekday" key={name}>
                {name}
              </span>
            ))}
            {["일", "월", "화", "수", "목", "금", "토"].slice(0, start).map((name) => (
              <span key={`blank-${name}`} />
            ))}
            {Array.from({ length: count }, (_, index) => {
              const day = calendarDate(year, monthIndex, index + 1);
              const total = available.get(day) || 0;
              return (
                <button
                  type="button"
                  key={day}
                  className="album-calendar-day"
                  disabled={loading || !!error || loadedMonth !== month || !total}
                  aria-label={`${day} · 사진 ${total}장`}
                  aria-pressed={day === date}
                  onClick={() => {
                    onChange(day);
                    dialog.current?.close();
                  }}
                >
                  {index + 1}
                  {total > 0 && loadedMonth === month && <span className="album-photo-dot" />}
                </button>
              );
            })}
          </section>
        </LoadingRegion>
        {error && (
          <div className="album-calendar-error">
            <p role="alert" className="error-message">
              {error}
            </p>
            <RefreshButton
              label="앨범 날짜 다시 불러오기"
              pending={loading}
              onClick={() => setRetry((value) => value + 1)}
            />
          </div>
        )}
        {!loading && !error && days.length === 0 && (
          <p className="settings-hint">이 달에는 사진이 없어요.</p>
        )}
      </dialog>
    </div>
  );
}

function AlbumTools({
  pending,
  selecting,
  exportDisabled,
  onRefresh,
  onExport,
}: {
  pending: boolean;
  selecting: boolean;
  exportDisabled: boolean;
  onRefresh: () => void;
  onExport: () => void;
}) {
  const details = useRef<HTMLDetailsElement>(null);
  const menuId = useId();
  useEffect(() => {
    const outside = (event: PointerEvent) => {
      if (
        details.current &&
        event.target instanceof Node &&
        !details.current.contains(event.target)
      )
        details.current.open = false;
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, []);
  const choose = (action: () => void) => {
    if (details.current) {
      details.current.open = false;
      details.current.querySelector("summary")?.focus();
    }
    action();
  };
  return (
    <details
      className="album-tools"
      ref={details}
      onKeyDown={(event) => {
        if (event.key === "Escape" && details.current?.open) {
          event.preventDefault();
          details.current.open = false;
          details.current.querySelector("summary")?.focus();
        }
      }}
    >
      <summary
        className="icon-button"
        aria-label="사진 도구"
        title="사진 도구"
        aria-controls={menuId}
      >
        <Ellipsis size={20} aria-hidden="true" />
      </summary>
      <fieldset className="album-tools-menu" id={menuId} aria-label="사진 도구 목록">
        <button
          type="button"
          disabled={pending}
          aria-busy={pending}
          onClick={() => choose(onRefresh)}
        >
          <RefreshCw size={18} aria-hidden="true" /> 사진 새로고침
        </button>
        <button
          type="button"
          disabled={exportDisabled}
          aria-pressed={selecting}
          onClick={() => choose(onExport)}
        >
          <Download size={18} aria-hidden="true" /> {selecting ? "사진 선택 닫기" : "사진 내보내기"}
        </button>
      </fieldset>
    </details>
  );
}
