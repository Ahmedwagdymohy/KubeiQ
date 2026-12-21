import Link from "next/link";

import { EmptyState } from "@/components/states";

export default function NotFound() {
  return (
    <div className="flex min-h-[60vh] flex-1 items-center justify-center">
      <EmptyState
        title="There is no page here"
        text="The address may be mistyped, or the page moved."
        action={
          <Link href="/" className="inline-flex h-9 items-center rounded-lg bg-accent px-3.5 text-sm font-medium text-accent-ink hover:bg-accent-strong">
            Go to Overview
          </Link>
        }
      />
    </div>
  );
}
