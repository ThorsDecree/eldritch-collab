"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const WizardState = require("../src/vestigia_manager/ui_assets/wizard-state.js");

function readyPlan() {
  return {
    schema_version: "vestigia.install-plan.v0.1",
    readiness: "ready_for_2a3_execution",
    blocking_checks: [],
    writes_files: false,
    executable: false,
    candidate_sources: { mode: "suite-catalog", status: "pinned" }
  };
}

test("plan inputs retain their values and invalidate prior findings", () => {
  const state = WizardState.createWizardState();
  WizardState.setInput(state, "root", "C:\\VESTIGIA");
  WizardState.setInput(state, "suiteId", "dev-suite");
  WizardState.setInput(state, "thresholdGiB", "4");
  const requestKey = WizardState.planKey(state);
  assert.equal(WizardState.acceptPlan(state, readyPlan(), requestKey), true);
  assert.equal(WizardState.canExportPlan(state), true);

  WizardState.setInput(state, "thresholdGiB", "6");
  assert.equal(state.root, "C:\\VESTIGIA");
  assert.equal(state.suiteId, "dev-suite");
  assert.equal(state.thresholdGiB, "6");
  assert.equal(state.plan, null);
  assert.equal(WizardState.canExportPlan(state), false);
});

test("changing destination, suite, or threshold invalidates an accepted plan", () => {
  for (const [field, value] of [
    ["root", "D:\\\\VESTIGIA"],
    ["suiteId", "another-suite"],
    ["thresholdGiB", "8"]
  ]) {
    const state = WizardState.createWizardState();
    WizardState.setInput(state, "root", "C:\\\\VESTIGIA");
    WizardState.setInput(state, "suiteId", "dev-suite");
    WizardState.setInput(state, "thresholdGiB", "4");
    WizardState.acceptPlan(state, readyPlan(), WizardState.planKey(state));
    WizardState.setInput(state, field, value);
    assert.equal(state.plan, null, field);
    assert.equal(WizardState.canExportPlan(state), false, field);
  }
});

test("a delayed plan response cannot replace results for changed inputs", () => {
  const state = WizardState.createWizardState();
  WizardState.setInput(state, "root", "C:\\VESTIGIA");
  WizardState.setInput(state, "suiteId", "dev-suite");
  const requestedKey = WizardState.planKey(state);

  WizardState.setInput(state, "root", "D:\\VESTIGIA");
  assert.equal(WizardState.acceptPlan(state, readyPlan(), requestedKey), false);
  assert.equal(state.plan, null);
});

test("blocked, executable, and malformed plans cannot be exported", () => {
  const state = WizardState.createWizardState();
  WizardState.setInput(state, "root", "C:\\VESTIGIA");
  WizardState.setInput(state, "suiteId", "dev-suite");

  const blocked = readyPlan();
  blocked.readiness = "blocked";
  WizardState.acceptPlan(state, blocked, WizardState.planKey(state));
  assert.equal(WizardState.canExportPlan(state), false);

  const executable = readyPlan();
  executable.executable = true;
  WizardState.acceptPlan(state, executable, WizardState.planKey(state));
  assert.equal(WizardState.canExportPlan(state), false);

  WizardState.acceptPlan(state, {}, WizardState.planKey(state));
  assert.equal(WizardState.canExportPlan(state), false);
});

test("only a current ready read-only catalog plan is exportable", () => {
  const state = WizardState.createWizardState();
  WizardState.setInput(state, "root", "C:\\VESTIGIA");
  WizardState.setInput(state, "suiteId", "dev-suite");
  const plan = readyPlan();
  assert.equal(WizardState.acceptPlan(state, plan, WizardState.planKey(state)), true);
  assert.equal(WizardState.canExportPlan(state), true);
  assert.equal(JSON.parse(JSON.stringify(state.plan)).schema_version, "vestigia.install-plan.v0.1");
});

test("wizard navigation follows destination, suite, and current preflight state", () => {
  const state = WizardState.createWizardState();
  assert.equal(WizardState.canAdvance(state), true);

  state.step = 1;
  assert.equal(WizardState.canAdvance(state), false);
  WizardState.setInput(state, "root", "C:\\VESTIGIA");
  assert.equal(WizardState.canAdvance(state), true);

  state.step = 2;
  assert.equal(WizardState.canAdvance(state), false);
  WizardState.setInput(state, "suiteId", "dev-suite");
  assert.equal(WizardState.canAdvance(state), true);

  state.step = 3;
  assert.equal(WizardState.canAdvance(state), false);
  WizardState.acceptPlan(state, readyPlan(), WizardState.planKey(state));
  assert.equal(WizardState.canAdvance(state), true);
  WizardState.setInput(state, "thresholdGiB", "4");
  assert.equal(WizardState.canAdvance(state), false);
});
