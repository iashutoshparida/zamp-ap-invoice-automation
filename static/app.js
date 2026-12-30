/* VeriPay AP front end: live pipeline stream, results, dashboard, purchase orders and vendors.
   Drawing and sound live in scene.js. */

const STAGES = [
  { name: "Read", doing: "Reading the PDF", about: "Pulls out every field" },
  { name: "Match", doing: "Matching vendor and PO", about: "Finds the vendor and PO" },
  { name: "Check", doing: "Running nine checks", about: "Nine rules in plain Python" },
  { name: "Decide", doing: "Making the decision", about: "Approve, flag or reject" },
  { name: "Save", doing: "Saving the run", about: "Logs it, updates the PO" },
];

const VERDICTS = {
  AUTO_APPROVED: { tone: "good", icon: "check", stamp: "Approved", label: "Auto-approved" },
  APPROVED_BY_HUMAN: { tone: "good", icon: "check", stamp: "Approved", label: "Approved by a person" },
  FLAGGED_FOR_REVIEW: { tone: "warn", icon: "alert", stamp: "Flagged", label: "Flagged for review" },
  REJECTED: { tone: "bad", icon: "cross", stamp: "Rejected", label: "Rejected" },
  REJECTED_BY_HUMAN: { tone: "bad", icon: "cross", stamp: "Rejected", label: "Rejected by a person" },
};
const RULE_STATUS = {
  PASS: { tone: "good", icon: "check", label: "Passed" },
  WARN: { tone: "warn", icon: "alert", label: "Needs a look" },
  FAIL: { tone: "bad", icon: "cross", label: "Failed" },
};
const RULE_ICONS = {
  R1_VENDOR: "store",
  R2_FIELDS: "form",
  R3_DUPLICATE: "copies",
  R4_PO_MATCH: "tag",
  R5_ARITHMETIC: "sigma",
  R6_TOLERANCE: "gauge",
  R7_AUTHENTICATION: "pen",
  R8_STATUTORY: "scales",
  R9_RED_FLAGS: "flag",
};
const PASTELS = ["#d9f3df", "#d5effb", "#ffe1d2", "#e8e3fb", "#fff0b8", "#ffdbe4"];
const CURRENCY_SYMBOLS = { USD: "$", INR: "₹", EUR: "€", GBP: "£" };

let currentRun = null;
let source = null;
let runToken = 0;
let queue = Promise.resolve();
let running = false;
let samples = [];
let ledgerStatus = "ALL";
let progress = null;

/* ---------------------------------------------------------------- helpers */

const $ = (id) => document.getElementById(id);
const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const icon = (name) => `<svg class="i" aria-hidden="true"><use href="#i-${name}"/></svg>`;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const riskTone = (score) => (score >= 50 ? "bad" : score >= 20 ? "warn" : "good");
const pastel = (text) => PASTELS[[...String(text)].reduce((sum, c) => sum + c.charCodeAt(0), 0) % PASTELS.length];
const verdictChip = (status) => {
  const v = VERDICTS[status] || { tone: "warn", icon: "alert", label: status };
  return `<span class="chip" data-tone="${v.tone}">${icon(v.icon)}${esc(v.label)}</span>`;
};

function money(value, currency = "USD") {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  const code = currency || "USD";
  const amount = Number(value).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return (CURRENCY_SYMBOLS[code] || `${esc(code)} `) + amount;
}

function moneyTotals(byCurrency) {
  const entries = Object.entries(byCurrency || {}).filter(([, amount]) => amount);
  return entries.length ? entries.map(([code, amount]) => money(amount, code)).join(" + ") : money(0);
}

function face(name) {
  const letters = String(name || "?").split(/\s+/).slice(0, 2).map((word) => word[0]).join("");
  return `<span class="face" style="--tile:${pastel(name)}" aria-hidden="true">${esc(letters.toUpperCase())}</span>`;
}

async function api(path, body) {
  const options = body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  let res;
  try {
    res = await fetch(path, options);
  } catch {
    throw new Error("Couldn't reach the app's server. Check that it's running.");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Something in the form isn't valid. Check it and try again.");
  return data;
}

function toast(message, badge) {
  const el = document.createElement("div");
  el.className = "toast";
  el.innerHTML = badge ? `<span class="hex">${icon(badge.icon)}</span><span><b>${esc(badge.title)}</b>${esc(message)}</span>` : esc(message);
  $("toasts").append(el);
  while ($("toasts").children.length > 4) $("toasts").firstChild.remove();
  setTimeout(() => {
    el.classList.add("bye");
    setTimeout(() => el.remove(), 260);
  }, badge ? 5200 : 4200);
}

function showError(id, message) {
  $(id).textContent = message;
  $(id).hidden = false;
}

/* ---------------------------------------------------------------- tabs, search, sound */

function switchTab(tab) {
  for (const name of ["live", "dashboard", "master"]) $(`tab-${name}`).hidden = name !== tab;
  document.querySelectorAll(".tabs button").forEach((button) => {
    if (button.dataset.tab === tab) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  if (tab === "dashboard") loadDashboard();
  if (tab === "master") loadMaster();
  updateDock();
}

let searchTimer = 0;
$("global-search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    if ($("tab-dashboard").hidden) switchTab("dashboard");
    else loadDashboard();
  }, 180);
});

