"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { UserManager } from "oidc-client-ts";
import type { AuthConfiguration, Fleet, Session } from "./operations-types";
import { sessionError, startProviderSignIn } from "./provider-session";

export const API_URL = (
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000"
).replace(/\/$/, "");

export function useOperations() {
  const [session, setSession] = useState<Session | null>(null);
  const [auth, setAuth] = useState<AuthConfiguration | null>(null);
  const [ready, setReady] = useState(false);
  const [fleet, setFleet] = useState<Fleet | null>(null);
  const [refreshFailed, setRefreshFailed] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const manager = useRef<UserManager | null>(null);
  const sessionRequests = useRef(new AbortController());
  const latestRefresh = useRef(0);
  const lastContact = useRef(0);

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
          if (cancelled) return;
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
          if (user?.expired) await client.removeUser();
          else if (user) token = user.access_token;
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
            const message = await sessionError(
              me.status,
              "/api/auth/me",
              manager.current,
            );
            if (cancelled) return;
            if (!message)
              throw new Error("Could not verify your sign-in. Please retry.");
            window.sessionStorage.removeItem("equipment-session");
            setError(message);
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

  const endSession = useCallback((message = "") => {
    sessionRequests.current.abort();
    latestRefresh.current++;
    window.sessionStorage.removeItem("equipment-session");
    setSession(null);
    setFleet(null);
    setRefreshFailed(false);
    setError(message);
    setNotice("");
    setBusy(false);
  }, []);

  const logout = useCallback(() => {
    endSession();
    if (manager.current) void manager.current.signoutRedirect();
  }, [endSession]);

  const request = useCallback(
    async <T>(path: string, options: RequestInit = {}): Promise<T> => {
      const headers = new Headers(options.headers);
      if (session)
        headers.set("Authorization", `Bearer ${session.access_token}`);
      const signals = [
        sessionRequests.current.signal,
        AbortSignal.timeout(15000),
      ];
      if (options.signal) signals.push(options.signal);
      const signal = AbortSignal.any(signals);
      const response = await fetch(`${API_URL}${path}`, {
        ...options,
        headers,
        signal,
      });
      signal.throwIfAborted();
      const message = await sessionError(
        response.status,
        path,
        manager.current,
      );
      if (message) {
        endSession(message);
        throw new Error(message);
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
    [session, endSession],
  );

  const refresh = useCallback(async () => {
    // A slow poll must never overwrite a later retry or alarm acknowledgement.
    const sequence = ++latestRefresh.current;
    try {
      const data = await request<Fleet>("/api/fleet", { cache: "no-store" });
      if (sequence === latestRefresh.current) {
        setFleet(data);
        setRefreshFailed(false);
        lastContact.current = Date.now();
      }
    } catch {
      if (sequence === latestRefresh.current) setRefreshFailed(true);
    }
  }, [request]);

  useEffect(() => {
    if (!session) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      await refresh();
      if (!stopped) timer = setTimeout(poll, 5000);
    }
    function onResume() {
      if (document.hidden) return;
      // A suspended browser can resume with a much older snapshot still visible.
      if (Date.now() - lastContact.current >= 15000) setRefreshFailed(true);
      void refresh();
    }
    function onOffline() {
      latestRefresh.current++;
      setRefreshFailed(true);
    }
    document.addEventListener("visibilitychange", onResume);
    window.addEventListener("online", onResume);
    window.addEventListener("offline", onOffline);
    void poll();
    return () => {
      stopped = true;
      document.removeEventListener("visibilitychange", onResume);
      window.removeEventListener("online", onResume);
      window.removeEventListener("offline", onOffline);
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
      sessionRequests.current = new AbortController();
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
    const { signal } = sessionRequests.current;
    setBusy(true);
    setNotice("");
    setError("");
    try {
      const body = await request<{ message: string }>(path, {
        method: "POST",
        ...options,
      });
      if (signal.aborted) return false;
      setNotice(body.message);
      await refresh();
      return true;
    } catch (exception) {
      if (signal.aborted) return false;
      setError(
        exception instanceof Error ? exception.message : "The action failed.",
      );
      return false;
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  return {
    session,
    auth,
    ready,
    fleet,
    connected: !!fleet && !refreshFailed,
    refreshFailed,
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
      setBusy(true);
      try {
        if (!manager.current) throw new Error("Sign-in is unavailable.");
        await startProviderSignIn(manager.current);
      } catch {
        setError("Could not open your sign-in provider.");
      } finally {
        setBusy(false);
      }
    },
  };
}
