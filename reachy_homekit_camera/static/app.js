const days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const dayLabel = { mon: "ma", tue: "di", wed: "wo", thu: "do", fri: "vr", sat: "za", sun: "zo" };
const $ = (id) => document.getElementById(id);
let windows = [];
let ready = false;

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
  const node = $("fout");
  node.hidden = !error;
  node.textContent = error ? error.message || String(error) : "";
}

function renderWindows() {
  const root = $("vensters");
  root.replaceChildren();
  windows.forEach((window, index) => {
    const row = document.createElement("div");
    row.className = "venster";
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
      label.append(input, " " + dayLabel[day]);
      dayBox.append(label);
    });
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
    remove.textContent = "Weg";
    remove.addEventListener("click", () => {
      windows.splice(index, 1);
      renderWindows();
    });
    row.append(dayBox, start, end, remove);
    root.append(row);
  });
}

function render(status) {
  if (!status.ready) {
    $("pill").textContent = "robot verbinden…";
    return;
  }
  const pill = $("pill");
  const reason = status.guard_reason === "schema" ? "Schedule on" : status.guard_reason === "guard" ? "Guard on" : "Not guarding";
  pill.textContent = reason;
  pill.classList.toggle("on", status.guarding);
  const button = $("guard");
  button.setAttribute("aria-pressed", status.switch ? "true" : "false");
  button.textContent = status.switch ? "Aan" : "Uit";
  const detection = $("detection");
  if (detection) {
    const on = status.detection !== false;
    detection.setAttribute("aria-pressed", on ? "true" : "false");
    detection.textContent = on ? "On" : "Off";
  }
  $("caption").textContent = status.guard_reason === "schema"
    ? "Schedule open: patrol, motion, and recording, even while Guard is off."
    : status.guard_reason === "guard_switch"
      ? "Nobody home: patrol, motion, and recording."
      : "Not guarding. Live video stays on; patrol and recording do not.";
  const face = status.face && status.face.known ? status.face.name : "onbekend";
  const event = status.last_event
    ? `${status.last_event.kind}, ${status.last_event.known ? status.last_event.name : "onbekend"}`
    : "nothing yet";
  $("facts").innerHTML = `
    <div><dt>Reason</dt><dd>${status.guard_reason || "none"}</dd></div>
    <div><dt>Schema</dt><dd>${status.schedule_open ? "open" : "dicht"}</dd></div>
    <div><dt>Motion</dt><dd>${status.motion ? "yes" : "no"}${status.suppressed ? " (suppressed)" : ""}</dd></div>
    <div><dt>Laatste</dt><dd>${event}</dd></div>
    <div><dt>Gezicht</dt><dd>${face}</dd></div>
    <div><dt>Detector</dt><dd>${status.detector}</dd></div>
    <div><dt>Encoder</dt><dd>${status.encoder.ffmpeg ? (status.encoder.running ? "bezig" : "klaar") : "ffmpeg ontbreekt"}</dd></div>`;
  if (!ready) {
    windows = status.schedule.slice();
    renderWindows();
    $("gevoelig").value = Math.round(status.sensitivity * 100);
    $("gevoelig-label").textContent = $("gevoelig").value + "%";
    $("tz").textContent = status.timezone;
    ready = true;
  }
  const people = $("mensen");
  people.replaceChildren();
  (status.faces || []).forEach((person) => {
    const item = document.createElement("li");
    item.textContent = `${person.name} (${person.samples}) `;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Verwijder";
    remove.addEventListener("click", async () => {
      try {
        await api("/api/faces/" + person.id, { method: "DELETE" });
        ready = false;
      } catch (error) { showError(error); }
    });
    item.append(remove);
    people.append(item);
  });
  const home = $("homekit");
  const hk = status.homekit || {};
  if (hk.error) home.textContent = hk.error;
  else if (hk.paired) home.textContent = "Gekoppeld met Apple Home.";
  else if (hk.pin) {
    home.replaceChildren();
    const line = document.createElement("p");
    line.append("Code ");
    const code = document.createElement("code");
    code.textContent = hk.pin;
    line.append(code);
    home.append(line);
    if (hk.uri) {
      const img = document.createElement("img");
      img.alt = "HomeKit QR";
      img.src = "/api/homekit/qr.png?ts=" + Date.now();
      home.append(img);
    }
  } else home.textContent = "HomeKit start…";
  $("mock").hidden = !status.mock;
}

$("guard").addEventListener("click", async () => {
  const on = $("guard").getAttribute("aria-pressed") !== "true";
  try { await api("/api/guard", { method: "POST", body: JSON.stringify({ on }) }); }
  catch (error) { showError(error); }
});

$("detection").addEventListener("click", async () => {
  const on = $("detection").getAttribute("aria-pressed") !== "true";
  try { await api("/api/detection", { method: "POST", body: JSON.stringify({ on }) }); }
  catch (error) { showError(error); }
});

$("gevoelig").addEventListener("change", async () => {
  const value = Number($("gevoelig").value) / 100;
  $("gevoelig-label").textContent = $("gevoelig").value + "%";
  try { await api("/api/sensitivity", { method: "POST", body: JSON.stringify({ value }) }); }
  catch (error) { showError(error); }
});

$("venster-toevoegen").addEventListener("click", () => {
  windows.push({ days: [...days], start: "18:00", end: "23:00" });
  renderWindows();
});

$("schema-opslaan").addEventListener("click", async () => {
  try {
    await api("/api/schema", { method: "POST", body: JSON.stringify({ windows }) });
    showError(null);
  } catch (error) { showError(error); }
});

$("inschrijven").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/faces", { method: "POST", body: JSON.stringify({ name: $("person-name").value }) });
    $("naam").value = "";
    ready = false;
    showError(null);
  } catch (error) { showError(error); }
});

$("wakker").addEventListener("click", async () => {
  try { await api("/api/wakker", { method: "POST", body: "{}" }); }
  catch (error) { showError(error); }
});

document.querySelectorAll("[data-sim]").forEach((button) => {
  button.addEventListener("click", async () => {
    try { await api("/api/simuleer", { method: "POST", body: JSON.stringify({ kind: button.dataset.sim }) }); }
    catch (error) { showError(error); }
  });
});

async function poll() {
  try {
    const status = await api("/api/status");
    render(status);
    showError(null);
  } catch (error) {
    $("pill").textContent = "no connection";
  }
  $("view").src = "/api/snapshot.jpg?ts=" + Date.now();
}

poll();
setInterval(poll, 1000);
