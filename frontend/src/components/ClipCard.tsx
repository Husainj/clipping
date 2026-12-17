"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { api, fmtTime, youtubeAt, type Clip } from "@/lib/api";

const SCORE_LABELS: ["standalone" | "completeness" | "hook" | "value", string][] = [
  ["standalone", "Makes sense alone"],
  ["completeness", "Complete"],
  ["hook", "Hook"],
  ["value", "Value"],
];

const ORIGIN_BADGE: Record<string, string> = { live_manual: "✂️ You clipped", live_auto: "🤖 AI pick" };

export function ClipCard({
  clip,
  sourceUrl,
  canSeek = true,
  offset = 0,
}: {
  clip: Clip;
  sourceUrl: string;
  canSeek?: boolean;
  offset?: number; // when only part of the video was used: where that part starts in the source
}) {
  const router = useRouter();
  const [showText, setShowText] = useState(false);
  const [posting, setPosting] = useState(false);
  const [postError, setPostError] = useState<string | null>(null);

  async function postToYouTube() {
    setPosting(true);
    setPostError(null);
    try {
      const post = await api.postFromClip(clip.id);
      router.push(`/publish/${post.id}`);
    } catch (e) {
      setPostError((e as Error).message);
      setPosting(false);
    }
  }
  const duration = clip.end_s - clip.start_s;
  const fileBase = `clip-${clip.rank}-${(clip.title ?? "clip").replace(/[^\w]+/g, "-").slice(0, 40)}`;
  const hasScores = SCORE_LABELS.some(([key]) => clip.scores[key] != null);
  const badge = ORIGIN_BADGE[clip.origin];

  return (
    <article className="flex flex-col overflow-hidden rounded-2xl border border-white/10 bg-white/[0.03]">
      <div className="relative aspect-[9/16] bg-black">
        {clip.video_url && (
          <video
            src={clip.video_url}
            poster={clip.thumb_url ?? undefined}
            controls
            preload="none"
            playsInline
            className="h-full w-full object-contain"
          />
        )}
        <span className="pointer-events-none absolute left-3 top-3 rounded-full bg-black/70 px-2 py-0.5 text-xs font-semibold">
          {badge ?? `#${clip.rank}`}
        </span>
        {clip.score != null && (
          <span className="pointer-events-none absolute right-3 top-3 rounded-full bg-violet-500/90 px-2 py-0.5 text-xs font-semibold">
            {clip.score.toFixed(1)}
          </span>
        )}
      </div>

      <div className="flex flex-1 flex-col gap-3 p-4">
        <div>
          <h3 className="font-semibold leading-snug">{clip.title}</h3>
          <p className="mt-1 text-xs text-white/40">
            {fmtTime(clip.start_s + offset)}–{fmtTime(clip.end_s + offset)} · {Math.round(duration)}s
            {clip.category && <> · {clip.category.replace("_", " ")}</>}
          </p>
        </div>

        {clip.scores.confident === false && (
          <p className="rounded-lg bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
            Lower confidence: the AI reviewer wasn&apos;t sure this works on its own. Check it before posting.
          </p>
        )}

        {clip.reason && <p className="text-sm text-white/60">{clip.reason}</p>}

        {hasScores && (
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
            {SCORE_LABELS.map(([key, label]) => (
              <div key={key} className="flex justify-between">
                <dt className="text-white/40">{label}</dt>
                <dd className="font-mono">{clip.scores[key] ?? "-"}/10</dd>
              </div>
            ))}
          </dl>
        )}

        <button onClick={() => setShowText((v) => !v)} className="self-start text-xs text-violet-300 hover:text-violet-200">
          {showText ? "Hide transcript" : "Show transcript"}
        </button>
        {showText && <p className="text-sm leading-relaxed text-white/70">{clip.transcript}</p>}

        {postError && <p className="text-xs text-red-400">{postError}</p>}
        <div className="mt-auto flex flex-wrap gap-2 pt-2">
          {clip.video_url && (
            <a
              href={clip.video_url}
              download={`${fileBase}.mp4`}
              className="rounded-lg bg-violet-500 px-3 py-1.5 text-sm font-medium hover:bg-violet-400"
            >
              Download MP4
            </a>
          )}
          {clip.video_url && (
            <button
              onClick={postToYouTube}
              disabled={posting}
              className="rounded-lg bg-red-600 px-3 py-1.5 text-sm font-medium hover:bg-red-500 disabled:opacity-50"
            >
              {posting ? "Opening…" : "Upload to YouTube"}
            </button>
          )}
          {clip.srt_url && (
            <a
              href={clip.srt_url}
              download={`${fileBase}.srt`}
              className="rounded-lg border border-white/15 px-3 py-1.5 text-sm hover:border-white/40"
            >
              SRT
            </a>
          )}
          {canSeek && (
            <a
              href={youtubeAt(sourceUrl, clip.start_s + offset)}
              target="_blank"
              rel="noreferrer"
              className="rounded-lg border border-white/15 px-3 py-1.5 text-sm hover:border-white/40"
            >
              Open in source
            </a>
          )}
        </div>
      </div>
    </article>
  );
}