function rotateSearchHints(runs) {
  const terms = runs.slice(0, 6).flatMap((run) => [run.vendor_name, run.invoice_number]).filter((t) => t && t !== "MISSING").map((t) => t.split(" ").slice(0, 2).join(" "));
  if (!terms.length || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  let i = 0;
  clearInterval(rotateSearchHints.timer);
  rotateSearchHints.timer = setInterval(() => {
    if (document.activeElement !== $("global-search")) $("global-search").placeholder = `Search “${terms[i++ % terms.length]}”`;
  }, 2600);
}

function showSoundState() {
  $("sound-btn").setAttribute("aria-pressed", Sound.on);
  $("sound-icon").setAttribute("href", Sound.on ? "#i-sound" : "#i-mute");
}

/* ---------------------------------------------------------------- shelf of samples */

/* Small pictures of what is hiding in each sample, tinted with that invoice's own colour. */
function invoiceArt(kind, color) {
  const paper = (x, turn, extra = "") => `
    <g transform="rotate(${turn} ${x + 34} 64)">
      <path d="M${x} 20h68v88l-8.5-6-8.5 6-8.5-6-8.5 6-8.5-6-8.5 6-8.5-6-8.5 6z" fill="#fff"/>
      <path d="M${x} 20h68v15h-68z" fill="${color}"/>
      <path d="M${x + 9} 46h32M${x + 9} 56h50M${x + 9} 66h44" stroke="#d8d1ba" stroke-width="4.5" stroke-linecap="round"/>
      <path d="M${x + 35} 82h24" stroke="#1c1a12" stroke-width="6" stroke-linecap="round"/>${extra}
    </g>`;
  const badge = (fill, mark, stroke = "#fff") => `
    <circle cx="142" cy="88" r="21" fill="#1c1a12"/><circle cx="142" cy="88" r="17" fill="${fill}"/>
    <path d="${mark}" fill="none" stroke="${stroke}" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>`;
  const art = {
    "01": paper(66, -5) + badge("#0b7f31", "m134 88 6 6 11-12"),
    "02": paper(56, -5) + `<rect x="132" y="66" width="24" height="42" rx="4" fill="#1c1a12"/><rect x="132" y="40" width="24" height="24" rx="4" fill="#d62f1f"/><path d="M122 65h44" stroke="#1c1a12" stroke-width="3" stroke-dasharray="6 4"/>`,
    "03": `<g>${paper(66, 9, `<g fill="#8c8468"><circle cx="82" cy="75" r="1.6"/><circle cx="118" cy="50" r="1.6"/><circle cx="100" cy="95" r="1.6"/><circle cx="124" cy="92" r="1.6"/></g>`)}</g><path d="M46 70h108" stroke="#37b6e9" stroke-width="4" stroke-linecap="round"/><path d="M46 70h108v20H46z" fill="#37b6e9" opacity=".25"/>` + badge("#f07a13", "M142 97V80m-7 6 7-7 7 7", "#1c1a12"),
    "04": paper(48, -9) + paper(82, 6),
    "05": paper(66, -4, `<path d="M74 45h34v22H74z" fill="#fff"/><path d="M76 47h34v17H76z" fill="#ffe0d9" stroke="#d62f1f" stroke-width="2.5" stroke-dasharray="5 4"/>`) + badge("#d62f1f", "M134 84h16M134 92h16M147 78l-10 20"),
  }[kind];
  return `<svg viewBox="0 0 200 128" preserveAspectRatio="xMidYMid slice" aria-hidden="true">${art || paper(66, -5)}</svg>`;
}

const SAMPLE_LOOKS = {
  "01": ["#d9f3df", "#0f766e"],
  "02": ["#d5effb", "#1d4ed8"],
  "03": ["#ece7d8", "#374151"],
  "04": ["#e8e3fb", "#4f46e5"],
  "05": ["#ffe1d2", "#b45309"],
};

async function loadSamples() {
  samples = (await api("/api/samples")).samples || [];
  const cards = samples.map((s, i) => {
    const kind = s.id.slice(0, 2);
    const [tile, color] = SAMPLE_LOOKS[kind] || [PASTELS[i % PASTELS.length], "#1c1a12"];
    const [kicker, title] = s.label.includes(" — ") ? s.label.split(" — ") : [s.tag, s.label];
    return `
      <button class="sample" type="button" data-sample="${esc(s.filename)}" title="${esc(s.label)}">
        <span class="sample-art" style="--tile:${tile}">${invoiceArt(kind, color)}<kbd class="sample-key">${i + 1}</kbd></span>
        <span class="chip cleared">${icon("check")}<span class="word">Sent</span></span>
        <span class="sample-text"><span class="kicker">${esc(kicker)}</span><b>${esc(title)}</b><span class="about">${esc(s.description)}</span>
          <span class="sample-buy">${money(s.amount, s.currency)}<span class="sample-run">Run</span></span></span>
      </button>`;
  });
  cards.push(`
    <button class="sample sample-own" type="button" data-upload>
      <span class="sample-art" style="--tile:transparent"><svg viewBox="0 0 200 128" preserveAspectRatio="xMidYMid slice" aria-hidden="true"><path d="m74 20 50-6 6 44-50 6Z" fill="#fff"/><path d="m83 27 30-3.6M85 37l34-4" stroke="#d8d1ba" stroke-width="4.5" stroke-linecap="round"/><path d="M58 58h86v58H58z" fill="#fff6dd"/><path d="M58 58h20v58H58z" fill="#e3cd8b"/><path d="M51 48h100v16H51z" fill="#1c1a12"/><path d="m92 88 10 10 19-22" fill="none" stroke="#0b7f31" stroke-width="9" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
      <span class="sample-text"><span class="kicker">Real invoice</span><b>Your own PDF</b><span class="about">Works with rupee, dollar, euro and pound invoices.</span>
        <span class="sample-buy"><span></span><span class="sample-run">Upload</span></span></span>
    </button>`);
  $("samples-grid").innerHTML = cards.join("");
  markSentSamples();
}

function markSentSamples() {
  const sent = new Set((progress?.runs || []).map((run) => run.filename));
  document.querySelectorAll("[data-sample]").forEach((card) => card.toggleAttribute("data-cleared", sent.has(card.dataset.sample)));
}

/* ---------------------------------------------------------------- live run */

function startSample(filename) {
  const name = encodeURIComponent(filename);
  startRun(`/api/process/stream?sample_filename=${name}`, `/api/samples/${name}/pdf`, filename);
}

async function uploadAndRun(file) {
  if (!file) return;
  if (!file.name.toLowerCase().endsWith(".pdf")) {
    toast("That isn't a PDF. Choose a .pdf invoice.");
    return;
  }
  const form = new FormData();
  form.append("file", file);
  try {
    const res = await fetch("/api/upload", { method: "POST", body: form });
    if (!res.ok) throw new Error();
    const data = await res.json();
    startRun(`/api/process/stream?upload_token=${encodeURIComponent(data.file_token)}`, data.preview_url, data.filename);
  } catch {
    toast("The upload didn't go through. Try that PDF again.");
  }
}

/* Server events are queued so the street can keep up. The times shown are always the server's own. */
function startRun(streamUrl, previewUrl, filename) {
  const token = ++runToken;
  source?.close();
  queue = Promise.resolve();
  running = true;
  currentRun = null;
  if ($("tab-live").hidden) switchTab("live");
  window.scrollTo({ top: 0 });

  Scene.reset();
  resetRunView(previewUrl, filename);

  const stream = new EventSource(streamUrl);
  source = stream;
  let finished = false;
  const partial = {};
  const enqueue = (task) => {
    queue = queue.then(() => (token === runToken ? task() : undefined)).catch(console.error);
  };
  stream.onmessage = (message) => {
    const event = JSON.parse(message.data);
    if (event.event === "run_complete") {
      finished = true;
      stream.close();
    }
    enqueue(() => playEvent(event, partial));
  };
  stream.onerror = () => {
    stream.close();
    if (!finished) enqueue(showRunFailure);
  };
}

function playEvent(event, partial) {
  if (event.event === "run_started") $("run-meta").textContent = event.run_id;
  if (event.event === "stage_start") return arriveAt(event.stage);
  if (event.event === "stage_complete") return leaveFrom(event, partial);
  if (event.event === "run_complete") return finishRun(event.run);
  return undefined;
}

async function arriveAt(n) {
  $("run-title").textContent = `Stop ${n} of 5: ${STAGES[n - 1].doing}`;
  setLeg(n, "active");
  $("doc-view").classList.toggle("scanning", n === 1);
  updateDock();
  await Scene.rideTo(n);
}

async function leaveFrom(event, partial) {
  const { stage, data } = event;
  if (stage === 1) {
    partial.extracted = data;
    $("doc-view").classList.remove("scanning");
    $("pdf-type-badge").textContent = data.is_scanned_image ? "Scanned" : "Digital";
    $("pdf-type-badge").hidden = false;
    $("receipt-card").innerHTML = receiptHtml(data, null, null, true);
  }
  if (stage === 2) Scene.tickShop(data.vendor.matched && data.po.matched);
  if (stage === 3) {
    await Scene.lightWindows(data.map((rule) => (rule.details?.skipped ? "SKIP" : rule.status)));
    const open = data.filter(needsAttention);
    Scene.shout(open.length ? `${open.length} to look at` : "Perfect 9");
    $("checks-card").innerHTML = checksHtml(data, "live");
  }
  if (stage === 4) Scene.setLamp((VERDICTS[data.decision] || VERDICTS.FLAGGED_FOR_REVIEW).tone);
  setLeg(stage, "done", event);
  Scene.leave(stage);
  await Scene.wait(110);
}

function setLeg(n, state, event) {
  const leg = $(`leg-${n}`);
  leg.dataset.state = state;
  leg.querySelector(".leg-time").textContent = event ? `${event.duration_ms} ms` : "";
  leg.querySelector(".leg-sum").innerHTML = event
    ? event.summary.split(" • ").map((part) => `<span>${esc(part)}</span>`).join("")
    : esc(state === "active" ? "Working on it" : STAGES[n - 1].about);
}

function resetLegs() {
  $("stages-list").innerHTML = STAGES.map(
    (stage, i) => `
      <li class="leg" id="leg-${i + 1}"><div><span class="leg-name"><span class="leg-mark">${icon("check")}</span>${stage.name}</span> <span class="leg-time"></span></div><span class="leg-sum">${stage.about}</span></li>`
  ).join("");
}

function resetRunView(previewUrl, filename) {
  resetLegs();
  $("run-title").textContent = "Loading the crate";
  $("run-meta").textContent = filename;
  $("hero-verdict").hidden = true;
  $("hero-copy").hidden = false;
  $("shelf").classList.add("compact");
  document.querySelectorAll("[data-sample]").forEach((card) => card.toggleAttribute("data-current", card.dataset.sample === filename));

  $("bench").hidden = false;
  $("pdf-filename-label").textContent = filename;
  showPages(previewUrl.replace(/\/pdf$/, "/pages/"));
  $("pdf-open-link").href = previewUrl;
  $("pdf-type-badge").hidden = true;
  for (const id of ["checks-card", "po-utilization-card", "receipt-card", "vendor-email-card"]) $(id).innerHTML = "";
  $("decision-banner").innerHTML = `<div class="ticket pending"><div class="ticket-main"><h3>The verdict lands here</h3><p>Fields and checks appear below as each stop finishes.</p></div></div>`;
  ticketSeen = false;
}

async function showPages(base) {
  const box = $("doc-pages");
  const token = runToken;
  box.innerHTML = "";
  box.scrollTop = 0;
  const res = await fetch(`${base}1`).catch(() => null);
  if (token !== runToken) return;
  if (!res?.ok) {
    box.innerHTML = `<p>No preview for this file. Use Open to see the original.</p>`;
    return;
  }
  const count = Math.min(Number(res.headers.get("X-Page-Count")) || 1, 20);
  const first = URL.createObjectURL(await res.blob());
  if (token !== runToken) return;
  box.innerHTML = Array.from({ length: count }, (_, i) => `<img src="${i ? esc(`${base}${i + 1}`) : first}" alt="Invoice page ${i + 1}" loading="${i ? "lazy" : "eager"}" />`).join("");
  box.firstElementChild.addEventListener("load", () => URL.revokeObjectURL(first), { once: true });
}

function showRunFailure() {
  running = false;
  $("doc-view").classList.remove("scanning");
  document.querySelectorAll('.leg[data-state="active"]').forEach((leg) => {
    leg.removeAttribute("data-state");
    leg.querySelector(".leg-sum").textContent = "Stopped here";
  });
  $("run-title").textContent = "This one didn't get through";
  $("run-meta").textContent = "Nothing was approved.";
  $("decision-banner").innerHTML = `<div class="ticket pending"><div class="ticket-main"><h3>This invoice couldn't be processed</h3><p>The PDF may be damaged, or the connection dropped. Run it again, or try another file.</p></div></div>`;
  updateDock();
}

async function finishRun(run) {
  running = false;
  currentRun = run;
  const verdict = VERDICTS[run.final_status];
  $("run-title").textContent = `Checked in ${(run.processing_time_ms / 1000).toFixed(1)} seconds`;
  $("run-meta").textContent = run.run_id;
  renderResults(run);
  showHeroVerdict(run);
  Scene.finale(verdict.tone);
  updateDock();
  await refreshProgress(true);
}

function showHeroVerdict(run) {
  const verdict = VERDICTS[run.final_status];
  const box = $("hero-verdict");
  box.dataset.tone = verdict.tone;
  box.innerHTML = `
    <p class="lettering stamp" data-text="${verdict.stamp}">${verdict.stamp}</p>
    <p class="who">${esc(run.vendor_name)}</p>
    <p class="sum">${money(run.total_amount, run.currency)}</p>
    <div class="actions">
      <button class="btn btn-ink" type="button" data-see-why>See why${icon("arrow")}</button>
      <button class="btn" type="button" data-upload>${icon("upload")}Upload another</button>
    </div>`;
  $("hero-copy").hidden = true;
  box.hidden = false;
}

function seeWhy() {
  $("bench").scrollIntoView({ block: "start" });
}

/* ---------------------------------------------------------------- result panels, shared by the live view and the drawer */

function renderResults(run) {
  const po = run.matching?.po || {};
  $("decision-banner").innerHTML = ticketHtml(run, "live");
  $("checks-card").innerHTML = checksHtml(run.rules || [], "live");
  $("po-utilization-card").innerHTML = budgetHtml(po, run.rules || []);
  $("receipt-card").innerHTML = receiptHtml(run.extracted || {}, po, run.rules || []);
  $("vendor-email-card").innerHTML = emailHtml(run.decision_detail);
}

const needsAttention = (rule) => rule.status !== "PASS" && !rule.details?.skipped;

function dialHtml(score) {
  const length = Math.PI * 70;
  return `
    <svg class="dial" viewBox="0 0 180 104" role="img" aria-label="Risk score ${score} out of 100">
      <path class="track" d="M20 92a70 70 0 0 1 140 0" fill="none" stroke-width="20" stroke-linecap="round"/>
      ${score > 0 ? `<path class="fill" d="M20 92a70 70 0 0 1 140 0" fill="none" stroke-width="20" stroke-linecap="round" stroke-dasharray="${(length * score) / 100} 999"/>` : ""}
      <text x="90" y="92">${score}</text>
    </svg>`;
}

function ticketHtml(run, place) {
  const d = run.decision_detail || {};
  const verdict = VERDICTS[run.final_status] || VERDICTS[d.decision];
  const headline = (d.headline || "").split(" — ").slice(1).join(" — ") || d.headline;
  // The bullets repeat the check summaries shown right below, so they become links to them.
  const [why, ...bullets] = (d.plain_english_reasoning || "").split("\n• ");
  const open = (run.rules || []).filter(needsAttention);
  const jumps = bullets.length
    ? `<div class="jumps">${open.map((r) => `<a class="chip" href="#${place}-${r.rule_id}">${icon(RULE_ICONS[r.rule_id] || "flag")}${esc(r.rule_name)}</a>`).join("")}</div>`
    : "";
  const override = run.human_override;
  const live = place === "live";
  const unknownVendor = live && d.decision === "FLAGGED_FOR_REVIEW" && run.extracted?.vendor_name && run.matching?.vendor && !run.matching.vendor.matched;
  const undecided = live && d.decision !== "AUTO_APPROVED" && !override;
  return `
    <div class="ticket" data-tone="${verdict.tone}">
      <div class="ticket-main">
        ${verdictChip(run.final_status)}
        <h3>${esc(headline)}</h3>
        <p class="why">${esc(why)}</p>
        ${jumps}
        <div class="next"><b>Next step</b>${esc(d.recommended_action)}</div>
        ${override ? `<p class="signed"><b>${esc(VERDICTS[override.action]?.label)}:</b> ${esc(override.reviewer_name)}, ${esc(localTime(override.timestamp))}${override.note ? `. “${esc(override.note)}”` : ""}</p>` : ""}
        ${unknownVendor ? `<div class="decide"><button class="btn btn-line" id="add-vendor-from-run" type="button">${icon("plus")}Add ${esc(run.extracted.vendor_name)} to approved vendors</button></div>` : ""}
        ${undecided ? `
          <div class="decide">
            <input id="override-note" type="text" maxlength="500" placeholder="Add a note for the audit trail (optional)" aria-label="Note for the audit trail" />
            <button class="btn btn-leaf" type="button" data-decide="APPROVED_BY_HUMAN">${icon("check")}Approve Anyway</button>
            <button class="btn btn-chili" type="button" data-decide="REJECTED_BY_HUMAN">${icon("cross")}Confirm Rejection</button>
          </div>` : ""}
      </div>
      <div class="ticket-stub" data-tone="${riskTone(run.risk_score)}">
        ${dialHtml(run.risk_score)}
        <small><b>Risk out of 100</b><br />${esc(run.run_id)}</small>
      </div>
    </div>`;
}

function checklistHtml(rule) {
  const checks = rule.details?.checks || [];
  return `<ul class="checklist">${checks
    .map((c) => `<li data-tone="${c.ok ? "good" : "warn"}">${icon(c.ok ? "check" : "alert")}<span>${esc(c.label)}${c.ok ? "" : ' <b>(missing or wrong)</b>'}</span><small>${esc(c.ref)}</small></li>`)
    .join("")}</ul>`;
}

function findingHtml(rule, place) {
  const status = RULE_STATUS[rule.status];
  const checks = rule.details?.checks || [];
  const gaps = checks.filter((c) => !c.ok);
  const flags = rule.details?.flags || [];
  let body = `<p>${esc(rule.summary)}</p>`;
  if (gaps.length) {
    body = `<p>${esc(rule.summary.split(" Needs attention:")[0])}</p>
      <ul>${gaps.map((c) => `<li>${esc(c.note)} <small>${esc(c.ref)}</small></li>`).join("")}</ul>
      <details class="more"><summary>See all ${checks.length} items</summary>${checklistHtml(rule)}</details>`;
  } else if (flags.length) {
    body = `<ul>${flags.map((flag) => `<li>${esc(flag)}</li>`).join("")}</ul>`;
  }
  return `
    <article class="finding" id="${place}-${rule.rule_id}" data-tone="${status.tone}">
      <span class="tile">${icon(RULE_ICONS[rule.rule_id] || "flag")}</span>
      <div><div class="top"><b>${esc(rule.rule_name)}</b><span class="chip" data-tone="${status.tone}">${icon(status.icon)}${status.label}</span></div>${body}</div>
    </article>`;
}

function checksHtml(rules, place) {
  const open = rules.filter(needsAttention);
  const passed = rules.filter((r) => r.status === "PASS");
  const skipped = rules.filter((r) => r.details?.skipped);
  const pass = (r) => `
    <details class="pass"><summary>${icon(RULE_ICONS[r.rule_id] || "flag")}${esc(r.rule_name)}${icon("check")}</summary>
      <div>${esc(r.summary)}${r.details?.checks?.length ? checklistHtml(r) : ""}</div></details>`;
  return `
    <div class="panel-head"><h3>${passed.length} of ${rules.length} checks passed</h3><p>Worked out in Python, never by the AI.</p></div>
    <div class="findings">${open.map((r) => findingHtml(r, place)).join("")}</div>
    <div class="passes">${passed.map(pass).join("")}</div>
    ${skipped.map((r) => `<p class="hint-line">${esc(r.rule_name)}: ${esc(r.summary)}</p>`).join("")}`;
}

function budgetHtml(po, rules) {
  const d = rules.find((r) => r.rule_id === "R6_TOLERANCE")?.details;
  if (!po.matched || !d?.po_total) return "";
  const cash = (value) => money(value, po.po_currency);
  const scale = Math.max(d.po_total, d.cumulative_total);
  const over = Math.max(0, d.cumulative_total - d.po_total);
  const within = d.current_invoice - Math.min(over, d.current_invoice);
  const left = d.po_total - d.cumulative_total;
  const pct = (value) => `${(value / scale) * 100}%`;
  const limitAt = (d.po_total / scale) * 100;
  const parts = [
    ["was", d.prior_invoiced, "Already billed", "#8c8468"],
    ["now", within, over ? "This invoice, within the limit" : "This invoice", "var(--leaf)"],
    ["over", over, "Over the limit", "var(--chili)"],
  ].filter(([, value]) => value > 0);
  return `
    <section class="panel">
      <div class="panel-head"><h3>${esc(po.po_number)} budget</h3>
        <p>${po.match_method === "inferred" ? `Matched by its items, ${Math.round(po.match_confidence * 100)}% sure` : "PO number printed on the invoice"}</p></div>
      <div class="meter" role="img" aria-label="${esc(`${cash(d.cumulative_total)} billed against a limit of ${cash(d.po_total)}`)}">
        ${parts.map(([name, value, label]) => `<i class="${name}" style="width:${pct(value)}" title="${label}: ${cash(value)}"></i>`).join("")}
        ${left > 0 ? `<i class="left" title="Left: ${cash(left)}"></i>` : ""}
        <span class="limit${limitAt < 35 ? " start" : ""}" style="left:${limitAt}%"><span>Limit ${cash(d.po_total)}</span></span>
      </div>
      <ul class="keylist">
        ${parts.map(([, value, label, color]) => `<li><i style="background:${color}"></i>${label} <b>${cash(value)}</b></li>`).join("")}
        ${left > 0 ? `<li><i style="background:var(--leaf-tint);box-shadow:inset 0 0 0 1.5px var(--leaf)"></i>Left <b>${cash(left)}</b></li>` : ""}
      </ul>
    </section>`;
}

function receiptHtml(x, po, rules, printing = false) {
  const cash = (value) => money(value, x.currency);
  const missing = `<span class="missing">Missing</span>`;
  const hikes = rules?.find((r) => r.rule_id === "R6_TOLERANCE")?.details?.price_variances || [];
  const poText = x.po_number ? esc(x.po_number) : po?.matched ? `${esc(po.po_number)}<small>Matched by items</small>` : missing;
  const items = (x.line_items || []).map((item) => {
    const hike = hikes.find((h) => h.description === item.description);
    return `<li><b>${esc(item.description)}</b><b class="num">${cash(item.amount)}</b><small>${esc(item.quantity)} × ${cash(item.unit_price)}</small>
      ${hike ? `<span class="chip hike" data-tone="warn">${icon("trend")}PO price ${cash(hike.po_unit_price)}, billed ${cash(hike.invoice_unit_price)} (+${esc(hike.variance_pct)}%)</span>` : ""}</li>`;
  });
  const notes = x.extraction_notes || [];
  return `
    <section class="receipt-panel"><div class="receipt-shadow"><div class="receipt${printing ? " printing" : ""}">
      <h3>${x.vendor_name ? esc(x.vendor_name) : missing}</h3>
      <p class="read-by">${x.extraction_engine ? `${esc(x.extraction_engine)}, ` : ""}${Math.round((x.overall_confidence || 0) * 100)}% confident</p>
      <dl>
        <div><dt>Invoice</dt><dd>${x.invoice_number ? esc(x.invoice_number) : missing}</dd></div>
        <div><dt>Date</dt><dd>${x.invoice_date ? esc(x.invoice_date) : missing}</dd></div>
        <div><dt>Purchase order</dt><dd>${poText}</dd></div>
      </dl>
      ${items.length ? `<ul class="lines">${items.join("")}</ul>` : "<p>No itemised lines could be read.</p>"}
      <div class="sums">
        ${x.subtotal != null ? `<p><span>Subtotal</span><span class="num">${cash(x.subtotal)}</span></p>` : ""}
        <p><span>Tax${x.tax_rate_pct ? ` (${esc(x.tax_rate_pct)}%)` : ""}</span><span class="num">${x.tax_embedded ? "Included in prices" : cash(x.tax_amount)}</span></p>
        <p class="total"><span>Total</span><span class="num">${x.total_amount != null ? cash(x.total_amount) : missing}</span></p>
      </div>
      ${notes.length ? `<details class="more"><summary>Reading notes</summary><ul>${notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></details>` : ""}
    </div></div></section>`;
}

function emailHtml(d, copyable = true) {
  if (!d?.vendor_email_body) return "";
  return `
    <section class="panel">
      <div class="panel-head"><h3>Email ready for the vendor</h3>${copyable ? `<button class="btn btn-line" type="button" id="copy-email">${icon("copies")}Copy draft</button>` : ""}</div>
      <div class="mail"><b>${esc(d.vendor_email_subject)}</b><pre>${esc(d.vendor_email_body)}</pre></div>
    </section>`;
}

async function decide(action, button) {
  const buttons = [...button.parentElement.querySelectorAll("button")];
  buttons.forEach((b) => (b.disabled = true));
  try {
    const run = await api(`/api/runs/${encodeURIComponent(currentRun.run_id)}/override`, {
      action,
      reviewer_name: "AP Operations Manager",
      note: $("override-note").value.trim(),
    });
    currentRun = run;
    renderResults(run);
    showHeroVerdict(run);
    const { tone, label } = VERDICTS[run.final_status];
    Scene.setLamp(tone);
    Scene.finale(tone);
    toast(`${label}. Saved to the audit trail.`);
    await refreshProgress(true);
  } catch (error) {
    buttons.forEach((b) => (b.disabled = false));
    toast(error.message);
  }
}

async function copyEmail() {
  const d = currentRun.decision_detail;
  try {
    await navigator.clipboard.writeText(`Subject: ${d.vendor_email_subject}\n\n${d.vendor_email_body}`);
    toast("Email draft copied.");
  } catch {
    toast("Your browser blocked copying. Select the text and copy it instead.");
  }
}

/* ---------------------------------------------------------------- floating status bar */

let ticketSeen = false;
let heroInView = true;
new IntersectionObserver(([entry]) => {
  heroInView = entry.isIntersecting;
  updateDock();
}, { rootMargin: "-120px 0px 0px" }).observe($("hero"));
new IntersectionObserver(([entry]) => {
  if (entry.isIntersecting && currentRun) ticketSeen = true;
  updateDock();
}, { rootMargin: "0px 0px -160px" }).observe($("decision-banner"));

function updateDock() {
  const live = !$("tab-live").hidden;
  const showRunning = running && !heroInView;
  const showResult = !running && currentRun && !ticketSeen;
  $("dock").classList.toggle("show", Boolean(live && (showRunning || showResult)));
  if (showRunning) {
    $("dock").removeAttribute("data-tone");
    $("dock-title").textContent = $("run-title").textContent;
    $("dock-sub").textContent = $("pdf-filename-label").textContent;
    $("dock-go").textContent = "Watch";
  } else if (showResult) {
    const verdict = VERDICTS[currentRun.final_status];
    $("dock").dataset.tone = verdict.tone;
    $("dock-title").textContent = verdict.label;
    $("dock-sub").textContent = `${currentRun.vendor_name}, risk ${currentRun.risk_score} of 100`;
    $("dock-go").textContent = "See why";
  }
}

/* ---------------------------------------------------------------- level and trophies, worked out from real runs */

const LEVELS = [
  [0, "Rookie"], [60, "Spotter"], [120, "Sharp eye"], [200, "Bill hawk"], [320, "Audit ace"], [480, "Fraud hunter"], [700, "Legend"],
];
const rule = (run, id) => (run.rules || []).find((r) => r.rule_id === id) || {};
const TROPHIES = [
  { name: "First delivery", how: "Process any invoice", icon: "box", won: () => true },
  { name: "Perfect nine", how: "Pass all nine checks", icon: "star", won: (r) => r.rules?.length === 9 && r.rules.every((x) => x.status === "PASS") },
  { name: "Double-bill buster", how: "Catch a duplicate", icon: "copies", won: (r) => rule(r, "R3_DUPLICATE").status === "FAIL" },
  { name: "Budget guard", how: "Stop a PO overrun", icon: "gauge", won: (r) => { const d = rule(r, "R6_TOLERANCE").details || {}; return d.overage_usd > d.max_allowed_overage_usd; } },
  { name: "Price hawk", how: "Spot a price hike", icon: "trend", won: (r) => rule(r, "R6_TOLERANCE").details?.price_variances?.length > 0 },
  { name: "Number cruncher", how: "Catch wrong math", icon: "sigma", won: (r) => rule(r, "R5_ARITHMETIC").status === "FAIL" && r.total_amount != null },
  { name: "Gatekeeper", how: "Stop an unknown vendor", icon: "store", won: (r) => rule(r, "R1_VENDOR").status === "FAIL" },
  { name: "Eagle eye", how: "Process a scanned page", icon: "eye", won: (r) => r.is_scanned },
  { name: "Final say", how: "Approve or reject one yourself", icon: "gavel", won: (r) => Boolean(r.human_override) },
];

function measureProgress(allRuns) {
  const runs = allRuns.filter((run) => !run.is_seeded);
  const xp = runs.reduce((sum, run) => sum + 10 + (run.decision === "AUTO_APPROVED" ? 0 : 20) + (run.human_override ? 15 : 0), 0);
  const level = LEVELS.filter(([needed]) => xp >= needed).length;
  return { runs, xp, level, won: TROPHIES.filter((t) => runs.some(t.won)).map((t) => t.name) };
}

async function refreshProgress(announce = false) {
  const data = await api("/api/dashboard").catch(() => null);
  if (!data) return;
  const before = progress;
  progress = measureProgress(data.runs);
  const [floor, name] = LEVELS[progress.level - 1];
  const next = LEVELS[progress.level]?.[0];
  $("level-num").textContent = progress.level;
  $("level-name").textContent = name;
  $("level-bar").style.width = next ? `${((progress.xp - floor) / (next - floor)) * 100}%` : "100%";
  const status = `Level ${progress.level}, ${name}: ${progress.xp} XP${next ? `, ${next - progress.xp} to the next level` : ""}`;
  $("level-chip").title = status;
  $("level-chip").setAttribute("aria-label", status);
  if (data.metrics.avg_processing_ms) $("speed-line").textContent = `About ${(data.metrics.avg_processing_ms / 1000).toFixed(1)} seconds.`;
  markSentSamples();
  renderTrophies();
  if (!before) rotateSearchHints(data.runs);
  if (!announce || !before) return;

  const gained = progress.xp - before.xp;
  if (gained > 0) {
    $("xp-gain").textContent = `+${gained} XP`;
    $("xp-gain").classList.remove("go");
    void $("xp-gain").offsetWidth;
    $("xp-gain").classList.add("go");
  }
  const fresh = TROPHIES.filter((t) => progress.won.includes(t.name) && !before.won.includes(t.name));
  if (progress.level > before.level) toast(`You're now a ${name}.`, { icon: "bolt", title: `Level ${progress.level}` });
  if (fresh.length) {
    const names = fresh.map((t) => t.name).join(", ");
    toast(fresh.length > 1 ? names : "Trophy unlocked", { icon: fresh[0].icon, title: fresh.length > 1 ? `${fresh.length} trophies unlocked` : names });
    Sound.play("trophy");
  }
}

function renderTrophies() {
  $("trophy-count").textContent = `${progress.won.length} of ${TROPHIES.length} won, ${progress.xp} XP so far.${progress.won.length < 8 ? " The five samples can win you eight." : ""}`;
  $("trophies").innerHTML = TROPHIES.map((t) => {
    const won = progress.won.includes(t.name);
    return `<li class="trophy"${won ? " data-won" : ""}><span class="badge">${icon(won ? t.icon : "lock")}</span><b>${t.name}</b>${won ? "Won" : t.how}</li>`;
  }).join("");
}

/* ---------------------------------------------------------------- dashboard */

const localTime = (iso) => new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

async function loadDashboard() {
  const search = $("global-search").value.trim();
  const params = new URLSearchParams({ status: ledgerStatus });
  if (search) params.set("search", search);
  let data;
  try {
    data = await api(`/api/dashboard?${params}`);
  } catch (error) {
    toast(error.message);
    return;
  }
  renderKpis(data.metrics);
  renderFilters();
  $("ledger-note").textContent = search ? `Showing matches for “${search}”.` : "Every run is saved with its fields, checks and decisions.";
  $("dashboard-table-body").innerHTML = data.runs.length
    ? data.runs.map(ledgerRow).join("")
    : `<tr><td class="none" colspan="7">Nothing here matches. Try another search or status.</td></tr>`;
}

function renderKpis(m) {
  const mix = [
    ["Auto-approved", m.auto_approved_count, "var(--leaf)", ""],
    ["Flagged", m.flagged_count, "var(--tang)", "data-dark"],
    ["Rejected", m.rejected_count, "var(--chili)", ""],
  ].filter(([, count]) => count);
  const share = (count) => Math.round((count / m.total_processed) * 100);
  $("kpi-cards").innerHTML = `
    <article class="kpi kpi-ink">
      <h3>Approved without a person</h3>
      <div class="kpi-split">
        <p class="big">${m.auto_approval_rate_pct}%</p>
        <div>
          <div class="mix" role="img" aria-label="${mix.map(([name, count]) => `${name} ${count}`).join(", ")}">
            ${mix.map(([name, count, color, dark]) => `<span style="flex:${count} 1 0;--c:${color}" title="${name}: ${count} of ${m.total_processed}" ${dark}>${share(count) >= 12 ? `${share(count)}%` : ""}</span>`).join("")}
          </div>
          <ul class="keylist">${mix.map(([name, count, color]) => `<li><i style="background:${color}"></i>${name} (${count})</li>`).join("")}</ul>
        </div>
      </div>
      <p>${plural(m.total_processed, "invoice")} processed, worth ${moneyTotals(m.total_value_processed_by_currency)}</p>
    </article>
    <article class="kpi"><h3>Spend protected</h3><p class="big">${moneyTotals(m.value_protected_by_currency)}</p><p>Flagged or rejected before payment</p></article>
    <article class="kpi"><h3>Average check</h3><p class="big">${(m.avg_processing_ms / 1000).toFixed(2)} s</p><p>From PDF to verdict</p></article>`;
}

function renderFilters() {
  const options = [["ALL", "All"], ...Object.entries(VERDICTS).map(([status, v]) => [status, v.label])];
  $("status-filters").innerHTML = options
    .map(([status, label]) => `<button type="button" data-status="${status}" aria-pressed="${status === ledgerStatus}">${label}</button>`)
    .join("");
}

function ledgerRow(run) {
  const poNumber = run.po_number && run.po_number !== "NONE" ? run.po_number : "No PO";
  return `
    <tr data-run="${esc(run.run_id)}">
      <td><div class="with-face">${face(run.vendor_name)}<div><span class="who">${esc(run.vendor_name || "Unknown vendor")}</span><small>${esc(run.filename)}${run.is_scanned ? ", scanned" : ""}</small></div></div></td>
      <td>${esc(run.invoice_number || "No number")}<small>${esc(poNumber)}</small></td>
      <td class="num amount">${money(run.total_amount, run.currency)}</td>
      <td><div class="risk" data-tone="${riskTone(run.risk_score)}"><span><i style="width:${run.risk_score}%"></i></span>${run.risk_score}</div></td>
      <td>${verdictChip(run.final_status)}</td>
      <td>${esc(localTime(run.created_at))}<small>${esc(run.run_id)}</small></td>
      <td><button class="link" type="button" aria-label="Open ${esc(run.run_id)}">Open${icon("arrow")}</button></td>
    </tr>`;
}

async function openDrawer(runId) {
  let run;
  try {
    run = await api(`/api/runs/${encodeURIComponent(runId)}`);
  } catch (error) {
    toast(error.message);
    return;
  }
  const po = run.matching?.po || {};
  $("drawer-title").textContent = run.vendor_name;
  $("drawer-subtitle").textContent = `${run.run_id}, processed ${localTime(run.created_at)}`;
  $("drawer-body").innerHTML = `
    <div class="facts"><span class="sum">${money(run.total_amount, run.currency)}</span><span>${esc(run.filename)}</span>
      ${run.file_path ? `<a class="link" href="/api/runs/${encodeURIComponent(run.run_id)}/pdf" target="_blank" rel="noopener">Original PDF${icon("open")}</a>` : ""}</div>
    ${ticketHtml(run, "drawer")}
    <div>${checksHtml(run.rules || [], "drawer")}</div>
    ${budgetHtml(po, run.rules || [])}
    ${receiptHtml(run.extracted || {}, po, run.rules || [])}
    ${emailHtml(run.decision_detail, false)}`;
  $("audit-drawer").showModal();
  $("audit-drawer").scrollTop = 0;
}

/* ---------------------------------------------------------------- purchase orders, vendors, rules */

const PO_STATUS = { OPEN: "Open", PARTIALLY_INVOICED: "Part used", CLOSED: "Fully used", CANCELLED: "Cancelled" };
const RULEBOOK_ICONS = ["trend", "gauge", "copies", "tag", "sigma", "store", "pen", "scales", "flag"];

async function loadMaster() {
  let data;
  try {
    data = await api("/api/master-data");
  } catch (error) {
    toast(error.message);
    return;
  }
  $("po-cards").innerHTML = data.purchase_orders.map(poCard).join("");
  $("master-vendors-list").innerHTML = data.vendors
    .map((v) => {
      const active = v.status === "ACTIVE";
      return `
        <li class="vendor"${active ? "" : " data-off"}>${face(v.name)}
          <div><span class="who">${esc(v.name)}</span><small>${esc(v.vendor_id)}, ${esc(v.payment_terms)}</small><small>${v.tax_id ? `Tax ID ${esc(v.tax_id)}` : "No tax ID"}</small><small>${esc(v.email || "No billing email")}</small></div>
          <button class="switch" type="button" role="switch" aria-checked="${active}" aria-label="${esc(v.name)} approved" data-vendor="${esc(v.vendor_id)}"><i></i>${active ? "Approved" : "Off"}</button>
        </li>`;
    })
    .join("");
  $("master-assumptions-list").innerHTML = data.assumptions
    .map(
      (a, i) => `
        <li style="--tile:${PASTELS[i % PASTELS.length]}"><span class="tile">${icon(RULEBOOK_ICONS[i] || "scales")}</span>
          <div><b>${esc(a.rule)}</b><p class="limit-text">${esc(a.setting)}</p><p class="why">${esc(a.rationale)}</p></div></li>`
    )
    .join("");
}

function poCard(po) {
  const cash = (value) => money(value, po.currency);
  const off = po.status === "CLOSED" || po.status === "CANCELLED";
  const chip = off ? `<span class="chip">${PO_STATUS[po.status]}</span>` : `<span class="chip" data-tone="good">${PO_STATUS[po.status] || esc(po.status)}</span>`;
  const cancellable = po.status === "OPEN" && !po.prior_invoiced;
  return `
    <article class="po"${off ? " data-off" : ""}>
      <div class="po-top"><b>${esc(po.po_number)}</b>${chip}</div>
      <span class="who">${esc(po.vendor_name)}</span>
      <p class="left-line">${cash(po.remaining_balance)} <small>left of ${cash(po.po_total)}</small></p>
      <div class="fuel" role="img" aria-label="${esc(po.utilization_pct)}% used"><i style="width:${100 - Math.min(100, po.utilization_pct)}%"></i></div>
      <ul>${po.line_items.map((li) => `<li>${esc(li.description)} <small>${esc(li.quantity)} × ${cash(li.unit_price)}</small></li>`).join("")}</ul>
      <div class="po-foot"><span>${esc(po.utilization_pct)}% used</span>${cancellable ? `<button class="quiet" type="button" data-cancel-po="${esc(po.po_number)}">Cancel PO</button>` : ""}</div>
    </article>`;
}

async function toggleVendor(button) {
  const status = button.getAttribute("aria-checked") === "true" ? "INACTIVE" : "ACTIVE";
  try {
    const vendor = await api(`/api/vendors/${encodeURIComponent(button.dataset.vendor)}/status`, { status });
    toast(status === "ACTIVE" ? `${vendor.name} is approved again.` : `${vendor.name} is switched off. Their invoices will be rejected.`);
  } catch (error) {
    toast(error.message);
  }
  await loadMaster();
}

async function cancelPo(number) {
  try {
    await api(`/api/purchase-orders/${encodeURIComponent(number)}/cancel`, {});
    toast(`${number} cancelled.`);
  } catch (error) {
    toast(error.message);
  }
  await loadMaster();
}

/* ---------------------------------------------------------------- dialogs */

function openVendorDialog(name = "") {
  $("vendor-form").reset();
  $("vendor-name").value = name;
  $("vendor-error").hidden = true;
  $("vendor-dialog").showModal();
  $("vendor-name").focus();
}

$("vendor-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const vendor = await api("/api/vendors", {
      name: $("vendor-name").value,
      email: $("vendor-email").value,
      tax_id: $("vendor-tax-id").value,
      payment_terms: $("vendor-terms").value,
    });
    $("vendor-dialog").close();
    $("add-vendor-from-run")?.parentElement.remove();
    toast(`${vendor.name} added. This applies to invoices you run from now on.`);
    await loadMaster();
  } catch (error) {
    showError("vendor-error", error.message);
  }
});

