"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { PostBadge } from "@/components/PostBadge";
import { YouTubeCard } from "@/components/YouTubeCard";
import { api, fmtTime, isPostBusy, type Post, type YouTubeStatus } from "@/lib/api";

export default function PublishPage() {
  const router = useRouter();
  const [url, setUrl] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [posts, setPosts] = useState<Post[] | null>(null);
  const [yt, setYt] = useState<YouTubeStatus | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    let cancelled = false;
    Promise.all([api.listPosts(), api.youtubeStatus()])
      .then(([ps, st]) => {
        if (cancelled) return;
        setPosts(ps);
        setYt(st);
        // Back from Google's sign-in page.
        if (new URLSearchParams(window.location.search).get("youtube") === "connected") {
          setNotice(st.connected ? "YouTube connected." : null);
          window.history.replaceState(null, "", "/publish");
        }
      })
      .catch((e: Error) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [tick]);

  const anyBusy = posts?.some(isPostBusy) ?? false;
  useEffect(() => {
    if (!anyBusy) return;
    const t = setInterval(refresh, 2000);
    return () => clearInterval(t);
  }, [anyBusy, refresh]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const p = await api.createPost(url);
      router.push(`/publish/${p.id}`);
    } catch (err) {
      setError((err as Error).message);
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-10">
      <section className="mx-auto max-w-2xl text-center">
        <h1 className="text-4xl font-bold tracking-tight">Post to YouTube</h1>
        <p className="mt-4 text-white/60">
          Paste an Instagram Reel or YouTube Short. Clipper downloads it, the AI writes the title, description and tags,
          and you post it to your channel with one click.
        </p>
        <form onSubmit={submit} className="mt-8 flex flex-col gap-3 sm:flex-row">
          <input
            type="url"
            required
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://www.instagram.com/reel/…  or  https://youtube.com/shorts/…"
            className="flex-1 rounded-xl border border-white/15 bg-white/5 px-4 py-3 outline-none placeholder:text-white/30 focus:border-violet-400"
          />
          <button
            type="submit"
            disabled={submitting}
            className="rounded-xl bg-violet-500 px-6 py-3 font-semibold text-white transition hover:bg-violet-400 disabled:opacity-50"
          >
            {submitting ? "Checking link…" : "Prepare post"}
          </button>
        </form>
        {error && <p className="mt-3 text-sm text-red-400">{error}</p>}
        <p className="mt-3 text-xs text-white/35">
          Only post videos you own or have permission to use. Reposting others&apos; content can get copyright strikes.
        </p>
      </section>

      {notice && <p className="rounded-lg bg-emerald-500/10 px-4 py-2 text-sm text-emerald-200">{notice}</p>}
      <YouTubeCard status={yt} onChange={refresh} />

      <section>
        <h2 className="mb-4 text-sm font-semibold uppercase tracking-wider text-white/50">Your posts</h2>
        {posts && posts.length === 0 && (
          <p className="text-white/40">No posts yet. Paste a link above, or press &quot;Upload to YouTube&quot; on a clip.</p>
        )}
        <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {posts?.map((p) => (
            <li key={p.id}>
              <Link
                href={`/publish/${p.id}`}
                className="flex gap-3 rounded-xl border border-white/10 bg-white/[0.03] p-3 transition hover:border-white/25"
              >
                {p.thumb_url ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={p.thumb_url} alt="" className="h-24 w-14 flex-none rounded-md object-cover" />
                ) : (
                  <div className="h-24 w-14 flex-none rounded-md bg-white/10" />
                )}
                <div className="min-w-0 flex-1">
                  <p className="line-clamp-2 text-sm font-medium">{p.title ?? p.orig_title ?? p.source_url}</p>
                  <p className="mt-1 text-xs text-white/40">
                    {p.source === "clip" ? "Clipper clip" : p.source_url?.includes("instagram") ? "Instagram" : "YouTube"}
                    {p.duration_s ? ` · ${fmtTime(p.duration_s)}` : ""}
                  </p>
                  <div className="mt-2">
                    <PostBadge post={p} />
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
