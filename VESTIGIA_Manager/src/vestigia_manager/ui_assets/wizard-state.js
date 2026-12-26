(function (root) {
  "use strict";

  const inputFields = new Set(["root", "suiteId", "thresholdGiB"]);

  function createWizardState() {
    return {
      step: 0,
      root: "",
      suiteId: "",
      thresholdGiB: "",
      suites: null,
      catalogError: null,
      catalogLoading: false,
      checking: false,
      plan: null,
      planKey: null,
      planError: null
    };
  }

  function planKey(state) {
    return JSON.stringify([state.root, state.suiteId, state.thresholdGiB]);
  }

  function invalidatePlan(state) {
    state.plan = null;
    state.planKey = null;
    state.planError = null;
  }

  function setInput(state, field, value) {
    if (!inputFields.has(field) || typeof value !== "string") {
      throw new TypeError("Unsupported guided-plan input.");
    }
    if (state[field] !== value) {
      state[field] = value;
      invalidatePlan(state);
    }
    return state;
  }

  function acceptPlan(state, plan, requestedKey) {
    if (requestedKey !== planKey(state) || !plan || typeof plan !== "object") {
      return false;
    }
    state.plan = plan;
    state.planKey = requestedKey;
    state.planError = null;
    return true;
  }

  function isPlanCurrent(state) {
    return Boolean(state.plan && state.planKey === planKey(state));
  }

  function canAdvance(state) {
    if (state.step === 0) return true;
    if (state.step === 1) return typeof state.root === "string" && state.root.trim().length > 0;
    if (state.step === 2) return typeof state.suiteId === "string" && state.suiteId.trim().length > 0;
    if (state.step === 3) return isPlanCurrent(state);
    return false;
  }

  function canExportPlan(state) {
    if (!isPlanCurrent(state)) return false;
    const plan = state.plan;
    return plan.readiness === "ready_for_2a3_execution"
      && Array.isArray(plan.blocking_checks)
      && plan.blocking_checks.length === 0
      && plan.writes_files === false
      && plan.executable === false
      && plan.candidate_sources
      && plan.candidate_sources.mode === "suite-catalog"
      && plan.candidate_sources.status === "pinned";
  }

  const api = Object.freeze({
    createWizardState,
    planKey,
    invalidatePlan,
    setInput,
    acceptPlan,
    isPlanCurrent,
    canExportPlan,
    canAdvance
  });

  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.VestigiaWizardState = api;
  }
})(globalThis);
