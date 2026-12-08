"use client";

import { useEffect, useState } from "react";
import { MobileRemoteView } from "@/components/MobileRemoteView";
import { Workspace } from "@/components/Workspace";

/**
 * Pairing links may point at the configured public root and carry their one-use
 * credential only in the URL fragment. Detect that fragment client-side and
 * render the remote client before the fragment is removed by MobileRemoteView.
 */
export default function Page() {
  const [route, setRoute] = useState<"remote" | "workspace" | null>(null);

  useEffect(() => {
    setRoute(window.location.hash.startsWith("#pair=") || window.location.hash.startsWith("#EFANGO_PAIR_V1:")
      ? "remote"
      : "workspace");
  }, []);

  if (route === null) return <main className="min-h-screen bg-slate-50" aria-busy="true" />;
  return route === "remote" ? <MobileRemoteView /> : <Workspace />;
}