async function openPoDialog() {
  let data;
  try {
    data = await api("/api/master-data");
  } catch (error) {
    toast(error.message);
    return;
  }
  $("po-form").reset();
  $("po-vendor").innerHTML = data.vendors
    .filter((v) => v.status === "ACTIVE")
    .map((v) => `<option value="${esc(v.vendor_id)}">${esc(v.name)}</option>`)
    .join("");
  $("po-lines").innerHTML = "";
  delete $("po-total").dataset.edited;
  addPoLine();
  updatePoSubtotal();
  $("po-error").hidden = true;
  $("po-dialog").showModal();
}

function addPoLine() {
  const row = document.createElement("div");
  row.className = "po-line";
  row.innerHTML = `
    <input class="po-desc" type="text" required maxlength="300" placeholder="What was ordered" aria-label="Description" />
    <input class="po-qty" type="number" required min="0.01" step="any" value="1" aria-label="Quantity" />
    <input class="po-price" type="number" required min="0" step="0.01" placeholder="Unit price" aria-label="Unit price" />
    <button class="close" type="button" aria-label="Remove item">${icon("cross")}</button>`;
  row.querySelector("button").addEventListener("click", () => {
    if (document.querySelectorAll(".po-line").length > 1) row.remove();
    updatePoSubtotal();
  });
  $("po-lines").append(row);
}

