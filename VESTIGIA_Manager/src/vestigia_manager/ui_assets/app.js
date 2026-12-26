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
    setHeading("LOCAL MANAGER", "We couldn't load that view.", String(error.message || error));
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
    message.append(strong, document.createElement("br"), document.createTextNode("Installation, migration, and resident setup are separate steps that will ask before they change anything."));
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

  navLinks.forEach((link) => {
    link.addEventListener("click", () => {
      if (link.dataset.view === "catalog") showCatalog();
      else if (link.dataset.view === "layout") showLayout("");
      else showOverview();
    });
  });

  if (!session) {
    showError(new Error("This tab has no local Manager session. Start the UI from the Manager command again."));
  } else {
    showOverview();
  }
})();