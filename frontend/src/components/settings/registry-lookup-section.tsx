"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { QueryState, Section, Switch } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { api } from "@/lib/api";

const KEY = ["settings", "registry-lookup"];

/** Settings › Image Registries, second part: whether scans may ask a public registry which tags exist. */
export function RegistryLookupSection() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const setting = useQuery({ queryKey: KEY, queryFn: api.registrySetting });
  const save = useMutation({
    mutationFn: api.saveRegistrySetting,
    onSuccess: (value) => {
      queryClient.setQueryData(KEY, value);
      queryClient.invalidateQueries({ queryKey: ["audit"] });
      toast(value.enabled ? "Registry lookup is on" : "Registry lookup is off");
    },
  });
  const enabled = setting.data?.enabled ?? false;
  return (
    <Section
      id="registry-lookup"
      title="Tag Lookup"
      description="When an image cannot be pulled because its tag does not exist, KubeiQ can look up the closest tag that does and suggest it"
    >
      <QueryState query={setting} rows={2} title="This setting did not load" />
      {setting.data && (
        <div className="flex flex-col gap-4">
          <Switch
            checked={enabled}
            onChange={(value) => save.mutate(value)}
            label={enabled ? "Look up tags in public registries" : "Registry lookup is off"}
          />
          {save.error && <p className="text-sm text-danger">{save.error.message}</p>}
          <p className="text-sm text-muted">
            The registry named in the image learns that KubeiQ asked about it. KubeiQ asks without signing in and never uses
            your pull secrets, so private repositories have no answer. Leave this off when KubeiQ has no way out to the
            internet
          </p>
        </div>
      )}
    </Section>
  );
}
