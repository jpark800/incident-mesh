import {
  type INavigator,
  type User,
  UserManager,
  WebStorageStateStore,
} from "oidc-client-ts";
import { useContext } from "react";
import { AuthContext } from "react-oidc-context";

/** Where to sign in, from the `config.json` the AWS deploy writes next to the dashboard (#142).
 * Any OIDC provider works: the client reads the rest from the issuer's discovery document.
 * Locally there is no such file, and auth is off. */
export interface AuthConfig {
  /** The OIDC issuer. */
  authority: string;
  client_id: string;
}

/** How the browser leaves for sign-in and sign-out. Tests set it, since jsdom can't navigate. */
export const navigation: { redirect: INavigator | undefined } = {
  redirect: undefined,
};

let loaded: Promise<UserManager | null> | null = null;
let refreshing: Promise<User | null> | null = null;

async function config(): Promise<AuthConfig | null> {
  try {
    const response = await fetch("/config.json", {
      cache: "no-store",
      // The page waits for this file, so it must not wait long. The API refuses requests without
      // a token, so falling back to auth off only changes what the header shows.
      signal: AbortSignal.timeout(5000),
    });
    const type = response.headers.get("content-type") ?? "";
    if (!response.ok || !type.includes("json")) return null;
    const body = (await response.json()) as { auth?: AuthConfig | null };
    return body.auth ?? null;
  } catch {
    return null;
  }
}

async function load(): Promise<UserManager | null> {
  const auth = await config();
  if (!auth) return null;
  const origin = window.location.origin;
  return new UserManager(
    {
      authority: auth.authority,
      client_id: auth.client_id,
      redirect_uri: `${origin}/auth/callback`,
      post_logout_redirect_uri: `${origin}/`,
      scope: "openid email profile",
      // Signed in across tabs and visits, until the refresh token runs out.
      userStore: new WebStorageStateStore({ store: window.localStorage }),
    },
    navigation.redirect,
  );
}

/** The OIDC client, or null when auth is off. Made once per page load. */
export function authManager(): Promise<UserManager | null> {
  loaded ??= load();
  return loaded;
}

/** Forget the client, for tests. */
export function resetAuth(): void {
  loaded = null;
  refreshing = null;
}

/** The ID token to send with a request, refreshed once it has expired; null when signed out or
 * auth is off. The API checks the token; the dashboard only reads who it names. */
export async function bearer(): Promise<string | null> {
  const manager = await authManager();
  let user = (await manager?.getUser()) ?? null;
  if (manager && user?.expired) {
    refreshing ??= user.refresh_token
      ? manager.signinSilent().catch(async () => {
          await manager.removeUser();
          return null;
        })
      : manager.removeUser().then(() => null);
    user = await refreshing;
    refreshing = null;
  }
  return user?.id_token ?? null;
}

/** Whether auth is on, who is signed in, and how to sign in and out. */
export function useSession():
  | { enabled: false }
  | {
      enabled: true;
      email: string | null;
      /** Why the last sign-in didn't finish, if it didn't. */
      error: string | null;
      signIn: (returnTo: string) => void;
      signOut: () => void;
    } {
  const auth = useContext(AuthContext);
  if (!auth) return { enabled: false };
  const email =
    auth.user && !auth.user.expired ? auth.user.profile.email : null;
  return {
    enabled: true,
    email: email ?? null,
    error: auth.error?.message ?? null,
    signIn: (returnTo) => {
      void auth.signinRedirect({ state: { returnTo } });
    },
    signOut: () => {
      // Cognito's logout endpoint also wants the client ID and `logout_uri`; others ignore them.
      void auth.signoutRedirect({
        extraQueryParams: {
          client_id: auth.settings.client_id,
          logout_uri: `${window.location.origin}/`,
        },
      });
    },
  };
}
