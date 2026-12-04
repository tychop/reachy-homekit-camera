const days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const dayLabel = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };
const $ = (id) => document.getElementById(id);
const scheduleLib = (typeof ReachySchedule !== "undefined") ? ReachySchedule : null;

const ui = {
  windows: [],
  scheduleLoaded: false,
  scheduleDirty: false,
  scheduleSig: "",
  facesSig: "",
  homekitKey: "",
  sensitivityDirty: false,
  sentryPending: false,
  detectionPending: false,
  rebootPending: false,
  presenceLoaded: false,
  presenceDirty: false,
  presencePending: false,
  presenceDraft: { auto_sentry: false, grace_s: 300, devices: [] },
  patternNames: [],
  frameBusy: false,
  frameToken: 0,
  frameUrl: "",
  framesSwapped: 0,
  statusTicks: 0,
};
window.__reachyUi = ui;

async function api(path, options) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const type = response.headers.get("content-type") || "";
  const body = type.includes("json") ? await response.json() : null;
  if (!response.ok) throw new Error((body && body.error) || response.statusText);
  return body;
}

function showError(error) {
  const node = $("error");
  node.hidden = !error;
  node.textContent = error ? error.message || String(error) : "";
}

function setText(id, value) {
  const node = $(id);
  const text = value == null ? "" : String(value);
  if (node && node.textContent !== text) node.textContent = text;
}

function setToggle(id, on, onLabel, offLabel) {
  const button = $(id);
  if (!button) return;
  const checked = on ? "true" : "false";
  if (button.getAttribute("aria-checked") !== checked) {
    button.setAttribute("aria-checked", checked);
  }
  const label = button.querySelector(".toggle-text");
  const text = on ? onLabel : offLabel;
  if (label && label.textContent !== text) label.textContent = text;
}

function cloneWindows(windows) {
  return scheduleLib ? scheduleLib.cloneWindows(windows) : (windows || []).map((item) => ({
    days: Array.isArray(item.days) ? item.days.slice() : [],
    start: item.start,
    end: item.end,
    pattern: item.pattern || "sweep",
  }));
}

function scheduleSignature(windows) {
  return scheduleLib ? scheduleLib.scheduleSignature(windows) : JSON.stringify(cloneWindows(windows));
}

function markScheduleDirty() {
  ui.scheduleDirty = true;
}

function applyServerSchedule(serverWindows, timezone) {
  ui.windows = cloneWindows(serverWindows);
  ui.scheduleSig = scheduleSignature(ui.windows);
  ui.scheduleDirty = false;
  ui.scheduleLoaded = true;
  renderWindows();
  if (timezone) setText("tz", timezone);
}

function maybeApplyServerSchedule(status) {
  const incoming = status.schedule || [];
  const should = scheduleLib
    ? scheduleLib.shouldApplyServerSchedule(ui, incoming)
    : (!ui.scheduleLoaded || (!ui.scheduleDirty && scheduleSignature(incoming) !== ui.scheduleSig));
  if (should) applyServerSchedule(incoming, status.timezone);
}

function renderWindows() {
  const root = $("windows");
  root.replaceChildren();
  ui.windows.forEach((window, index) => {
    const row = document.createElement("div");
    row.className = "window";
    const dayBox = document.createElement("div");
    dayBox.className = "days";
    days.forEach((day) => {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.checked = window.days.includes(day);
      input.addEventListener("change", () => {
        const set = new Set(window.days);
        if (input.checked) set.add(day);
        else set.delete(day);
        window.days = days.filter((item) => set.has(item));
        markScheduleDirty();
      });
      label.append(input, dayLabel[day]);
      dayBox.append(label);
    });
    const times = document.createElement("div");
    times.className = "window-times";
    const start = document.createElement("input");
    start.type = "time";
    start.value = window.start === "24:00" ? "23:59" : window.start;
    const end = document.createElement("input");
    end.type = "time";
    end.value = window.end === "24:00" ? "23:59" : window.end;
    const syncTimes = () => {
      window.start = start.value;
      window.end = end.value;
      markScheduleDirty();
    };
    start.addEventListener("input", syncTimes);
    start.addEventListener("change", syncTimes);
    end.addEventListener("input", syncTimes);
    end.addEventListener("change", syncTimes);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Remove";
    remove.addEventListener("click", () => {
      ui.windows.splice(index, 1);
      markScheduleDirty();
      renderWindows();
    });
    const pattern = document.createElement("select");
    pattern.setAttribute("aria-label", "Pattern for this window");
    fillPatternSelect(pattern, window.pattern || "sweep");
    pattern.addEventListener("change", () => {
      window.pattern = pattern.value || "sweep";
      markScheduleDirty();
    });
    times.append(start, end, pattern, remove);
    row.append(dayBox, times);
    root.append(row);
  });
}

