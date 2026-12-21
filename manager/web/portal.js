"use strict";
// Everything from the server is put in with textContent, never as HTML.
const $ = (sel, root = document) => root.querySelector(sel);
const cards = new Map();
const open = new Set();
let timer = null;

async function call(method, path, body) {
  const options = { method, headers: { "X-Portal": "1" }, credentials: "same-origin" };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch (e) {
    throw new Error("The portal didn't answer. Is the PC on?");
  }
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && path !== "/api/login") { showLogin(); throw new Error("Sign in first."); }
  if (!response.ok) throw Object.assign(new Error(data.error || `Error ${response.status}`), { canInsist: data.can_insist === true });
  return data;
}

function showLogin() {
  clearInterval(timer);
  timer = null;
  $("#login").hidden = false;
  $("#logout").hidden = true;
  $("#servers").replaceChildren();
  cards.clear();
  $("#checked").textContent = "";
  $("#password").focus();
}

function showServers() {
  $("#login").hidden = true;
  $("#logout").hidden = false;
  refresh();
  if (!timer) timer = setInterval(refresh, 4000);
}

function duration(s) {
  const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
}

function fact(dl, label, value) {
  if (value === null || value === undefined || value === "") return;
  const dt = document.createElement("dt"), dd = document.createElement("dd");
  dt.textContent = label;
  dd.textContent = value;
  dl.append(dt, dd);
}