const readPoLines = () =>
  [...document.querySelectorAll(".po-line")].map((row) => ({
    description: row.querySelector(".po-desc").value,
    quantity: Number(row.querySelector(".po-qty").value),
    unit_price: Number(row.querySelector(".po-price").value),
  }));

function updatePoSubtotal() {
  const subtotal = readPoLines().reduce((sum, line) => sum + line.quantity * line.unit_price, 0);
  $("po-subtotal").textContent = subtotal.toFixed(2);
  if (!$("po-total").dataset.edited) $("po-total").value = subtotal ? subtotal.toFixed(2) : "";
}

$("po-lines").addEventListener("input", updatePoSubtotal);
$("po-total").addEventListener("input", () => ($("po-total").dataset.edited = "1"));
$("add-po-line").addEventListener("click", () => {
  addPoLine();
  $("po-lines").lastElementChild.querySelector("input").focus();
});
$("po-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const po = await api("/api/purchase-orders", {
      vendor_id: $("po-vendor").value,
      currency: $("po-currency").value,
      po_number: $("po-number").value,
      po_total: Number($("po-total").value),
      line_items: readPoLines(),
    });
    $("po-dialog").close();
    toast(`${po.po_number} is ready for ${po.vendor_name} invoices.`);
    await loadMaster();
  } catch (error) {
    showError("po-error", error.message);
  }
});

