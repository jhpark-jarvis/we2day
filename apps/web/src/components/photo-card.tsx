"use client";

import {
  ChevronLeft,
  ChevronRight,
  Download,
  Ellipsis,
  Info,
  Maximize2,
  Pencil,
  RotateCcw,
  Trash2,
  X,
} from "lucide-react";
import { type ReactNode, useActionState, useCallback, useEffect, useRef, useState } from "react";
import { createPortal, useFormStatus } from "react-dom";
import { changePhoto, editPhoto } from "@/app/actions/photos";
import { koreanTimestamp, type SharedPhoto } from "@/lib/photos";

function ActionSubmit({
  children,
  ready,
  icon = false,
  label,
  restore = false,
}: {
  children: ReactNode;
  ready: boolean;
  icon?: boolean;
  label: string;
  restore?: boolean;
}) {
  const { pending } = useFormStatus();
  return (
    <button
      className={icon ? "icon-button" : restore ? "photo-restore-button" : "text-button"}
      type="submit"
      disabled={!ready || pending}
      aria-busy={pending}
      aria-label={label}
      title={label}
    >
      {children}
    </button>
  );
}

function PhotoActionForm({
  photo,
  action,
  label,
  onChanged,
  icon = false,
  onError,
}: {
  photo: SharedPhoto;
  action: "trash" | "restore" | "purge";
  label: string;
  onChanged: (message: string, date?: string) => void;
  icon?: boolean;
  onError?: (message: string) => void;
}) {
  const [requestId, setRequestId] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [state, submit] = useActionState(changePhoto, { error: "" });
  useEffect(() => {
    setRequestId(crypto.randomUUID());
  }, []);
  useEffect(() => {
    if (state.changed) onChanged(state.changed);
  }, [state.changed, onChanged]);
  useEffect(() => {
    if (icon) onError?.(state.error);
  }, [state.error, icon, onError]);
  return (
    <form action={submit} className={`photo-action-form${icon ? " photo-action-icon" : ""}`}>
      <input type="hidden" name="id" value={photo.id} />
      <input type="hidden" name="version" value={photo.lifecycle_version} />
      <input type="hidden" name="request_id" value={requestId} />
      <input type="hidden" name="action" value={action} />
      {action === "purge" && (
        <>
          <p className="error-message">이 사진 파일과 기록을 영구 삭제하면 복구할 수 없어요.</p>
          <div className="auth-field">
            <label htmlFor={`purge-${photo.id}`}>확인 문구 ‘영구 삭제’ 입력</label>
            <input
              id={`purge-${photo.id}`}
              name="confirmation"
              required
              pattern="영구 삭제"
              autoComplete="off"
              placeholder="영구 삭제"
              maxLength={20}
              value={confirmation}
              onChange={(event) => setConfirmation(event.target.value)}
            />
          </div>
        </>
      )}
      <ActionSubmit
        ready={!!requestId && (action !== "purge" || confirmation === "영구 삭제")}
        icon={icon}
        label={label}
        restore={action === "restore"}
      >
        {icon ? (
          <Trash2 size={18} aria-hidden="true" />
        ) : action === "restore" ? (
          <>
            <RotateCcw size={16} aria-hidden="true" />
            복구
          </>
        ) : (
          label
        )}
      </ActionSubmit>
      {state.error && !icon && (
        <p className="error-message" role="alert">
          {state.error}
        </p>
      )}
    </form>
  );
}