function makeCard(s) {
  const card = $("#card").content.firstElementChild.cloneNode(true);
  card.dataset.id = s.id;
  if (s.color && /^#[0-9a-f]{6}$/i.test(s.color)) card.style.setProperty("--game", s.color);
  card.querySelectorAll("[data-action]").forEach(b => b.addEventListener("click", () => act(s.id, b.dataset.action, b)));
  $(".more", card).addEventListener("click", () => {
    if (open.has(s.id)) open.delete(s.id); else open.add(s.id);
    draw(card, card.server);
    if (open.has(s.id)) loadDetails(card);
  });
  $(".command", card).addEventListener("submit", e => { e.preventDefault(); command(card); });
  $(".log-all", card).addEventListener("change", () => loadDetails(card));
  return card;
}

function draw(card, s) {
  card.server = s;
  const running = s.running, starting = /start/i.test(s.state);
  $(".name", card).textContent = s.name;
  $(".game", card).textContent = s.game;
  $(".state", card).textContent = s.state;
  $(".dot", card).className = "dot " + (starting ? "starting" : running ? "running" : /check|crash|pending/i.test(s.state) ? "problem" : "");
  const dl = $(".facts", card);
  dl.replaceChildren();
  if (s.friend) {
    fact(dl, "Players", running && s.online !== null ? String(s.online) : null);
  } else if (running) {
    fact(dl, "Up for", s.uptime !== null ? duration(s.uptime) : null);
    fact(dl, "Players", s.online !== null ? String(s.online) : s.players_note ? "Unknown" : null);
    fact(dl, "Load", s.cpu !== null ? `${s.cpu}% CPU, ${s.memory} GB memory` : null);
  }
  if (!s.friend) fact(dl, "Build", s.build ? s.build + (s.latest && s.latest !== s.build ? ` (${s.latest} available)` : "") : null);
  if (!s.friend) fact(dl, "Service", s.service ? s.service.replace(/_/g, " ") : "No");
  $(".note", card).textContent = s.can_control ? "" : s.friend ? "This one can't be started from here." : s.control_note;

  const busy = s.job && s.job.running;
  const button = name => $(`[data-action="${name}"]`, card);
  button("start").disabled = busy || !s.can_control || running || !s.installed;
  button("stop").disabled = busy || !s.can_control || (!running && s.service === "stopped");
  button("restart").disabled = busy || !s.can_control || !running;
  button("backup").disabled = busy;
  button("check_update").hidden = !s.can_update;
  button("check_update").disabled = busy;
  const update = button("update");
  update.hidden = !(s.can_update && s.latest && s.latest !== s.build);
  update.disabled = busy || (running && !s.can_control);
  $(".more", card).textContent = open.has(s.id) ? "Less" : "More";
  card.classList.toggle("open", open.has(s.id));

  const job = $(".job", card);
  job.hidden = !s.job;
  if (s.job) {
    $(".job-title", card).textContent = s.job.title + ":";
    const state = $(".job-state", card);
    state.textContent = s.job.running ? "working…" : s.job.error ? s.job.error : "done";
    state.className = "job-state" + (s.job.error ? " error" : "");
  }

  if (s.friend) {  // friends can only start servers, and the portal refuses everything else
    for (const b of card.querySelectorAll(".buttons button")) b.hidden = b.dataset.action !== "start";
    $(".details", card).hidden = true;
    return;
  }

  const details = $(".details", card);
  details.hidden = !open.has(s.id);
  $(".players-box", card).hidden = !(s.players && s.players.length);
  const list = $(".players", card);
  const names = JSON.stringify(s.players || []);
  if (list.dataset.names !== names) {
    list.dataset.names = names;
    list.replaceChildren(...(s.players || []).map(name => {
      const li = document.createElement("li"), span = document.createElement("span");
      span.textContent = name;
      li.append(span);
      for (const action of s.player_actions) {
        const b = document.createElement("button");
        b.textContent = action === "kick" ? "Kick" : "Ban";
        b.addEventListener("click", () => kickOrBan(s.id, action, name, b));
        li.append(b);
      }
      return li;
    }));
  }
  const form = $(".command", card);
  form.hidden = !s.can_command;
  $(".command-text", card).placeholder = s.examples.length ? `For example: ${s.examples.join(", ")}` : "Type a command";
  $(".command button", card).disabled = !running;
  $(".log-box", card).hidden = !s.has_log;
}

async function refresh() {
  try {
    const data = await call("GET", "/api/servers");
    $("#problem").hidden = true;
    const seen = new Set();
    const box = $("#servers");
    for (const s of data.servers) {
      seen.add(s.id);
      let card = cards.get(s.id);
      if (!card) { card = makeCard(s); cards.set(s.id, card); box.append(card); }
      const before = card.server && card.server.job;
      draw(card, s);
      if (open.has(s.id)) loadDetails(card);
      else if (s.job && (s.job.running || !before || before.running)) loadJob(card);
    }
    for (const [id, card] of cards) if (!seen.has(id)) { card.remove(); cards.delete(id); }
    if (!data.servers.length) box.textContent = "There are no servers here yet.";
    $("#checked").textContent = data.checked ? "Updated " + new Date(data.checked * 1000).toLocaleTimeString() : "";
  } catch (e) {
    if (!$("#login").hidden) return;
    $("#problem").textContent = e.message;
    $("#problem").hidden = false;
  }
}

async function loadJob(card) {
  const s = card.server;
  if (!s.job || s.friend) return;
  const data = await call("GET", `/api/servers/${encodeURIComponent(s.id)}/job`).catch(() => null);
  if (data && data.job) {
    const pre = $(".job-lines", card);
    pre.textContent = data.job.lines.join("\n");
    pre.hidden = !data.job.lines.length;
    pre.scrollTop = pre.scrollHeight;
  }
}

async function loadDetails(card) {
  const s = card.server;
  loadJob(card);
  if (!s.has_log) return;
  const all = $(".log-all", card).checked ? "?all=1" : "";
  const data = await call("GET", `/api/servers/${encodeURIComponent(s.id)}/log${all}`).catch(() => null);
  if (!data) return;
  const pre = $(".log", card);
  const end = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 4;
  pre.textContent = data.lines.join("\n") || "Nothing in the log yet.";
  if (end) pre.scrollTop = pre.scrollHeight;
}

const QUESTIONS = {
  stop: name => `Stop ${name}? Anyone playing is disconnected.`,
  restart: name => `Restart ${name}? Anyone playing is disconnected.`,
  update: name => `Update ${name}? Its worlds are backed up first, and anyone playing is disconnected.`,
};

async function send(id, action) {
  const path = `/api/servers/${encodeURIComponent(id)}/${action}`;
  try {
    await call("POST", path, {});
  } catch (e) {
    if (!e.canInsist) throw e;
    if (confirm(`${e.message}\n\nStart it anyway?`)) await call("POST", path, { anyway: true });
  }
}

async function act(id, action, button) {
  const s = cards.get(id).server;
  if (QUESTIONS[action] && !confirm(QUESTIONS[action](s.name))) return;
  button.disabled = true;
  try {
    await send(id, action);
  } catch (e) {
    alert(e.message);
  }
  refresh();
}

async function kickOrBan(id, action, name, button) {
  if (action === "ban" && !confirm(`Ban ${name}? They can't join again until you take them off the ban list.`)) return;
  button.disabled = true;
  try {
    const data = await call("POST", `/api/servers/${encodeURIComponent(id)}/${action}`, { name });
    alert(data.message);
  } catch (e) {
    alert(e.message);
    button.disabled = false;
  }
}

async function command(card) {
  const input = $(".command-text", card), out = $(".answer", card), text = input.value.trim();
  if (!text) return;
  out.hidden = false;
  out.textContent = "> " + text + "\n…";
  try {
    const data = await call("POST", `/api/servers/${encodeURIComponent(card.server.id)}/command`, { text });
    out.textContent = "> " + text + "\n" + data.message;
    input.value = "";
  } catch (e) {
    out.textContent = "> " + text + "\n" + e.message;
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  $("#login").addEventListener("submit", async e => {
    e.preventDefault();
    $("#login-error").textContent = "";
    const button = $("#login button");
    button.disabled = true;
    try {
      await call("POST", "/api/login", { password: $("#password").value });
      $("#password").value = "";
      showServers();
    } catch (err) {
      $("#login-error").textContent = err.message;
    }
    button.disabled = false;
  });
  $("#logout").addEventListener("click", async () => {
    await call("POST", "/api/logout", {}).catch(() => {});
    showLogin();
  });
  const ping = await call("GET", "/api/ping").catch(() => ({}));
  if (ping.signed_in) showServers(); else showLogin();
});
