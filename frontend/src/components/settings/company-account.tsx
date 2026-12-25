"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";

import { CodeField } from "@/components/auth/two-factor";
import { Field, input, primaryButton, secondaryButton, Section } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { api, type Me, type SsoOption } from "@/lib/api";
import { SIGN_IN_ERRORS } from "@/lib/sso";

/** Settings › Account: use the company account from now on (ADR 0031). Shown when there is one to connect. */
export function CompanyAccountSection({ me }: { me: Me }) {
  const methods = useQuery({ queryKey: ["auth", "providers"], queryFn: api.signInMethods });
  const [chosen, setChosen] = useState<SsoOption | null>(null);
  const back = useSearchParams().get("sso");
  const options = methods.data?.sso ?? [];
  if (!options.length) return null;
  const error = back && back !== "connected" ? SIGN_IN_ERRORS[back] : undefined;

  return (
    <Section
      id="company-account"
      title="Company Account"
      description="Connect it to sign in with it and keep this account's projects and history"
    >
      <div className="flex flex-col gap-4">
        {error && !chosen && <p role="alert" className="text-sm text-danger">{error}</p>}
        {chosen ? (
          <Connect me={me} option={chosen} onCancel={() => setChosen(null)} />
        ) : (
          <div className="flex flex-wrap gap-3">
            {options.map((option) => (
              <button key={option.id} type="button" className={secondaryButton} onClick={() => setChosen(option)}>
                Connect {option.label}
              </button>
            ))}
          </div>
        )}
      </div>
    </Section>
  );
}

function Connect({ me, option, onCancel }: { me: Me; option: SsoOption; onCancel: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const own = me.auth_provider === "password"; // a Google account has no password here
  const twoFactor = useQuery({ queryKey: ["me", "two-factor"], queryFn: api.twoFactor, enabled: own });
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [directoryPassword, setDirectoryPassword] = useState("");
  const connect = useMutation({
    mutationFn: () => api.connectSso(option.id, { password, code, directory_username: name, directory_password: directoryPassword }),
    onSuccess: ({ url }) => {
      if (url) {
        window.location.assign(url);
        return;
      }
      toast("Company account connected");
      queryClient.invalidateQueries({ queryKey: ["me"] });
      onCancel();
    },
  });

  return (
    <form
      className="flex max-w-md flex-col gap-4"
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        connect.mutate();
      }}
    >
      <p className="text-sm text-muted">
        From then on you sign in with {option.label} only.
        {own && " Your KubeiQ password stops working, and you are signed out everywhere else."}
      </p>
      {own && (
        <Field label="Your KubeiQ password">
          <input className={input} type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
        </Field>
      )}
      {twoFactor.data?.enabled && <CodeField value={code} onChange={setCode} />}
      {option.form && (
        <>
          <Field label={`Username in ${option.label}`}>
            <input className={input} value={name} onChange={(e) => setName(e.target.value)} autoCapitalize="none" autoComplete="off" spellCheck={false} required />
          </Field>
          <Field label={`Password in ${option.label}`}>
            <input
              className={input}
              type="password"
              value={directoryPassword}
              onChange={(e) => setDirectoryPassword(e.target.value)}
              autoComplete="off"
              required
            />
          </Field>
        </>
      )}
      {connect.error && <p role="alert" className="text-sm text-danger">{connect.error.message}</p>}
      <div className="flex gap-2">
        <button type="submit" className={primaryButton} disabled={connect.isPending || (own && !twoFactor.data)}>
          {connect.isPending ? "Connecting" : "Connect"}
        </button>
        <button type="button" className={secondaryButton} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
