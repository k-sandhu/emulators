(() => {
  "use strict";

  const catalog = globalThis.EmulatorCatalog;
  const lookup = new Map(catalog.map((provider) => [provider.key, provider]));
  const presets = {
    advisory: ["zoom", "google", "slack"],
    logistics: ["airtable", "google", "twilio", "quickbooks"],
    saas: ["stripe", "hubspot", "xero", "slack"],
  };
  const composeFilename = "emulators.compose.json";
  const gateway = "http://127.0.0.1:44080";

  function checkedKeys(keys) {
    const unique = [...new Set(keys)];
    if (!unique.length || unique.some((key) => !lookup.has(key))) {
      throw new Error("Choose at least one supported provider.");
    }
    return unique;
  }

  function launchCommand(keys) {
    return `uv run emulators serve --providers ${checkedKeys(keys).join(",")} --no-provider-ports`;
  }

  function composeConfig(keys) {
    const selected = checkedKeys(keys);
    const aliases = [...new Set(selected.flatMap((key) => lookup.get(key).hosts))].sort();
    return {
      name: "emulators-lab",
      services: {
        emulators: {
          build: { context: "." },
          command: ["serve", "--providers", selected.join(","), "--no-provider-ports"],
          environment: { EMULATORS_PORT: "80", EMULATORS_HTTPS_PORT: "443" },
          sysctls: { "net.ipv4.ip_unprivileged_port_start": 0 },
          ports: ["127.0.0.1:44080:80", "127.0.0.1:44443:443"],
          volumes: ["certs:/certs"],
          networks: { vendors: { aliases } },
        },
      },
      volumes: { certs: { name: "emulators-lab-certs" } },
      networks: { vendors: { name: "emulators-lab" } },
    };
  }

  function agentPrompt(keys) {
    const selected = checkedKeys(keys);
    return [
      `Test this integration against the local emulators for ${selected.map((key) => lookup.get(key).label).join(", ")}.`,
      "",
      "From the emulators repository, run uv sync --locked, then start the gateway with:",
      launchCommand(selected),
      "",
      `Check ${gateway}/_emulator/health and inspect the gateway index at ${gateway}/_emulator.`,
      `For a configurable HTTP client, use ${gateway}/<provider> as its local prefix. Read each provider's /_emulator/info for fictional credentials; use POST /_emulator/tokens for test tokens where supported.`,
      "For Python integration tests that use vendor URLs, route them through EmulatorHub.async_transport() or the repo's emulator_intercept fixture. Keep all calls inside this local stack.",
      "Run one successful flow and one failure case. Inspect /_emulator/requests, verify persisted state through the provider API, and report the commands and results.",
    ].join("\n");
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { agentPrompt, composeConfig, launchCommand, presets };
  }
  if (typeof document === "undefined") return;

  const grid = document.querySelector("#providers");
  const search = document.querySelector("#provider-search");
  const count = document.querySelector("#selection-count");
  const command = document.querySelector("#command");
  const copy = document.querySelector("#copy");
  const download = document.querySelector("#download");
  const status = document.querySelector("#output-status");
  const clear = document.querySelector("#clear");
  const launcher = document.querySelector("#launcher");
  const presetButtons = [...document.querySelectorAll("[data-preset]")];
  const modeButtons = [...document.querySelectorAll("[data-mode]")];
  const checkboxes = new Map();
  let selection = new Set(presets.advisory);
  let mode = "python";

  for (const provider of catalog) {
    const option = document.createElement("label");
    option.className = "provider-option";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = provider.key;
    const label = document.createElement("span");
    label.textContent = provider.label;
    option.append(input, label);
    grid.append(option);
    checkboxes.set(provider.key, { input, option });
    input.addEventListener("change", () => {
      if (input.checked) selection.add(provider.key);
      else selection.delete(provider.key);
      render();
    });
  }

  function render() {
    const selected = [...selection];
    const empty = selected.length === 0;
    for (const [key, { input }] of checkboxes) input.checked = selection.has(key);
    for (const button of presetButtons) {
      const expected = presets[button.dataset.preset];
      button.setAttribute("aria-pressed", String(expected.length === selection.size && expected.every((id) => selection.has(id))));
    }
    for (const button of modeButtons) {
      button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
    }
    count.textContent = `${selection.size} selected`;
    copy.disabled = empty;
    clear.disabled = empty;
    download.hidden = mode !== "docker";
    download.disabled = empty;
    document.querySelector("#terminal-label").textContent = mode === "agent" ? "AGENT PROMPT" : "TERMINAL";
    document.querySelector("#mode-note").textContent = {
      python: "Run from the repo root. The gateway listens on localhost:44080.",
      docker: "Download the Compose file to the repo root. It declares only the selected provider aliases.",
      agent: "Copy the prompt into a coding agent that can run commands in your local workspace.",
    }[mode];
    status.textContent = "";
    if (empty) {
      command.textContent = "Choose at least one provider to generate a setup.";
      return;
    }
    command.textContent = {
      python: () => `uv sync --locked\n${launchCommand(selected)}`,
      docker: () => `docker compose -f ${composeFilename} up -d --build --wait\ncurl -fsS ${gateway}/_emulator/health`,
      agent: () => agentPrompt(selected),
    }[mode]();
  }

  function filter() {
    const query = search.value.trim().toLowerCase();
    let matches = 0;
    for (const provider of catalog) {
      const visible = `${provider.label} ${provider.key} ${provider.category}`.toLowerCase().includes(query);
      checkboxes.get(provider.key).option.hidden = !visible;
      if (visible) matches += 1;
    }
    document.querySelector("#no-results").hidden = matches !== 0;
  }

  function usePreset(preset) {
    selection = new Set(presets[preset]);
    search.value = "";
    filter();
    render();
  }

  for (const button of presetButtons) {
    button.addEventListener("click", () => usePreset(button.dataset.preset));
  }
  for (const button of modeButtons) {
    button.addEventListener("click", () => {
      mode = button.dataset.mode;
      render();
    });
  }
  for (const button of document.querySelectorAll("[data-open-preset]")) {
    button.addEventListener("click", () => {
      usePreset(button.dataset.openPreset);
      launcher.scrollIntoView();
      presetButtons.find((preset) => preset.dataset.preset === button.dataset.openPreset).focus({ preventScroll: true });
    });
  }
  document.querySelector("#open-agent").addEventListener("click", () => {
    mode = "agent";
    render();
    launcher.scrollIntoView();
    modeButtons.find((button) => button.dataset.mode === "agent").focus({ preventScroll: true });
  });
  search.addEventListener("input", filter);
  clear.addEventListener("click", () => {
    selection.clear();
    render();
  });
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(command.textContent);
      status.textContent = "Copied to clipboard.";
    } catch {
      const selected = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(command);
      selected.removeAllRanges();
      selected.addRange(range);
      status.textContent = "Text selected. Use your copy shortcut.";
    }
  });
  download.addEventListener("click", () => {
    const output = JSON.stringify(composeConfig(selection), null, 2) + "\n";
    const url = URL.createObjectURL(new Blob([output], { type: "application/json" }));
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = composeFilename;
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    status.textContent = "Save the Compose file in the emulator repository root.";
  });
  render();
})();