async function loadSettings() {
  const data = await api("/api/settings").catch(() => null);
  if (!data) return;
  $("settings-model").value = data.gemini_model;
  $("engine-dot").toggleAttribute("data-on", data.gemini_configured);
  $("engine-label").textContent = data.gemini_configured ? "Gemini on" : "Gemini off";
  $("engine-status-btn").title = data.gemini_configured ? `Reading with ${data.gemini_model}` : "Using the built-in reader. Add a Gemini key to read any scan.";
  $("engine-status-btn").setAttribute("aria-label", `AI reader settings. ${$("engine-label").textContent}`);
  $("settings-key-hint").textContent = data.gemini_configured
    ? `Current key: ${data.gemini_key_masked}. Leave blank to keep it.`
    : "No key yet. You can get a free one at aistudio.google.com/apikey.";
}

$("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const key = $("settings-api-key").value.trim();
  try {
    await api("/api/settings", { gemini_model: $("settings-model").value, ...(key && { gemini_api_key: key }) });
    $("settings-api-key").value = "";
    $("settings-dialog").close();
    toast("AI reader settings saved.");
    await loadSettings();
  } catch (error) {
    toast(error.message);
  }
});

$("confirm-reset").addEventListener("click", async () => {
  try {
    await api("/api/reset-demo", {});
  } catch (error) {
    toast(error.message);
    return;
  }
  $("reset-dialog").close();
  toast("Demo reset. Vendors and POs you added were kept.");
  await refreshProgress();
  if (!$("tab-dashboard").hidden) loadDashboard();
  if (!$("tab-master").hidden) loadMaster();
});

