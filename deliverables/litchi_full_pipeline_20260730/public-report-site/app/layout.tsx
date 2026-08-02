import type { Metadata } from "next";
import { headers } from "next/headers";
import { Noto_Sans_SC, Space_Grotesk } from "next/font/google";
import "./globals.css";

const notoSans = Noto_Sans_SC({
  variable: "--font-noto-sans",
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
});

const spaceGrotesk = Space_Grotesk({
  variable: "--font-space-grotesk",
  subsets: ["latin"],
});

export async function generateMetadata(): Promise<Metadata> {
  const requestHeaders = await headers();
  const host = requestHeaders.get("x-forwarded-host") ?? requestHeaders.get("host");
  const protocol = requestHeaders.get("x-forwarded-proto") ?? "https";
  const metadataBase = new URL(host ? `${protocol}://${host}` : "http://localhost:3000");

  return {
    metadataBase,
    title: "Litchi Data Report｜实时数据报告",
    description: "现场 Bag 上传、质量筛选、处理与文件统计的实时公网看板。",
    openGraph: {
      type: "website",
      title: "Litchi Data Report",
      description: "实时查看 Bag 数量、容量、质量与处理进度。",
    },
    twitter: {
      card: "summary",
      title: "Litchi Data Report",
      description: "实时查看 Bag 数量、容量、质量与处理进度。",
    },
    icons: { icon: "/favicon.svg", shortcut: "/favicon.svg" },
  };
}

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="zh-CN">
      <body className={`${notoSans.variable} ${spaceGrotesk.variable}`}>
        {children}
      </body>
    </html>
  );
}