function fillPatternSelect(select, selected) {
  if (!select || document.activeElement === select) return;
  const names = ui.patternNames.length ? ui.patternNames : ["sweep", "pet", "saved-viewpoints"];
  const value = selected || names[0];
  if (select.dataset.names === names.join("|") && select.value === value) return;
  select.replaceChildren();
  names.forEach((name) => {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    select.append(option);
  });
  select.value = names.includes(value) ? value : names[0];
  select.dataset.names = names.join("|");
}

function renderPatternPickers(status) {
  ui.patternNames = Array.isArray(status.patterns) ? status.patterns.slice() : [];
  fillPatternSelect($("pattern-on"), status.pattern_on || "sweep");
  fillPatternSelect($("pattern-off"), status.pattern_off || "pet");
  fillPatternSelect($("save-view-pattern"), $("save-view-pattern").value || "saved-viewpoints");
  const descriptions = status.pattern_descriptions || {};
  setText("pattern-on-help", descriptions[$("pattern-on").value] || "");
  setText("pattern-off-help", descriptions[$("pattern-off").value] || "");
  const running = status.pattern || "";
  setText(
    "pattern-running",
    running ? "Running " + running + ". " + (descriptions[running] || "") : ""
  );
  const error = $("patterns-error");
  if (status.patterns_error) {
    error.hidden = false;
    error.textContent = status.patterns_error;
  } else {
    error.hidden = true;
    error.textContent = "";
  }
}

function facesSignature(faces) {
  return (faces || []).map((person) => person.id + ":" + person.name + ":" + person.samples).join("|");
}

function renderFaces(faces) {
  const sig = facesSignature(faces);
  if (sig === ui.facesSig) return;
  ui.facesSig = sig;
  const people = $("people");
  people.replaceChildren();
  (faces || []).forEach((person) => {
    const item = document.createElement("li");
    const name = document.createElement("span");
    name.textContent = `${person.name} (${person.samples})`;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Remove";
    remove.addEventListener("click", async () => {
      try {
        await api("/api/faces/" + person.id, { method: "DELETE" });
        ui.facesSig = "";
        showError(null);
      } catch (error) { showError(error); }
    });
    item.append(name, remove);
    people.append(item);
  });
}

function renderHomeKit(hk) {
  const key = [hk.error || "", hk.paired ? "1" : "0", hk.pin || "", hk.uri || ""].join(":");
  if (key === ui.homekitKey) return;
  ui.homekitKey = key;
  const status = $("homekit-status");
  const pinRow = $("homekit-pin");
  const qr = $("homekit-qr");
  if (hk.error) {
    setText("homekit-status", hk.error);
    status.hidden = false;
    pinRow.hidden = true;
    qr.hidden = true;
    qr.removeAttribute("src");
    return;
  }
  if (hk.paired) {
    setText("homekit-status", "Paired with Apple Home.");
    status.hidden = false;
    pinRow.hidden = true;
    qr.hidden = true;
    qr.removeAttribute("src");
    return;
  }
  if (hk.pin) {
    status.hidden = true;
    pinRow.hidden = false;
    setText("homekit-code", hk.pin);
    if (hk.uri) {
      qr.hidden = false;
      if (!qr.getAttribute("src")) qr.src = "/api/homekit/qr.png";
    } else {
      qr.hidden = true;
    }
    return;
  }
  setText("homekit-status", "HomeKit is starting…");
  status.hidden = false;
  pinRow.hidden = true;
  qr.hidden = true;
}

function captionFor(status) {
  if (status.sentry_reason === "schedule") {
    return "Schedule open: the window pattern, motion, and recording, even while Sentry is off.";
  }
  if (status.sentry_reason === "sentry_switch") {
    return "Nobody home: patrol, motion, and recording.";
  }
  return "Sentry is off. Live video stays on. The off pattern runs, and recording does not.";
}

function presenceSignature(settings) {
  return JSON.stringify({
    auto_sentry: !!settings.auto_sentry,
    grace_s: Number(settings.grace_s) || 0,
    devices: (settings.devices || []).map((item) => ({
      name: item.name || "",
      address: item.address || "",
    })),
  });
}

function markPresenceDirty() {
  ui.presenceDirty = true;
}

