"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { ClipCard } from "@/components/ClipCard";
import { LivePanel } from "@/components/LivePanel";
import { api, fmtClock, fmtTime, isActive, type Project } from "@/lib/api";

export function ProjectView() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [project, setProject] = useState<Project | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    let cancelled = false;
    api
      .getProject(id)
      .then((p) => {
        if (cancelled) return;
        setProject(p);
        setError(null);
      })
      .catch((e: Error) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [id, tick]);

  const active = project ? isActive(project) : false;
  useEffect(() => {
    if (!active) return;
    const t = setInterval(refresh, 2000);
    return () => clearInterval(t);
  }, [active, refresh]);

  async function retry(full: boolean) {
    setBusy(true);
    try {
      setProject(await api.retryProject(id, full));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function stop() {
    if (!confirm("Stop processing this video? You can press Retry later to continue where it stopped.")) return;
    setBusy(true);
    try {
      setProject(await api.cancelProject(id));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!confirm("Delete this project and all its clips?")) return;
    setBusy(true);
    try {
      await api.deleteProject(id);
      router.push("/");
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  if (error && !project) return <p className="text-red-400">{error}</p>;
  if (!project) return <p className="text-white/40">Loading…</p>;

  const isLive = project.kind === "live";
  const recording = project.status === "live";
  const allClips = project.clips ?? [];
  const liveClips = allClips.filter((c) => c.origin !== "vod").sort((a, b) => b.start_s - a.start_s);
  const clips = allClips.filter((c) => c.origin === "vod");
  const canProcessRecording = isLive && project.status === "done" && clips.length === 0;
  const offset = project.range_start_s ?? 0;
  const partLabel =
    project.range_end_s != null ? `Part ${fmtClock(project.range_start_s ?? 0)}–${fmtClock(project.range_end_s)}` : null;

  return (
    <div className="space-y-8">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <Link href="/" className="text-sm text-white/40 hover:text-white/70">
            ← All projects
          </Link>
          <h1 className="mt-2 text-2xl font-bold tracking-tight">{project.title ?? "Processing video…"}</h1>
          <p className="mt-1 truncate text-sm text-white/40">
            {isLive
              ? recording
                ? "Live stream"
                : `Recorded ${fmtTime(project.duration_s)} of a live stream`
              : partLabel
                ? `${partLabel} of the video (${fmtTime(project.duration_s)})`
                : fmtTime(project.duration_s)}{" "}
            ·{" "}
            <a href={project.source_url} target="_blank" rel="noreferrer" className="hover:text-white/70">
              {project.source_url}
            </a>
          </p>
        </div>
        <div className="flex flex-none gap-2">
          {(project.status === "done" || project.status === "failed" || project.status === "stopped") &&
            !canProcessRecording && (
            <>
              <button
                onClick={() => retry(false)}
                disabled={busy}
                className="rounded-lg border border-white/15 px-3 py-1.5 text-sm hover:border-white/40 disabled:opacity-50"
                title="Re-run. Download, transcript and AI results are reused where they already exist."
              >
                Retry
              </button>
              <button
                onClick={() => retry(true)}
                disabled={busy}
                className="rounded-lg border border-white/15 px-3 py-1.5 text-sm hover:border-white/40 disabled:opacity-50"
                title="Run the AI clip finding again from scratch (download and transcript are reused)"
              >
                Re-find clips
              </button>
            </>
          )}
          {project.status !== "processing" && !recording && (
            <button
              onClick={remove}
              disabled={busy}
              className="rounded-lg border border-red-500/30 px-3 py-1.5 text-sm text-red-300 hover:border-red-400 disabled:opacity-50"
            >
              Delete
            </button>
          )}
        </div>
      </div>

      {error && <p className="text-sm text-red-400">{error}</p>}

      {recording && project.live && <LivePanel project={project} onChange={(p) => (p ? setProject(p) : refresh())} />}

      {isLive && !recording && project.live && (
        <div className="rounded-xl border border-white/10 bg-white/[0.03] p-5 text-sm">
          <p className="font-semibold">Stream recording finished</p>
          <p className="mt-1 text-white/60">{project.live.message ?? "Recording stopped."}</p>
          {canProcessRecording && (
            <>
              <p className="mt-3 text-white/60">
                Want more? The AI can now go through the whole recording, the same way it does for a normal video, and
                pick the best clips from the full stream.
              </p>
              <button
                onClick={() => retry(false)}
                disabled={busy}
                className="mt-3 rounded-lg bg-violet-500 px-4 py-2 font-medium hover:bg-violet-400 disabled:opacity-50"
              >
                Find the best clips in the full recording
              </button>
            </>
          )}
        </div>
      )}

      {isActive(project) && !recording && (
        <div className="rounded-xl border border-white/10 bg-white/[0.03] p-5">
          <div className="flex items-center justify-between gap-3 text-sm">
            <span>{project.stage ?? "Working…"}</span>
            <span className="flex items-center gap-3">
              <span className="text-white/50">{Math.round(project.progress * 100)}%</span>
              <button
                onClick={stop}
                disabled={busy || project.stage === "Stopping…"}
                className="rounded-lg border border-white/20 px-3 py-1 text-xs hover:border-red-400 hover:text-red-300 disabled:opacity-50"
              >
                {project.stage === "Stopping…" ? "Stopping…" : "■ Stop"}
              </button>
            </span>
          </div>
          <div className="mt-3 h-2 overflow-hidden rounded-full bg-white/10">
            <div
              className="h-full rounded-full bg-violet-500 transition-all duration-700"
              style={{ width: `${Math.max(3, project.progress * 100)}%` }}
            />
          </div>
          <p className="mt-3 text-xs text-white/40">
            Everything runs on this machine. A 1-hour video usually takes 10–25 minutes. You can leave this page open
            or come back later.
          </p>
        </div>
      )}

      {project.status === "stopped" && (
        <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-5 text-sm text-amber-100">
          <p className="font-semibold">Stopped</p>
          <p className="mt-1 text-amber-100/80">
            You stopped this. Press Retry to continue; finished steps (download, transcript) are reused.
          </p>
        </div>
      )}

      {project.status === "failed" && (
        <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-5 text-sm text-red-200">
          <p className="font-semibold">Processing failed</p>
          <p className="mt-1 whitespace-pre-wrap text-red-200/80">{project.error}</p>
        </div>
      )}

      {project.status === "done" && !isLive && clips.length === 0 && (
        <p className="text-white/50">No clips were produced for this video.</p>
      )}

      {clips.length > 0 && (
        <section>
          <h2 className="mb-4 text-sm font-semibold uppercase tracking-wider text-white/50">
            {clips.length} clips{isLive ? " from the full recording" : ""} · best first
          </h2>
          <div className="grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
            {clips.map((c) => (
              <ClipCard key={c.id} clip={c} sourceUrl={project.source_url} canSeek={!isLive} offset={offset} />
            ))}
          </div>
        </section>
      )}

      {isLive && (
        <section>
          <h2 className="mb-4 text-sm font-semibold uppercase tracking-wider text-white/50">
            {liveClips.length} clip{liveClips.length === 1 ? "" : "s"} made during the stream · newest first
          </h2>
          {liveClips.length === 0 ? (
            <p className="text-sm text-white/40">
              {recording
                ? "No clips yet. Press \u201cClip that!\u201d when something good happens, or leave AI auto-clips on."
                : "No clips were made while the stream was live."}
            </p>
          ) : (
            <div className="grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
              {liveClips.map((c) => (
                <ClipCard key={c.id} clip={c} sourceUrl={project.source_url} canSeek={false} />
              ))}
            </div>
          )}
        </section>
      )}
    </div>
  );
}
