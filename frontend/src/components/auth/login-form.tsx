"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";

import { GoogleMark } from "@/components/auth/google-mark";
import { CodeField } from "@/components/auth/two-factor";
import { Logo } from "@/components/logo";
import { Field, input, primaryButton, secondaryButton, textAction } from "@/components/settings/fields";
import { ThemeToggle } from "@/components/theme-toggle";
import { api, API_BASE_URL, ApiError, type Me, type SsoOption } from "@/lib/api";
import { SIGN_IN_ERRORS } from "@/lib/sso";

/** Only same-site paths, so ?next= cannot send people to another site. */
function safeNext(value: string | null) {
  return value && value.startsWith("/") && !value.startsWith("//") ? value : "/";
}

export function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const queryClient = useQueryClient();
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const methods = useQuery({ queryKey: ["auth", "providers"], queryFn: api.signInMethods });
  const cameBack = SIGN_IN_ERRORS[params.get("error") ?? ""];
  const startUrl = (path: string) => `${API_BASE_URL}/api/v1${path}?next=${encodeURIComponent(safeNext(params.get("next")))}`;
  const options = methods.data?.sso ?? [];
  // Signing in with the company directory: its own form, so a KubeiQ password never goes there.
  const [directory, setDirectory] = useState<SsoOption | null>(null);
  const switchTo = (option: SsoOption | null) => {
    setDirectory(option);
    setUsername("");
    setPassword("");
    login.reset();
  };

  // The password was right (or Google said yes, ?step=code) and the account has two-factor on.
  const [codeStep, setCodeStep] = useState(params.get("step") === "code");
  const [code, setCode] = useState("");

  const enter = (me: Me) => {
    queryClient.clear();
    queryClient.setQueryData(["me"], me);
    router.replace(safeNext(params.get("next")));
  };
  const login = useMutation({
    mutationFn: () => (directory ? api.directoryLogin : api.login)(username.trim(), password),
    onSuccess: (result) => {
      setPassword("");
      if ("two_factor_required" in result) setCodeStep(true);
      else enter(result);
    },
  });
  const second = useMutation({
    mutationFn: () => api.loginCode(code),
    onSuccess: enter,
    onError: (error) => {
      setCode("");
      if (error instanceof ApiError && error.status === 401) startAgain(); // too slow: the first step is gone
    },
  });
  const startAgain = () => {
    setCodeStep(false);
    setCode("");
    login.reset();
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (codeStep) second.mutate();
    else login.mutate();
  };

  return (
    <div className="flex min-h-screen flex-col bg-frame">
      <div className="flex justify-end p-4">
        <ThemeToggle />
      </div>
      <main className="flex flex-1 items-start justify-center px-4 pt-[12vh]">
        <form
          onSubmit={submit}
          className="flex w-full max-w-sm flex-col gap-5 rounded-2xl border border-border bg-bg p-8"
        >
          <div className="flex flex-col items-center gap-4 pb-2">
            <Logo />
            <h1 className="text-lg font-semibold">{codeStep ? "Enter Your Code" : directory ? directory.label : "Sign In"}</h1>
          </div>
          {codeStep ? (
            <>
              <CodeField value={code} onChange={setCode} autoFocus />
              {second.error && <p role="alert" className="text-sm text-danger">{second.error.message}</p>}
              <button type="submit" className={primaryButton} disabled={second.isPending}>
                {second.isPending ? "Checking" : "Continue"}
              </button>
              <button
                type="button"
                className={`${textAction} self-center`}
                onClick={() => {
                  second.reset();
                  startAgain();
                }}
              >
                Start again
              </button>
            </>
          ) : (
            <>
              {cameBack && !directory && <p role="alert" className="text-sm text-danger">{cameBack}</p>}
              {!directory && (methods.data?.google || options.length > 0) && (
                <>
                  <div className="flex flex-col gap-2.5">
                    {options.map((option) =>
                      option.form ? (
                        <button key={option.id} type="button" className={`${secondaryButton} h-10 w-full`} onClick={() => switchTo(option)}>
                          <span className="truncate">Continue with {option.label}</span>
                        </button>
                      ) : (
                        <a key={option.id} href={startUrl(option.path)} className={`${secondaryButton} h-10 w-full`}>
                          <span className="truncate">Continue with {option.label}</span>
                        </a>
                      ),
                    )}
                    {methods.data?.google && (
                      <a href={startUrl("/auth/google/start")} className={`${secondaryButton} h-10 w-full`}>
                        <GoogleMark />
                        Continue with Google
                      </a>
                    )}
                  </div>
                  <div className="flex items-center gap-3 text-xs text-subtle">
                    <span className="h-px flex-1 bg-border" />
                    or with a password
                    <span className="h-px flex-1 bg-border" />
                  </div>
                </>
              )}
              <Field label="Username">
                <input
                  key={directory?.id} // a new field, so the cursor moves to it
                  autoFocus={!!directory}
                  className={input}
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  autoComplete="username"
                  autoCapitalize="none"
                  spellCheck={false}
                  required
                />
              </Field>
              <Field
                label="Password"
                hint={
                  directory
                    ? "The one you use for your company account."
                    : methods.data?.hosted
                      ? undefined
                      : "The admin signs in with the master key created at install."
                }
              >
                <input
                  className={input}
                  type="password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  autoComplete="current-password"
                  autoFocus
                  required
                />
              </Field>
              {(login.error ?? second.error) && (
                    <p role="alert" className="text-sm text-danger">{(login.error ?? second.error)?.message}</p>
                  )}
              <button type="submit" className={primaryButton} disabled={login.isPending}>
                {login.isPending ? "Signing in" : "Sign In"}
              </button>
              {directory && (
                <button type="button" className={`${textAction} self-center`} onClick={() => switchTo(null)}>
                  Sign in another way
                </button>
              )}
            </>
          )}
        </form>
      </main>
    </div>
  );
}
