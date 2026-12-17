import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import Link from "next/link";

import { ActivityMenu } from "@/components/ActivityMenu";
import "./globals.css";

const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

export const metadata: Metadata = {
  title: "Clipper - AI viral clips from YouTube",
  description: "Paste a YouTube link, get standalone short clips that make sense.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}>
      <body className="min-h-full flex flex-col font-sans">
        <header className="border-b border-white/10">
          <div className="mx-auto flex max-w-6xl items-center justify-between px-6 py-4">
            <Link href="/" className="text-lg font-semibold tracking-tight">
              ✂️ Clipper
            </Link>
            <nav className="flex items-center gap-5 text-sm">
              <ActivityMenu />
              <Link href="/" className="text-white/70 hover:text-white">
                Clips
              </Link>
              <Link href="/publish" className="text-white/70 hover:text-white">
                Post to YouTube
              </Link>
              <span className="text-xs text-white/30">local mode</span>
            </nav>
          </div>
        </header>
        <main className="mx-auto w-full max-w-6xl flex-1 px-6 py-10">{children}</main>
      </body>
    </html>
  );
}
