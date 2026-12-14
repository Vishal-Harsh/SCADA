import test from "node:test";
import assert from "node:assert/strict";
import {
  InMemoryWebStorage,
  User,
  UserManager,
  WebStorageStateStore,
} from "oidc-client-ts";
import { sessionError, startProviderSignIn } from "../lib/provider-session.ts";
import {
  historyChartData,
  isReadingStale,
  machineStatus,
  primaryMetric,
  statusTone,
} from "../lib/operations-types.ts";

function providerSession() {
  let destination;
  const client = new UserManager(
    {
      authority: "https://login.example.org/",
      client_id: "dashboard",
      redirect_uri: "https://dashboard.example.org/",
      metadata: {
        authorization_endpoint: "https://login.example.org/authorize",
      },
      extraQueryParams: { audience: "equipment" },
      automaticSilentRenew: false,
      userStore: new WebStorageStateStore({ store: new InMemoryWebStorage() }),
      stateStore: new WebStorageStateStore({ store: new InMemoryWebStorage() }),
    },
    {
      async prepare() {
        return {
          async navigate({ url }) {
            destination = new URL(url);
          },
        };
      },
    },
  );
  return { client, destination: () => destination };
}

const savedUser = new User({
  profile: { sub: "previous-user" },
  access_token: "previous-token",
  token_type: "Bearer",
});

test("switching accounts requests a fresh login without losing the API audience or PKCE", async () => {
  const { client, destination } = providerSession();
  await client.storeUser(savedUser);
  await startProviderSignIn(client);
  const params = destination().searchParams;
  assert.equal(params.get("prompt"), "login");
  assert.equal(params.get("audience"), "equipment");
  assert.equal(params.get("code_challenge_method"), "S256");
  assert.equal(await client.getUser(), null);
});

test("a denied or expired dashboard session cannot be restored from storage", async () => {
  const { client } = providerSession();
  for (const [status, path] of [
    [403, "/api/auth/me"],
    [403, "/api/fleet"],
    [401, "/api/auth/me"],
  ]) {
    await client.storeUser(savedUser);
    assert.ok(await sessionError(status, path, client));
    assert.equal(await client.getUser(), null, path);
  }
});

test("successful checks, unavailable servers and individual action denials keep the session", async () => {
  const { client } = providerSession();
  await client.storeUser(savedUser);
  for (const [status, path] of [
    [200, "/api/auth/me"],
    [503, "/api/fleet"],
    [403, "/api/admin/backup"],
  ]) {
    assert.equal(await sessionError(status, path, client), null);
    assert.equal((await client.getUser()).profile.sub, "previous-user");
  }
});

test("a gap at the configured timeout breaks the line without changing the source", () => {
  const points = [0, 14, 29, 49].map((second, value) => ({
    measured_at: new Date(second * 1000).toISOString(),
    value,
    unit: "bar",
  }));
  const chart = historyChartData(points, 15);
  assert.deepEqual(
    chart.map((row) => row.value),
    [0, 1, null, 2, null, 3],
  );
  assert.equal(chart[2].time, 21500);
  assert.equal(points.length, 4);
  assert.deepEqual(historyChartData([], 15), []);
});

test("one overdue sensor does not mark other readings stale", () => {
  const machine = { freshness: "stale", stale_metrics: ["Pressure"] };
  assert.equal(isReadingStale(machine, "Temperature"), false);
  assert.equal(isReadingStale(machine, "Pressure"), true);
  assert.equal(isReadingStale({ freshness: "stale" }, "Pressure"), true);
});

test("lost connections and critical alarms never use the normal status color", () => {
  const machine = { freshness: "reporting", active_alarms: 0 };
  assert.equal(statusTone(machine, false), "status-alert");
  assert.equal(statusTone(machine, true), "status-good");
  assert.equal(
    statusTone({ ...machine, active_alarms: 1 }, true),
    "status-alert",
  );
  assert.match(
    machineStatus({ freshness: "stale", severity: "CRITICAL" }),
    /Critical/,
  );
});

test("pressure is the pump summary only for profiles that provide it", () => {
  const profile = { metrics: ["Temperature", "Pressure"] };
  assert.equal(primaryMetric({ profile: "pump" }, profile), "Pressure");
  assert.equal(primaryMetric({ profile: "custom" }, profile), "Temperature");
  assert.equal(
    primaryMetric({ profile: "pump" }, { metrics: ["Flow"] }),
    "Flow",
  );
});