function clonePresence(settings) {
  return {
    auto_sentry: !!settings.auto_sentry,
    grace_s: Number(settings.grace_s) || 300,
    devices: (settings.devices || []).map((item) => ({
      name: item.name || "",
      address: item.address || "",
    })),
  };
}

function applyServerPresence(settings) {
  ui.presenceDraft = clonePresence(settings);
  ui.presenceLoaded = true;
  ui.presenceDirty = false;
  renderPresenceForm();
}

function maybeApplyServerPresence(settings) {
  if (!settings) return;
  if (!ui.presenceLoaded) {
    applyServerPresence(settings);
    return;
  }
  if (ui.presenceDirty || ui.presencePending) return;
  if (presenceSignature(settings) !== presenceSignature(ui.presenceDraft)) {
    applyServerPresence(settings);
  }
}

function renderPresenceForm() {
  const draft = ui.presenceDraft;
  setToggle("auto-sentry", !!draft.auto_sentry, "On", "Off");
  const grace = $("presence-grace");
  if (grace && document.activeElement !== grace) {
    const minutes = Math.max(1, Math.round((Number(draft.grace_s) || 300) / 60) || 5);
    if (grace.value !== String(minutes)) grace.value = String(minutes);
  }
  const root = $("presence-devices");
  if (!root) return;
  root.replaceChildren();
  draft.devices.forEach((device, index) => {
    const row = document.createElement("div");
    row.className = "device-row";
    const name = document.createElement("input");
    name.type = "text";
    name.placeholder = "Name";
    name.value = device.name || "";
    name.autocomplete = "off";
    name.addEventListener("input", () => {
      device.name = name.value;
      markPresenceDirty();
    });
    const address = document.createElement("input");
    address.type = "text";
    address.placeholder = "Hostname, IP, or MAC";
    address.value = device.address || "";
    address.autocomplete = "off";
    address.addEventListener("input", () => {
      device.address = address.value;
      markPresenceDirty();
    });
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Remove";
    remove.addEventListener("click", () => {
      draft.devices.splice(index, 1);
      markPresenceDirty();
      renderPresenceForm();
    });
    row.append(name, address, remove);
    root.append(row);
  });
}

function formatAge(seconds) {
  if (seconds == null) return "No reply yet";
  const s = Math.max(0, Math.round(Number(seconds)));
  if (s < 15) return "Last seen just now";
  if (s < 60) return `Last seen ${s}s ago`;
  const minutes = Math.round(s / 60);
  if (minutes < 60) return `Last seen ${minutes} min ago`;
  return `Last seen ${Math.round(minutes / 60)} h ago`;
}

function updatePresenceIndicator(presence) {
  if (!presence) return;
  const state = presence.state || "unknown";
  const label = state === "home" ? "Home" : state === "away" ? "Away" : "Unknown";
  setText("presence-state", label);
  const badge = $("presence-state");
  if (badge) badge.dataset.state = state;
  const ageText = formatAge(presence.last_seen_age_s);
  const who = presence.last_device ? ` (${presence.last_device})` : "";
  setText("presence-seen", state === "unknown" && presence.last_seen_age_s == null ? "No reply yet" : ageText + who);
}

