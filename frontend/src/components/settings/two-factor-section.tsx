"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { BackupCodes, CodeField, TwoFactorSetup } from "@/components/auth/two-factor";
import { Modal, useConfirm } from "@/components/dialog";
import { Field, input, primaryButton, QueryState, secondaryButton, Section, Switch } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { api, type TwoFactor } from "@/lib/api";

const KEY = ["me", "two-factor"];
const POLICY = ["settings", "two-factor"];

/** Settings › Account: the user's own second step (ADR 0022). Only for accounts that type a password here. */
export function TwoFactorSection() {
  const queryClient = useQueryClient();
  const state = useQuery({ queryKey: KEY, queryFn: api.twoFactor });
  const [settingUp, setSettingUp] = useState(false);
  const refresh = () => queryClient.invalidateQueries({ queryKey: KEY });
  if (state.data && !state.data.available) return null; // the provider has its own second step

  return (
    <Section
      id="two-factor"
      title="Two-Factor Sign-In"
      description="Ask for a code from your phone after your password, so a stolen password is not enough"
    >
      <QueryState query={state} rows={2} title="Two-factor sign-in did not load" />
      {state.data &&
        (settingUp ? (
          <TwoFactorSetup
            onCancel={() => setSettingUp(false)}
            onDone={() => {
              setSettingUp(false);
              refresh();
            }}
          />
        ) : state.data.enabled ? (
          <TurnedOn state={state.data} onChanged={refresh} />
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-sm text-muted">Off. You sign in with your password alone</p>
            <button type="button" className={secondaryButton} onClick={() => setSettingUp(true)}>
              Turn On
            </button>
          </div>
        ))}
    </Section>
  );
}

function TurnedOn({ state, onChanged }: { state: TwoFactor; onChanged: () => void }) {
  const [action, setAction] = useState<"codes" | "off" | null>(null);
  const left = state.backup_codes_left;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-1 text-sm">
        <p className="font-medium">
          On since <TimeAgo value={state.enabled_at} />
        </p>
        <p className={left <= 2 ? "text-warning" : "text-muted"}>
          {left === 0 ? "No backup codes left. Create new ones" : `${left} backup ${left === 1 ? "code" : "codes"} left`}
        </p>
        {state.required && <p className="text-muted">Your admin requires it, so it cannot be turned off</p>}
      </div>
      <div className="flex flex-wrap gap-3">
        <button type="button" className={secondaryButton} onClick={() => setAction("codes")}>
          New Backup Codes
        </button>
        {!state.required && (
          <button type="button" className={secondaryButton} onClick={() => setAction("off")}>
            Turn Off
          </button>
        )}
      </div>
      {action && (
        <ConfirmIdentity
          action={action}
          onClose={() => {
            setAction(null);
            onChanged();
          }}
        />
      )}
    </div>
  );
}

function ConfirmIdentity({ action, onClose }: { action: "codes" | "off"; onClose: () => void }) {
  const toast = useToast();
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const send = useMutation({
    mutationFn: async () => {
      if (action === "codes") return (await api.newBackupCodes(password, code)).codes;
      await api.turnOffTwoFactor(password, code);
      return null;
    },
    onSuccess: (codes) => {
      if (codes) return;
      toast("Two-factor sign-in is off");
      onClose();
    },
  });
  const off = action === "off";

  return (
    <Modal
      title={off ? "Turn off two-factor sign-in?" : "Create new backup codes?"}
      description={off ? "Your password alone will sign you in" : "The codes you have now stop working"}
      onClose={onClose}
    >
      <div className="p-5">
        {send.data ? (
          <BackupCodes codes={send.data} onDone={onClose} />
        ) : (
          <form
            className="flex flex-col gap-4"
            onSubmit={(event: FormEvent) => {
              event.preventDefault();
              send.mutate();
            }}
          >
            <Field label="Password">
              <input
                className={input}
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="current-password"
                required
              />
            </Field>
            <CodeField value={code} onChange={setCode} />
            {send.error && <p role="alert" className="text-sm text-danger">{send.error.message}</p>}
            <div className="flex justify-end gap-2">
              <button type="button" className={secondaryButton} onClick={onClose}>
                Cancel
              </button>
              <button
                type="submit"
                className={off ? `${primaryButton} !bg-danger hover:opacity-90` : primaryButton}
                disabled={send.isPending}
              >
                {off ? "Turn Off" : "Create Codes"}
              </button>
            </div>
          </form>
        )}
      </div>
    </Modal>
  );
}

/** Settings › Sign-In: ask everyone who has a password to use two-factor. */
export function TwoFactorPolicySection() {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const policy = useQuery({ queryKey: POLICY, queryFn: api.twoFactorPolicy });
  const methods = useQuery({ queryKey: ["auth", "providers"], queryFn: api.signInMethods });
  const directory = methods.data?.sso.some((option) => option.form);
  const hosted = useMe().data?.hosted;
  const save = useMutation({
    mutationFn: api.saveTwoFactorPolicy,
    onSuccess: (value) => {
      queryClient.setQueryData(POLICY, value);
      queryClient.invalidateQueries({ queryKey: KEY });
      toast(value.required ? "Two-factor sign-in is required" : "Two-factor sign-in is optional");
    },
  });
  const change = async (required: boolean) => {
    const agreed =
      !required ||
      (await confirm({
        title: "Require two-factor sign-in?",
        text: "At their next sign-in, people with a password set it up before they can use KubeiQ.",
        action: "Require",
        danger: false,
      }));
    if (agreed) save.mutate(required);
  };

  return (
    <Section
      id="require-two-factor"
      title="Two-Factor Sign-In"
      description="Anyone with a password can turn on a second step under Account. You can require it of everyone"
    >
      <QueryState query={policy} rows={2} title="This setting did not load" />
      {policy.data && (
        <div className="flex flex-col gap-3">
          <Switch checked={policy.data.required} onChange={change} label="Require two-factor for everyone with a password" />
          <p className="text-[13px] text-muted">
            People who sign in with Google{methods.data?.sso.some((option) => !option.form) && " or your identity provider"} use
            the second step of that account.{directory && " People who sign in with the company directory are asked here."}{" "}
            {hosted
              ? "If every admin loses their device and backup codes, KubeiQ Cloud support can let you back in."
              : "The master key never asks for a code, so you can always get back in."}
          </p>
          {save.error && <p role="alert" className="text-sm text-danger">{save.error.message}</p>}
        </div>
      )}
    </Section>
  );
}
