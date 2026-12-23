"use client";

import { useEffect, useRef, useState } from "react";
import { isChristmasSeason } from "@/lib/calendar";

export function Christmas({ inSeason }: { inSeason: boolean }) {
  const layer = useRef<HTMLDivElement>(null);
  const [finished, setFinished] = useState(false);
  const [expired, setExpired] = useState(false);

  useEffect(() => {
    const container = layer.current;
    if (!container || expired) return;
    const canvas = container.querySelector("canvas");
    if (!canvas) return;
    const screen = window.matchMedia(
      "(max-width: 840px) and (prefers-reduced-motion: no-preference)",
    );
    const standalone = window.matchMedia("(display-mode: standalone)");
    const installed = () =>
      standalone.matches || (navigator as Navigator & { standalone?: boolean }).standalone === true;
    if (!installed()) return;

    let stop: (() => void) | undefined;
    function sync() {
      stop?.();
      stop = undefined;
      if (!container || !canvas) return;
      if (!isChristmasSeason()) {
        setExpired(true);
        return;
      }
      const active = screen.matches && installed();
      container.dataset.active = String(active);
      const visible = !document.hidden && active;
      container.dataset.paused = String(!visible);
      if (visible) stop = snowfall(canvas, container);
      else setFinished(true);
    }
    sync();
    const midnight = new Date();
    midnight.setUTCHours(15, 0, 0, 0);
    if (midnight.getTime() <= Date.now()) midnight.setUTCDate(midnight.getUTCDate() + 1);
    let timer = window.setTimeout(checkDate, midnight.getTime() - Date.now());
    function checkDate() {
      sync();
      timer = window.setTimeout(checkDate, 86_400_000);
    }
    const skip = () => setFinished(true);
    // CSS can finish before React attaches its animationend listener on cold starts.
    const fallback = window.setTimeout(skip, 2800);
    const keyboard = (e: KeyboardEvent) => {
      if (e.key === "Escape" || e.key === "Tab") skip();
    };
    document.addEventListener("keydown", keyboard);
    document.addEventListener("visibilitychange", sync);
    window.addEventListener("pageshow", sync);
    screen.addEventListener("change", sync);
    standalone.addEventListener("change", sync);
    return () => {
      stop?.();
      window.clearTimeout(timer);
      window.clearTimeout(fallback);
      delete container.dataset.active;
      document.removeEventListener("keydown", keyboard);
      document.removeEventListener("visibilitychange", sync);
      window.removeEventListener("pageshow", sync);
      screen.removeEventListener("change", sync);
      standalone.removeEventListener("change", sync);
    };
  }, [expired]);

  if (expired) return null;
  return (
    <div className="winter-visit" ref={layer} data-season={inSeason}>
      {!finished && (
        <button
          className="winter-intro"
          type="button"
          aria-label="크리스마스 인사 건너뛰기"
          onClick={() => setFinished(true)}
          onAnimationEnd={(e) => {
            if (e.target === e.currentTarget) setFinished(true);
          }}
        >
          <span className="winter-brand" aria-hidden="true">
            WE<b>2</b>DAY
          </span>
          <span className="winter-message" lang="en">
            Merry
            <br />
            Christmas
          </span>
          <span className="winter-moon" aria-hidden="true" />
          <span className="winter-village" aria-hidden="true" />
          <span className="winter-flight" aria-hidden="true" />
        </button>
      )}
      <div aria-hidden="true">
        <canvas />
      </div>
    </div>
  );
}

