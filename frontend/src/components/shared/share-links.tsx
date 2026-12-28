"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { useConfirm } from "@/components/dialog";
import { dangerAction } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { api, type Share } from "@/lib/api";

const KEY = ["shares"];

/** Public links: whether an admin allows them, and the reader's own (everybody's for admins). */
export const useShares = () => useQuery({ queryKey: KEY, queryFn: api.shares });

export function useRefreshShares() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: KEY });
    void queryClient.invalidateQueries({ queryKey: ["audit"] });
  };
}

const day = (value: string) =>
  new Date(value).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });

/** Links as rows, each with Revoke. `showCreator` for the list that holds other people's. */
export function ShareLinks({ items, showCreator = false }: { items: Share[]; showCreator?: boolean }) {
  return (
    <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
      {items.map((share) => (
        <ShareRow key={share.id} share={share} showCreator={showCreator} />
      ))}
    </ul>
  );
}

function ShareRow({ share, showCreator }: { share: Share; showCreator: boolean }) {
  const confirm = useConfirm();
  const toast = useToast();
  const refresh = useRefreshShares();
  const revoke = useMutation({
    mutationFn: () => api.revokeShare(share.id),
    onSuccess: () => toast("Link revoked"),
    onError: (error) => toast.error(error.message),
    onSettled: refresh,
  });
  const name = share.title.replace(/^Incident Report: /, "");
  return (
    <li className="flex items-center gap-4 px-4 py-3">
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium [overflow-wrap:anywhere]">
          {name}
          <span className="font-normal text-subtle">{share.incident_id ? ", one issue" : ", whole investigation"}</span>
        </p>
        <p className="mt-0.5 flex flex-wrap gap-x-3 text-[13px] text-subtle">
          {showCreator && <span className="[overflow-wrap:anywhere]">By {share.created_by}</span>}
          <span>Expires {day(share.expires_at)}</span>
          <span>
            {share.last_opened_at ? (
              <>
                Last opened <TimeAgo value={share.last_opened_at} />
              </>
            ) : (
              "Not opened yet"
            )}
          </span>
        </p>
        {!share.works && (
          <p className="mt-0.5 text-[13px] text-warning">Does not open: whoever made it can no longer see the investigation</p>
        )}
      </div>
      <button
        type="button"
        className={dangerAction}
        aria-label={`Revoke the link to ${name}`}
        disabled={revoke.isPending}
        onClick={async () => {
          if (
            await confirm({
              title: `Revoke the link to ${name}?`,
              text: "It stops opening right away, for everybody who has it.",
              action: "Revoke",
            })
          )
            revoke.mutate();
        }}
      >
        Revoke
      </button>
    </li>
  );
}
