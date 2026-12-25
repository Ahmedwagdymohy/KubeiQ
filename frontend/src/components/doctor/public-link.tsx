"use client";

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";

import { Modal } from "@/components/dialog";
import { Choice, primaryButton, secondaryButton } from "@/components/settings/fields";
import { SecretOnce } from "@/components/settings/secret-once";
import { ShareLinks, useRefreshShares, useShares } from "@/components/shared/share-links";
import { api } from "@/lib/api";
import { shareUrl } from "@/lib/shared-report";

const EXPIRY: [number, string][] = [
  [1, "1 day"],
  [7, "7 days"],
  [30, "30 days"],
];

/** Make a link that opens this report without signing in, and see the ones there are. */
export function PublicLinkDialog({
  investigationId,
  incidentId,
  onClose,
}: {
  investigationId: string;
  incidentId: string | null;
  onClose: () => void;
}) {
  const [days, setDays] = useState(7);
  const shares = useShares();
  const refresh = useRefreshShares();
  const create = useMutation({
    mutationFn: () => api.createShare(investigationId, incidentId, days),
    onSettled: refresh,
  });
  const url = create.data?.token ? shareUrl(create.data.token) : null;
  const existing = (shares.data?.items ?? []).filter(
    (s) => s.investigation_id === investigationId && s.incident_id === incidentId,
  );
  return (
    <Modal
      title="Public Link"
      description={`Anyone with the link can read ${incidentId ? "this issue" : "this investigation"}, without signing in`}
      onClose={onClose}
    >
      <div className="flex flex-col gap-5 p-5">
        <div className="flex flex-col gap-1.5 text-sm text-muted">
          <p>
            People see a copy made now: the summary, the root causes with their evidence and the fix in words. Commands,
            Team Memory, IP addresses, email addresses and the cluster&apos;s address are left out
          </p>
          <p className="text-fg">Resource names, namespaces and log lines stay in. Open the link and read it before you send it</p>
        </div>
        {url ? (
          <>
            <SecretOnce label="Copy the link now." value={url} noun="link" />
            <a href={url} target="_blank" rel="noopener noreferrer" className={`${secondaryButton} self-start`}>
              Open the Link
            </a>
          </>
        ) : (
          <>
            <div className="flex flex-col gap-2">
              <span id="link-expiry" className="text-sm font-medium">
                Expires after
              </span>
              <div role="radiogroup" aria-labelledby="link-expiry" className="flex flex-wrap gap-2">
                {EXPIRY.map(([value, label]) => (
                  <Choice key={value} selected={days === value} onSelect={() => setDays(value)}>
                    {label}
                  </Choice>
                ))}
              </div>
            </div>
            {create.error && (
              <p role="alert" className="text-sm text-danger">
                {create.error.message}
              </p>
            )}
            <button type="button" className={`${primaryButton} self-start`} disabled={create.isPending} onClick={() => create.mutate()}>
              {create.isPending ? "Creating" : "Create Link"}
            </button>
          </>
        )}
        {existing.length > 0 && (
          <div className="flex flex-col gap-2">
            <h3 className="text-sm font-medium">Links to This Report</h3>
            <ShareLinks items={existing} showCreator />
          </div>
        )}
      </div>
    </Modal>
  );
}
