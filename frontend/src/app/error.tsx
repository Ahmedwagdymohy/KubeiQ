"use client";

import { useEffect } from "react";

import { ErrorState } from "@/components/states";

/** A page that failed to render: the shell stays, the page offers a retry. */
export default function PageError({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => {
    console.error(error);
  }, [error]);
  return (
    <div className="flex min-h-[60vh] flex-1 items-center justify-center">
      <ErrorState title="This page ran into a problem" error="Your clusters are not affected. Try again, or reload the page if it keeps happening." onRetry={retry} />
    </div>
  );
}
