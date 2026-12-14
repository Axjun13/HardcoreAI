import { createClient, type Provider, type Session, type User } from "@supabase/supabase-js";
import { get, writable } from "svelte/store";

const supabaseUrl = (import.meta.env.VITE_SUPABASE_URL || "").trim();
const supabaseAnonKey = (import.meta.env.VITE_SUPABASE_ANON_KEY || "").trim();
export type SupportedOAuthProvider = Extract<Provider, "github" | "google">;
const configuredProvider =
  import.meta.env.VITE_SUPABASE_OAUTH_PROVIDER === "google"
    ? "google"
    : "github";

// Local end-to-end testing only: `vite` (dev) with VITE_E2E_TEST_TOKEN and a
// backend started with ALLOW_TEST_TOKEN=1. `import.meta.env.DEV` is false in
// production builds, so this whole path is removed from the shipped app.
const e2eToken = import.meta.env.DEV ? (import.meta.env.VITE_E2E_TEST_TOKEN || "").trim() : "";

export const authConfigured = Boolean(e2eToken || (supabaseUrl && supabaseAnonKey));

export type AuthState = {
  loading: boolean;
  session: Session | null;
  user: User | null;
  error: string;
};

export const authState = writable<AuthState>({
  loading: true,
  session: null,
  user: null,
  error: "",
});

export const supabase = authConfigured
  ? createClient(supabaseUrl, supabaseAnonKey, {
      auth: {
        autoRefreshToken: true,
        detectSessionInUrl: true,
        persistSession: true,
        flowType: "pkce",
      },
    })
  : null;

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export async function initializeAuth(): Promise<void> {
  if (e2eToken) {
    const user = { id: "cee19697-23d0-44f1-8e98-1460239ed921", email: "e2e@local.test", user_metadata: { full_name: "E2E Tester" } } as unknown as User;
    authState.set({ loading: false, session: { access_token: e2eToken, user } as unknown as Session, user, error: "" });
    return;
  }
  if (!supabase) {
    authState.set({
      loading: false,
      session: null,
      user: null,
      error:
        "Authentication is not configured. Set VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY.",
    });
    return;
  }

  const { data, error } = await supabase.auth.getSession();
  authState.set({
    loading: false,
    session: data.session,
    user: data.session?.user ?? null,
    error: error ? error.message : "",
  });

  supabase.auth.onAuthStateChange((_event, session) => {
    authState.set({
      loading: false,
      session,
      user: session?.user ?? null,
      error: "",
    });
  });
}

export async function signInWithOAuth(
  provider: SupportedOAuthProvider = configuredProvider,
): Promise<void> {
  if (!supabase) {
    authState.update((state) => ({
      ...state,
      error:
        "Authentication is not configured. Set VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY.",
    }));
    return;
  }

  authState.update((state) => ({ ...state, loading: true, error: "" }));
  const redirectTo =
    (import.meta.env.VITE_SUPABASE_REDIRECT_URL || "").trim() ||
    `${window.location.origin}${window.location.pathname}`;
  const { error } = await supabase.auth.signInWithOAuth({
    provider,
    options: {
      redirectTo,
      // Google otherwise commonly reuses the last browser account, which makes
      // the explicit Switch user flow appear to do nothing.
      queryParams:
        provider === "google" ? { prompt: "select_account" } : undefined,
    },
  });
  if (error) {
    authState.update((state) => ({
      ...state,
      loading: false,
      error: error.message,
    }));
  }
}

export async function signOut(): Promise<boolean> {
  if (!supabase) return false;
  const { error } = await supabase.auth.signOut({ scope: "local" });
  if (error) {
    authState.update((state) => ({ ...state, error: error.message }));
    return false;
  }
  authState.set({ loading: false, session: null, user: null, error: "" });
  return true;
}

export async function switchUser(): Promise<boolean> {
  if (!supabase) return false;
  authState.update((state) => ({ ...state, loading: true, error: "" }));
  const { error } = await supabase.auth.signOut({ scope: "local" });
  if (error) {
    authState.update((state) => ({
      ...state,
      loading: false,
      error: error.message,
    }));
    return false;
  }
  authState.set({ loading: false, session: null, user: null, error: "" });
  return true;
}

export async function getAccessToken(): Promise<string> {
  if (e2eToken) return e2eToken;
  if (!supabase) throw new Error("Supabase authentication is not configured.");

  let session = get(authState).session;
  if (!session) {
    const result = await supabase.auth.getSession();
    if (result.error) throw result.error;
    session = result.data.session;
  }
  if (!session?.access_token) {
    throw new Error("Your session has expired. Sign in again.");
  }
  return session.access_token;
}

function withAuthorization(init: RequestInit, accessToken: string): RequestInit {
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${accessToken}`);
  return { ...init, headers };
}

/** Fetch a local backend route with the current, auto-refreshed user session. */
export async function authenticatedFetch(
  input: RequestInfo | URL,
  init: RequestInit = {},
): Promise<Response> {
  const accessToken = await getAccessToken();
  let response = await fetch(input, withAuthorization(init, accessToken));
  if (response.status !== 401 || !supabase || e2eToken) return response;

  const refreshed = await supabase.auth.refreshSession();
  const replacementToken = refreshed.data.session?.access_token;
  if (!replacementToken) {
    authState.update((state) => ({
      ...state,
      session: null,
      user: null,
      error: refreshed.error?.message || "Your session expired. Sign in again.",
    }));
    return response;
  }

  response = await fetch(input, withAuthorization(init, replacementToken));
  return response;
}

export function authError(error: unknown): void {
  authState.update((state) => ({ ...state, error: errorMessage(error) }));
}
