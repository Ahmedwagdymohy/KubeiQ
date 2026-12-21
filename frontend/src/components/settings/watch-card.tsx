"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { Field, input, QueryState, Switch } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { api, type WatchSettings } from "@/lib/api";

/** Watch: scheduled scans that keep incidents and feed the "workload keeps failing" alert. */
export function WatchCard() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const watch = useQuery({ queryKey: ["watch"], queryFn: api.watch });
  const save = useMutation({
    mutationFn: (body: WatchSettings) => api.saveWatch(body),
    onSuccess: (next) => {
      queryClient.setQueryData(["watch"], next);
      toast("Saved");
    },
    onError: (e) => toast.error((e as Error).message),
  });
  const data = watch.data;
  const change = (patch: Partial<WatchSettings>) => {
    if (!data) return;
    save.mutate({
      enabled: data.enabled,
      interval_minutes: data.interval_minutes,
      use_model: data.use_model,
      ...patch,
    });
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-medium">Watch</h2>
        {data?.enabled && (
          <span className="text-[13px] text-subtle">
            {data.last_scan ? (
              <>
                Last scan <TimeAgo value={data.last_scan} />
              </>
            ) : (
              "First scan is on its way"
            )}
          </span>
        )}
      </div>
      <p className="text-sm text-muted">
        KubeiQ scans every cluster in a project on a schedule and follows what it finds as
        incidents: when each started, when it was resolved, and whether it came back. The alert
        for a failing workload carries the root cause and the fix command
      </p>
      <QueryState query={watch} rows={2} title="The Watch settings did not load" />
      {data && (
        <div className="flex flex-col gap-5 rounded-lg border border-border bg-bg p-4">
          <Switch checked={data.enabled} onChange={(enabled) => change({ enabled })} label="Scan clusters on a schedule" />
          {data.enabled && (
            <>
              <Field label="Scan every" hint="Minutes between scans of each cluster">
                <select
                  className={`${input} sm:max-w-48`}
                  value={data.interval_minutes}
                  onChange={(e) => change({ interval_minutes: Number(e.target.value) })}
                >
                  {[1, 2, 5, 10, 15, 30, 60].map((m) => (
                    <option key={m} value={m}>
                      {m === 1 ? "1 minute" : m === 60 ? "1 hour" : `${m} minutes`}
                    </option>
                  ))}
                  {![1, 2, 5, 10, 15, 30, 60].includes(data.interval_minutes) && (
                    <option value={data.interval_minutes}>{data.interval_minutes} minutes</option>
                  )}
                </select>
              </Field>
              <div className="flex flex-col gap-1.5">
                <Switch
                  checked={data.use_model}
                  onChange={(use_model) => change({ use_model })}
                  label="Let the AI model look at new incidents the rules cannot explain"
                />
                <p className="pl-12 text-[13px] text-subtle">
                  {data.model_available
                    ? "Off by default: scans run all day. When on, the model looks once at each new incident, within the daily token budget set under AI Model"
                    : "Needs an AI model (Settings, AI Model). Without one, incidents get the root cause the rules find"}
                </p>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
