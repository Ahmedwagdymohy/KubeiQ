"use client";

import { useQueryClient } from "@tanstack/react-query";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";

import { TwoFactorSetup } from "@/components/auth/two-factor";
import { Logo } from "@/components/logo";
import { primaryButton, secondaryButton } from "@/components/settings/fields";
import { ErrorState } from "@/components/states";
import { Spinner } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { api, ApiError, UNAUTHORIZED_EVENT } from "@/lib/api";

/** Pages render only for a signed-in user; everyone else is sent to /login. */
export function AuthGate({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const queryClient = useQueryClient();
  const isLogin = pathname === "/login";
  const me = useMe();
  const signedOut = me.error instanceof ApiError && me.error.status === 401;
  // First sign-in: an admin sets up a project before anything else (Settings stays open).
  const setup = Boolean(me.data?.setup_needed) && pathname !== "/welcome" && !pathname.startsWith("/settings");
  const noProject = me.data?.role === "user" && me.data.projects.length === 0 && !pathname.startsWith("/settings");

  useEffect(() => {
    const onUnauthorized = () => queryClient.invalidateQueries({ queryKey: ["me"] });
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, [queryClient]);

  useEffect(() => {
    if (signedOut && !isLogin) {
      const next = window.location.pathname + window.location.search;
      router.replace(next === "/" ? "/login" : `/login?next=${encodeURIComponent(next)}`);
    }
  }, [signedOut, isLogin, router]);

  useEffect(() => {
    if (setup && !isLogin) router.replace("/welcome");
  }, [setup, isLogin, router]);

  if (me.data?.two_factor_setup && !isLogin) return <SetUpTwoFactor username={me.data.username} />;
  if (noProject && !isLogin) return <NoProject username={me.data?.username ?? ""} />;

  // Pages stay mounted (hidden) while signing in so routing and prefetching keep working.
  const ready = isLogin || (Boolean(me.data) && !setup);
  return (
    <>
      {!ready && (
        <div className="flex flex-1 items-center justify-center p-6 text-sm text-muted">
          {me.error && !signedOut ? (
            // Not a sign-in problem: the server did not answer or failed. Plain words and a way back.
            <div className="flex flex-col items-center gap-2">
              <Logo />
              <ErrorState
                title="KubeiQ Is Not Responding"
                error={
                  me.isFetching
                    ? "Trying again"
                    : "The app could not reach its server. Check that KubeiQ is running and that you are connected, then try again"
                }
                onRetry={me.isFetching ? undefined : () => me.refetch()}
              />
            </div>
          ) : (
            <span role="status" aria-label="Signing you in">
              <Spinner />
            </span>
          )}
        </div>
      )}
      <div className={ready ? "contents" : "hidden"}>{children}</div>
    </>
  );
}

function useSignOut() {
  const queryClient = useQueryClient();
  const router = useRouter();
  return async () => {
    await api.logout();
    queryClient.clear();
    router.replace("/login");
  };
}

/** An admin requires two-factor sign-in: the server refuses everything else until it is on. */
function SetUpTwoFactor({ username }: { username: string }) {
  const queryClient = useQueryClient();
  const signOut = useSignOut();
  return (
    <div className="flex flex-1 items-start justify-center bg-frame p-4 sm:p-6 sm:pt-[10vh]">
      <div className="flex w-full max-w-[600px] flex-col gap-6 rounded-2xl border border-border bg-bg p-6 sm:p-8">
        <Logo />
        <div className="flex flex-col gap-1.5">
          <h1 className="text-xl font-semibold tracking-tight">Set Up Two-Factor Sign-In</h1>
          <p className="text-sm text-muted">
            Your admin asks for a second step. You need an authenticator app on your phone, and it
            takes a minute
          </p>
        </div>
        <TwoFactorSetup onDone={() => queryClient.resetQueries()} />
        <p className="border-t border-border pt-4 text-[13px] text-subtle">
          Signed in as {username}.{" "}
          <button type="button" className="text-muted underline underline-offset-2 hover:text-fg" onClick={signOut}>
            Sign out
          </button>
        </p>
      </div>
    </div>
  );
}

/** A signed-in user who is not in any project yet: nothing to show until an admin adds them. */
function NoProject({ username }: { username: string }) {
  const signOut = useSignOut();
  return (
    <div className="flex flex-1 items-center justify-center p-6">
      <div className="flex max-w-[420px] flex-col items-center gap-4 text-center">
        <Logo />
        <h1 className="text-xl font-semibold tracking-tight">You&apos;re Not in a Project Yet</h1>
        <p className="text-sm text-muted">
          Signed in as {username}. KubeiQ shows the clusters of your projects. Ask an admin to add
          you to one, then reload this page.
        </p>
        <div className="flex gap-3">
          <button type="button" className={primaryButton} onClick={() => window.location.reload()}>
            Reload
          </button>
          <button type="button" className={secondaryButton} onClick={signOut}>
            Sign Out
          </button>
        </div>
      </div>
    </div>
  );
}
