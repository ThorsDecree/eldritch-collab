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
  const operationKey = "vestigia-manager-guided-operation";
  let activeOperationId = null;
  let operationPollTimer = null;
  const WizardState = window.VestigiaWizardState;
  const wizard = WizardState.createWizardState();
  const wizardSteps = ["Welcome", "Destination", "Suite", "Preflight", "Review"];
  const wizardDescriptions = [
    "We’ll help you make a plan before anything is acquired or installed.",
    "Choose the place the Manager should plan around. No folders will be created.",
    "Choose one of the exact suites in the bundled catalog.",
    "Check this destination and suite against the current host.",
    "Review the findings, then choose whether to acquire the pinned sources."
  ];
  let preflightSequence = 0;

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  async function api(path, options = {}) {
    const headers = { "X-VESTIGIA-Session": session || "" };
    if (options.body !== undefined) headers["Content-Type"] = "application/json";
    const response = await fetch(path, {
      method: options.method || "GET",
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      credentials: "omit",
      cache: "no-store"
    });
    const body = await response.json();
    if (!response.ok) {
      const error = new Error(body.message || body.error || "The local Manager request failed.");
      error.code = body.error || "manager_request_failed";
      throw error;
    }
    return body;
  }

  function stopOperationPolling() {
    if (operationPollTimer !== null) window.clearTimeout(operationPollTimer);
    operationPollTimer = null;
  }

  function operationId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
    return "op_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2);
  }

  function progressList(title, entries, labels) {
    const section = node("section", "operation-progress-section");
    section.append(node("h3", "wizard-section-title", title));
    const list = node("ol", "output-list");
    if (!Array.isArray(entries) || !entries.length) {
      list.append(node("li", "", "Waiting for the transaction receipt…"));
    } else {
      entries.forEach((entry) => {
        const state = String(entry.status || "unknown").replaceAll("-", " ");
        const label = labels[entry.id] || (entry.kind ? entry.kind + " source" : "Step");
        list.append(node("li", "", label + " · " + state));
      });
    }
    section.append(list);
    return section;
  }

  function renderInstallPreview(operation) {
    const preview = operation.preview;
    const content = node("div", "install-preview");
    content.append(
      node("h3", "wizard-section-title", "Review exactly what installation will do"),
      node("p", "review-value", "Destination: " + preview.root),
      node("p", "review-value", "Suite: " + preview.suite_id + " · catalog " + preview.catalog_id),
      node("p", "review-value", "Python: " + preview.python_version + " · " + preview.python_executable),
      node("p", "review-value", "Network access: " + (preview.network_access ? "required to prepare and verify environments" : "not required")),
      node("p", "review-value", "Software manifest: " + preview.manifest_path)
    );
    const components = node("ul", "output-list");
    (preview.components || []).forEach((component) => {
      components.append(node("li", "", component.id + " " + component.version + " → " + component.install_path + " · " + component.source + (component.extras && component.extras.length ? " · extras: " + component.extras.join(", ") : "")));
    });
    content.append(node("h3", "wizard-section-title", "Components"), components);
    const environments = node("ul", "output-list");
    (preview.environments || []).forEach((environment) => {
      environments.append(node("li", "", environment.id + " → " + environment.path + " · " + (environment.component_ids || []).join(", ")));
    });
    content.append(node("h3", "wizard-section-title", "Python environments"), environments);
    const confirmation = node("label", "operation-confirmation");
    const check = document.createElement("input");
    check.type = "checkbox";
    check.id = "confirm-install";
    const text = node("span", "", "I reviewed these effects and authorize installation of the verified software into this destination.");
    confirmation.append(check, text);
    content.append(confirmation);
    const button = wizardButton("Install verified suite", "primary", true, async () => {
      button.disabled = true;
      try {
        const snapshot = await api("/api/operations/install", {
          method: "POST",
          body: { operation_id: activeOperationId, preview_digest: operation.preview_digest, confirm: true }
        });
        renderOperation(snapshot);
      } catch (error) {
        renderOperationError(error);
        check.checked = false;
        button.disabled = true;
      }
    });
    check.addEventListener("change", () => { button.disabled = !check.checked; });
    content.append(button);
    return content;
  }

  function renderOperationError(error) {
    const message = node("div", "wizard-error", String(error.message || error));
    panel.append(message);
  }

  function renderOperation(operation) {
    stopOperationPolling();
    activeOperationId = operation.operation_id;
    try { window.sessionStorage.setItem(operationKey, activeOperationId); } catch (_) {}
    setActive("wizard");
    const titles = {
      acquiring: "Acquiring pinned sources",
      awaiting_install: "Sources are ready for your review",
      installing: "Installing the reviewed suite",
      complete: "Your software suite is installed",
      recovering: "Applying the confirmed recovery action",
      recovery_complete: "The recovery action is complete",
      recovery_failed: "The recovery action stopped safely",
      awaiting_recovery_confirmation: "The transaction changed; review again",
      acquisition_failed: "Source acquisition stopped",
      install_preview_unavailable: "Install preview needs review",
      installation_failed: "Installation stopped"
    };
    const failedPhases = new Set(["recovery_failed", "acquisition_failed", "install_preview_unavailable", "installation_failed"]);
    const description = failedPhases.has(operation.phase)
      ? "The Manager stopped and preserved the transaction evidence. Review the guidance below before taking another action."
      : operation.message || "The Manager is reading the local transaction receipt.";
    setHeading("GUIDED EXECUTION", titles[operation.phase] || "Checking transaction status", description);
    const content = node("div", "wizard-content");
    content.append(
      node("p", "review-value", "Destination: " + operation.root),
      node("p", "review-value", "Transaction: " + (operation.transaction_id || "being prepared"))
    );
    if (operation.acquisition) {
      const sourceLabels = {};
      content.append(progressList("Source acquisition · receipt status", operation.acquisition.sources, sourceLabels));
      if (operation.acquisition.components && operation.acquisition.components.length) {
        content.append(progressList("Verified staged components", operation.acquisition.components, {}));
      }
    } else if (operation.phase === "acquiring") {
      content.append(node("p", "wizard-muted", "Preparing the recovery transaction. No installation actions have started."));
    }
    if (operation.installation) {
      const labels = {
        "materialize-layout": "Prepare managed folders",
        "copy-components": "Place verified components",
        "prepare-environments": "Prepare Python environments",
        "verify-environments": "Verify installed packages",
        "validate-manifest": "Validate software manifest",
        "commit-manifest": "Commit software manifest"
      };
      content.append(progressList("Installation · receipt checkpoints", operation.installation.steps, labels));
    }
    if (operation.phase === "awaiting_install" && operation.preview) {
      content.append(renderInstallPreview(operation));
    }
    if (operation.phase === "complete") {
      content.append(node("div", "readiness ready", "Verified installation complete"));
      content.append(node("p", "wizard-help", "The Manager verified the installed environments and committed its software-only manifest. Resident homes and credentials were not configured."));
      if (operation.completion) content.append(renderCompletion(operation.completion));
    }
    if (operation.phase === "recovery_complete") {
      content.append(node("div", "readiness ready", operation.message));
      if (operation.completion) content.append(renderCompletion(operation.completion));
      else if (operation.recovery_result) {
        content.append(node("p", "wizard-help", "Current transaction status: " + operation.recovery_result.status + ". No additional action was started."));
        content.append(node("p", "wizard-help", "Choose “Check this destination” to inspect the updated receipt and decide whether another explicit step is appropriate."));
      }
    }
    if (operation.phase === "awaiting_recovery_confirmation") {
      content.append(node("p", "wizard-help", "Nothing was changed by the stale confirmation. Return to destination inspection and request a fresh preview."));
      const refresh = wizardButton("Refresh transaction status", "secondary", false, () => {
        wizard.step = 1;
        wizard.root = operation.root;
        renderWizard();
      });
      content.append(refresh);
    }
    if (operation.phase === "recovery_failed" || operation.phase === "acquisition_failed" || operation.phase === "install_preview_unavailable" || operation.phase === "installation_failed") {
      content.append(node("div", "wizard-error", operation.message));
      if (operation.receipt_path) content.append(node("p", "wizard-help", "Transaction receipt: " + operation.receipt_path));
      content.append(node("p", "wizard-help", "No automatic retry, resume, rollback, or cleanup was run. Review the transaction before choosing another action."));
    }
    panel.append(content);
    if (operation.phase === "acquiring" || operation.phase === "installing" || operation.phase === "recovering") {
      operationPollTimer = window.setTimeout(async () => {
        try {
          const snapshot = await api("/api/operations/" + encodeURIComponent(activeOperationId));
          renderOperation(snapshot);
        } catch (error) {
          operationPollTimer = null;
          renderOperationError(error);
        }
      }, 1000);
    }
  }

  async function resumeOperation() {
    let saved = null;
    try { saved = window.sessionStorage.getItem(operationKey); } catch (_) {}
    if (!saved) return false;
    try {
      const snapshot = await api("/api/operations/" + encodeURIComponent(saved));
      renderOperation(snapshot);
      return true;
    } catch (error) {
      try { window.sessionStorage.removeItem(operationKey); } catch (_) {}
      if (error.code === "operation_not_found") return false;
      showError(error);
      return true;
    }
  }

  async function startAcquisition() {
    if (!WizardState.canExportPlan(wizard)) return;
    const id = operationId();
    activeOperationId = id;
    try { window.sessionStorage.setItem(operationKey, id); } catch (_) {}
    setActive("wizard");
    setHeading("GUIDED EXECUTION", "Starting source acquisition", "The Manager is rechecking your reviewed plan before creating a transaction.");
    panel.append(node("p", "wizard-muted", "Submitting your confirmed request. The Manager will recheck the plan before acquisition begins."));
    try {
      const snapshot = await api("/api/operations/acquire", {
        method: "POST",
        body: { operation_id: id, plan: wizard.plan, confirm: true }
      });
      renderOperation(snapshot);
    } catch (error) {
      stopOperationPolling();
      try { window.sessionStorage.removeItem(operationKey); } catch (_) {}
      activeOperationId = null;
      renderWizard();
      renderOperationError(error);
    }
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
    setHeading("NEXT LITTLE STEP", "Look around first.", "Explore the catalog and plan a fresh installation. Source acquisition and installation each require a separate confirmation.");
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
      connection.textContent = status.read_only ? "Connected · local session" : "Connected";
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
        node("p", "", "Planning inspects the computer and prepares a plan in memory. After review, source acquisition and installation each ask for separate confirmation.")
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
    const inspectButton = wizardButton("Check this destination", "secondary", false, async () => {
      results.textContent = "Reading the transaction workspace. No files will be changed.";
      try {
        const inspectedRoot = input.value.trim();
        const report = await api("/api/recovery?root=" + encodeURIComponent(inspectedRoot));
        if (input.value.trim() !== inspectedRoot) return;
        renderRecoveryDiscovery(results, report);
      } catch (error) {
        results.replaceChildren(node("p", "wizard-error", String(error.message || error)));
      }
    });
    const results = node("div", "recovery-discovery");
    content.append(inspectButton, results);
    const note = node("div", "wizard-note");
    note.append(node("strong", "", "No folders are created here."));
    note.append(node("p", "", "A fresh installation can use a destination that does not exist yet or is empty. Existing transaction receipts can be inspected here after the Manager restarts. Inspection is read-only; every recovery action asks again before writing."));
    content.append(note);
  }

  function renderCompletion(completion) {
    const section = node("section", "operation-progress-section");
    section.append(node("h3", "wizard-section-title", "Verified software-only installation"));
    const components = node("ul", "output-list");
    (completion.components || []).forEach((item) => {
      components.append(node("li", "", item.id + " " + item.version + " → " + item.path));
    });
    section.append(node("p", "review-value", "Release channel: " + completion.release_channel));
    section.append(node("h4", "wizard-section-title", "Components and locations"), components);
    const environments = node("ul", "output-list");
    (completion.environments || []).forEach((item) => environments.append(node("li", "", item.id + " → " + item.path)));
    section.append(node("h4", "wizard-section-title", "Python environments"), environments);
    section.append(node("p", "wizard-help", "Manifest: " + completion.manifest_path));
    section.append(node("p", "wizard-help", "Acquisition receipt: " + completion.acquisition_receipt));
    section.append(node("p", "wizard-help", "Installation receipt: " + completion.installation_receipt));
    if (completion.software_only) {
      section.append(node("p", "wizard-help", "No resident Home, provider, credentials, deployment, or service was configured."));
      const next = node("ul", "output-list");
      (completion.next_steps || []).forEach((item) => next.append(node("li", "", item)));
      section.append(node("h4", "wizard-section-title", "Possible next steps"), next);
    }
    return section;
  }

  function renderRecoveryDiscovery(container, report) {
    container.replaceChildren();
    const stateLabels = {
      fresh: "No prior transaction found",
      transaction_found: "A transaction was found",
      multiple_transactions: "More than one transaction needs review",
      destination_conflict: "This destination contains other files",
      manual_review: "The transaction area needs manual review",
      empty_transaction_workspace: "No transaction receipt was found",
      too_many_transactions: "There are too many transactions to inspect here",
      too_many_root_entries: "This destination is too busy for a bounded scan"
    };
    container.append(node("h3", "wizard-section-title", stateLabels[report.state] || "Destination inspection"));
    container.append(node("p", "wizard-help", "Destination: " + report.root));
    if (report.state === "fresh") {
      container.append(node("p", "wizard-help", "This read-only scan found no existing Manager transaction. You can continue with a fresh plan."));
    } else if (report.state === "destination_conflict" || report.state === "manual_review" || report.state.startsWith("too_many")) {
      container.append(node("p", "wizard-help", "The Manager preserved the destination. Review it manually before planning or changing anything."));
    } else if (report.state === "empty_transaction_workspace") {
      container.append(node("p", "wizard-help", "The recovery folder exists but contains no transaction receipt. The Manager did not create or repair it."));
    }
    (report.transactions || []).forEach((transaction) => {
      const card = node("section", "wizard-note");
      card.append(node("strong", "", (transaction.transaction_id || "Unidentified transaction") + " · " + transaction.status));
      if (transaction.lock_state) card.append(node("p", "", "Lock: " + transaction.lock_state + " · Manifest: " + (transaction.manifest || "unknown")));
      if (transaction.receipt_path) card.append(node("p", "", "Receipt: " + transaction.receipt_path));
      if (transaction.completion) card.append(renderCompletion(transaction.completion));
      if (transaction.manual_review) {
        card.append(node("p", "wizard-help", "The receipt or managed state could not be verified. Preserve the files and use manual review."));
      } else if (Array.isArray(transaction.actions) && transaction.actions.length) {
        if (transaction.status === "blocked") {
          card.append(node("p", "wizard-help", "Some transaction state is blocked. The listed action is the only action currently authorized by the recovery inspector."));
        }
        transaction.actions.forEach((action) => {
          const labels = { apply: "Review install", resume: "Review resume", finalize: "Review finalization", rollback: "Review rollback", unlock: "Review stale lock" };
          const button = wizardButton(labels[action] || ("Review " + action), "secondary", false, async () => {
            card.append(node("p", "wizard-muted", "Refreshing this transaction before showing effects…"));
            try {
              const preview = await api("/api/recovery/preview", { method: "POST", body: { root: report.root, transaction_id: transaction.transaction_id, action } });
              renderRecoveryPreview(card, preview);
            } catch (error) {
              card.append(node("p", "wizard-error", String(error.message || error)));
            }
          });
          card.append(button);
        });
      } else {
        card.append(node("p", "wizard-help", "No recovery action is currently authorized. The transaction remains unchanged."));
      }
      container.append(card);
    });
  }

  function renderRecoveryPreview(container, preview) {
    const section = node("section", "wizard-note recovery-preview");
    const names = { apply: "Install verified sources", resume: "Resume the interrupted installation", finalize: "Finalize the verified installation", rollback: "Roll back incomplete outputs", unlock: "Remove the verified stale lock" };
    section.append(node("h3", "wizard-section-title", names[preview.action] || "Review recovery action"));
    section.append(node("p", "review-value", "Destination: " + preview.root));
    section.append(node("p", "review-value", "Transaction: " + preview.transaction_id + " · current state: " + preview.status + " · lock: " + preview.lock_state));
    section.append(node("p", "", preview.effects));
    const checkedState = node("ul", "output-list");
    (preview.components || []).forEach((item) => checkedState.append(node("li", "", "Component " + item.id + " · " + item.state)));
    (preview.environments || []).forEach((item) => checkedState.append(node("li", "", "Environment " + item.id + " · " + item.state)));
    if (checkedState.childElementCount) {
      section.append(node("h4", "wizard-section-title", "Inspected transaction state"), checkedState);
    }
    if (preview.install_preview) {
      const install = preview.install_preview;
      section.append(node("p", "review-value", "Suite: " + install.suite_id + " · catalog " + install.catalog_id));
      const entries = node("ul", "output-list");
      (install.components || []).forEach((item) => entries.append(node("li", "", item.id + " " + item.version + " → " + item.install_path + " · " + item.source)));
      (install.environments || []).forEach((item) => entries.append(node("li", "", "Environment " + item.id + " → " + item.path)));
      section.append(entries, node("p", "wizard-help", "Network access: " + (install.network_access ? "required" : "not required") + " · manifest: " + install.manifest_path));
    }
    section.append(node("p", "wizard-help", "Closing this window cancels nothing. The Manager will not retry or continue another step unless you confirm it."));
    const confirm = node("label", "operation-confirmation");
    const check = document.createElement("input");
    check.type = "checkbox";
    const wording = preview.action === "rollback"
      ? "I reviewed the rollback effects and authorize removal of only outputs proven to belong to this transaction."
      : "I reviewed these effects and authorize this one recovery action.";
    confirm.append(check, node("span", "", wording));
    const button = wizardButton("Confirm and continue", "primary", true, async () => {
      button.disabled = true;
      try {
        const snapshot = await api("/api/recovery/confirm", {
          method: "POST",
          body: {
            operation_id: operationId(),
            root: preview.root,
            transaction_id: preview.transaction_id,
            action: preview.action,
            preview_digest: preview.preview_digest,
            confirm: true
          }
        });
        renderOperation(snapshot);
      } catch (error) {
        button.disabled = true;
        check.checked = false;
        section.append(node("p", "wizard-error", String(error.message || error)), node("p", "wizard-help", "Request a fresh preview before confirming again."));
      }
    });
    check.addEventListener("change", () => { button.disabled = !check.checked; });
    section.append(confirm, button);
    container.append(section);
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
      ? "This read-only plan matches the current host and catalog. You can download it, or separately confirm acquisition of its pinned sources."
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
      ? "Downloading the plan remains read-only. Source acquisition is a separate confirmed action and creates a recovery transaction under the selected destination."
      : "Resolve each blocking check before exporting a plan for source acquisition.");
    exportStatus.id = "plan-export-status";
    const confirmation = node("label", "operation-confirmation");
    const check = document.createElement("input");
    check.type = "checkbox";
    check.id = "confirm-acquisition";
    check.disabled = !exportable;
    confirmation.append(
      check,
      node("span", "", "I reviewed the destination and pinned sources. Acquire them now and create a recovery transaction; do not install them yet.")
    );
    const acquireButton = wizardButton("Acquire pinned sources", "primary", !exportable, startAcquisition);
    acquireButton.disabled = true;
    check.addEventListener("change", () => { acquireButton.disabled = !check.checked || !exportable; });
    content.append(exportStatus, confirmation, acquireButton);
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
    resumeOperation().then((restored) => { if (!restored) showOverview(); });
  }
})();
