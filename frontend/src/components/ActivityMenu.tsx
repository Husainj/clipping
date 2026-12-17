"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { api, type ActivityItem } from "@/lib/api";

const KIND_LABEL: Record<ActivityItem["kind"], string> = {
  project: "🎬 Clips",
  live: "🔴 Live",
  post: "▶ YouTube post",
};

/** Header pill: what's running right now, with a Stop button for each and "Stop everything". */
export function ActivityMenu() {
  const [items, setItems] = useState<ActivityItem[]>([]);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const ref = useRef<HTMLDivElement>(null);

  const load = useCallback(() => {
    if (document.hidden) return;
    api
      .activity()
      .then(setItems)
      .catch(() => {});
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [load]);

  // Close when clicking outside.
  useEffect(() => {
    if (!open) return;
    const onClick = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, [open]);

  async function stopOne(item: ActivityItem) {
    const what = item.kind === "live" ? "Stop recording this stream?" : `Stop "${item.title}"?`;
    if (!confirm(what)) return;
    setBusy(item.id);
    try {
      if (item.kind === "post") await api.cancelPost(item.id);
      else await api.cancelProject(item.id);
    } catch (e) {
      alert((e as Error).message);
    } finally {
      setBusy(null);
      load();
    }
  }

  async function stopAll() {
    if (!confirm(`Stop all ${items.length} running task${items.length > 1 ? "s" : ""}?`)) return;
    setBusy("all");
    try {
      setItems(await api.stopAll());
    } catch (e) {
      alert((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  if (items.length === 0) return null;

  return (
    <div ref={ref} className="relative">
      <button
        onClick={() => setOpen((o) => !o)}
        className="flex items-center gap-2 rounded-full border border-sky-400/40 bg-sky-500/10 px-3 py-1 text-xs font-medium text-sky-100 hover:bg-sky-500/20"
      >
        <span className="h-2 w-2 animate-pulse rounded-full bg-sky-400" />
        {items.length} running
      </button>

      {open && (
        <div className="absolute right-0 z-50 mt-2 w-96 rounded-2xl border border-white/15 bg-neutral-900 p-3 shadow-2xl">
          <ul className="max-h-96 space-y-2 overflow-y-auto">
            {items.map((item) => (
              <li key={`${item.kind}-${item.id}`} className="rounded-xl bg-white/[0.04] p-3">
                <div className="flex items-start justify-between gap-3">
                  <Link href={item.href} onClick={() => setOpen(false)} className="min-w-0 flex-1">
                    <p className="text-xs text-white/40">{KIND_LABEL[item.kind]}</p>
                    <p className="truncate text-sm font-medium hover:underline">{item.title}</p>
                    <p className="truncate text-xs text-white/50">
                      {item.stopping ? "Stopping…" : item.stage}
                      {item.kind !== "live" && item.progress > 0 && !item.stopping
                        ? ` · ${Math.round(item.progress * 100)}%`
                        : ""}
                    </p>
                  </Link>
                  <button
                    onClick={() => stopOne(item)}
                    disabled={busy !== null || item.stopping}
                    className="flex-none rounded-lg border border-white/20 px-2.5 py-1 text-xs hover:border-red-400 hover:text-red-300 disabled:opacity-40"
                  >
                    {item.stopping ? "Stopping…" : "■ Stop"}
                  </button>
                </div>
              </li>
            ))}
          </ul>
          {items.length > 1 && (
            <button
              onClick={stopAll}
              disabled={busy !== null}
              className="mt-3 w-full rounded-xl bg-red-600 py-2 text-sm font-semibold hover:bg-red-500 disabled:opacity-50"
            >
              {busy === "all" ? "Stopping…" : "■ Stop everything"}
            </button>
          )}
          <p className="mt-2 text-center text-[11px] text-white/35">
            Stopped videos keep finished steps; press Retry / Try again to continue.
          </p>
        </div>
      )}
    </div>
  );
}
