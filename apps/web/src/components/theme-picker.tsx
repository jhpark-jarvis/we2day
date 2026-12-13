"use client";

import { Check, ChevronDown, Palette } from "lucide-react";
import Image from "next/image";
import { useEffect, useState, useTransition } from "react";
import { saveTheme } from "@/app/actions/theme";
import { LoadingRegion } from "@/components/loading-region";
import { type Theme, themes } from "@/lib/theme";

export function ThemePicker({ initialTheme }: { initialTheme: Theme }) {
  const [selected, setSelected] = useState(initialTheme);
  const [pending, startTransition] = useTransition();
  const [error, setError] = useState("");

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", selected);
  }, [selected]);

  function choose(theme: Theme) {
    if (pending || theme === selected) return;
    const previous = selected;
    setSelected(theme);
    setError("");
    startTransition(async () => {
      try {
        await saveTheme(theme);
      } catch {
        setSelected(previous);
        setError("테마를 저장하지 못했어요. 다시 선택해 주세요.");
      }
    });
  }

  return (
    <details className="theme-fold">
      <summary>
        <Palette size={20} aria-hidden="true" />
        <span>화면 테마</span>
        <small>{themes.find((t) => t.value === selected)?.name}</small>
        <ChevronDown aria-hidden="true" size={16} />
      </summary>
      <LoadingRegion busy={pending} label="테마를 저장하는 중">
        <fieldset className="theme-options" aria-label="화면 테마">
          {themes.map((option) => (
            <button
              className="theme-option"
              type="button"
              key={option.value}
              aria-pressed={selected === option.value}
              disabled={pending}
              onClick={() => choose(option.value)}
            >
              <span className={`theme-swatch swatch-${option.value}`} aria-hidden="true">
                {option.character ? (
                  <Image
                    src={option.character}
                    alt=""
                    width={96}
                    height={96}
                    sizes="96px"
                    className="theme-character-preview"
                  />
                ) : (
                  <>
                    <span>WE2DAY</span>
                    <i />
                    <i />
                    <i />
                  </>
                )}
              </span>
              <span className="theme-option-copy">
                <strong>
                  <span>{option.name}</span>
                  {selected === option.value && (
                    <Check className="theme-check" size={18} aria-hidden="true" />
                  )}
                </strong>
                <small>{option.description}</small>
              </span>
            </button>
          ))}
        </fieldset>
      </LoadingRegion>
      <p className="settings-hint" role="status">
        선택한 테마는 이 브라우저에 1년 동안 저장돼요.
      </p>
      {error && (
        <p className="error-message" role="alert">
          {error}
        </p>
      )}
    </details>
  );
}
