import type { Project } from "@/lib/api";

const styles: Record<Project["status"], string> = {
  queued: "bg-white/10 text-white/70",
  processing: "bg-violet-500/20 text-violet-300",
  done: "bg-emerald-500/20 text-emerald-300",
  failed: "bg-red-500/20 text-red-300",
  live: "bg-red-500/90 text-white",
  stopped: "bg-amber-500/15 text-amber-200",
};

export function StatusBadge({ project }: { project: Project }) {
  const label =
    project.status === "processing"
      ? `${Math.round(project.progress * 100)}% · ${project.stage ?? "Processing"}`
      : project.status === "stopped"
        ? "stopped"
      : project.status === "live"
        ? "● LIVE · recording"
        : project.kind === "live" && project.status === "done"
          ? "stream ended"
          : project.status;
  return (
    <span className={`inline-block max-w-full truncate rounded-full px-2 py-0.5 text-xs ${styles[project.status]}`}>
      {label}
    </span>
  );
}
