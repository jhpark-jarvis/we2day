import type { Metadata, Viewport } from "next";
import { cookies } from "next/headers";
import { AppShell } from "@/components/app-shell";
import { PwaRegistration } from "@/components/pwa-registration";
import { isChristmasSeason } from "@/lib/calendar";
import { iphoneStartupImages } from "@/lib/iphone-startup";
import { APP_BACKGROUND, resolveTheme, THEME_COOKIE } from "@/lib/theme";
import "./styles.css";

export const metadata: Metadata = {
  title: { default: "WE2DAY", template: "%s · WE2DAY" },
  description: "함께할 약속과 함께한 날을 담는 둘의 일정 공간.",
  applicationName: "WE2DAY",
  appleWebApp: {
    capable: true,
    title: "WE2DAY",
    statusBarStyle: "default",
    startupImage: iphoneStartupImages.map(({ url, media }) => ({ url, media })),
  },
  icons: { icon: "/pwa-icon/192?v=brand2", apple: "/pwa-icon/180?v=brand2" },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  themeColor: APP_BACKGROUND,
  colorScheme: "only light",
};

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  const inSeason = isChristmasSeason();
  const theme = resolveTheme((await cookies()).get(THEME_COOKIE)?.value);
  return (
    <html
      lang="ko"
      data-theme={theme}
      style={{ backgroundColor: `var(--background, ${APP_BACKGROUND})`, colorScheme: "only light" }}
    >
      <body>
        <PwaRegistration />
        <AppShell inSeason={inSeason}>{children}</AppShell>
      </body>
    </html>
  );
}
