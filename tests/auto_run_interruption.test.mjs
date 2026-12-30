import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";

// Execute the real popup/transition functions with a small DOM and HTTP double.
const source = readFileSync(new URL("../lfw/src/harness/control_center/static/auto-run.js", import.meta.url), "utf8");
function popupFixture({rejectNotification = false} = {}) {
  const elements = [];
  function element() {
    const value = {
      open: false, textContent: "", isConnected: true,
      setAttribute() {}, append() {}, addEventListener() {}, replaceChildren() {}, focus() {},
      showModal() { this.open = true; }, close() { this.open = false; },
    };
    elements.push(value);
    return value;
  }
  let session = {id: "session-1", status: "paused", updated_at: "first", pause_reason: "worker exited"};
  const requests = [];
  const context = vm.createContext({
    document: {querySelector: element, querySelectorAll: () => [], createElement: element, body: element(), activeElement: element()},
    node: (_, text) => Object.assign(element(), {textContent: text}),
    api: async (path, options) => {
      requests.push({path, options});
      if (options && rejectNotification) throw new Error("notification unavailable");
      return options ? {notified: true} : session;
    },
  });
  const prefix = source.slice(0, source.indexOf("  function showNextCompletion()"));
  vm.runInContext(prefix + `
    function showNextCompletion() {}
    active = true;
    globalThis.popup = {observeCompletions, showInterruption, interruptionDialog, detailError};
  })();`, context);
  return {popup: context.popup, requests, setSession: value => { session = {...session, ...value}; }};
}
const settle = () => new Promise(resolve => setImmediate(resolve));

test("interruption popup alerts once per observed transition and rearms on resume", async () => {
  const {popup, requests, setSession} = popupFixture();
  popup.observeCompletions([{id: "session-1", status: "paused"}]);
  await settle();
  assert.equal(requests.length, 0, "historical pauses stay quiet");
  popup.observeCompletions([{id: "session-1", status: "running"}]);
  popup.observeCompletions([{id: "session-1", status: "paused"}]);
  await settle();
  assert.equal(popup.interruptionDialog.open, true);
  let alerts = requests.filter(request => request.options);
  assert.equal(alerts.length, 1);
  assert.equal(alerts[0].path, "/api/auto-run/sessions/session-1/interruption-notification");
  assert.deepEqual(JSON.parse(alerts[0].options.body), {status: "paused", updated_at: "first"});
  popup.observeCompletions([{id: "session-1", status: "paused"}]);
  await settle();
  assert.equal(requests.filter(request => request.options).length, 1);
  popup.observeCompletions([{id: "session-1", status: "running"}]);
  setSession({status: "cancelled", updated_at: "second"});
  popup.observeCompletions([{id: "session-1", status: "cancelled"}]);
  await settle();
  alerts = requests.filter(request => request.options);
  assert.equal(alerts.length, 2);
  assert.equal(JSON.parse(alerts[1].options.body).status, "cancelled");
});

test("failed notification request leaves recovery popup open without an error", async () => {
  const {popup} = popupFixture({rejectNotification: true});
  await popup.showInterruption("session-1");
  await settle();
  assert.equal(popup.interruptionDialog.open, true);
  assert.equal(popup.detailError.textContent, "");
});
