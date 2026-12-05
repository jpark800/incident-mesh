import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { User } from "oidc-client-ts";
import { expect, test } from "vitest";
import { bearer, navigation } from "./auth";
import { events, incident } from "./test/fixtures";
import { type Call, renderAt, type Responses } from "./test/render";

const ISSUER = "https://issuer.example.com/pool";
const LOGIN = "https://login.example.com";
const CLIENT = "web-client";
const TOKEN = `POST ${LOGIN}/oauth2/token`;

/** The deployed config.json and the issuer's discovery document. */
const AUTH: Responses = {
  "/config.json": { auth: { authority: ISSUER, client_id: CLIENT } },
  [`${ISSUER}/.well-known/openid-configuration`]: {
    issuer: ISSUER,
    authorization_endpoint: `${LOGIN}/oauth2/authorize`,
    token_endpoint: `${LOGIN}/oauth2/token`,
    end_session_endpoint: `${LOGIN}/logout`,
    code_challenge_methods_supported: ["S256"],
  },
};

function base64url(value: object): string {
  return btoa(JSON.stringify(value))
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/, "");
}

/** Fixed once, so the same person's token is the same text wherever a test makes it. */
const NOW = Math.floor(Date.now() / 1000);

function idToken(email: string): string {
  const claims = { iss: ISSUER, aud: CLIENT, sub: "s-1", email };
  return `${base64url({ alg: "RS256" })}.${base64url({ ...claims, iat: NOW, exp: NOW + 3600 })}.sig`;
}

function tokens(email: string) {
  return {
    id_token: idToken(email),
    access_token: "access",
    refresh_token: "r-2",
    token_type: "Bearer",
    expires_in: 3600,
  };
}

/** Where the browser was sent, instead of going there. */
function redirects(): string[] {
  const urls: string[] = [];
  navigation.redirect = {
    prepare: () =>
      Promise.resolve({
        navigate: ({ url }) => {
          urls.push(url);
          return new Promise(() => undefined);
        },
        close: () => undefined,
      }),
    callback: () => Promise.resolve(),
  };
  return urls;
}

function signedIn(email: string, expiresIn: number, refresh?: string) {
  const user = new User({
    id_token: idToken(email),
    access_token: "access",
    token_type: "Bearer",
    refresh_token: refresh,
    profile: { iss: ISSUER, aud: CLIENT, sub: "s-1", email, exp: 0, iat: 0 },
    expires_at: Math.floor(Date.now() / 1000) + expiresIn,
  });
  localStorage.setItem(`oidc.user:${ISSUER}:${CLIENT}`, user.toStorageString());
}

function form(call: Call | undefined): Record<string, string> {
  return Object.fromEntries(new URLSearchParams(String(call?.body)));
}

test("locally auth is off, and the person picks who they act as", async () => {
  renderAt("/");

  expect(await screen.findByText("Acting as")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Sign in" })).toBeNull();
});

test("signing in goes to the issuer's login with PKCE and comes back to the page", async () => {
  const urls = redirects();
  renderAt("/scenarios", { ...AUTH, "/api/scenarios": [] });

  await userEvent.click(await screen.findByRole("button", { name: "Sign in" }));
  await waitFor(() => {
    expect(urls).toHaveLength(1);
  });
  const url = new URL(urls[0] ?? "");
  expect(url.origin + url.pathname).toBe(`${LOGIN}/oauth2/authorize`);
  expect(Object.fromEntries(url.searchParams)).toMatchObject({
    response_type: "code",
    client_id: CLIENT,
    redirect_uri: `${window.location.origin}/auth/callback`,
    scope: "openid email profile",
    code_challenge_method: "S256",
  });

  // Login sends the browser back with a code for the state it was given.
  const back = `/auth/callback?code=c-1&state=${url.searchParams.get("state") ?? ""}`;
  window.history.replaceState({}, "", back);
  const calls = renderAt(back, {
    ...AUTH,
    "/api/scenarios": [],
    [TOKEN]: tokens("ana@example.com"),
  });

  expect(
    await screen.findByText("Signed in as ana@example.com"),
  ).toBeInTheDocument();
  expect(
    await screen.findByRole("heading", { name: "Scenarios" }),
  ).toBeInTheDocument();
  const exchange = calls.find((call) => `${call.method} ${call.url}` === TOKEN);
  expect(form(exchange)).toMatchObject({
    grant_type: "authorization_code",
    code: "c-1",
    client_id: CLIENT,
  });
  expect(form(exchange).code_verifier).toBeTruthy();
  expect(await bearer()).toBe(idToken("ana@example.com"));
});

test("a callback this browser didn't start is refused", async () => {
  window.history.replaceState({}, "", "/auth/callback?code=c-1&state=forged");
  renderAt("/auth/callback?code=c-1&state=forged", AUTH);

  expect(
    await screen.findByText(
      /^Sign-in didn't finish: .*Try signing in again\.$/,
    ),
  ).toBeInTheDocument();
  expect(await bearer()).toBeNull();
});

test("an expired token is refreshed, and a failed refresh signs out", async () => {
  renderAt("/", { ...AUTH, [TOKEN]: tokens("ana@example.com") });
  signedIn("ana@example.com", -10, "r-1");

  expect(await bearer()).toBe(idToken("ana@example.com"));

  renderAt("/", { ...AUTH, [TOKEN]: Response.json({}, { status: 400 }) });
  signedIn("ana@example.com", -10, "r-1");
  expect(await bearer()).toBeNull();
  expect(localStorage.getItem(`oidc.user:${ISSUER}:${CLIENT}`)).toBeNull();
});

test("signing out forgets the session and signs out at the issuer", async () => {
  const urls = redirects();
  signedIn("ana@example.com", 3600, "r-1");
  renderAt("/", AUTH);

  await userEvent.click(
    await screen.findByRole("button", { name: "Sign out" }),
  );

  await waitFor(() => {
    expect(urls).toHaveLength(1);
  });
  const url = new URL(urls[0] ?? "");
  expect(url.origin + url.pathname).toBe(`${LOGIN}/logout`);
  expect(url.searchParams.get("client_id")).toBe(CLIENT);
  expect(url.searchParams.get("logout_uri")).toBe(`${window.location.origin}/`);
  expect(localStorage.getItem(`oidc.user:${ISSUER}:${CLIENT}`)).toBeNull();
});

test("signed in, requests carry the ID token and decisions are the signed-in person's", async () => {
  signedIn("ben@example.com", 3600, "r-1");
  const calls = renderAt("/incidents/inc-1", {
    ...AUTH,
    "/api/incidents/inc-1": { incident, events },
    "/api/incidents/inc-1/metrics": [],
    "POST /api/incidents/inc-1/decisions": incident,
  });

  expect(await screen.findByText("Acting as Ben")).toBeInTheDocument();
  await userEvent.click(
    screen.getByRole("button", { name: "Approve proposed action" }),
  );

  await waitFor(() => {
    expect(calls).toContainEqual({
      method: "POST",
      url: "/api/incidents/inc-1/decisions",
      body: { decision: "approve", actor: "Ben" },
      authorization: `Bearer ${idToken("ben@example.com")}`,
    });
  });
});

test("signed out, an action asks the person to sign in", async () => {
  renderAt("/incidents/inc-1", {
    ...AUTH,
    "/api/incidents/inc-1": { incident, events },
    "/api/incidents/inc-1/metrics": [],
  });

  await userEvent.click(
    await screen.findByRole("button", { name: "Approve proposed action" }),
  );

  expect(await screen.findAllByText("Sign in first.")).not.toHaveLength(0);
});
