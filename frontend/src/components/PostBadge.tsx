import { fmtWhen, type Post } from "@/lib/api";

const STYLES: Record<Post["status"], [string, string]> = {
  queued: ["bg-white/10 text-white/70", "Waiting"],
  preparing: ["bg-sky-500/15 text-sky-200", "Preparing"],
  ready: ["bg-violet-500/20 text-violet-200", "Ready to review"],
  upload_queued: ["bg-sky-500/15 text-sky-200", "Waiting to upload"],
  uploading: ["bg-sky-500/15 text-sky-200", "Uploading"],
  scheduled: ["bg-indigo-500/20 text-indigo-200", "Scheduled"],
  uploaded: ["bg-emerald-500/15 text-emerald-200", "On YouTube"],
  locked_private: ["bg-amber-500/15 text-amber-200", "On YouTube · locked private"],
  failed: ["bg-red-500/15 text-red-300", "Failed"],
  stopped: ["bg-amber-500/15 text-amber-200", "Stopped"],
};

export function PostBadge({ post }: { post: Post }) {
  const [cls, label] = STYLES[post.status];
  const pct =
    post.status === "uploading" || post.status === "preparing"
      ? ` ${Math.round(post.progress * 100)}%`
      : post.status === "scheduled" && post.publish_at
        ? ` · ${fmtWhen(post.publish_at)}`
        : post.status === "ready" && post.publish_at
          ? ` · for ${fmtWhen(post.publish_at)}`
          : "";
  return (
    <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${cls}`}>
      {label}
      {pct}
    </span>
  );
}
