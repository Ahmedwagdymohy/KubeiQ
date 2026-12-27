"use client";

import { useMutation } from "@tanstack/react-query";

import { useConfirm } from "@/components/dialog";
import { QueryState, Section, Switch } from "@/components/settings/fields";
import { ShareLinks, useRefreshShares, useShares } from "@/components/shared/share-links";
import { useToast } from "@/components/toast";
import { useMe } from "@/hooks/use-me";
import { useProducts } from "@/hooks/use-products";
import { api } from "@/lib/api";

/** Settings › Shared Links: the switch for admins, and the links that still open. */
export function SharingSection() {
  const admin = useMe().data?.role === "admin";
  const shares = useShares();
  const confirm = useConfirm();
  const toast = useToast();
  const refresh = useRefreshShares();
  const save = useMutation({
    mutationFn: api.saveSharingSetting,
    onSuccess: (value) => toast(value.enabled ? "Public links are on" : "Public links are off"),
    onSettled: refresh,
  });
  const doctor = useProducts().has("doctor");
  const items = shares.data?.items ?? [];
  const enabled = shares.data?.enabled ?? false;
  const toggle = async (value: boolean) => {
    const ok =
      value ||
      items.length === 0 ||
      (await confirm({
        title: "Turn public links off?",
        text: `${items.length === 1 ? "One link stops" : `${items.length} links stop`} opening right away. Turning this on again does not bring ${items.length === 1 ? "it" : "them"} back.`,
        action: "Turn Off",
        danger: true,
      }));
    if (ok) save.mutate(value);
  };

  return (
    <Section
      id="sharing"
      title="Shared Links"
      description="Links that open one incident report without signing in. Each shows a cleaned copy, expires by itself and can be revoked here"
    >
      <QueryState query={shares} rows={3} title="The links did not load" />
      {shares.data && (
        <div className="flex flex-col gap-6">
          {admin && (
            <div className="flex flex-col gap-1">
              <Switch
                checked={enabled}
                onChange={(value) => void toggle(value)}
                label={enabled ? "Public links are on" : "Public links are off"}
              />
              <span className="pl-12 text-[13px] text-subtle">
                Everybody who can read an investigation can share it, for 30 days at most. Recorded in Activity
              </span>
              {save.error && <p className="text-sm text-danger">{save.error.message}</p>}
            </div>
          )}
          {items.length > 0 ? (
            <ShareLinks items={items} showCreator={admin} />
          ) : (
            <p className="rounded-lg border border-border bg-bg px-4 py-6 text-sm text-muted">
              {enabled
                ? doctor
                  ? "No links. Make one from the Share menu of an investigation"
                  : "No links. New ones are made in Cluster Doctor, which is not turned on"
                : admin
                  ? "No links can be made while this is off"
                  : "Public links are off. An admin can allow them"}
            </p>
          )}
        </div>
      )}
    </Section>
  );
}
