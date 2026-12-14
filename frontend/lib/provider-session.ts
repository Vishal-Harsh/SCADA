import type { UserManager } from "oidc-client-ts";

export const ADMIN_REQUIRED =
  "This account doesn’t have dashboard access. Sign in with an administrator account.";

export async function startProviderSignIn(client: UserManager) {
  // Clearing this tab alone still allows the provider to reuse its SSO cookie.
  await client.removeUser();
  await client.signinRedirect({ prompt: "login" });
}

export async function sessionError(
  status: number,
  path: string,
  client: UserManager | null,
) {
  // A permission error on one action should not sign out a valid viewer.
  const denied =
    status === 403 && (path === "/api/auth/me" || path === "/api/fleet");
  if (!denied && status !== 401) return null;
  await client?.removeUser();
  return denied
    ? ADMIN_REQUIRED
    : "Your session expired. Please sign in again.";
}
