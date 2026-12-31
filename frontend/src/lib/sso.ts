import type { SsoKind } from "@/lib/api";

export const SSO_NAMES: Record<SsoKind, string> = { oidc: "OpenID Connect", saml: "SAML", ldap: "LDAP" };

/** Whether an account belongs to the company's identity provider. */
export const isCompanyAccount = (provider: string): provider is SsoKind => provider in SSO_NAMES;

/** Why a sign-in with another site came back without one (?error= on the login page, ?sso= in Settings). */
export const SIGN_IN_ERRORS: Record<string, string> = {
  not_invited: "This account is not allowed yet. Ask an admin to allow your email under Users.",
  pending: "An admin has to confirm your first sign-in. Ask one to open Users, then sign in again.",
  slow_down: "Too many sign-ins from here. Try again in a minute.",
  google_off: "Sign in with Google is turned off.",
  sso_off: "Company sign-in is turned off.",
  expired: "The sign-in took too long or was opened in another tab. Try again.",
  cancelled: "The sign-in was cancelled.",
  failed: "This account could not be confirmed. Try again. If it keeps happening, an admin finds the reason under Settings, Activity.",
  unavailable: "Your company's sign-in does not answer. Try again in a few minutes.",
  no_access: "You are in none of the groups that may use KubeiQ. Ask your admin.",
  name_taken:
    "A KubeiQ user with your name exists already. Sign in the way you did before, then connect your company account under Settings, Account.",
  plan_full: "There is no room for another user. Ask your admin.",
  license: "New company sign-ins are off because the license ended. Ask your admin.",
  already_connected: "This company account belongs to another KubeiQ user.",
};