export function PhotoCard({
  photo,
  priority = false,
  userId,
  trash,
  onChanged,
  selected = false,
  selectingDisabled = false,
  onSelect,
  authorName,
  albumPhotos,
  albumOffset = 0,
  albumTotal,
  onViewerReturn,
  albumNames,
}: {
  photo: SharedPhoto;
  userId: string | null;
  trash: boolean;
  onChanged: (message: string, date?: string) => void;
  selected?: boolean;
  selectingDisabled?: boolean;
  onSelect?: () => void;
  authorName?: string;
  albumPhotos?: SharedPhoto[];
  priority?: boolean;
  albumOffset?: number;
  albumTotal?: number;
  onViewerReturn?: (id: string) => void;
  albumNames?: Record<string, string>;
}) {
  const [now, setNow] = useState(0);
  const [imageError, setImageError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const checkThumbnail = useCallback((node: HTMLImageElement | null) => {
    // Eager thumbnails can finish before React attaches the error handler.
    if (node?.complete && node.naturalWidth === 0) setImageError(true);
  }, []);
  const [viewing, setViewing] = useState<string>();
  const [actionError, setActionError] = useState("");
  const [trashOptions, setTrashOptions] = useState(false);
  const [viewerPanel, setViewerPanel] = useState<"info" | "more">();
  const expanded = !!viewing;
  const viewIndex = albumPhotos?.findIndex((item) => item.id === viewing) ?? -1;
  const activePhoto = albumPhotos?.[viewIndex] || photo;
  const activeAlt = activePhoto.caption || `${activePhoto.date} 함께한 날의 사진`;
  const viewerChanged = useCallback(
    (message: string, date?: string) => {
      setViewing(undefined);
      onChanged(message, date);
    },
    [onChanged],
  );
  const viewer = useRef<HTMLDialogElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const showPhoto = (id: string) => {
    setViewerPanel(undefined);
    setViewing(id);
  };
  useEffect(() => {
    if (expanded && !viewer.current?.open) viewer.current?.showModal();
    if (expanded)
      return () => {
        const button = opener.current;
        requestAnimationFrame(() => {
          if (button?.isConnected && !button.closest("[inert]"))
            button.focus({ preventScroll: true });
        });
      };
    if (viewer.current?.open) viewer.current.close();
  }, [expanded]);
  useEffect(() => {
    if (!trash) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, [trash]);
  const imagePath = `/api/photos/${photo.id}/image${trash ? "?trash=true" : ""}`;
  const canPurge = !!photo.purge_after && new Date(photo.purge_after).valueOf() <= now;
  const thumbnail = (
    // biome-ignore lint/performance/noImgElement: private authenticated image, no public proxy
    <img
      key={attempt}
      ref={checkThumbnail}
      src={`${imagePath}${trash ? "&" : "?"}thumbnail=true`}
      alt={photo.caption || `${photo.date} 함께한 날의 사진`}
      width={photo.width}
      height={photo.height}
      loading={priority ? "eager" : "lazy"}
      fetchPriority={priority ? "high" : "auto"}
      onLoad={() => setImageError(false)}
      onError={() => setImageError(true)}
    />
  );
  return (
    <article className={trash ? "shared-photo-card photo-trash-card" : "shared-photo-card"}>
      {!trash && onSelect && (
        <label className="annual-option photo-export-choice">
          <input
            type="checkbox"
            checked={selected}
            disabled={selectingDisabled}
            onChange={onSelect}
          />
          <span className="sr-only">이 사진 내보내기 선택</span>
        </label>
      )}
      {!photo.purging_at && (
        <figure className="photo-draft-story">
          <div className="photo-image-frame">
            {onSelect ? (
              thumbnail
            ) : albumPhotos || trash ? (
              <>
                <button
                  ref={opener}
                  type="button"
                  className={trash ? "photo-trash-preview" : "album-photo-open"}
                  aria-label="사진 크게 보기"
                  title={photo.caption || "사진 크게 보기"}
                  disabled={imageError}
                  onClick={() => showPhoto(photo.id)}
                >
                  {thumbnail}
                </button>
                {albumPhotos && (
                  <fieldset className="photo-image-actions album-direct" aria-label="사진 작업">
                    <button
                      type="button"
                      className="icon-button"
                      title="전체 화면"
                      aria-label="전체 화면"
                      disabled={imageError}
                      onClick={() => showPhoto(photo.id)}
                    >
                      <Maximize2 size={18} aria-hidden="true" />
                    </button>
                    <a
                      className="icon-button"
                      href={imagePath}
                      download={`we2day-${photo.date}.webp`}
                      title="저장된 압축본 내려받기"
                      aria-label="저장된 압축본 내려받기"
                    >
                      <Download size={18} aria-hidden="true" />
                    </a>
                    <button
                      type="button"
                      className="icon-button"
                      title="사진 휴지통으로 이동"
                      aria-label="사진 휴지통으로 이동 확인"
                      onClick={() => {
                        showPhoto(photo.id);
                        setViewerPanel("more");
                      }}
                    >
                      <Trash2 size={18} aria-hidden="true" />
                    </button>
                  </fieldset>
                )}
              </>
            ) : (
              <>
                <fieldset className="photo-image-actions" aria-label="사진 작업">
                  <button
                    className="icon-button"
                    type="button"
                    ref={opener}
                    aria-label="사진 크게 보기"
                    title="사진 크게 보기"
                    disabled={imageError}
                    onClick={() => showPhoto(photo.id)}
                  >
                    <Maximize2 size={18} aria-hidden="true" />
                  </button>
                  <a
                    className="icon-button"
                    href={imagePath}
                    download={`we2day-${photo.date}.webp`}
                    aria-label="저장된 압축본 내려받기"
                    title="저장된 압축본 내려받기"
                  >
                    <Download size={18} aria-hidden="true" />
                  </a>
                  <PhotoEdit photo={photo} onChanged={onChanged} />
                  <PhotoActionForm
                    photo={photo}
                    action="trash"
                    label="사진 휴지통으로 이동"
                    onChanged={onChanged}
                    icon
                    onError={setActionError}
                  />
                </fieldset>
                {thumbnail}
              </>
            )}
          </div>
          <figcaption className={albumPhotos ? "sr-only" : undefined}>
            <small>
              {photo.date} ·{" "}
              {authorName
                ? `${authorName}님의 사진`
                : `${photo.created_by === userId ? "내가" : "상대가"} 남긴 사진`}
            </small>
            <strong>{photo.caption || "함께한 하루의 한 장면"}</strong>
          </figcaption>
        </figure>
      )}
      {expanded &&
        createPortal(
          <dialog
            ref={viewer}
            className={albumPhotos ? "photo-viewer album-photo-viewer" : "photo-viewer"}
            aria-label="사진 크게 보기"
            onClose={(event) => {
              if (event.target !== event.currentTarget) return;
              if (viewing && viewing !== photo.id) onViewerReturn?.(viewing);
              else opener.current?.focus({ preventScroll: true });
              setViewing(undefined);
            }}
          >
            {albumPhotos && <p className="album-viewer-date">{activePhoto.date}</p>}
            <button
              className="icon-button photo-viewer-close"
              type="button"
              aria-label="사진 크게 보기 닫기"
              title="닫기"
              onClick={() => viewer.current?.close()}
            >
              <X size={22} aria-hidden="true" />
            </button>
            {
              // biome-ignore lint/performance/noImgElement: same private authenticated image, no public proxy
              <img
                className="photo-viewer-image"
                src={albumPhotos ? `/api/photos/${activePhoto.id}/image` : imagePath}
                alt={activeAlt}
                width={activePhoto.width}
                height={activePhoto.height}
              />
            }
            {albumPhotos && (
              <>
                <div className="album-viewer-caption">
                  <button
                    className="icon-button"
                    type="button"
                    aria-label="이전 사진"
                    disabled={viewIndex <= 0}
                    onClick={() => showPhoto(albumPhotos[viewIndex - 1].id)}
                  >
                    <ChevronLeft size={20} aria-hidden="true" />
                  </button>
                  <div aria-live="polite">
                    <strong>{activePhoto.caption || "함께한 하루의 한 장면"}</strong>
                    <small>
                      {albumOffset + viewIndex + 1} / {albumTotal ?? albumPhotos.length}
                    </small>
                  </div>
                  <button
                    className="icon-button"
                    type="button"
                    aria-label="다음 사진"
                    disabled={viewIndex < 0 || viewIndex >= albumPhotos.length - 1}
                    onClick={() => showPhoto(albumPhotos[viewIndex + 1].id)}
                  >
                    <ChevronRight size={20} aria-hidden="true" />
                  </button>
                </div>
                {actionError && (
                  <p className="error-message" role="alert">
                    {actionError}
                  </p>
                )}
                <fieldset className="album-viewer-tools" aria-label="사진 작업">
                  <button
                    className="album-viewer-action"
                    type="button"
                    aria-expanded={viewerPanel === "info"}
                    onClick={() => setViewerPanel(viewerPanel === "info" ? undefined : "info")}
                  >
                    <Info size={17} aria-hidden="true" /> 정보
                  </button>
                  <PhotoEdit
                    key={activePhoto.id}
                    photo={activePhoto}
                    onChanged={viewerChanged}
                    labelVisible
                  />
                  <a
                    className="album-viewer-action"
                    href={`/api/photos/${activePhoto.id}/image`}
                    download={`we2day-${activePhoto.date}.webp`}
                    aria-label="저장된 압축본 내려받기"
                  >
                    <Download size={17} aria-hidden="true" /> 받기
                  </a>
                  <button
                    type="button"
                    className="icon-button"
                    aria-label="사진 더보기"
                    aria-expanded={viewerPanel === "more"}
                    onClick={() => setViewerPanel(viewerPanel === "more" ? undefined : "more")}
                  >
                    <Ellipsis size={20} aria-hidden="true" />
                  </button>
                </fieldset>
                <div hidden={viewerPanel !== "info"} className="album-viewer-extra">
                  <PhotoMetadata
                    photo={activePhoto}
                    authorName={albumNames?.[activePhoto.created_by]}
                    expanded
                  />
                </div>
                <div hidden={viewerPanel !== "more"} className="album-viewer-extra">
                  <details key={activePhoto.id}>
                    <summary>휴지통으로 이동</summary>
                    <p className="settings-hint">설정의 사진 휴지통에서 다시 복구할 수 있어요.</p>
                    <PhotoActionForm
                      photo={activePhoto}
                      action="trash"
                      label="사진 휴지통으로 이동"
                      onChanged={viewerChanged}
                    />
                  </details>
                </div>
              </>
            )}
          </dialog>,
          document.body,
        )}
      {!albumPhotos && actionError && (
        <p className="error-message" role="alert">
          {actionError}
        </p>
      )}
      {imageError && (
        <div className="calendar-toolbar">
          <p className="error-message" role="alert">
            사진을 불러오지 못했어요.
          </p>
          <button
            className="text-button"
            type="button"
            onClick={() => {
              setImageError(false);
              setAttempt((value) => value + 1);
            }}
          >
            사진 다시 불러오기
          </button>
        </div>
      )}
      {photo.purging_at && (
        <p className="photo-local-notice">
          {photo.date} · {photo.caption || "사진"}
          <br />
          영구 삭제를 진행 중이에요. 다시 시도해 파일과 기록 정리를 마무리해 주세요.
        </p>
      )}
      {!albumPhotos && !trash && <PhotoMetadata photo={photo} authorName={authorName} />}
      {trash && (
        <>
          {photo.trashed_at && (
            <p className="settings-hint">
              휴지통 이동: {koreanTimestamp(photo.trashed_at)} (한국 시간)
            </p>
          )}
          {photo.purge_after && (
            <p className="settings-hint">
              영구 삭제 가능: {koreanTimestamp(photo.purge_after)} (한국 시간)
            </p>
          )}
          {!photo.purging_at && (
            <div className="photo-trash-actions">
              <PhotoActionForm
                photo={photo}
                action="restore"
                label="원래 앨범으로 복구"
                onChanged={onChanged}
              />
              <button
                type="button"
                className="icon-button"
                aria-label="휴지통 사진 더보기"
                aria-expanded={trashOptions}
                aria-controls={`trash-options-${photo.id}`}
                onClick={() => setTrashOptions(!trashOptions)}
              >
                <Ellipsis size={20} aria-hidden="true" />
              </button>
            </div>
          )}
          <div
            className="photo-trash-options"
            id={`trash-options-${photo.id}`}
            hidden={!trashOptions && !photo.purging_at}
          >
            {!photo.purging_at && (
              <a
                className="photo-trash-download"
                href={imagePath}
                download={`we2day-${photo.date}.webp`}
              >
                <Download size={16} aria-hidden="true" />
                저장된 압축본 내려받기
              </a>
            )}
            <PhotoMetadata photo={photo} authorName={authorName} />
            {canPurge ? (
              <details className="photo-purge-confirm">
                <summary>
                  {photo.purging_at ? "영구 삭제 다시 시도" : "영구 삭제 확인 열기"}
                </summary>
                <PhotoActionForm
                  photo={photo}
                  action="purge"
                  label={photo.purging_at ? "영구 삭제 다시 시도하기" : "이 사진 영구 삭제하기"}
                  onChanged={onChanged}
                />
              </details>
            ) : (
              <p className="settings-hint">
                30일 동안 보관해요. 자동으로 삭제하지 않으며, 삭제 시작 전까지 복구할 수 있어요.
              </p>
            )}
          </div>
        </>
      )}
    </article>
  );
}

function PhotoMetadata({
  photo,
  authorName,
  expanded = false,
}: {
  photo: SharedPhoto;
  authorName?: string;
  expanded?: boolean;
}) {
  const content = (
    <dl className="detail-list photo-details">
      <div>
        <dt>올린 사람</dt>
        <dd>{authorName || "이름 미설정"}</dd>
      </div>
      <div>
        <dt>올린 시각</dt>
        <dd>{koreanTimestamp(photo.uploaded_at)} (한국 시간)</dd>
      </div>
      <div>
        <dt>원본 파일명</dt>
        <dd>{photo.filename}</dd>
      </div>
      <div>
        <dt>촬영 기기</dt>
        <dd>{photo.device || "기기 정보 없음"}</dd>
      </div>
      <div>
        <dt>촬영 시각</dt>
        <dd>{photo.captured_at ? `${photo.captured_at} (사진 기록값)` : "촬영 시각 없음"}</dd>
      </div>
      <div>
        <dt>파일 수정</dt>
        <dd>{photo.file_modified ? koreanTimestamp(photo.file_modified) : "수정 시각 없음"}</dd>
      </div>
    </dl>
  );
  return expanded ? (
    content
  ) : (
    <details className="photo-metadata">
      <summary>휴대폰에서 원본 찾기</summary>
      {content}
    </details>
  );
}

export function RecordPhotoPreview({
  photo,
  children,
  className,
}: {
  photo: { id: string; date: string; caption: string };
  children: ReactNode;
  className: string;
}) {
  const viewer = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [opened, setOpened] = useState(false);
  const label = photo.caption || `${photo.date}에 남긴 사진`;
  return (
    <>
      <button
        ref={trigger}
        type="button"
        className={className}
        aria-haspopup="dialog"
        aria-label={`${label} 크게 보기`}
        onClick={() => {
          setOpened(true);
          viewer.current?.showModal();
        }}
      >
        {children}
      </button>
      <dialog
        ref={viewer}
        className="photo-viewer album-photo-viewer record-photo-preview"
        aria-label="사진 크게 보기"
        onClose={() => {
          setOpened(false);
          trigger.current?.focus({ preventScroll: true });
        }}
      >
        <p className="album-viewer-date">{photo.date}</p>
        <button
          type="button"
          className="icon-button photo-viewer-close"
          aria-label="사진 크게 보기 닫기"
          onClick={() => viewer.current?.close()}
        >
          <X size={20} aria-hidden="true" />
        </button>
        {opened && (
          // biome-ignore lint/performance/noImgElement: private authenticated image, loaded when opened only
          <img className="photo-viewer-image" src={`/api/photos/${photo.id}/image`} alt={label} />
        )}
        {photo.caption && <p className="record-preview-caption">{photo.caption}</p>}
      </dialog>
    </>
  );
}

function PhotoEdit({
  photo,
  onChanged,
  labelVisible = false,
}: {
  photo: SharedPhoto;
  onChanged: (message: string, date?: string) => void;
  labelVisible?: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const retry = useRef({ signature: "", id: "" });
  const [date, setDate] = useState(photo.date);
  const [caption, setCaption] = useState(photo.caption);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const titleId = `photo-edit-${photo.id}`;
  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const signature = JSON.stringify([date, caption, photo.lifecycle_version]);
    if (retry.current.signature !== signature)
      retry.current = { signature, id: crypto.randomUUID() };
    setPending(true);
    setError("");
    try {
      const result = await editPhoto({
        id: photo.id,
        date,
        caption,
        expected_version: photo.lifecycle_version,
        request_id: retry.current.id,
      });
      if (result.error) setError(result.error);
      else {
        dialog.current?.close();
        onChanged("사진 정보를 저장했어요.", result.date);
      }
    } catch {
      setError("사진을 저장하지 못했어요. 입력을 확인하고 다시 시도해 주세요.");
    } finally {
      setPending(false);
    }
  }
  return (
    <>
      <button
        ref={trigger}
        type="button"
        className={labelVisible ? "album-viewer-action" : "icon-button"}
        aria-label="사진 정보 수정"
        title="사진 정보 수정"
        onClick={() => dialog.current?.showModal()}
      >
        <Pencil size={18} aria-hidden="true" />
        {labelVisible && "편집"}
      </button>
      <dialog
        ref={dialog}
        className="photo-upload-dialog record-photo-panel"
        aria-labelledby={titleId}
        onCancel={(event) => {
          if (pending) event.preventDefault();
        }}
        onClose={() => trigger.current?.focus()}
      >
        <div className="section-heading">
          <h2 id={titleId}>사진 정보</h2>
          <button
            type="button"
            className="icon-button"
            aria-label="사진 정보 닫기"
            title="닫기"
            disabled={pending}
            onClick={() => dialog.current?.close()}
          >
            <X size={20} aria-hidden="true" />
          </button>
        </div>
        <form onSubmit={save} className="photo-edit-form" aria-busy={pending}>
          <div className="auth-field">
            <label htmlFor={`${titleId}-date`}>앨범 날짜</label>
            <input
              id={`${titleId}-date`}
              type="date"
              min="2000-01-01"
              max="2100-12-31"
              required
              value={date}
              disabled={pending}
              onChange={(event) => setDate(event.target.value)}
            />
          </div>
          <div className="auth-field">
            <label htmlFor={`${titleId}-caption`}>설명</label>
            <textarea
              id={`${titleId}-caption`}
              maxLength={500}
              value={caption}
              disabled={pending}
              onChange={(event) => setCaption(event.target.value)}
            />
          </div>
          <p className="settings-hint">
            앨범 날짜와 설명만 바뀌어요. 촬영 정보와 사진 파일은 그대로예요.
          </p>
          {error && (
            <p role="alert" className="error-message">
              {error}
            </p>
          )}
          <div className="photo-edit-actions">
            <button type="submit" className="primary-button" disabled={pending}>
              {pending ? "저장 중…" : "저장"}
            </button>
          </div>
        </form>
      </dialog>
    </>
  );
}
