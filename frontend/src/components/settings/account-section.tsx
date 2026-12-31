"use client";

import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { ChatAccountSection } from "@/components/settings/chat-account";
import { CompanyAccountSection } from "@/components/settings/company-account";
import { Field, input, primaryButton, QueryState, Section } from "@/components/settings/fields";
import { TwoFactorSection } from "@/components/settings/two-factor-section";
import { useToast } from "@/components/toast";
import { useMe } from "@/hooks/use-me";
import { api } from "@/lib/api";
import { isCompanyAccount, SSO_NAMES } from "@/lib/sso";

export function AccountSection() {
  const me = useMe();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const toast = useToast();
  const change = useMutation({
    mutationFn: () => api.changePassword(current, next),
    onSuccess: () => {
      setCurrent("");
      setNext("");
      toast("Password changed");
    },
  });
  if (!me.data)
    return (
      <Section id="account" title="Account" description="How you sign in">
        <QueryState query={me} rows={3} title="Your account did not load" />
      </Section>
    );

  const submit = (event: FormEvent) => {
    event.preventDefault();
    change.mutate();
  };

  return (
    <>
      <Section id="account" title="Account" description={`Signed in as ${me.data.username}`}>
        {me.data.builtin && me.data.hosted ? (
          <p className="max-w-2xl text-sm text-muted">
            This is the KubeiQ Cloud support account. It has no password to change here.
          </p>
        ) : me.data.builtin ? (
          <p className="max-w-2xl text-sm text-muted">
            This account signs in with the master key created at install. To change it, set{" "}
            <code className="font-mono text-xs">KUBEIQ_MASTER_KEY</code> and restart KubeiQ.
          </p>
        ) : me.data.auth_provider === "google" ? (
          <p className="max-w-2xl text-sm text-muted">
            You sign in with your Google account. Its password and security are managed by Google.
          </p>
        ) : isCompanyAccount(me.data.auth_provider) ? (
          <p className="max-w-2xl text-sm text-muted">
            You sign in with your company account ({SSO_NAMES[me.data.auth_provider]}). Your company manages its
            password, and your groups there decide what you can do here.
          </p>
        ) : (
          <form onSubmit={submit} className="flex max-w-md flex-col gap-4">
            <Field label="Current password">
              <input
                className={input}
                type="password"
                value={current}
                onChange={(e) => setCurrent(e.target.value)}
                autoComplete="current-password"
                required
              />
            </Field>
            <Field label="New password" hint="At least 8 characters">
              <input
                className={input}
                type="password"
                value={next}
                onChange={(e) => setNext(e.target.value)}
                autoComplete="new-password"
                minLength={8}
                required
              />
            </Field>
            {change.error && <p className="text-sm text-danger">{change.error.message}</p>}
            <div>
              <button type="submit" className={primaryButton} disabled={change.isPending}>
                {change.isPending ? "Saving" : "Change Password"}
              </button>
            </div>
          </form>
        )}
      </Section>
      {!me.data.builtin && !isCompanyAccount(me.data.auth_provider) && <CompanyAccountSection me={me.data} />}
      {!me.data.builtin && <TwoFactorSection />}
      {/* The built-in admin is never a chat account: it would carry the master key's rights there. */}
      {!me.data.builtin && <ChatAccountSection />}
    </>
  );
}
