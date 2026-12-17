"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { StatusBadge } from "@/components/StatusBadge";
import { api, fmtClock, fmtTime, isActive, parseClock, type Project } from "@/lib/api";

export default function Home() {
  const router = useRouter();
  const [url, setUrl] = useState("");
  const [maxClips, setMaxClips] = useState(10);
  const [partOn, setPartOn] = useState(false);
  const [fromText, setFromText] = useState("0:00:00");
  const [toText, setToText] = useState("2:00:00");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);

  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    let cancelled = false;
    api
      .listProjects()
      .then((ps) => {
        if (cancelled) return;
        setProjects(ps);
        setListError(null);
      })
      .catch((e: Error) => !cancelled && setListError(e.message));
    return () => {
      cancelled = true;
    };
  }, [tick]);

  // Poll while anything is still processing.
  const anyActive = projects?.some(isActive) ?? false;
  useEffect(() => {
    if (!anyActive) return;
    const t = setInterval(refresh, 3000);
    return () => clearInterval(t);
  }, [anyActive, refresh]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      let range: { start_s?: number; end_s?: number } | undefined;
      if (partOn) {
        const start = fromText.trim() ? parseClock(fromText) : 0;
        const end = toText.trim() ? parseClock(toText) : undefined;
        if (start == null || end === null) throw new Error("Write times like 1:30:00 (hours:minutes:seconds) or 90m.");
        if (end != null && end <= start) throw new Error("The end time must be after the start time.");
        range = { start_s: start, ...(end != null ? { end_s: end } : {}) };
      }
      const p = await api.createProject(url, maxClips, range);
      router.push(`/projects/${p.id}`);
    } catch (err) {
      setError((err as Error).message);
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-14">
      <section className="mx-auto max-w-2xl text-center">
        <h1 className="text-4xl font-bold tracking-tight sm:text-5xl">Turn long videos into viral clips</h1>
        <p className="mt-4 text-white/60">
          Paste a YouTube video or live stream link. The AI finds moments that make sense on their own, cuts them
          cleanly, reframes them to 9:16 and adds captions. For live streams, clip moments as they happen.
        </p>

        <form onSubmit={submit} className="mt-8 flex flex-col gap-3 sm:flex-row">
          <input
            type="url"
            required
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://www.youtube.com/watch?v=..."
            className="flex-1 rounded-xl border border-white/15 bg-white/5 px-4 py-3 outline-none placeholder:text-white/30 focus:border-violet-400"
          />
          <select
            value={maxClips}
            onChange={(e) => setMaxClips(Number(e.target.value))}
            className="rounded-xl border border-white/15 bg-white/5 px-3 py-3 outline-none"
            aria-label="Number of clips"
          >
            {[3, 5, 10, 15, 20].map((n) => (
              <option key={n} value={n} className="bg-neutral-900">
                up to {n} clips
              </option>
            ))}
          </select>
          <button
            type="submit"
            disabled={submitting}
            className="rounded-xl bg-violet-500 px-6 py-3 font-semibold text-white transition hover:bg-violet-400 disabled:opacity-50"
          >
            {submitting ? "Checking link…" : "Get clips"}
          </button>
        </form>
        <div className="mt-4 text-left">
          <label className="flex cursor-pointer items-center gap-2 text-sm text-white/70">
            <input type="checkbox" checked={partOn} onChange={(e) => setPartOn(e.target.checked)} className="accent-violet-500" />
            Only part of the video (good for very long videos and streams)
          </label>
          {partOn && (
            <div className="mt-3 rounded-xl border border-white/10 bg-white/[0.03] p-4">
              <div className="flex flex-wrap items-end gap-3">
                <TimeField label="From" value={fromText} onChange={setFromText} placeholder="0:00:00" />
                <TimeField label="To" value={toText} onChange={setToText} placeholder="end of video" />
                <div className="flex flex-wrap gap-2">
                  {[1, 2, 3].map((h) => (
                    <button
                      key={h}
                      type="button"
                      onClick={() => {
                        setFromText("0:00:00");
                        setToText(`${h}:00:00`);
                      }}
                      className="rounded-lg border border-white/15 px-3 py-2 text-sm hover:border-white/40"
                    >
                      First {h} h
                    </button>
                  ))}
                </div>
              </div>
              <p className="mt-3 text-xs text-white/45">{partSummary(fromText, toText)}</p>
            </div>
          )}
        </div>
        {error && <p className="mt-3 text-sm text-red-400">{error}</p>}
      </section>

      <section>
        <h2 className="mb-4 text-sm font-semibold uppercase tracking-wider text-white/50">Your projects</h2>
        {listError && <p className="text-sm text-red-400">{listError}</p>}
        {projects && projects.length === 0 && <p className="text-white/40">No projects yet. Paste a link above.</p>}
        <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {projects?.map((p) => (
            <li key={p.id}>
              <Link
                href={`/projects/${p.id}`}
                className="flex gap-3 rounded-xl border border-white/10 bg-white/[0.03] p-3 transition hover:border-white/25"
              >
                {p.thumbnail ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={p.thumbnail} alt="" className="h-16 w-28 flex-none rounded-md object-cover" />
                ) : (
                  <div className="h-16 w-28 flex-none rounded-md bg-white/10" />
                )}
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium">{p.title ?? p.source_url}</p>
                  <p className="mt-1 text-xs text-white/40">
                    {p.kind === "live"
                      ? `Live stream · ${fmtTime(p.duration_s)} recorded`
                      : p.range_end_s != null
                        ? `Part ${fmtClock(p.range_start_s ?? 0)}–${fmtClock(p.range_end_s)}`
                        : fmtTime(p.duration_s)}
                  </p>
                  <div className="mt-2">
                    <StatusBadge project={p} />
                  </div>
                </div>
              </Link>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}

function TimeField({
  label,
  value,
  onChange,
  placeholder,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  placeholder: string;
}) {
  const bad = value.trim() !== "" && parseClock(value) == null;
  return (
    <label className="text-xs text-white/50">
      {label}
      <input
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        className={`mt-1 block w-32 rounded-lg border bg-white/5 px-3 py-2 font-mono text-sm text-white outline-none focus:border-violet-400 ${
          bad ? "border-red-400" : "border-white/15"
        }`}
      />
    </label>
  );
}

function partSummary(fromText: string, toText: string): string {
  const start = fromText.trim() ? parseClock(fromText) : 0;
  const end = toText.trim() ? parseClock(toText) : undefined;
  if (start == null || end === null) return "Write times as hours:minutes:seconds, e.g. 1:30:00 (or 90m, 2h).";
  if (end != null && end <= start) return "The end time must be after the start time.";
  const length = end != null ? end - start : null;
  const len = length != null ? ` (${Math.floor(length / 3600)} h ${Math.round((length % 3600) / 60)} min)` : "";
  return `Clips will come only from ${fmtClock(start)} to ${end != null ? fmtClock(end) : "the end"}${len}. The video downloads in full (that's fastest), then only this part is transcribed and searched; the rest is deleted.`;
}
