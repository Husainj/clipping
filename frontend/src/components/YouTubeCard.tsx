"use client";

import { useState } from "react";

import { api, type YouTubeStatus } from "@/lib/api";

export function YouTubeCard({ status, onChange }: { status: YouTubeStatus | null; onChange: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function connect() {
    setBusy(true);
    setError(null);
    try {
      const { url } = await api.youtubeConnect(`${window.location.origin}/publish`);
      window.location.href = url;
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  async function disconnect() {
    if (!confirm("Disconnect your YouTube channel from Clipper?")) return;
    await api.youtubeDisconnect().catch(() => {});
    onChange();
  }

  if (!status) return <div className="h-20 animate-pulse rounded-2xl bg-white/[0.03]" />;

  if (!status.configured) {
    return (
      <div className="rounded-2xl border border-amber-500/30 bg-amber-500/[0.06] p-5 text-sm">
        <p className="font-semibold text-amber-200">One-time YouTube setup needed</p>
        <ol className="mt-2 list-decimal space-y-1 pl-5 text-white/70">
          <li>
            In{" "}
            <a className="text-violet-300 underline" href="https://console.cloud.google.com/" target="_blank" rel="noreferrer">
              Google Cloud Console
            </a>
            , create a project and enable <b>YouTube Data API v3</b>.
          </li>
          <li>
            OAuth consent screen: <b>External</b>, leave it in <b>Testing</b>, add your Gmail under <b>Test users</b>.
          </li>
          <li>
            Credentials → Create OAuth client ID → <b>Desktop app</b> → download the JSON.
          </li>
          <li>
            Save it as <code className="text-white">data/youtube/client_secret.json</code> in the Clipper folder, then
            reload this page.
          </li>
        </ol>
      </div>
    );
  }

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/10 bg-white/[0.03] p-4">
      <div className="flex items-center gap-3">
        {status.channel?.thumbnail ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={status.channel.thumbnail} alt="" className="h-10 w-10 rounded-full" />
        ) : (
          <div className="flex h-10 w-10 items-center justify-center rounded-full bg-red-600 text-lg">▶</div>
        )}
        <div className="text-sm">
          {status.connected ? (
            <>
              <p className="font-semibold">Connected to YouTube{status.channel ? `: ${status.channel.title}` : ""}</p>
              <p className="text-white/40">Google asks you to sign in again about once a week (test-mode app).</p>
            </>
          ) : status.needs_reconnect ? (
            <>
              <p className="font-semibold text-amber-200">YouTube login expired</p>
              <p className="text-white/40">Google ends test-app logins every 7 days. Reconnect to keep uploading.</p>
            </>
          ) : (
            <>
              <p className="font-semibold">YouTube isn&apos;t connected</p>
              <p className="text-white/40">Connect your channel once; Google will warn that the app is unverified (it&apos;s yours).</p>
            </>
          )}
          {error && <p className="mt-1 text-red-400">{error}</p>}
        </div>
      </div>
      <div className="flex gap-2">
        {!status.connected && (
          <button
            onClick={connect}
            disabled={busy}
            className="rounded-lg bg-red-600 px-4 py-2 text-sm font-semibold hover:bg-red-500 disabled:opacity-50"
          >
            {busy ? "Opening Google…" : status.needs_reconnect ? "Reconnect YouTube" : "Connect YouTube"}
          </button>
        )}
        {(status.connected || status.needs_reconnect) && (
          <button onClick={disconnect} className="rounded-lg border border-white/15 px-3 py-2 text-sm hover:border-white/40">
            Disconnect
          </button>
        )}
      </div>
    </div>
  );
}
