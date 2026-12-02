import { ImageResponse } from "next/og";
import { iphoneStartupImages } from "@/lib/iphone-startup";
import { APP_BACKGROUND } from "@/lib/theme";

export const dynamic = "force-static";
export const dynamicParams = false;

export function generateStaticParams() {
  return iphoneStartupImages.map(({ size }) => ({ size }));
}

export async function GET(_request: Request, { params }: { params: Promise<{ size: string }> }) {
  const { size } = await params;
  const screen = iphoneStartupImages.find((image) => image.size === size);
  if (!screen) return new Response(null, { status: 404 });

  return new ImageResponse(
    <div
      style={{
        display: "flex",
        width: "100%",
        height: "100%",
        alignItems: "center",
        justifyContent: "center",
        backgroundColor: APP_BACKGROUND,
        color: "#46392f",
        fontSize: 38 * screen.scale,
        fontWeight: 900,
        letterSpacing: -2 * screen.scale,
      }}
    >
      <span>WE</span>
      <span style={{ color: "#a2543e" }}>2</span>
      <span>DAY</span>
    </div>,
    {
      width: screen.pixelWidth,
      height: screen.pixelHeight,
      headers: { "Cache-Control": "public, max-age=86400" },
    },
  );
}
