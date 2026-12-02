const days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const dayLabel = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };
const $ = (id) => document.getElementById(id);

const ui = {
  windows: [],
  scheduleLoaded: false,
  facesSig: "",
  homekitKey: "",
  sensitivityDirty: false,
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
  const checked = on ? "true" : "false";
  if (button.getAttribute("aria-checked") !== checked) {
    button.setAttribute("aria-checked", checked);
  }
  const label = button.querySelector(".toggle-text");
  const text = on ? onLabel : offLabel;
  if (label && label.textContent !== text) label.textContent = text;
}

function scheduleFocused() {
  return Boolean($("windows") && $("windows").contains(document.activeElement));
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
      });
      label.append(input, dayLabel[day]);
      dayBox.append(label);
    });
    const times = document.createElement("div");
    times.className = "window-times";
    const start = document.createElement("input");
    start.type = "time";
    start.value = window.start === "24:00" ? "23:59" : window.start;
    start.addEventListener("change", () => { window.start = start.value; });
    const end = document.createElement("input");
    end.type = "time";
    end.value = window.end === "24:00" ? "23:59" : window.end;
    end.addEventListener("change", () => { window.end = end.value; });
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Remove";
    remove.addEventListener("click", () => {
      ui.windows.splice(index, 1);
      renderWindows();
    });
    times.append(start, end, remove);
    row.append(dayBox, times);
    root.append(row);
  });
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

function reasonLabel(status) {
  if (status.guard_reason === "schedule") return "Schedule on";
  if (status.guard_reason === "guard_switch") return "Guard on";
  return "Not guarding";
}

function captionFor(status) {
  if (status.guard_reason === "schedule") {
    return "Schedule open: patrol, motion, and recording, even while Guard is off.";
  }
  if (status.guard_reason === "guard_switch") {
    return "Nobody home: patrol, motion, and recording.";
  }
  return "Not guarding. Live video stays on; patrol and recording do not.";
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

  const guarding = !!status.guarding;
  const detectionOn = status.detection !== false;
  setText("badge-guard", guarding ? "Guarding" : "Idle");
  $("badge-guard").className = "badge " + (guarding ? "on" : "idle");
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
  setToggle("guard", !!status.switch, "On", "Off");
  setToggle("detection", detectionOn, "On", "Off");

  const face = status.face && status.face.known ? status.face.name : "unknown";
  setText("fact-reason", status.guard_reason || "none");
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

  if (!ui.scheduleLoaded) {
    ui.windows = (status.schedule || []).slice();
    renderWindows();
    setText("tz", status.timezone);
    ui.scheduleLoaded = true;
  } else if (!scheduleFocused()) {
    const incoming = JSON.stringify(status.schedule || []);
    const current = JSON.stringify(ui.windows);
    if (incoming !== current) {
      ui.windows = (status.schedule || []).slice();
      renderWindows();
    }
  }

  const slider = $("sensitivity");
  if (!ui.sensitivityDirty && document.activeElement !== slider && status.sensitivity != null) {
    const pct = String(Math.round(status.sensitivity * 100));
    if (slider.value !== pct) {
      slider.value = pct;
    }
    setSensitivityFill(slider.value);
  }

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
  } catch (error) { showError(error); }
}

$("guard").addEventListener("click", async () => {
  const on = $("guard").getAttribute("aria-checked") !== "true";
  setToggle("guard", on, "On", "Off");
  try { await api("/api/guard", { method: "POST", body: JSON.stringify({ on }) }); }
  catch (error) { showError(error); }
});

$("detection").addEventListener("click", async () => {
  const on = $("detection").getAttribute("aria-checked") !== "true";
  setToggle("detection", on, "On", "Off");
  try { await api("/api/detection", { method: "POST", body: JSON.stringify({ on }) }); }
  catch (error) { showError(error); }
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
  ui.sensitivityDirty = false;
});
slider.addEventListener("blur", () => { ui.sensitivityDirty = false; });

$("window-add").addEventListener("click", () => {
  ui.windows.push({ days: [...days], start: "18:00", end: "23:00" });
  renderWindows();
});

$("schedule-save").addEventListener("click", async () => {
  try {
    await api("/api/schedule", { method: "POST", body: JSON.stringify({ windows: ui.windows }) });
    showError(null);
  } catch (error) { showError(error); }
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
