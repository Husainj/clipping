export type ProjectStatus = "queued" | "processing" | "done" | "failed" | "live" | "stopped";
export type ClipOrigin = "vod" | "live_auto" | "live_manual";

export interface ClipScores {
  standalone: number;
  completeness: number;
  hook: number;
  value: number;
  virality: number;
  critic: number;
  heat: number;
  confident: boolean;
  dangling: string[];
}

export interface Clip {
  id: string;
  rank: number;
  start_s: number;
  end_s: number;
  title: string | null;
  hook: string | null;
  reason: string | null;
  category: string | null;
  transcript: string | null;
  score: number | null;
  scores: Partial<ClipScores>;
  video_url: string | null;
  srt_url: string | null;
  thumb_url: string | null;
  origin: ClipOrigin;
}

export interface ClipRequest {
  id: string;
  at_s: number;
  length_s: number;
  status: "pending" | "working" | "done" | "failed";
  error: string | null;
  created_at: number;
}

export interface LiveState {
  state: "starting" | "recording" | "reconnecting" | "stopping" | "ended" | "error";
  recorded_s: number;
  transcribed_s: number;
  chat_ok: boolean;
  chat_rate: number | null;
  message: string | null;
  auto_clips: boolean;
  stop_requested: boolean;
  started_at: number | null;
  heartbeat_at: number | null;
  ended_at: number | null;
  tail: { t: number; text: string }[];
  requests: ClipRequest[];
}

export interface Project {
  id: string;
  source_url: string;
  kind: "vod" | "live";
  title: string | null;
  duration_s: number | null;
  thumbnail: string | null;
  status: ProjectStatus;
  stage: string | null;
  progress: number;
  error: string | null;
  max_clips: number;
  range_start_s: number | null; // only this part of the source video was used (source seconds)
  range_end_s: number | null;
  created_at: number;
  updated_at: number;
  clips?: Clip[];
  live?: LiveState | null;
}

export type PostStatus =
  | "queued"
  | "preparing"
  | "ready"
  | "upload_queued"
  | "uploading"
  | "scheduled"
  | "uploaded"
  | "locked_private"
  | "failed"
  | "stopped";
export type Privacy = "public" | "unlisted" | "private";

export interface ActivityItem {
  kind: "project" | "live" | "post";
  id: string;
  title: string;
  status: string;
  stage: string | null;
  progress: number;
  stopping: boolean;
  href: string;
}

export interface Post {
  id: string;
  source: "link" | "clip";
  source_url: string | null;
  project_id: string | null;
  clip_id: string | null;
  status: PostStatus;
  stage: string | null;
  progress: number;
  error: string | null;
  duration_s: number | null;
  width: number | null;
  height: number | null;
  orig_title: string | null;
  uploader: string | null;
  language: string | null;
  title: string | null;
  description: string | null;
  tags: string[];
  category_id: string | null;
  privacy: Privacy;
  add_credit: boolean;
  made_for_kids: boolean;
  youtube_id: string | null;
  youtube_url: string | null;
  actual_privacy: string | null;
  publish_at: number | null;
  video_url: string | null;
  thumb_url: string | null;
  credit_preview: string;
  warnings: string[];
  is_short: boolean;
  created_at: number;
  updated_at: number;
}

export type PostEdit = Partial<
  Pick<Post, "title" | "description" | "tags" | "privacy" | "category_id" | "add_credit" | "made_for_kids" | "publish_at">
>;

export interface YouTubeStatus {
  configured: boolean;
  connected: boolean;
  needs_reconnect: boolean;
  channel: { id: string; title: string; thumbnail: string | null } | null;
  message: string | null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    cache: "no-store",
  });
  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") message = body.detail;
      else if (Array.isArray(body.detail) && body.detail[0]?.msg) message = String(body.detail[0].msg).replace(/^Value error, /, "");
    } catch {
      /* not JSON - backend probably not running */
      if (res.status >= 500) message = "Backend is not reachable. Is ./scripts/dev.sh running?";
    }
    throw new Error(message);
  }
  return (res.status === 204 ? undefined : await res.json()) as T;
}