/* ---------------------------------------------------------------- clicks, keys, drag and drop */

document.addEventListener("click", (event) => {
  const hit = (selector) => event.target.closest(selector);
  let el;
  if ((el = hit("[data-tab]"))) {
    switchTab(el.dataset.tab);
    window.scrollTo({ top: 0, behavior: "instant" });
  } else if ((el = hit("[data-sample]"))) startSample(el.dataset.sample);
  else if (hit("[data-upload]")) $("pdf-file-input").click();
  else if (hit("[data-see-why]")) seeWhy();
  else if ((el = hit("[data-decide]"))) decide(el.dataset.decide, el);
  else if (hit("#add-vendor-from-run")) openVendorDialog(currentRun.extracted.vendor_name);
  else if (hit("#copy-email")) copyEmail();
  else if ((el = hit(".jumps a"))) {
    event.preventDefault();
    const target = $(el.hash.slice(1));
    target.scrollIntoView({ block: "center" });
    target.classList.add("lit");
    setTimeout(() => target.classList.remove("lit"), 1800);
  } else if ((el = hit("[data-status]"))) {
    ledgerStatus = el.dataset.status;
    loadDashboard();
  } else if ((el = hit("[data-run]"))) openDrawer(el.dataset.run);
  else if ((el = hit("[data-vendor]"))) toggleVendor(el);
  else if ((el = hit("[data-cancel-po]"))) cancelPo(el.dataset.cancelPo);
  else if ((el = hit("[data-close]"))) el.closest("dialog").close();
  else if (event.target.matches("#audit-drawer, #settings-dialog, #reset-dialog")) event.target.close();
});

