import { Suspense } from "react";

import { ProjectView } from "@/components/ProjectView";

export default function ProjectPage() {
  return (
    <Suspense fallback={<p className="text-white/40">Loading…</p>}>
      <ProjectView />
    </Suspense>
  );
}
