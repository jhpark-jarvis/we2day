import {
  Bell,
  ChevronDown,
  ChevronRight,
  Clock,
  Download,
  MapPin,
  Plug,
  Smartphone,
  Trash2,
} from "lucide-react";
import type { Metadata } from "next";
import { cookies } from "next/headers";
import { Suspense } from "react";
import { PageHeading } from "@/components/page-heading";
import Link from "@/components/progress-link";
import { PushSettings } from "@/components/push-settings";
import { PwaSettings } from "@/components/pwa-settings";
import { ThemePicker } from "@/components/theme-picker";
import { callApi } from "@/lib/api";
import type { AccountRead } from "@/lib/page-reads";
import { resolveTheme, THEME_COOKIE } from "@/lib/theme";

export const metadata: Metadata = { title: "설정" };

async function accountView() {
  try {
    const account = await callApi<AccountRead>("/bootstrap/account");
    if (!account.data)
      return { status: account.status === 401 ? ("guest" as const) : ("unavailable" as const) };
    return {
      status: "ready" as const,
      identity: account.data.profiles.data?.mine?.display_name || null,
    };
  } catch {
    return { status: "unavailable" as const };
  }
}

export default async function SettingsPage() {
  const account = accountView();
  const cookieStore = await cookies();
  const theme = resolveTheme(cookieStore.get(THEME_COOKIE)?.value);
  return (
    <>
      <PageHeading>
        <div>
          <p className="eyebrow">MAKE IT YOURS</p>
          <h1>설정</h1>
          <p className="muted">우리의 공간을 편안한 모습으로.</p>
        </div>
      </PageHeading>
      <div className="settings-home">
        <Suspense
          fallback={
            <section
              className="settings-section account-settings"
              aria-label="계정 설정"
              aria-busy="true"
            >
              <h2>계정</h2>
              <p className="muted" role="status">
                계정 정보를 확인하는 중이에요.
              </p>
            </section>
          }
        >
          <AccountSettings account={account} />
        </Suspense>

        <section className="settings-section settings-menu" aria-label="일상">
          <h2>일상</h2>
          <ThemePicker initialTheme={theme} />
          <details>
            <summary>
              <Bell size={20} aria-hidden="true" />
              <span>푸시 알림</span>
              <ChevronDown size={16} aria-hidden="true" />
            </summary>
            <PushSettings />
          </details>
          <Link href="/settings/places" prefetch={false}>
            <MapPin size={20} aria-hidden="true" />
            <span>자주 가는 곳</span>
            <ChevronRight size={16} aria-hidden="true" />
          </Link>
          <Link href="/timezones" prefetch={false}>
            <Clock size={20} aria-hidden="true" />
            <span>각자의 시간대</span>
            <ChevronRight size={16} aria-hidden="true" />
          </Link>
        </section>
        <section className="settings-section settings-menu" aria-label="기록 관리">
          <h2>기록 관리</h2>
          <Link href="/settings/export" prefetch={false}>
            <Download size={20} aria-hidden="true" />
            <span>기록 내보내기</span>
            <ChevronRight size={16} aria-hidden="true" />
          </Link>
          <Link href="/settings/trash" prefetch={false}>
            <Trash2 size={20} aria-hidden="true" />
            <span>사진 휴지통</span>
            <ChevronRight size={16} aria-hidden="true" />
          </Link>
        </section>
        <section className="settings-section settings-menu" aria-label="앱과 연결">
          <h2>앱과 연결</h2>
          <Link href="/settings/agents" prefetch={false}>
            <Plug size={20} aria-hidden="true" />
            <span>에이전트 연결</span>
            <ChevronRight size={16} aria-hidden="true" />
          </Link>
          <details>
            <summary>
              <Smartphone size={20} aria-hidden="true" />
              <span>앱 설치 및 업데이트</span>
              <ChevronDown size={16} aria-hidden="true" />
            </summary>
            <PwaSettings />
          </details>
        </section>
      </div>
    </>
  );
}

async function AccountSettings({ account }: { account: ReturnType<typeof accountView> }) {
  const view = await account;
  return (
    <section className="settings-section account-settings" aria-label="계정 설정">
      <h2>계정</h2>
      {view.status === "ready" ? (
        <>
          <p className="muted">
            {view.identity ? `${view.identity}님으로 로그인했어요.` : "로그인한 상태예요."}
          </p>
          <Link className="text-button" href="/account">
            계정 관리
          </Link>
        </>
      ) : view.status === "guest" ? (
        <>
          <p className="muted">로그인하고 둘의 공간을 이용해 보세요.</p>
          <Link className="text-button" href="/login">
            로그인
          </Link>
        </>
      ) : (
        <>
          <p className="muted">계정 상태를 확인하지 못했어요. 잠시 후 다시 확인해 주세요.</p>
          <Link className="text-button" href="/settings">
            다시 확인하기
          </Link>
        </>
      )}
    </section>
  );
}
