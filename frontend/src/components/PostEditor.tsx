"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { PostBadge } from "@/components/PostBadge";
import { SchedulePicker } from "@/components/SchedulePicker";
import { api, fmtTime, fmtWhen, isPostBusy, type Post, type PostEdit, type Privacy, type YouTubeStatus } from "@/lib/api";

const TITLE_MAX = 100;
const DESC_MAX = 4900;
const TAGS_MAX = 500;

const MIN_LEAD_S = 15 * 60;

const tagsLength = (tags: string[]) =>
  tags.reduce((n, t) => n + t.length + (t.includes(" ") ? 2 : 0), 0) + Math.max(tags.length - 1, 0);

interface Draft {
  title: string;
  description: string;
  tags: string[];
  privacy: Privacy;
  category_id: string;
  add_credit: boolean;
  publish_at: number | null;
}

function draftFrom(p: Post): Draft {
  return {
    title: p.title ?? "",
    description: p.description ?? "",
    tags: p.tags,
    privacy: p.privacy,
    category_id: p.category_id ?? "24",
    add_credit: p.add_credit,
    publish_at: p.publish_at,
  };
}

export function PostEditor() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [post, setPost] = useState<Post | null>(null);
  // Unsaved edits; while null the form shows what the server has (so AI rewrites appear live).
  const [edits, setEdits] = useState<Draft | null>(null);
  const dirty = edits !== null;
  const [tagInput, setTagInput] = useState("");
  const [categories, setCategories] = useState<Record<string, string>>({});
  const [slots, setSlots] = useState<number[]>([]);
  const [yt, setYt] = useState<YouTubeStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    api.categories().then(setCategories).catch(() => {});
    api
      .slots(id)
      .then((r) => setSlots(r.slots))
      .catch(() => {});
    api.youtubeStatus().then(setYt).catch(() => {});
  }, [id]);

  useEffect(() => {
    let cancelled = false;
    api
      .getPost(id)
      .then((p) => {
        if (cancelled) return;
        setPost(p);
        setError(null);
      })
      .catch((e: Error) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [id, tick]);

  const polling = post ? isPostBusy(post) : false;
  useEffect(() => {
    if (!polling) return;
    const t = setInterval(refresh, 1500);
    return () => clearInterval(t);
  }, [polling, refresh]);

  const draft: Draft | null = edits ?? (post ? draftFrom(post) : null);

  function edit(patch: Partial<Draft>) {
    if (draft) setEdits({ ...draft, ...patch });
  }

  function addTags(text: string) {
    const parts = text.split(",").map((t) => t.replace(/#/g, "").trim()).filter(Boolean);
    if (!parts.length || !draft) return;
    const have = new Set(draft.tags.map((t) => t.toLowerCase()));
    edit({ tags: [...draft.tags, ...parts.filter((t) => !have.has(t.toLowerCase()))] });
    setTagInput("");
  }

  async function save(): Promise<Post | void> {
    if (!edits) return;
    const edit: PostEdit = edits;
    const p = await api.editPost(id, edit);
    setPost(p);
    setEdits(null);
    return p;
  }

  async function run(action: () => Promise<Post | void>) {
    setBusy(true);
    setError(null);
    try {
      const p = await action();
      if (p) setPost(p);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const uploadNow = () =>
    run(async () => {
      if (dirty) await save();
      return api.uploadPost(id);
    });

  const regenerate = () => {
    if (dirty && !confirm("The AI will replace your edits. Continue?")) return;
    setEdits(null);
    return run(() => api.regeneratePost(id));
  };

  const stop = () => run(() => api.cancelPost(id));

  const remove = () => {
    const onYouTube = post?.youtube_id ? " The video stays on YouTube." : "";
    if (!confirm(`Delete this post from Clipper?${onYouTube}`)) return;
    return run(async () => {
      await api.deletePost(id);
      router.push("/publish");
    });
  };

  if (error && !post) return <p className="text-red-400">{error}</p>;
  if (!post || !draft) return <p className="text-white/40">Loading…</p>;

  const editable = post.status === "ready" || post.status === "failed" || post.status === "stopped";
  const scheduling = draft.publish_at != null;
  // eslint-disable-next-line react-hooks/purity -- a render-time clock check is fine for this warning
  const tooSoon = scheduling && draft.publish_at! < Date.now() / 1000 + MIN_LEAD_S;
  const canUpload = post.status === "ready" && !!draft.title.trim() && !tooSoon;
  const onYouTube = post.status === "uploaded" || post.status === "locked_private" || post.status === "scheduled";
  const tagsLen = tagsLength(draft.tags);
  const ytReady = yt?.connected;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Link href="/publish" className="text-sm text-white/40 hover:text-white/70">
          ← All posts
        </Link>
        <div className="flex items-center gap-3">
          <PostBadge post={post} />
          {!["preparing", "uploading"].includes(post.status) && (
            <button onClick={remove} className="text-sm text-white/40 hover:text-red-300">
              Delete
            </button>
          )}
        </div>
      </div>

      <div className="grid gap-8 md:grid-cols-[280px_1fr]">
        <div className="space-y-3">
          <div className="aspect-[9/16] overflow-hidden rounded-2xl bg-black">
            {post.video_url ? (
              <video
                src={post.video_url}
                poster={post.thumb_url ?? undefined}
                controls
                playsInline
                className="h-full w-full object-contain"
              />
            ) : (
              <div className="flex h-full items-center justify-center text-sm text-white/30">Downloading…</div>
            )}
          </div>
          <p className="text-xs text-white/40">
            {post.duration_s ? fmtTime(post.duration_s) : ""}
            {post.width && post.height ? ` · ${post.width}×${post.height}` : ""}
            {post.uploader ? ` · by ${post.uploader}` : ""}
          </p>
          {post.source_url && (
            <a href={post.source_url} target="_blank" rel="noreferrer" className="block truncate text-xs text-violet-300">
              {post.source === "clip" ? "Source video" : "Original post"} ↗
            </a>
          )}
        </div>

        <div className="space-y-5">
          {polling && (
            <div className="rounded-xl border border-sky-500/30 bg-sky-500/[0.06] p-4">
              <div className="flex items-center justify-between gap-3">
                <p className="text-sm text-sky-100">{post.stage}</p>
                <button
                  onClick={stop}
                  disabled={busy || post.stage === "Stopping…"}
                  className="flex-none rounded-lg border border-white/20 px-3 py-1 text-xs hover:border-red-400 hover:text-red-300 disabled:opacity-50"
                >
                  {post.stage === "Stopping…" ? "Stopping…" : "■ Stop"}
                </button>
              </div>
              <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-white/10">
                <div className="h-full bg-sky-400 transition-all" style={{ width: `${Math.round(post.progress * 100)}%` }} />
              </div>
            </div>
          )}

          {post.status === "scheduled" && post.youtube_url && post.publish_at && (
            <div className="rounded-xl bg-indigo-500/10 p-4 text-sm text-indigo-100">
              <p className="font-semibold">
                Scheduled: goes public {fmtWhen(post.publish_at)} ·{" "}
                <a href={post.youtube_url} target="_blank" rel="noreferrer" className="underline">
                  open video ↗
                </a>
              </p>
              <p className="mt-1 opacity-80">
                It&apos;s already on YouTube as Private; YouTube publishes it at that time, even if your Mac is off. To
                change the time, edit it in YouTube Studio.
              </p>
            </div>
          )}

          {onYouTube && post.status !== "scheduled" && post.youtube_url && (
            <div
              className={`rounded-xl p-4 text-sm ${
                post.status === "uploaded" ? "bg-emerald-500/10 text-emerald-100" : "bg-amber-500/10 text-amber-100"
              }`}
            >
              <p className="font-semibold">
                {post.status === "uploaded" ? "Posted to YouTube" : "Uploaded, but YouTube kept it private"} ·{" "}
                <a href={post.youtube_url} target="_blank" rel="noreferrer" className="underline">
                  open video ↗
                </a>
              </p>
              <p className="mt-1 opacity-80">Visibility on YouTube: {post.actual_privacy ?? post.privacy}</p>
            </div>
          )}

          {(post.error || error) && (
            <p className="whitespace-pre-line rounded-xl bg-red-500/10 px-4 py-3 text-sm text-red-200">
              {linkify(error ?? post.error ?? "")}
            </p>
          )}
          {post.warnings.map((w) => (
            <p key={w} className="rounded-xl bg-amber-500/10 px-4 py-2 text-sm text-amber-200">
              {linkify(w)}
            </p>
          ))}

          {post.title != null || editable ? (
            <fieldset disabled={!editable || busy} className="space-y-5 disabled:opacity-70">
              <label className="block">
                <span className="flex justify-between text-sm font-medium">
                  Title
                  <span className={draft.title.length > TITLE_MAX ? "text-red-400" : "text-white/40"}>
                    {draft.title.length}/{TITLE_MAX}
                  </span>
                </span>
                <input
                  value={draft.title}
                  maxLength={TITLE_MAX}
                  onChange={(e) => edit({ title: e.target.value })}
                  className="mt-1 w-full rounded-lg border border-white/15 bg-white/5 px-3 py-2 outline-none focus:border-violet-400"
                />
              </label>

              <label className="block">
                <span className="flex justify-between text-sm font-medium">
                  Description
                  <span className="text-white/40">
                    {draft.description.length}/{DESC_MAX}
                  </span>
                </span>
                <textarea
                  value={draft.description}
                  maxLength={DESC_MAX}
                  rows={5}
                  onChange={(e) => edit({ description: e.target.value })}
                  className="mt-1 w-full rounded-lg border border-white/15 bg-white/5 px-3 py-2 outline-none focus:border-violet-400"
                />
                {draft.add_credit && post.credit_preview && (
                  <span className="mt-1 block whitespace-pre-line text-xs text-white/40">
                    Added at the end when posting:{"\n"}
                    {post.credit_preview}
                  </span>
                )}
              </label>

              <div>
                <span className="flex justify-between text-sm font-medium">
                  Tags
                  <span className={tagsLen > TAGS_MAX ? "text-red-400" : "text-white/40"}>
                    {tagsLen}/{TAGS_MAX}
                  </span>
                </span>
                <div className="mt-1 flex flex-wrap gap-1.5 rounded-lg border border-white/15 bg-white/5 p-2">
                  {draft.tags.map((t) => (
                    <span key={t} className="flex items-center gap-1 rounded-full bg-white/10 px-2 py-0.5 text-xs">
                      {t}
                      <button
                        type="button"
                        aria-label={`Remove ${t}`}
                        onClick={() => edit({ tags: draft.tags.filter((x) => x !== t) })}
                        className="text-white/50 hover:text-white"
                      >
                        ×
                      </button>
                    </span>
                  ))}
                  <input
                    value={tagInput}
                    onChange={(e) => setTagInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === ",") {
                        e.preventDefault();
                        addTags(tagInput);
                      }
                    }}
                    onBlur={() => addTags(tagInput)}
                    placeholder="add a tag…"
                    className="min-w-24 flex-1 bg-transparent px-1 text-xs outline-none placeholder:text-white/30"
                  />
                </div>
              </div>

              <div className="space-y-2">
                <span className="text-sm font-medium">When to publish</span>
                <SchedulePicker value={draft.publish_at} onChange={(ts) => edit({ publish_at: ts })} slots={slots} />
              </div>

              <div className="grid gap-4 sm:grid-cols-2">
                <label className="block text-sm font-medium">
                  Visibility
                  <select
                    value={scheduling ? "public" : draft.privacy}
                    disabled={scheduling}
                    onChange={(e) => edit({ privacy: e.target.value as Privacy })}
                    className="mt-1 w-full rounded-lg border border-white/15 bg-white/5 px-3 py-2 outline-none disabled:opacity-60"
                  >
                    <option value="public" className="bg-neutral-900">Public</option>
                    <option value="unlisted" className="bg-neutral-900">Unlisted</option>
                    <option value="private" className="bg-neutral-900">Private</option>
                  </select>
                </label>
                <label className="block text-sm font-medium">
                  Category
                  <select
                    value={draft.category_id}
                    onChange={(e) => edit({ category_id: e.target.value })}
                    className="mt-1 w-full rounded-lg border border-white/15 bg-white/5 px-3 py-2 outline-none"
                  >
                    {Object.entries(categories).map(([k, v]) => (
                      <option key={k} value={k} className="bg-neutral-900">
                        {v}
                      </option>
                    ))}
                  </select>
                </label>
              </div>

              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={draft.add_credit}
                  onChange={(e) => edit({ add_credit: e.target.checked })}
                  className="accent-violet-500"
                />
                Credit the original creator in the description
              </label>
            </fieldset>
          ) : null}

          {!onYouTube && (
            <div className="flex flex-wrap items-center gap-3 border-t border-white/10 pt-5">
              <button
                onClick={uploadNow}
                disabled={!canUpload || busy || !ytReady || tagsLen > TAGS_MAX}
                className="rounded-xl bg-red-600 px-6 py-3 font-semibold hover:bg-red-500 disabled:opacity-50"
              >
                {post.status === "upload_queued" || post.status === "uploading"
                  ? "Uploading…"
                  : scheduling
                    ? "Schedule on YouTube"
                    : "Upload to YouTube"}
              </button>
              {editable && (
                <button
                  onClick={regenerate}
                  disabled={busy}
                  className="rounded-xl border border-white/15 px-4 py-3 text-sm hover:border-white/40 disabled:opacity-50"
                >
                  {post.status === "failed" || post.status === "stopped" ? "Try again" : "✨ Rewrite with AI"}
                </button>
              )}
              {dirty && editable && (
                <button onClick={() => run(save)} disabled={busy} className="text-sm text-violet-300 hover:text-violet-200">
                  Save changes
                </button>
              )}
              {yt && !ytReady && (
                <span className="text-sm text-amber-200">
                  <Link href="/publish" className="underline">
                    Connect YouTube
                  </Link>{" "}
                  first.
                </span>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function linkify(text: string) {
  const parts = text.split(/(https?:\/\/\S+?)(?=\s|$|\s\.)/g);
  return parts.map((part, i) =>
    /^https?:\/\//.test(part) ? (
      <a key={i} href={part} target="_blank" rel="noreferrer" className="underline">
        {part}
      </a>
    ) : (
      part
    ),
  );
}
