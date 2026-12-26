(() => {
  "use strict";

  const sessionKey = "vestigia-manager-ui-session";
  const fragment = new URLSearchParams(window.location.hash.slice(1));
  const suppliedSession = fragment.get("session");
  if (suppliedSession) {
    try { window.sessionStorage.setItem(sessionKey, suppliedSession); } catch (_) {}
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
  }
  let session = suppliedSession;
  if (!session) {
    try { session = window.sessionStorage.getItem(sessionKey); } catch (_) { session = null; }
  }

  const panel = document.getElementById("view-panel");
  const version = document.getElementById("manager-version");
  const connection = document.getElementById("connection-state");
  const navLinks = Array.from(document.querySelectorAll(".nav-link"));
  const startPlan = document.getElementById("start-guided-plan");
  const WizardState = window.VestigiaWizardState;
  const wizard = WizardState.createWizardState();
  const wizardSteps = ["Welcome", "Destination", "Suite", "Preflight", "Review"];
  const wizardDescriptions = [
    "We’ll help you make a plan before anything is acquired or installed.",
    "Choose the place the Manager should plan around. No folders will be created.",
    "Choose one of the exact suites in the bundled catalog.",
    "Check this destination and suite against the current host.",
    "Review the findings and export a ready plan for the existing acquisition command."
  ];
  let preflightSequence = 0;

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  async function api(path) {
    const response = await fetch(path, {
      method: "GET",
      headers: { "X-VESTIGIA-Session": session || "" },
      credentials: "omit",
      cache: "no-store"
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.message || body.error || "The local Manager request failed.");
    return body;
  }

  function setHeading(kicker, title, description) {
    panel.replaceChildren();
    const heading = node("div", "panel-heading");
    const wrapper = document.createElement("div");
    wrapper.append(node("p", "eyebrow", kicker), node("h2", "", title));
    heading.append(wrapper);
    panel.append(heading, node("p", "", description));
  }

  function setActive(view) {
    navLinks.forEach((link) => {
      const active = link.dataset.view === view;
      link.classList.toggle("active", active);
      if (active) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
  }

  function showError(error) {
    setHeading("LOCAL MANAGER", "We couldn’t load that view.", String(error.message || error));
    connection.textContent = "The Manager is local; please retry or check its terminal.";
  }

  async function showOverview() {
    setActive("overview");
    setHeading("NEXT LITTLE STEP", "Look around first.", "The Manager can show the bundled suite choices and preview its standard folder layout. These views are read-only and use the same functions as the command line.");
    const callout = node("div", "callout");
    callout.append(node("span", "", "🌼"));
    const message = node("p", "");
    const strong = document.createElement("strong");
    strong.textContent = "Your residents’ homes stay theirs.";
    message.append(strong, document.createElement("br"), document.createTextNode("Planning does not install software or change a Home, Archive, or credential."));
    callout.append(message);
    panel.append(callout);
    try {
      const status = await api("/api/status");
      version.textContent = "v" + status.manager_version;
      connection.textContent = status.read_only ? "Connected · read-only views" : "Connected";
    } catch (error) { showError(error); }
  }

  async function showCatalog() {
    setActive("catalog");
    setHeading("BUNDLED SUITE CATALOG", "What’s available?", "This is a local, read-only view of the Manager’s bundled catalog. It does not fetch sources or install anything.");
    try {
      const report = await api("/api/catalog");
      const list = node("ul", "output-list");
      report.suites.forEach((suite) => {
        const item = node("li", "");
        const title = node("strong", "", suite.label || suite.id);
        const meta = node("div", "", suite.channel + " · " + suite.id);
        const components = (suite.components || []).map((part) => part.id + " " + part.version).join(" · ");
        item.append(title, meta, node("div", "", components || "No component entries"));
        list.append(item);
      });
      panel.append(list);
      connection.textContent = report.writes_files === false ? "Connected · catalog listing is read-only" : "Connected";
    } catch (error) { showError(error); }
  }

  async function showLayout(root) {
    setActive("layout");
    setHeading("MANAGED LAYOUT PREVIEW", "Choose a place to picture it.", "Enter a path to preview the Manager’s standard folder layout. The preview does not create folders.");
    const form = node("form", "root-form");
    const label = node("label", "", "Installation root path");
    label.htmlFor = "root-path";
    const input = document.createElement("input");
    input.id = "root-path";
    input.name = "root";
    input.type = "text";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.placeholder = "For example: C:\\VESTIGIA";
    input.value = root || "";
    const button = document.createElement("button");
    button.type = "submit";
    button.textContent = "Preview layout";
    form.append(label, input, button);
    panel.append(form);
    const results = node("div", "");
    results.id = "layout-results";
    panel.append(results);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const value = input.value.trim();
      if (!value) {
        results.textContent = "Enter a path to preview.";
        return;
      }
      results.textContent = "Preparing a read-only preview…";
      try {
        const data = await api("/api/layout?root=" + encodeURIComponent(value));
        results.replaceChildren(node("p", "", "No folders were created under " + data.root + "."));
        const list = node("ul", "output-list");
        data.directories.forEach((entry) => list.append(node("li", "", entry.path + "/")));
        data.files.forEach((entry) => list.append(node("li", "", entry.path)));
        results.append(list);
        connection.textContent = data.writes_files === false ? "Connected · layout preview is read-only" : "Connected";
      } catch (error) {
        results.textContent = String(error.message || error);
      }
    });
  }

  function setWizardInput(field, value) {
    const prior = wizard[field];
    WizardState.setInput(wizard, field, value);
    if (prior !== value) {
      preflightSequence += 1;
      wizard.checking = false;
    }
    updateWizardNextButton();
  }

  function updateWizardNextButton() {
    const button = panel.querySelector(".wizard-next");
    if (button) button.disabled = !WizardState.canAdvance(wizard);
  }

  function renderWizardProgress() {
    const list = node("ol", "wizard-progress");
    wizardSteps.forEach((label, index) => {
      const item = node("li", "wizard-progress-step");
      if (index === wizard.step) {
        item.classList.add("active");
        item.setAttribute("aria-current", "step");
      } else if (index < wizard.step) {
        item.classList.add("complete");
      }
      item.append(node("span", "wizard-step-mark", String(index + 1)), node("span", "wizard-step-label", label));
      list.append(item);
    });
    return list;
  }

  function wizardButton(label, className, disabled, handler) {
    const button = node("button", "wizard-button " + (className || ""), label);
    button.type = "button";
    button.disabled = Boolean(disabled);
    button.addEventListener("click", handler);
    return button;
  }

  function renderWizardControls() {
    const controls = node("div", "wizard-controls");
    if (wizard.step > 0) {
      controls.append(wizardButton("Back", "secondary", false, () => {
        wizard.step -= 1;
        renderWizard();
      }));
    } else {
      controls.append(node("span", "wizard-control-spacer", ""));
    }

    const labels = ["Choose destination", "Choose suite", "Continue to preflight", "Review plan"];
    if (wizard.step < 4) {
      const disabled = !WizardState.canAdvance(wizard);
      controls.append(wizardButton(labels[wizard.step], "primary wizard-next", disabled, moveWizardForward));
    }
    return controls;
  }

  function renderWizard() {
    setActive("wizard");
    setHeading("GUIDED INSTALLATION PLAN", wizardSteps[wizard.step], wizardDescriptions[wizard.step]);
    panel.append(renderWizardProgress());
    const content = node("div", "wizard-content");

    if (wizard.step === 0) {
      content.append(
        node("p", "wizard-lede", "A plan helps you see the destination, selected versions, and anything that needs attention before software is downloaded."),
        node("p", "", "This flow only inspects the computer and prepares a plan in memory. It won’t create the destination, acquire packages, run installers, or configure a resident.")
      );
      const note = node("div", "callout");
      note.append(node("span", "", "✦"), node("p", "", "Existing Homes, Archives, credentials, and deployments remain outside this planning flow."));
      content.append(note);
    } else if (wizard.step === 1) {
      renderDestinationStep(content);
    } else if (wizard.step === 2) {
      renderSuiteStep(content);
    } else if (wizard.step === 3) {
      renderPreflightStep(content);
    } else {
      renderReviewStep(content);
    }

    panel.append(content, renderWizardControls());
    if (wizard.step === 2 && wizard.suites === null && !wizard.catalogLoading && !wizard.catalogError) {
      loadWizardCatalog();
    }
  }

  function renderDestinationStep(content) {
    const label = node("label", "wizard-label", "Installation directory");
    label.htmlFor = "wizard-root";
    const input = document.createElement("input");
    input.id = "wizard-root";
    input.className = "wizard-input";
    input.type = "text";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.placeholder = "For example: C:\\VESTIGIA";
    input.value = wizard.root;
    input.addEventListener("input", () => {
      setWizardInput("root", input.value);
    });
    content.append(label, input);
    const note = node("div", "wizard-note");
    note.append(node("strong", "", "No folders are created here."));
    note.append(node("p", "", "A fresh installation can use a destination that does not exist yet or is empty. Existing or conflicting contents are preserved and will be reported for review."));
    content.append(note);
  }

  async function loadWizardCatalog() {
    wizard.catalogLoading = true;
    wizard.catalogError = null;
    renderWizard();
    try {
      const report = await api("/api/catalog");
      wizard.suites = Array.isArray(report.suites) ? report.suites : [];
      if (!wizard.suites.length) wizard.catalogError = "The bundled catalog has no selectable suites.";
    } catch (error) {
      wizard.catalogError = String(error.message || error);
    } finally {
      wizard.catalogLoading = false;
      if (wizard.step === 2) renderWizard();
    }
  }

  function renderSuiteStep(content) {
    if (wizard.catalogLoading || wizard.suites === null) {
      content.append(node("p", "wizard-muted", "Loading the bundled catalog…"));
      return;
    }
    if (wizard.catalogError) {
      content.append(node("div", "wizard-error", wizard.catalogError));
      content.append(wizardButton("Try loading the catalog again", "secondary", false, () => {
        wizard.catalogError = null;
        loadWizardCatalog();
      }));
      return;
    }

    const fieldset = node("fieldset", "suite-options");
    fieldset.append(node("legend", "wizard-label", "Available suite"));
    wizard.suites.forEach((suite, index) => {
      const card = node("label", "suite-choice");
      if (wizard.suiteId === suite.id) card.classList.add("selected");
      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "wizard-suite";
      radio.value = suite.id;
      radio.checked = wizard.suiteId === suite.id;
      radio.addEventListener("change", () => {
        setWizardInput("suiteId", suite.id);
        renderWizard();
      });
      const detail = node("span", "suite-choice-detail");
      detail.append(
        node("strong", "", suite.label || suite.id),
        node("span", "suite-meta", String(suite.channel || "unclassified") + " · " + suite.id)
      );
      const components = Array.isArray(suite.components)
        ? suite.components.map((part) => part.id + " " + part.version).join(" · ")
        : "";
      if (components) detail.append(node("span", "suite-components", components));
      card.append(radio, detail);
      fieldset.append(card);
      if (index === 0 && wizard.suites.length === 1) {
        const available = node("p", "wizard-muted", "This is the only suite currently included in the bundled catalog.");
        content.append(fieldset, available);
      }
    });
    if (!wizard.suites.length) {
      content.append(node("p", "wizard-muted", "No suites are available."));
    } else if (wizard.suites.length !== 1) {
      content.append(fieldset);
    }
  }

  function renderPreflightStep(content) {
    const selectedSuite = (wizard.suites || []).find((suite) => suite.id === wizard.suiteId);
    const estimate = selectedSuite && Number.isSafeInteger(selectedSuite.estimated_install_bytes)
      ? selectedSuite.estimated_install_bytes
      : null;
    const estimateNote = estimate === null
      ? "The selected suite has no reviewed installation-size estimate. You may set your own minimum free-space threshold, or leave it blank and see that review requirement reported."
      : "The catalog's reviewed estimate is " + formatBytes(estimate) + ". You may set a higher operator threshold if your needs require it.";
    content.append(node("p", "", estimateNote));
    const thresholdLabel = node("label", "wizard-label", "Your minimum free-space threshold (GiB)");
    thresholdLabel.htmlFor = "wizard-threshold";
    const threshold = document.createElement("input");
    threshold.id = "wizard-threshold";
    threshold.className = "wizard-input threshold-input";
    threshold.type = "number";
    threshold.min = "0.1";
    threshold.step = "0.1";
    threshold.inputMode = "decimal";
    threshold.placeholder = "Leave blank to review the unknown estimate";
    threshold.value = wizard.thresholdGiB;
    content.append(thresholdLabel, threshold);
    const thresholdNote = node("p", "wizard-help", "This is your chosen free-space requirement. It is not a claim about how much disk space the suite will use.");
    content.append(thresholdNote);

    const form = node("form", "preflight-form");
    const check = node("button", "wizard-button primary", "Check this plan");
    check.type = "submit";
    check.disabled = wizard.checking;
    form.append(check);
    content.append(form);

    const results = node("div", "preflight-results");
    results.id = "preflight-results";
    if (wizard.checking) {
      results.append(node("p", "wizard-muted", "Checking the destination and selected suite…"));
    } else if (WizardState.isPlanCurrent(wizard)) {
      renderChecks(wizard.plan, results);
    } else if (wizard.planError) {
      results.append(node("div", "wizard-error", wizard.planError));
    } else {
      results.append(node("p", "wizard-muted", "No plan has been checked yet."));
    }
    content.append(results);

    threshold.addEventListener("input", () => {
      setWizardInput("thresholdGiB", threshold.value);
      if (!WizardState.isPlanCurrent(wizard)) {
        results.replaceChildren(node("p", "wizard-muted", "The threshold changed. Check the plan again to refresh these findings."));
        check.disabled = false;
      }
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      runPreflight(threshold.value);
    });
  }

  async function runPreflight(thresholdValue) {
    setWizardInput("thresholdGiB", thresholdValue);
    const params = new URLSearchParams({
      root: wizard.root,
      suite: wizard.suiteId
    });
    const rawThreshold = thresholdValue.trim();
    if (rawThreshold) {
      const gib = Number(rawThreshold);
      const bytes = gib * 1024 * 1024 * 1024;
      if (!Number.isFinite(gib) || gib <= 0 || !Number.isSafeInteger(Math.round(bytes))) {
        wizard.planError = "Enter a positive free-space threshold that can be represented safely.";
        renderWizard();
        return;
      }
      params.set("minimum_free_bytes", String(Math.round(bytes)));
    }

    const requestKey = WizardState.planKey(wizard);
    const sequence = ++preflightSequence;
    wizard.checking = true;
    wizard.planError = null;
    renderWizard();
    try {
      const plan = await api("/api/plan?" + params.toString());
      if (sequence === preflightSequence) {
        WizardState.acceptPlan(wizard, plan, requestKey);
      }
    } catch (error) {
      if (sequence === preflightSequence) wizard.planError = String(error.message || error);
    } finally {
      if (sequence === preflightSequence) {
        wizard.checking = false;
        if (wizard.step === 3) renderWizard();
      }
    }
  }

  function checkLabel(check) {
    if (check.status === "passed" || check.status === "available") return "Ready";
    if (check.status === "review_required") return "Needs your attention";
    if (check.status === "blocked" || check.blocks_apply) return "Cannot proceed safely";
    return "Informational";
  }

  function nextStepFor(check) {
    const steps = {
      "installation-root": "Choose a destination that is missing or empty. This slice does not adopt an existing installation.",
      "fresh-root": "Choose a missing or empty destination. Existing files will remain untouched.",
      "root-permissions": "Choose a location whose existing parent is readable and writable, or review its permissions.",
      "disk-estimate": "Enter a free-space threshold that reflects your requirements. The Manager has not estimated package size.",
      "disk-space": "Choose a destination with enough free space for the threshold you supplied.",
      "component-compatibility": "Choose a catalog suite with recorded evidence for this platform and Python version.",
      "component-sources": "Choose a bundled suite with complete immutable source pins.",
      "git": "Install Git or use a suite that does not require Git-pinned sources."
    };
    return steps[check.id] || "Review the destination and suite choices, then run preflight again.";
  }

  function renderChecks(plan, container) {
    const list = node("div", "check-list");
    plan.checks.forEach((check) => {
      const item = node("article", "check-card");
      const heading = node("div", "check-heading");
      heading.append(node("strong", "", check.id.replaceAll("-", " ")), node("span", "check-status", checkLabel(check)));
      item.append(heading, node("p", "", check.summary));
      item.append(node("p", "check-next", "Next: " + nextStepFor(check)));
      list.append(item);
    });
    container.append(list);
  }

  function formatBytes(value) {
    if (!Number.isFinite(value)) return "not available";
    const units = ["bytes", "KiB", "MiB", "GiB", "TiB"];
    let amount = value;
    let unit = 0;
    while (amount >= 1024 && unit < units.length - 1) {
      amount /= 1024;
      unit += 1;
    }
    return new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(amount) + " " + units[unit];
  }

  function renderReviewStep(content) {
    if (!WizardState.isPlanCurrent(wizard)) {
      content.append(node("div", "wizard-error", "The plan no longer matches your current choices. Return to preflight and check it again."));
      return;
    }

    const plan = wizard.plan;
    const exportable = WizardState.canExportPlan(wizard);
    const readinessClass = exportable ? "readiness ready" : "readiness blocked";
    content.append(node("div", readinessClass, exportable ? "Ready to acquire sources" : "Cannot proceed safely yet"));
    content.append(node("p", "wizard-lede", exportable
      ? "This read-only plan matches the current host and catalog. Exporting it downloads JSON in your browser; it does not acquire or install anything."
      : "Review the findings below, change a choice if needed, and run preflight again. A blocked plan cannot be exported as an acquisition plan."));
    content.append(
      node("p", "review-value", "Destination: " + plan.root.resolved_path),
      node("p", "review-value", "Suite: " + (plan.candidate_sources.label || plan.candidate_sources.suite_id)),
      node("p", "review-value", "Host: " + plan.host.system + " · Python " + plan.host.python.version)
    );
    const components = node("ul", "output-list");
    (plan.candidate_sources.components || []).forEach((component) => {
      components.append(node("li", "", component.id + " " + component.version + " · " + component.source_kind + " · " + (component.commit || component.artifact_sha256 || "pin not available")));
    });
    if (components.childElementCount) {
      content.append(node("h3", "wizard-section-title", "Pinned components"), components);
    }

    const checksHeading = node("h3", "wizard-section-title", "Checks and next steps");
    content.append(checksHeading);
    renderChecks(plan, content);

    const disk = plan.disk || {};
    const freeText = Number.isFinite(disk.free_bytes) ? formatBytes(disk.free_bytes) : "not available";
    const estimate = Number.isSafeInteger(plan.candidate_sources.estimated_install_bytes)
      ? formatBytes(plan.candidate_sources.estimated_install_bytes)
      : "not catalogued";
    const operatorThreshold = wizard.thresholdGiB
      ? formatBytes(Number(wizard.thresholdGiB) * 1024 * 1024 * 1024)
      : "not set";
    const effectiveMinimum = Number.isFinite(disk.minimum_free_bytes)
      ? formatBytes(disk.minimum_free_bytes)
      : "not established";
    content.append(node("p", "wizard-help", "Free space found: " + freeText + " · Catalog estimate: " + estimate + " · Your threshold: " + operatorThreshold + " · Effective check: " + effectiveMinimum));
    const actions = node("div", "wizard-note");
    actions.append(node("strong", "", "Proposed actions are not run."));
    (plan.actions || []).forEach((action) => {
      actions.append(node("p", "", action.summary + " — " + action.status));
    });
    content.append(actions);

    const exportButton = wizardButton("Download JSON plan", "primary", !exportable, downloadPlan);
    content.append(exportButton);
    const exportStatus = node("p", "wizard-help", exportable
      ? "Use this file with vestigia-manager install acquire after you explicitly choose that separate step."
      : "Resolve each blocking check before exporting a plan for source acquisition.");
    exportStatus.id = "plan-export-status";
    content.append(exportStatus);
  }

  function downloadPlan() {
    if (!WizardState.canExportPlan(wizard)) return;
    const blob = new Blob([JSON.stringify(wizard.plan, null, 2) + "\n"], { type: "application/json" });
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = "vestigia-install-plan.json";
    link.hidden = true;
    document.body.append(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 0);
    const status = document.getElementById("plan-export-status");
    if (status) status.textContent = "The read-only plan was downloaded. No files were written by the Manager.";
  }

  function moveWizardForward() {
    if (wizard.step === 1 && !wizard.root.trim()) return;
    if (wizard.step === 2 && !wizard.suiteId) return;
    if (wizard.step === 3 && !WizardState.isPlanCurrent(wizard)) return;
    if (wizard.step < 4) wizard.step += 1;
    renderWizard();
  }

  navLinks.forEach((link) => {
    link.addEventListener("click", () => {
      if (link.dataset.view === "catalog") showCatalog();
      else if (link.dataset.view === "layout") showLayout("");
      else if (link.dataset.view === "wizard") renderWizard();
      else showOverview();
    });
  });
  startPlan.addEventListener("click", () => {
    wizard.step = 0;
    renderWizard();
  });

  if (!session) {
    showError(new Error("This tab has no local Manager session. Start the UI from the Manager command again."));
  } else {
    showOverview();
  }
})();
