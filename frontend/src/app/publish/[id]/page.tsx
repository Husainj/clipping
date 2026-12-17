import { Suspense } from "react";

import { PostEditor } from "@/components/PostEditor";

export default function PostPage() {
  return (
    <Suspense fallback={<p className="text-white/40">Loading…</p>}>
      <PostEditor />
    </Suspense>
  );
}
