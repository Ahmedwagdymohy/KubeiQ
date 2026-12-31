"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { GoogleMark } from "@/components/auth/google-mark";
import { Field, input, primaryButton, QueryState, Section, Switch } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { CodeBlock } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { api, type GoogleSettings } from "@/lib/api";

/** Sign in with Google: the OAuth client and the domains whose people may join (ADR 0013). */
export function SignInSection() {
  const saved = useQuery({ queryKey: ["settings", "google"], queryFn: api.googleSettings });
  const hosted = useMe().data?.hosted;
  return (
    <Section
      id="signin"
      title="Sign-In"
      description={
        hosted
          ? "How people sign in. Passwords always work. Add Google so your team signs in with their Google accounts"
          : "How people sign in. Passwords and the master key always work. Add Google so your team signs in with their Google accounts"
      }
    >
      <QueryState query={saved} rows={5} title="The sign-in settings did not load" />
      {saved.data && <GoogleForm data={saved.data} />}
    </Section>
  );
}

function GoogleForm({ data }: { data: GoogleSettings }) {
  const queryClient = useQueryClient();
  const [enabled, setEnabled] = useState(data.enabled);
  const [clientId, setClientId] = useState(data.client_id);
  const [secret, setSecret] = useState("");
  const toast = useToast();

  const save = useMutation({
    mutationFn: () =>
      api.saveGoogleSettings({
        enabled,
        client_id: clientId.trim(),
        client_secret: secret.trim() ? secret.trim() : null,
      }),
    onSuccess: (data) => {
      queryClient.setQueryData(["settings", "google"], data);
      queryClient.invalidateQueries({ queryKey: ["auth", "providers"] });
      setSecret("");
      toast("Sign-in settings saved");
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };

  return (
    <form onSubmit={submit} className="flex flex-col gap-5">
        <div className="flex items-center gap-3">
          <GoogleMark size={20} />
          <span className="flex-1 text-sm font-medium">Sign in with Google</span>
          <Switch checked={enabled} onChange={setEnabled} label={enabled ? "Google is on" : "Google is off"} />
        </div>

        <div className="flex flex-col gap-2">
          <span className="text-sm font-medium">Redirect URI</span>
          <p className="text-[13px] text-muted">
            In Google Cloud, under APIs &amp; Services › Credentials, create an OAuth client of type
            Web application and add this as an authorized redirect URI. Google needs a domain, or
            localhost; an IP address is refused
          </p>
          <CodeBlock text={data.redirect_uri} className="whitespace-pre-wrap break-all" />
        </div>

        <Field label="Client ID">
          <input
            className={input}
            value={clientId}
            onChange={(e) => setClientId(e.target.value)}
            placeholder="1234567890-abc.apps.googleusercontent.com"
            spellCheck={false}
          />
        </Field>
        <Field
          label="Client Secret"
          hint={data.client_secret_set ? `Saved, ends in ${data.client_secret_hint}. Type a new one to replace it` : "Encrypted when saved, and never shown again"}
        >
          <input
            className={input}
            type="password"
            value={secret}
            onChange={(e) => setSecret(e.target.value)}
            placeholder={data.client_secret_set ? "••••••••" : "GOCSPX-..."}
            autoComplete="off"
          />
        </Field>
        <p className="text-[13px] text-muted">
          Only people you allow under Users can sign in, with the Google account of that email.
        </p>

        <div className="flex flex-wrap items-center gap-3">
          <button type="submit" className={`${primaryButton} self-start`} disabled={save.isPending}>
            {save.isPending ? "Saving" : "Save"}
          </button>
          {save.error && <span className="text-sm text-danger">{(save.error as Error).message}</span>}
        </div>
    </form>
  );
}
