"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { UserManager } from "oidc-client-ts";
import type { AuthConfiguration, Fleet, Session } from "./operations-types";

export const API_URL = (
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000"
).replace(/\/$/, "");

export function useOperations() {
  const [session, setSession] = useState<Session | null>(null);
  const [auth, setAuth] = useState<AuthConfiguration | null>(null);
  const [ready, setReady] = useState(false);
  const [fleet, setFleet] = useState<Fleet | null>(null);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const manager = useRef<UserManager | null>(null);

  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(() => setNotice(""), 7000);
    return () => clearTimeout(timer);
  }, [notice]);

  useEffect(() => {
    let cancelled = false;
    async function initialise() {
      try {
        const response = await fetch(`${API_URL}/api/auth/config`, {
          signal: AbortSignal.timeout(10000),
        });
        if (!response.ok) throw new Error("Sign-in service is unavailable.");
        const configuration: AuthConfiguration = await response.json();
        if (cancelled) return;
        setAuth(configuration);
        let token = "";
        if (configuration.mode === "oidc") {
          const { UserManager, WebStorageStateStore } =
            await import("oidc-client-ts");
          const client = new UserManager({
            authority: configuration.authority,
            client_id: configuration.client_id,
            redirect_uri: window.location.origin + "/",
            post_logout_redirect_uri: window.location.origin + "/",
            response_type: "code",
            scope: configuration.scope,
            userStore: new WebStorageStateStore({
              store: window.sessionStorage,
            }),
            extraQueryParams: { audience: configuration.audience },
          });
          manager.current = client;
          const hasCallback =
            new URLSearchParams(window.location.search).has("code") ||
            new URLSearchParams(window.location.search).has("error");
          const user = hasCallback
            ? await client.signinRedirectCallback()
            : await client.getUser();
          if (hasCallback) window.history.replaceState({}, "", "/");
          if (user && !user.expired) token = user.access_token;
        } else {
          const saved = window.sessionStorage.getItem("equipment-session");
          if (saved) token = (JSON.parse(saved) as Session).access_token;
        }
        if (token) {
          const me = await fetch(`${API_URL}/api/auth/me`, {
            headers: { Authorization: `Bearer ${token}` },
            signal: AbortSignal.timeout(10000),
          });
          if (cancelled) return;
          if (me.ok) {
            setSession({ ...(await me.json()), access_token: token });
          } else {
            window.sessionStorage.removeItem("equipment-session");
            if (me.status === 403)
              setError("Administrator access is required.");
          }
        }
      } catch (exception) {
        if (!cancelled)
          setError(
            exception instanceof Error
              ? exception.message
              : "Could not connect to sign-in.",
          );
      } finally {
        if (!cancelled) setReady(true);
      }
    }
    void initialise();
    return () => {
      cancelled = true;
    };
  }, []);

  const logout = useCallback(() => {
    window.sessionStorage.removeItem("equipment-session");
    setSession(null);
    setFleet(null);
    if (manager.current) void manager.current.signoutRedirect();
  }, []);

  const request = useCallback(
    async <T>(path: string, options: RequestInit = {}): Promise<T> => {
      const headers = new Headers(options.headers);
      if (session)
        headers.set("Authorization", `Bearer ${session.access_token}`);
      const response = await fetch(`${API_URL}${path}`, {
        ...options,
        headers,
        signal: options.signal || AbortSignal.timeout(15000),
      });
      if (response.status === 401) {
        window.sessionStorage.removeItem("equipment-session");
        setSession(null);
        setFleet(null);
        throw new Error("Your session expired. Please sign in again.");
      }
      if (response.status === 403 && path === "/api/fleet") {
        window.sessionStorage.removeItem("equipment-session");
        setSession(null);
        setFleet(null);
        setError("Administrator access is required.");
        throw new Error("Administrator access is required.");
      }
      const body = await response.json();
      if (!response.ok)
        throw new Error(
          typeof body.detail === "string"
            ? body.detail
            : typeof body.detail?.[0]?.msg === "string"
              ? body.detail[0].msg.replace(/^Value error, /, "")
              : "The request was not accepted. Check the supplied values.",
        );
      return body as T;
    },
    [session],
  );

  const refresh = useCallback(async () => {
    const data = await request<Fleet>("/api/fleet");
    setFleet(data);
    setConnected(true);
    return data;
  }, [request]);

  useEffect(() => {
    if (!session) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        await refresh();
      } catch {
        if (!stopped) setConnected(false);
      } finally {
        if (!stopped) timer = setTimeout(poll, 5000);
      }
    }
    void poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [session, refresh]);

  async function login(username: string, password: string) {
    setBusy(true);
    setError("");
    try {
      const response = await fetch(`${API_URL}/api/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
        signal: AbortSignal.timeout(10000),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.detail || "Sign-in failed.");
      window.sessionStorage.setItem("equipment-session", JSON.stringify(body));
      setSession(body);
    } catch (exception) {
      setError(
        exception instanceof Error ? exception.message : "Unable to sign in.",
      );
    } finally {
      setBusy(false);
    }
  }

  async function action(path: string, options: RequestInit = {}) {
    setBusy(true);
    setNotice("");
    setError("");
    try {
      const body = await request<{ message: string }>(path, {
        method: "POST",
        ...options,
      });
      setNotice(body.message);
      try {
        await refresh();
      } catch {
        setConnected(false);
      }
      return true;
    } catch (exception) {
      setError(
        exception instanceof Error ? exception.message : "The action failed.",
      );
      return false;
    } finally {
      setBusy(false);
    }
  }

  return {
    session,
    auth,
    ready,
    fleet,
    connected,
    error,
    busy,
    notice,
    login,
    logout,
    request,
    refresh,
    action,
    setError,
    signInWithProvider: async () => {
      try {
        await manager.current?.signinRedirect();
      } catch {
        setError("Could not open your sign-in provider.");
      }
    },
  };
}