function render(status) {
  const connection = $("connection");
  if (!status.ready) {
    connection.dataset.state = "connecting";
    setText("connection", "Connecting…");
    return;
  }
  connection.dataset.state = "live";
  setText("connection", "Connected");

  const onSentry = !!status.sentry;
  const detectionOn = status.detection !== false;
  setText("badge-sentry", onSentry ? "Sentry" : "Idle");
  $("badge-sentry").className = "badge " + (onSentry ? "on" : "idle");
  setText("badge-detection", detectionOn ? "Detection on" : "Detection off");
  $("badge-detection").className = "badge " + (detectionOn ? "on" : "mute");

  const event = status.last_event
    ? `${status.last_event.kind}, ${status.last_event.known ? status.last_event.name : "unknown"}`
    : "";
  if (status.motion) {
    setText("badge-motion", "Motion");
    $("badge-motion").className = "badge alert";
  } else if (event) {
    setText("badge-motion", "Last: " + event);
    $("badge-motion").className = "badge mute";
  } else {
    setText("badge-motion", "No motion yet");
    $("badge-motion").className = "badge mute";
  }

  setText("caption", captionFor(status));
  if (!ui.sentryPending) setToggle("sentry", !!status.switch, "On", "Off");
  if (!ui.detectionPending) setToggle("detection", detectionOn, "On", "Off");
  if (!ui.rebootPending) setToggle("run-after-reboot", !!status.run_after_reboot, "On", "Off");

  const face = status.face && status.face.known ? status.face.name : "unknown";
  setText("fact-reason", status.sentry_reason || "none");
  renderPatternPickers(status);
  setText("fact-schedule", status.schedule_open ? "open" : "closed");
  setText("fact-motion", (status.motion ? "yes" : "no") + (status.suppressed ? " (suppressed)" : ""));
  setText("fact-latest", event || "nothing yet");
  setText("fact-face", face);
  setText("fact-detector", status.detector);
  if ($("faces-hint")) {
    if (status.detector === "haar") {
      setText("faces-hint", "OpenCV Haar is active. Enrollment and recognition look for a face anywhere in the picture. Wake the robot first if the image is dark.");
    } else {
      setText("faces-hint", "OpenCV is not installed, so enrollment uses the center of the picture. Wake the robot first if the image is dark.");
    }
  }
  setText("fact-encoder", status.encoder.ffmpeg ? (status.encoder.running ? "running" : "ready") : "ffmpeg missing");

  maybeApplyServerSchedule(status);

  const slider = $("sensitivity");
  if (!ui.sensitivityDirty && document.activeElement !== slider && status.sensitivity != null) {
    const pct = String(Math.round(status.sensitivity * 100));
    if (slider.value !== pct) slider.value = pct;
    setSensitivityFill(slider.value);
  }

  updatePresenceIndicator(status.presence);
  maybeApplyServerPresence(status.presence);

  renderFaces(status.faces);
  renderHomeKit(status.homekit || {});
  $("mock").hidden = !status.mock;

  const test = status.test_recording || {};
  setText("test-recording-status", test.active ? `Test recording is on (${test.remaining_s}s left).` : "");
  $("test-recording").disabled = !!test.active;
}

async function refreshFrame() {
  if (ui.frameBusy) return;
  ui.frameBusy = true;
  const token = ++ui.frameToken;
  let objectUrl = "";
  try {
    const response = await fetch("/api/snapshot.jpg?ts=" + Date.now(), { cache: "no-store" });
    if (!response.ok) return;
    const blob = await response.blob();
    if (token !== ui.frameToken) return;
    objectUrl = URL.createObjectURL(blob);
    await new Promise((resolve, reject) => {
      const preload = new Image();
      preload.onload = resolve;
      preload.onerror = reject;
      preload.src = objectUrl;
    });
    if (token !== ui.frameToken) return;
    const view = $("view");
    const previous = ui.frameUrl;
    view.src = objectUrl;
    ui.frameUrl = objectUrl;
    objectUrl = "";
    ui.framesSwapped += 1;
    if (previous && previous !== ui.frameUrl) URL.revokeObjectURL(previous);
  } catch (error) {
    // Keep the last frame visible if a snapshot fails.
  } finally {
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    ui.frameBusy = false;
  }
}

async function saveSensitivity(value) {
  try {
    await api("/api/sensitivity", { method: "POST", body: JSON.stringify({ value: value / 100 }) });
    showError(null);
    ui.sensitivityDirty = false;
  } catch (error) { showError(error); }
}

$("sentry").addEventListener("click", async () => {
  const on = $("sentry").getAttribute("aria-checked") !== "true";
  ui.sentryPending = true;
  setToggle("sentry", on, "On", "Off");
  try { await api("/api/sentry", { method: "POST", body: JSON.stringify({ on }) }); }
  catch (error) { showError(error); }
  finally { ui.sentryPending = false; }
});

async function savePatternChoice() {
  try {
    await api("/api/patterns", {
      method: "POST",
      body: JSON.stringify({ on: $("pattern-on").value, off: $("pattern-off").value }),
    });
    showError(null);
  } catch (error) { showError(error); }
}

$("pattern-on").addEventListener("change", savePatternChoice);
$("pattern-off").addEventListener("change", savePatternChoice);
$("save-view").addEventListener("click", async () => {
  try {
    await api("/api/view", {
      method: "POST",
      body: JSON.stringify({ pattern: $("save-view-pattern").value || "saved-viewpoints" }),
    });
    showError(null);
  } catch (error) { showError(error); }
});

$("detection").addEventListener("click", async () => {
  const on = $("detection").getAttribute("aria-checked") !== "true";
  ui.detectionPending = true;
  setToggle("detection", on, "On", "Off");
  try { await api("/api/detection", { method: "POST", body: JSON.stringify({ on }) }); }
  catch (error) { showError(error); }
  finally { ui.detectionPending = false; }
});