// One small particle field for both scenes. Keep coordinates in CSS pixels
// and cap the backing store on high-DPI screens. No frame drives React.
function snowfall(canvas: HTMLCanvasElement, ledge: HTMLElement) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const random = Math.random;
  let width = 0;
  let height = 0;
  let floor = 0;
  const flakes = Array.from({ length: 56 }, (_, i) => ({
    x: random(),
    y: random(),
    phase: random() * Math.PI * 2,
    size: 0.9 + random() ** 2 * 2.2,
    speed: 24 + random() * 44,
    crystal: i % 9 === 0,
  }));
  const bank = new Float32Array(54);
  const stars = Array.from({ length: 24 }, (_, i) => ({
    x: (i % 2 ? 0.98 : 0.02) + Math.sin(i * 0.86) * 0.013,
    y: (i + 0.45) / 24,
    radius: 2.5 + (i % 4),
    phase: i * 2.3,
  }));
  function resize() {
    if (!ctx) return;
    width = canvas.clientWidth;
    height = canvas.clientHeight;
    const scale = Math.min(devicePixelRatio || 1, 1.6);
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    floor = Math.min(height, ledge.getBoundingClientRect().bottom);
  }
  const observer = new ResizeObserver(resize);
  observer.observe(canvas);
  observer.observe(ledge.parentElement ?? ledge);
  resize();
  let id = 0;
  let last = 0;
  let start = performance.now();
  // Follow a theme change in settings without rebuilding the particle field.
  let ice = "";
  let spark = "";
  function recolor() {
    const style = getComputedStyle(ledge);
    ice = style.getPropertyValue("--winter-ice").trim() || "#b8dbe4";
    spark = style.getPropertyValue("--winter-spark").trim() || "#ffd37c";
  }
  recolor();
  const colors = new MutationObserver(recolor);
  colors.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  const frame = (now: number) => {
    id = requestAnimationFrame(frame);
    if (now - last < 40 || !height || !width) return;
    const step = Math.min(0.08, (now - last) / 1000);
    last = now;
    const intro = !!ledge.firstElementChild?.classList.contains("winter-intro");
    const ground = intro ? height : floor;
    if (intro) start = now;
    ctx.clearRect(0, 0, width, height);
    const age = Math.min(1, (now - start) / 18000);
    if (!intro) {
      // Bounded drift with a scalloped rim and small mounds where flakes landed.
      for (const [offset, fill] of [
        [0.8, ice],
        [0, "#fff"],
      ] as const) {
        ctx.fillStyle = fill;
        ctx.beginPath();
        ctx.moveTo(0, floor + 1);
        for (let i = 0; i < bank.length; i++) {
          const x = (width * i) / (bank.length - 1);
          const mound = 1.5 + Math.sin(i * 0.71) + 1.2 * Math.cos(i * 0.32);
          const depth = 0.4 + age * (1.1 + mound * 0.45) + Math.min(1.2, bank[i]);
          ctx.lineTo(x, floor - depth - offset);
        }
        ctx.lineTo(width, floor + 1);
        ctx.fill();
      }
    }
    // Put the brightest points in the page gutters, away from date markers.
    for (const star of stars) {
      const x = width * (intro ? (star.phase * 1.6) % 1 : star.x);
      const y = ground * star.y;
      const glow = (1 + Math.sin(now / 640 + star.phase)) / 2;
      const r = star.radius * (0.38 + glow * 0.85);
      ctx.globalAlpha = 0.14 + glow ** 2 * 0.78;
      ctx.fillStyle = spark;
      ctx.shadowColor = spark;
      ctx.shadowBlur = 7;
      ctx.beginPath();
      ctx.moveTo(x, y - r);
      ctx.quadraticCurveTo(x + 0.15 * r, y - 0.15 * r, x + 0.8 * r, y);
      ctx.quadraticCurveTo(x + 0.15 * r, y + 0.15 * r, x, y + r);
      ctx.quadraticCurveTo(x - 0.15 * r, y + 0.15 * r, x - 0.8 * r, y);
      ctx.quadraticCurveTo(x - 0.15 * r, y - 0.15 * r, x, y - r);
      ctx.fill();
      ctx.shadowBlur = 0;
    }
    for (const flake of flakes) {
      flake.y += (flake.speed * step) / height;
      flake.x = (flake.x + ((Math.sin(now / 1400 + flake.phase) * 13 + 4) * step) / width + 1) % 1;
      const x = flake.x * width;
      const y = flake.y * height;
      if (y >= ground - (intro ? 0 : 1 + age * 2.5)) {
        if (!intro) {
          const i = Math.round(flake.x * (bank.length - 1));
          bank[i] = Math.min(4, bank[i] + 1.8);
          if (i) bank[i - 1] = Math.min(4, bank[i - 1] + 0.7);
          if (i + 1 < bank.length) bank[i + 1] = Math.min(4, bank[i + 1] + 0.7);
        }
        flake.y = -random() * 0.07;
        flake.x = random();
        continue;
      }
      const edge = Math.abs(flake.x - 0.5) * 2;
      ctx.globalAlpha = intro
        ? 0.48 + flake.size * 0.12
        : (0.11 + 0.64 * edge ** 6) * (flake.crystal ? 1 : 0.83);
      if (flake.crystal) {
        ctx.beginPath();
        for (let i = 0; i < 3; i++) {
          const angle = now / 3300 + flake.phase + (i * Math.PI) / 3;
          const dx = Math.cos(angle) * 4.6;
          const dy = Math.sin(angle) * 4.6;
          ctx.moveTo(x - dx, y - dy);
          ctx.lineTo(x + dx, y + dy);
        }
        ctx.strokeStyle = intro ? "#fff" : ice;
        ctx.lineWidth = 1.35;
        ctx.stroke();
      } else {
        ctx.beginPath();
        ctx.arc(x, y, flake.size, 0, Math.PI * 2);
        ctx.fillStyle = intro ? "#fff" : ice;
        ctx.fill();
        if (!intro && flake.size > 1.45) {
          ctx.beginPath();
          ctx.arc(x, y - 0.4, flake.size * 0.7, 0, Math.PI * 2);
          ctx.fillStyle = "#fff";
          ctx.fill();
        }
      }
    }
    ctx.globalAlpha = 1;
  };
  id = requestAnimationFrame(frame);
  return () => {
    cancelAnimationFrame(id);
    observer.disconnect();
    colors.disconnect();
    ctx.clearRect(0, 0, width, height);
  };
}