export const api = {
  listProjects: () => request<Project[]>("/api/projects"),
  getProject: (id: string) => request<Project>(`/api/projects/${id}`),
  createProject: (url: string, max_clips: number, range?: { start_s?: number; end_s?: number }) =>
    request<Project>("/api/projects", { method: "POST", body: JSON.stringify({ url, max_clips, ...range }) }),
  retryProject: (id: string, full = false) =>
    request<Project>(`/api/projects/${id}/retry?full=${full}`, { method: "POST" }),
  deleteProject: (id: string) => request<void>(`/api/projects/${id}`, { method: "DELETE" }),
  clipThat: (id: string, seconds: number) =>
    request<ClipRequest>(`/api/projects/${id}/clip`, { method: "POST", body: JSON.stringify({ seconds }) }),
  setAutoClips: (id: string, auto_clips: boolean) =>
    request<Project>(`/api/projects/${id}/live`, { method: "PATCH", body: JSON.stringify({ auto_clips }) }),
  stopLive: (id: string) => request<Project>(`/api/projects/${id}/stop`, { method: "POST" }),
  cancelProject: (id: string) => request<Project>(`/api/projects/${id}/cancel`, { method: "POST" }),
  cancelPost: (id: string) => request<Post>(`/api/posts/${id}/cancel`, { method: "POST" }),
  activity: () => request<ActivityItem[]>("/api/activity"),
  stopAll: () => request<ActivityItem[]>("/api/activity/stop-all", { method: "POST" }),

  listPosts: () => request<Post[]>("/api/posts"),
  getPost: (id: string) => request<Post>(`/api/posts/${id}`),
  createPost: (url: string) => request<Post>("/api/posts", { method: "POST", body: JSON.stringify({ url }) }),
  postFromClip: (clipId: string) => request<Post>(`/api/clips/${clipId}/post`, { method: "POST" }),
  editPost: (id: string, edit: PostEdit) =>
    request<Post>(`/api/posts/${id}`, { method: "PATCH", body: JSON.stringify(edit) }),
  regeneratePost: (id: string) => request<Post>(`/api/posts/${id}/regenerate`, { method: "POST" }),
  uploadPost: (id: string) => request<Post>(`/api/posts/${id}/upload`, { method: "POST" }),
  deletePost: (id: string) => request<void>(`/api/posts/${id}`, { method: "DELETE" }),
  categories: () => request<Record<string, string>>("/api/posts/categories"),
  slots: (exclude?: string) =>
    request<{ slots: number[]; times: string }>(`/api/posts/slots${exclude ? `?exclude=${exclude}` : ""}`),

  youtubeStatus: () => request<YouTubeStatus>("/api/youtube/status"),
  youtubeConnect: (return_to: string) =>
    request<{ url: string }>("/api/youtube/connect", { method: "POST", body: JSON.stringify({ return_to }) }),
  youtubeDisconnect: () => request<YouTubeStatus>("/api/youtube/disconnect", { method: "POST" }),
};

export const isPostBusy = (p: Post) =>
  p.status === "queued" || p.status === "preparing" || p.status === "upload_queued" || p.status === "uploading";

export function fmtTime(seconds: number | null | undefined): string {
  if (seconds == null) return "--:--";
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

export function youtubeAt(url: string, seconds: number): string {
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}t=${Math.floor(seconds)}s`;
}

export const isActive = (p: Project) => p.status === "queued" || p.status === "processing" || p.status === "live";

/** "Thu 20 Nov, 6:00 PM" in the browser's local time. */
export function fmtWhen(ts: number): string {
  return new Date(ts * 1000).toLocaleString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  });
}

/** Parse "2:00:00", "1:30", "90m", "2h", "1h30m" or a bare number of minutes into seconds (null if invalid). */
export function parseClock(text: string): number | null {
  const t = text.trim().toLowerCase();
  if (!t) return null;
  if (/^\d+(\.\d+)?$/.test(t)) return Math.round(parseFloat(t) * 60);
  const hm = t.match(/^(?:(\d+(?:\.\d+)?)\s*h)?\s*(?:(\d+)\s*m(?:in)?)?\s*(?:(\d+)\s*s)?$/);
  if (hm && (hm[1] || hm[2] || hm[3])) {
    return Math.round(parseFloat(hm[1] ?? "0") * 3600 + parseInt(hm[2] ?? "0") * 60 + parseInt(hm[3] ?? "0"));
  }
  const parts = t.split(":");
  if (parts.length < 2 || parts.length > 3 || parts.some((x) => !/^\d+$/.test(x))) return null;
  const nums = parts.map(Number);
  if (nums.slice(1).some((n) => n >= 60)) return null;
  return parts.length === 3 ? nums[0] * 3600 + nums[1] * 60 + nums[2] : nums[0] * 60 + nums[1];
}

/** 7200 -> "2:00:00" (always with hours, for long videos) */
export function fmtClock(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  return `${Math.floor(s / 3600)}:${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}