$("run-after-reboot").addEventListener("click", async () => {
  const on = $("run-after-reboot").getAttribute("aria-checked") !== "true";
  ui.rebootPending = true;
  setToggle("run-after-reboot", on, "On", "Off");
  try { await api("/api/run-after-reboot", { method: "POST", body: JSON.stringify({ on }) }); }
  catch (error) { showError(error); }
  finally { ui.rebootPending = false; }
});

function setSensitivityFill(value) {
  const slider = $("sensitivity");
  const pct = String(Math.round(Number(value)));
  slider.style.setProperty("--fill", pct + "%");
  slider.setAttribute("aria-valuenow", pct);
  setText("sensitivity-label", pct + "%");
}

const slider = $("sensitivity");
setSensitivityFill(slider.value);
slider.addEventListener("input", () => {
  ui.sensitivityDirty = true;
  setSensitivityFill(slider.value);
});
slider.addEventListener("change", async () => {
  setSensitivityFill(slider.value);
  await saveSensitivity(Number(slider.value));
});

$("window-add").addEventListener("click", () => {
  ui.windows.push({ days: [...days], start: "23:00", end: "07:00", pattern: "sweep" });
  markScheduleDirty();
  renderWindows();
});

$("schedule-save").addEventListener("click", async () => {
  try {
    await api("/api/schedule", { method: "POST", body: JSON.stringify({ windows: ui.windows }) });
    ui.scheduleSig = scheduleSignature(ui.windows);
    ui.scheduleDirty = false;
    ui.scheduleLoaded = true;
    showError(null);
  } catch (error) { showError(error); }
});

$("auto-sentry").addEventListener("click", () => {
  ui.presenceDraft.auto_sentry = $("auto-sentry").getAttribute("aria-checked") !== "true";
  setToggle("auto-sentry", ui.presenceDraft.auto_sentry, "On", "Off");
  markPresenceDirty();
});

$("presence-grace").addEventListener("input", () => {
  const minutes = Number($("presence-grace").value);
  if (!Number.isFinite(minutes) || minutes < 0) return;
  ui.presenceDraft.grace_s = Math.round(minutes * 60);
  markPresenceDirty();
});

$("presence-add").addEventListener("click", () => {
  ui.presenceDraft.devices.push({ name: "", address: "" });
  markPresenceDirty();
  renderPresenceForm();
});

$("presence-save").addEventListener("click", async () => {
  ui.presencePending = true;
  try {
    const devices = ui.presenceDraft.devices
      .map((item) => ({ name: (item.name || "").trim(), address: (item.address || "").trim() }))
      .filter((item) => item.address);
    const body = {
      auto_sentry: !!ui.presenceDraft.auto_sentry,
      grace_s: ui.presenceDraft.grace_s,
      devices,
    };
    const saved = await api("/api/presence/config", { method: "POST", body: JSON.stringify(body) });
    applyServerPresence(saved);
    showError(null);
  } catch (error) { showError(error); }
  finally { ui.presencePending = false; }
});

$("enroll").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/faces", { method: "POST", body: JSON.stringify({ name: $("person-name").value }) });
    $("person-name").value = "";
    ui.facesSig = "";
    showError(null);
  } catch (error) { showError(error); }
});

$("wake").addEventListener("click", async () => {
  try { await api("/api/wake", { method: "POST", body: "{}" }); }
  catch (error) { showError(error); }
});

$("test-recording").addEventListener("click", async () => {
  try {
    await api("/api/test-recording", { method: "POST", body: JSON.stringify({ seconds: 12 }) });
    setText("test-recording-status", "Test recording is on (12s).");
    $("test-recording").disabled = true;
  } catch (error) { showError(error); }
});

document.querySelectorAll("[data-sim]").forEach((button) => {
  button.addEventListener("click", async () => {
    try { await api("/api/simulate", { method: "POST", body: JSON.stringify({ kind: button.dataset.sim }) }); }
    catch (error) { showError(error); }
  });
});

async function pollStatus() {
  try {
    const status = await api("/api/status");
    render(status);
    ui.statusTicks += 1;
    if (!$("error").dataset.sticky) showError(null);
  } catch (error) {
    $("connection").dataset.state = "down";
    setText("connection", "No connection");
  }
}

pollStatus();
refreshFrame();
setInterval(pollStatus, 1000);
setInterval(refreshFrame, 1000);