$("open-vendor").addEventListener("click", () => openVendorDialog());
$("open-po").addEventListener("click", openPoDialog);
$("engine-status-btn").addEventListener("click", () => $("settings-dialog").showModal());
$("reset-btn").addEventListener("click", () => $("reset-dialog").showModal());
$("sound-btn").addEventListener("click", () => {
  Sound.toggle();
  showSoundState();
});
$("level-chip").addEventListener("click", () => {
  switchTab("dashboard");
  $("trophies").scrollIntoView({ block: "center" });
});
$("dock").addEventListener("click", () => (running ? window.scrollTo({ top: 0 }) : seeWhy()));
$("pdf-file-input").addEventListener("change", (event) => {
  uploadAndRun(event.target.files[0]);
  event.target.value = "";
});

document.addEventListener("keydown", (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey || event.target.matches("input, select, textarea") || document.querySelector("dialog[open]")) return;
  const key = event.key.toLowerCase();
  if (/^[1-9]$/.test(key) && samples[key - 1]) startSample(samples[key - 1].filename);
  else if (key === "u") $("pdf-file-input").click();
  else if (key === "m") $("sound-btn").click();
  else if (key === "/") {
    event.preventDefault();
    $("global-search").focus();
  }
});

const hasFile = (event) => event.dataTransfer?.types.includes("Files");
window.addEventListener("dragover", (event) => {
  if (!hasFile(event)) return;
  event.preventDefault();
  $("dropveil").hidden = false;
});
window.addEventListener("dragleave", (event) => {
  if (!event.relatedTarget) $("dropveil").hidden = true;
});
window.addEventListener("drop", (event) => {
  if (!hasFile(event)) return;
  event.preventDefault();
  $("dropveil").hidden = true;
  uploadAndRun(event.dataTransfer.files[0]);
});

resetLegs();
showSoundState();
loadSettings();
loadSamples().catch((error) => toast(error.message));
refreshProgress();
