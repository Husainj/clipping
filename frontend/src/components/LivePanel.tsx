"use client";

import { useEffect, useRef, useState } from "react";

import { api, fmtTime, type ClipRequest, type Project } from "@/lib/api";

const LENGTHS = [30, 60, 90, 120];

function requestLabel(r: ClipRequest, transcribed: number): string {
  if (r.status === "failed") return `Couldn't clip ${fmtTime(r.at_s)}: ${r.error ?? "unknown error"}`;
  if (r.status === "working") return `Cutting the clip at ${fmtTime(r.at_s)}…`;
  const behind = Math.max(0, r.at_s - transcribed);
  return behind > 2
    ? `Clip at ${fmtTime(r.at_s)}: waiting for the transcript to catch up (~${Math.ceil(behind)} s)…`
    : `Clip at ${fmtTime(r.at_s)}: queued…`;
}

export function LivePanel({ project, onChange }: { project: Project; onChange: (p?: Project) => void }) {
  const live = project.live!;
  const [length, setLength] = useState(60);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [flash, setFlash] = useState(false);
  const clipRef = useRef<() => void>(() => {});

  // The heartbeat is written every 2 s by the recorder process; a stale one means it isn't running.
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now() / 1000), 2000);
    return () => clearInterval(t);
  }, []);
  const offline = live.heartbeat_at != null ? now - live.heartbeat_at > 20 : now - project.created_at > 30;

  async function clipThat() {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.clipThat(project.id, length);
      setFlash(true);
      setTimeout(() => setFlash(false), 600);
      onChange();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    clipRef.current = clipThat;
  });

  // Press "C" anywhere on the page to clip.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const el = e.target as HTMLElement;
      if (e.key.toLowerCase() !== "c" || e.metaKey || e.ctrlKey || e.altKey) return;
      if (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT") return;
      clipRef.current();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  async function toggleAuto() {
    try {
      onChange(await api.setAutoClips(project.id, !live.auto_clips));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function stop() {
    if (!confirm("Stop recording this stream? Clips you already have are kept.")) return;
    try {
      onChange(await api.stopLive(project.id));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const lag = Math.max(0, live.recorded_s - live.transcribed_s);
  const stopping = live.state === "stopping" || live.stop_requested;
  const recording = live.state === "recording" && !stopping;

  return (
    <div className="space-y-5 rounded-2xl border border-red-500/30 bg-red-500/[0.06] p-5">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
        <span className="flex items-center gap-2 font-semibold text-red-300">
          <span className={`h-2.5 w-2.5 rounded-full bg-red-500 ${recording ? "animate-pulse" : "opacity-40"}`} />
          {stopping ? "STOPPING" : live.state === "reconnecting" ? "RECONNECTING" : live.state === "starting" ? "CONNECTING" : "LIVE"}
        </span>
        <span className="text-white/70">Recorded {fmtTime(live.recorded_s)}</span>
        <span className="text-white/40">transcript {lag < 1 ? "up to date" : `${Math.round(lag)} s behind`}</span>
        {live.chat_ok && live.chat_rate != null && <span className="text-white/40">chat {Math.round(live.chat_rate)}/min</span>}
      </div>

      {offline && (
        <p className="rounded-lg bg-amber-500/10 px-3 py-2 text-sm text-amber-200">
          The live recorder isn&apos;t responding. Make sure <code>./scripts/dev.sh</code> is running; recording resumes
          automatically when it starts.
        </p>
      )}
      {live.message && !offline && <p className="text-sm text-white/50">{live.message}</p>}

      <div className="flex flex-wrap items-center gap-3">
        <button
          onClick={clipThat}
          disabled={busy || stopping}
          className={`rounded-xl px-6 py-3 text-lg font-bold transition disabled:opacity-50 ${
            flash ? "scale-95 bg-white text-black" : "bg-red-500 text-white hover:bg-red-400"
          }`}
          title="Keyboard shortcut: C"
        >
          ✂️ Clip that!
        </button>
        <div className="flex overflow-hidden rounded-lg border border-white/15 text-sm">
          {LENGTHS.map((n) => (
            <button
              key={n}
              onClick={() => setLength(n)}
              className={`px-3 py-2 ${length === n ? "bg-white/15 font-semibold" : "text-white/60 hover:bg-white/5"}`}
            >
              last {n}s
            </button>
          ))}
        </div>
        <span className="text-xs text-white/40">or press C</span>
      </div>
      {error && <p className="text-sm text-red-400">{error}</p>}

      {live.requests.length > 0 && (
        <ul className="space-y-1 text-sm">
          {live.requests.map((r) => (
            <li key={r.id} className={r.status === "failed" ? "text-red-300" : "text-white/70"}>
              {r.status !== "failed" && <span className="mr-2 inline-block animate-spin">⏳</span>}
              {requestLabel(r, live.transcribed_s)}
            </li>
          ))}
        </ul>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-white/10 pt-4">
        <label className="flex cursor-pointer items-center gap-2 text-sm">
          <input type="checkbox" checked={live.auto_clips} onChange={toggleAuto} className="accent-violet-500" />
          AI auto-clips: the AI reviews the stream every few minutes and adds clips that work on their own
        </label>
        <button
          onClick={stop}
          disabled={stopping}
          className="rounded-lg border border-white/20 px-3 py-1.5 text-sm hover:border-white/50 disabled:opacity-50"
        >
          ■ Stop recording
        </button>
      </div>

      {live.tail.length > 0 && (
        <div>
          <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-white/40">Live transcript</p>
          <ul className="space-y-1 text-sm text-white/70">
            {live.tail.map((line, i) => (
              <li key={`${line.t}-${i}`}>
                <span className="mr-2 font-mono text-xs text-white/30">{fmtTime(line.t)}</span>
                {line.text}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
