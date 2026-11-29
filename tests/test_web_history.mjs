import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync(new URL("../src/kanary/web/app.js", import.meta.url), "utf8");

function createContext() {
  const status = { textContent: "" };
  const context = vm.createContext({
    console,
    document: {
      getElementById(id) {
        return id === "history-status" ? status : null;
      },
    },
    requestedUrls: [],
    responses: [],
    URLSearchParams,
    window: {
      addEventListener() {},
    },
  });
  vm.runInContext(source, context);
  return context;
}

{
  const context = createContext();
  const result = vm.runInContext(`mergeHistoryEntries([], [
    {
      kind: "operator_action",
      id: 4,
      action_type: "ack",
      rule_id: "database.down",
      occurred_at: "2026-01-01T00:00:00Z",
      operator: "alice",
      reason: "checking"
    },
    {
      kind: "alert_event",
      id: 7,
      rule_id: "database.down",
      occurred_at: "2026-01-01T00:00:00Z",
      current_state: "ACKED",
      transition: null
    }
  ])`, context);

  assert.equal(result.length, 1);
  assert.equal(result[0].kind, "alert_event");
  assert.equal(result[0].action_type, "ack");
  assert.equal(result[0].operator, "alice");
  assert.equal(result[0].reason, "checking");
}

{
  const context = createContext();
  context.responses = [
    {
      enabled: true,
      entries: [{ kind: "alert_event", id: 11, occurred_at: "2026-01-01T00:00:01Z" }],
      latest_alert_id: 11,
      latest_action_id: 20,
      alert_has_more: true,
      action_has_more: false,
    },
    {
      enabled: true,
      entries: [{ kind: "alert_event", id: 12, occurred_at: "2026-01-01T00:00:02Z" }],
      latest_alert_id: 12,
      latest_action_id: 20,
      alert_has_more: false,
      action_has_more: false,
    },
  ];
  await vm.runInContext(`
    state.route = "history";
    state.historyLoaded = true;
    state.historyCursor = { alertId: 10, actionId: 20 };
    renderHistoryPage = () => {};
    getJson = async (url) => {
      requestedUrls.push(url);
      return responses.shift();
    };
    loadHistory();
  `, context);

  assert.equal(context.requestedUrls.length, 2);
  assert.match(context.requestedUrls[0], /after_alert_id=10/);
  assert.match(context.requestedUrls[1], /after_alert_id=11/);
  assert.equal(vm.runInContext("state.historyEntries.length", context), 2);
  assert.equal(vm.runInContext("state.historyCatchingUp", context), false);
}

{
  const context = createContext();
  const matches = vm.runInContext(`
    state.historyFilter = "database.*";
    state.historyStateFilter = "";
    historyEntryMatchesFilters({
      kind: "operator_action",
      action_type: "cancel_silence",
      details: { rule_patterns: ["database.*"] }
    });
  `, context);

  assert.equal(matches, true);
}

{
  // Every rule is listed: one without an alert yet gets a WAITING row.
  const context = createContext();
  const rows = JSON.parse(vm.runInContext(`JSON.stringify(withWaitingRules(
    [{ rule_id: "oil.temperature", state: "FIRING", restored: true }],
    [
      { type: "rule", plugin_id: "oil.temperature", state: "READY" },
      { type: "rule", plugin_id: "oil.new", state: "created", severity: 20, tags: ["oil"] },
      { type: "rule", plugin_id: "oil.broken", state: "FAILED", last_error: "division by zero" },
      { type: "source", plugin_id: "oil", state: "READY" }
    ]
  ))`, context));
  assert.deepEqual(rows.map((row) => [row.rule_id, row.state]), [
    ["oil.temperature", "FIRING"], ["oil.new", "WAITING"], ["oil.broken", "WAITING"],
  ]);
  assert.equal(rows[1].message, "Not evaluated yet");
  assert.equal(rows[2].message, "evaluate() failed: division by zero");
  assert.match(vm.runInContext(`restoredBadge({ restored: true })`, context), /before restart/);
  assert.equal(vm.runInContext(`restoredBadge({})`, context), "");
}

{
  // A plugin's description is text: tags in it are shown, not rendered; its links are links.
  const context = createContext();
  const rows = JSON.parse(vm.runInContext(
    `JSON.stringify(pluginInfoRows({ type: "source", state: "READY", description: "<b>pumps</b> see https://wiki.example/p" }))`,
    context,
  ));
  const [, html, raw] = rows.find(([label]) => label === "Description");
  assert.equal(raw, true);
  assert.ok(html.includes("&lt;b&gt;pumps&lt;/b&gt;"), html);
  assert.ok(!html.includes("<b>pumps"), html);
  assert.ok(html.includes('href="https://wiki.example/p"'), html);
}
