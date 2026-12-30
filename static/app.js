/* VeriPay AP Frontend Controller — Real-Time SSE Pipeline + Dashboard + Audit Drawer */

const STAGES_META = [
  { num: 1, title: "Document Ingestion & Extraction", subtitle: "Inspecting PDF layer & extracting structured fields (AI / OCR)" },
  { num: 2, title: "Vendor Normalization & PO Lookup", subtitle: "Matching vendor master & locating explicit or inferred Purchase Order" },
  { num: 3, title: "Deterministic Policy & Compliance Engine", subtitle: "Running 9 pure-Python controls (duplicates, math, PO, signature & tax rules)" },
  { num: 4, title: "Decision & Plain-English Reasoning", subtitle: "Synthesizing executive verdict, risk score & vendor communication draft" },
  { num: 5, title: "Audit Trail & Ledger Persistence", subtitle: "Committing immutable run record & updating PO balance if auto-approved" },
];

let activeEventSource = null;
let currentRunData = null;
let currentSamples = [];

document.addEventListener("DOMContentLoaded", () => {
  renderInitialStages();
  loadSettingsStatus();
  loadSamples();
  setupDropzone();
});

function switchTab(tab) {
  ["live", "dashboard", "master"].forEach((t) => {
    document.getElementById(`tab-${t}`).classList.toggle("hidden", t !== tab);
    const btn = document.getElementById(`nav-${t}`);
    if (t === tab) {
      btn.className = "nav-tab px-3 sm:px-4 py-1.5 rounded-md text-xs sm:text-sm font-semibold transition bg-white text-slate-900 shadow-sm";
    } else {
      btn.className = "nav-tab px-3 sm:px-4 py-1.5 rounded-md text-xs sm:text-sm font-medium transition text-slate-600 hover:text-slate-900";
    }
  });
  if (tab === "dashboard") loadDashboard();
  if (tab === "master") loadMasterData();
}

function showToast(msg) {
  const el = document.getElementById("toast");
  document.getElementById("toast-msg").textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => el.classList.add("hidden"), 3400);
}

async function loadSettingsStatus() {
  try {
    const res = await fetch("/api/settings");
    const data = await res.json();
    const btn = document.getElementById("engine-status-btn");
    const dot = document.getElementById("engine-dot");
    const lbl = document.getElementById("engine-label");
    document.getElementById("settings-model").value = data.gemini_model || "gemini-2.5-flash";

    if (data.gemini_configured) {
      btn.className = "inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border transition bg-emerald-50 text-emerald-800 border-emerald-200 hover:bg-emerald-100";
      dot.className = "w-2 h-2 rounded-full bg-emerald-500";
      lbl.textContent = `Gemini Live (${data.gemini_model})`;
      document.getElementById("settings-key-hint").textContent = `Active key: ${data.gemini_key_masked}`;
    } else {
      btn.className = "inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border transition bg-amber-50 text-amber-800 border-amber-200 hover:bg-amber-100";
      dot.className = "w-2 h-2 rounded-full bg-amber-500";
      lbl.textContent = "Local Fallback (Add Gemini Key)";
      document.getElementById("settings-key-hint").textContent = "No key configured yet. Paste a free key from aistudio.google.com.";
    }
  } catch (e) {
    console.error(e);
  }
}

function openSettingsModal() { document.getElementById("settings-modal").classList.remove("hidden"); }
function closeSettingsModal() { document.getElementById("settings-modal").classList.add("hidden"); }

async function saveSettings() {
  const key = document.getElementById("settings-api-key").value;
  const model = document.getElementById("settings-model").value;
  const payload = { gemini_model: model };
  if (key.trim() !== "") payload.gemini_api_key = key.trim();

  const res = await fetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (res.ok) {
    document.getElementById("settings-api-key").value = "";
    closeSettingsModal();
    await loadSettingsStatus();
    showToast("AI extraction engine settings updated.");
  }
}

function openVendorModal(name = "") {
  document.getElementById("vendor-name").value = name;
  document.getElementById("vendor-email").value = "";
  document.getElementById("vendor-tax-id").value = "";
  document.getElementById("vendor-terms").value = "Net 30";
  document.getElementById("vendor-error").classList.add("hidden");
  document.getElementById("vendor-modal").classList.remove("hidden");
  document.getElementById("vendor-name").focus();
}
function closeVendorModal() { document.getElementById("vendor-modal").classList.add("hidden"); }

async function saveVendor(event) {
  event.preventDefault();
  const res = await fetch("/api/vendors", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: document.getElementById("vendor-name").value,
      email: document.getElementById("vendor-email").value,
      tax_id: document.getElementById("vendor-tax-id").value,
      payment_terms: document.getElementById("vendor-terms").value,
    }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = document.getElementById("vendor-error");
    err.textContent = typeof data.detail === "string" ? data.detail : "Could not add this vendor. Check the details and try again.";
    err.classList.remove("hidden");
    return;
  }
  closeVendorModal();
  const addBtn = document.getElementById("add-vendor-from-run");
  if (addBtn) addBtn.remove();
  await loadMasterData();
  showToast(`${data.name} added as ${data.vendor_id}. This applies to invoices processed from now on.`);
}

async function setVendorStatus(vendorId, status) {
  const res = await fetch(`/api/vendors/${encodeURIComponent(vendorId)}/status`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status }),
  });
  if (!res.ok) {
    showToast("Could not update this vendor.");
    return;
  }
  const vendor = await res.json();
  await loadMasterData();
  showToast(`${vendor.name} is now ${status === "ACTIVE" ? "active" : "deactivated"}.`);
}

async function openPoModal() {
  const data = await (await fetch("/api/master-data")).json();
  document.getElementById("po-vendor").innerHTML = data.vendors
    .filter((v) => v.status === "ACTIVE")
    .map((v) => `<option value="${escapeHtml(v.vendor_id)}">${escapeHtml(v.name)}</option>`)
    .join("");
  document.getElementById("po-number").value = "";
  document.getElementById("po-lines").innerHTML = "";
  const total = document.getElementById("po-total");
  total.value = "";
  delete total.dataset.edited;
  addPoLine();
  document.getElementById("po-error").classList.add("hidden");
  document.getElementById("po-modal").classList.remove("hidden");
  document.getElementById("po-vendor").focus();
}
function closePoModal() { document.getElementById("po-modal").classList.add("hidden"); }

function addPoLine() {
  const field = "rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500 px-3 py-2 text-xs";
  const row = document.createElement("div");
  row.className = "po-line flex items-center gap-2";
  row.innerHTML = `
    <input type="text" required maxlength="300" placeholder="Description" aria-label="Description" class="po-desc flex-1 min-w-0 ${field}" />
    <input type="number" required min="0.01" step="any" value="1" aria-label="Quantity" class="po-qty w-16 ${field}" />
    <input type="number" required min="0" step="0.01" placeholder="Unit price" aria-label="Unit price" class="po-price w-28 ${field}" />
    <button type="button" aria-label="Remove item" class="text-slate-400 hover:text-rose-600 text-lg leading-none">&times;</button>`;
  row.addEventListener("input", updatePoSubtotal);
  row.querySelector("button").addEventListener("click", () => {
    if (document.querySelectorAll(".po-line").length > 1) row.remove();
    updatePoSubtotal();
  });
  document.getElementById("po-lines").appendChild(row);
}

function readPoLines() {
  return [...document.querySelectorAll(".po-line")].map((row) => ({
    description: row.querySelector(".po-desc").value,
    quantity: Number(row.querySelector(".po-qty").value),
    unit_price: Number(row.querySelector(".po-price").value),
  }));
}

function updatePoSubtotal() {
  const subtotal = readPoLines().reduce((sum, li) => sum + li.quantity * li.unit_price, 0);
  document.getElementById("po-subtotal").textContent = subtotal.toFixed(2);
  const total = document.getElementById("po-total");
  if (!total.dataset.edited) total.value = subtotal ? subtotal.toFixed(2) : "";
}

async function savePo(event) {
  event.preventDefault();
  const res = await fetch("/api/purchase-orders", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      vendor_id: document.getElementById("po-vendor").value,
      currency: document.getElementById("po-currency").value,
      po_number: document.getElementById("po-number").value,
      po_total: Number(document.getElementById("po-total").value),
      line_items: readPoLines(),
    }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = document.getElementById("po-error");
    err.textContent = typeof data.detail === "string" ? data.detail : "Could not create this PO. Check the details and try again.";
    err.classList.remove("hidden");
    return;
  }
  closePoModal();
  await loadMasterData();
  showToast(`${data.po_number} created for ${data.vendor_name}.`);
}

async function cancelPo(poNumber) {
  const res = await fetch(`/api/purchase-orders/${encodeURIComponent(poNumber)}/cancel`, { method: "POST" });
  const data = await res.json().catch(() => ({}));
  await loadMasterData();
  showToast(res.ok ? `${poNumber} cancelled.` : data.detail || "Could not cancel this PO.");
}

async function resetDemo() {
  const res = await fetch("/api/reset-demo", { method: "POST" });
  if (res.ok) {
    showToast("Demo ledger & PO balances reset. Vendors and POs you added were kept.");
    loadDashboard();
    loadMasterData();
  }
}

async function loadSamples() {
  const res = await fetch("/api/samples");
  const data = await res.json();
  currentSamples = data.samples || [];
  const grid = document.getElementById("samples-grid");

  const badgeColors = {
    AUTO_APPROVED: "bg-emerald-50 text-emerald-700 border-emerald-200",
    FLAGGED_FOR_REVIEW: "bg-amber-50 text-amber-700 border-amber-200",
    REJECTED: "bg-rose-50 text-rose-700 border-rose-200",
  };
  const badgeLabels = {
    AUTO_APPROVED: "Auto-Approve",
    FLAGGED_FOR_REVIEW: "Flag Review",
    REJECTED: "Reject",
  };

  grid.innerHTML = currentSamples
    .map(
      (s) => `
    <button onclick="runSample('${s.filename}')"
      class="group text-left p-3 rounded-xl border border-slate-200 bg-white hover:border-indigo-400 hover:shadow-md transition flex flex-col justify-between gap-2">
      <div>
        <div class="flex items-center justify-between gap-1.5 mb-1.5">
          <span class="text-[10px] font-semibold uppercase tracking-wider text-slate-500">${s.tag}</span>
          <span class="px-1.5 py-0.5 rounded text-[10px] font-semibold border ${badgeColors[s.expected] || ""}">${badgeLabels[s.expected] || s.expected}</span>
        </div>
        <div class="text-xs font-bold text-slate-900 group-hover:text-indigo-700 transition">${s.label}</div>
        <p class="text-[11px] text-slate-500 mt-1 leading-snug">${s.description}</p>
      </div>
      <div class="text-[11px] font-semibold text-indigo-600 flex items-center gap-1 pt-1">
        <span>Run Live</span>
        <span class="group-hover:translate-x-0.5 transition">→</span>
      </div>
    </button>
  `
    )
    .join("");
}

function setupDropzone() {
  const dz = document.getElementById("dropzone");
  ["dragenter", "dragover"].forEach((ev) =>
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.add("dropzone-active");
    })
  );
  ["dragleave", "drop"].forEach((ev) =>
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.remove("dropzone-active");
    })
  );
  dz.addEventListener("drop", (e) => {
    const file = e.dataTransfer.files[0];
    if (file) uploadAndRunFile(file);
  });
}

function handleFileSelect(event) {
  const file = event.target.files[0];
  if (file) uploadAndRunFile(file);
  event.target.value = "";
}

async function uploadAndRunFile(file) {
  if (!file.name.toLowerCase().endsWith(".pdf")) {
    showToast("Please upload a valid .pdf invoice file.");
    return;
  }
  const form = new FormData();
  form.append("file", file);
  const res = await fetch("/api/upload", { method: "POST", body: form });
  if (!res.ok) {
    showToast("Upload failed. Please try another PDF.");
    return;
  }
  const data = await res.json();
  showPdfPreview(data.preview_url, data.filename);
  startLiveStream(`/api/process/stream?upload_token=${encodeURIComponent(data.file_token)}`, data.filename);
}

function runSample(filename) {
  const previewUrl = `/api/samples/${encodeURIComponent(filename)}/pdf`;
  showPdfPreview(previewUrl, filename);
  startLiveStream(`/api/process/stream?sample_filename=${encodeURIComponent(filename)}`, filename);
}

function showPdfPreview(url, filename) {
  document.getElementById("pdf-filename-label").textContent = filename;
  document.getElementById("pdf-empty-state").classList.add("hidden");
  const iframe = document.getElementById("pdf-iframe");
  iframe.src = `${url}#toolbar=0&navpanes=0`;
  iframe.classList.remove("hidden");
  const openLink = document.getElementById("pdf-open-link");
  openLink.href = url;
  openLink.classList.remove("hidden");
  document.getElementById("pdf-type-badge").classList.add("hidden");
}

function renderInitialStages() {
  const container = document.getElementById("stages-list");
  container.innerHTML = STAGES_META.map(
    (s) => `
    <div id="stage-row-${s.num}" class="flex items-start gap-3 p-3 rounded-xl border border-slate-100 bg-slate-50/60 transition">
      <div id="stage-icon-${s.num}" class="w-7 h-7 rounded-full bg-slate-200 text-slate-500 flex items-center justify-center text-xs font-bold shrink-0 mt-0.5">
        ${s.num}
      </div>
      <div class="flex-1 min-w-0">
        <div class="flex items-center justify-between gap-2">
          <span class="text-xs font-bold text-slate-800">${s.title}</span>
          <span id="stage-time-${s.num}" class="font-mono-num text-[11px] text-slate-400">Pending</span>
        </div>
        <div id="stage-sub-${s.num}" class="text-xs text-slate-500 mt-0.5 truncate">${s.subtitle}</div>
      </div>
    </div>
  `
  ).join("");
}

function startLiveStream(streamUrl, filename) {
  if (activeEventSource) activeEventSource.close();
  renderInitialStages();
  document.getElementById("decision-output-area").classList.add("hidden");
  document.getElementById("pipeline-total-time").classList.add("hidden");
  document.getElementById("pipeline-run-meta").textContent = `Executing live on ${filename}...`;

  activeEventSource = new EventSource(streamUrl);
  activeEventSource.onmessage = (event) => handlePipelineEvent(JSON.parse(event.data));
  activeEventSource.onerror = () => {
    if (activeEventSource) {
      activeEventSource.close();
      activeEventSource = null;
    }
  };
}

function handlePipelineEvent(evt) {
  if (evt.event === "run_started") {
    document.getElementById("pipeline-run-meta").textContent = `Run ${evt.run_id} • Processing ${evt.filename} in real time...`;
  } else if (evt.event === "stage_start") {
    const row = document.getElementById(`stage-row-${evt.stage}`);
    const icon = document.getElementById(`stage-icon-${evt.stage}`);
    const timeEl = document.getElementById(`stage-time-${evt.stage}`);
    row.className = "flex items-start gap-3 p-3 rounded-xl border border-indigo-200 bg-indigo-50/50 transition";
    icon.className = "w-7 h-7 rounded-full bg-indigo-600 text-white flex items-center justify-center text-xs font-bold shrink-0 mt-0.5 stage-running-dot";
    timeEl.textContent = "Running...";
    timeEl.className = "font-mono-num text-[11px] font-semibold text-indigo-600";
  } else if (evt.event === "stage_complete") {
    const row = document.getElementById(`stage-row-${evt.stage}`);
    const icon = document.getElementById(`stage-icon-${evt.stage}`);
    const timeEl = document.getElementById(`stage-time-${evt.stage}`);
    const subEl = document.getElementById(`stage-sub-${evt.stage}`);

    row.className = "flex items-start gap-3 p-3 rounded-xl border border-emerald-200/80 bg-emerald-50/30 transition";
    icon.className = "w-7 h-7 rounded-full bg-emerald-600 text-white flex items-center justify-center text-xs font-bold shrink-0 mt-0.5";
    icon.innerHTML = "✓";
    timeEl.textContent = `${evt.duration_ms} ms`;
    timeEl.className = "font-mono-num text-[11px] font-medium text-emerald-700";
    subEl.textContent = evt.summary;
    subEl.className = "text-xs text-slate-700 font-medium mt-0.5";

    if (evt.stage === 1 && evt.data) {
      const badge = document.getElementById("pdf-type-badge");
      badge.classList.remove("hidden");
      if (evt.data.is_scanned_image) {
        badge.className = "px-2 py-0.5 rounded-full text-[11px] font-semibold bg-purple-100 text-purple-800 border border-purple-200";
        badge.textContent = "Scanned Image PDF (OCR)";
      } else {
        badge.className = "px-2 py-0.5 rounded-full text-[11px] font-semibold bg-sky-100 text-sky-800 border border-sky-200";
        badge.textContent = "Digital Text PDF";
      }
    }
  } else if (evt.event === "run_complete") {
    if (activeEventSource) {
      activeEventSource.close();
      activeEventSource = null;
    }
    currentRunData = evt.run;
    document.getElementById("pipeline-run-meta").textContent = `Completed ${evt.run.run_id} • Audited & persisted`;
    const tot = document.getElementById("pipeline-total-time");
    tot.textContent = `Total: ${evt.run.processing_time_ms} ms`;
    tot.classList.remove("hidden");
    renderDecisionOutput(evt.run);
  }
}

function renderDecisionOutput(run) {
  document.getElementById("decision-output-area").classList.remove("hidden");
  const d = run.decision_detail;
  const ext = run.extracted || {};
  const match = run.matching || {};
  const rules = run.rules || [];

  const styles = {
    AUTO_APPROVED: { wrap: "bg-emerald-50/80 border-emerald-300", pill: "bg-emerald-600 text-white", label: "AUTO-APPROVED", text: "text-emerald-950" },
    FLAGGED_FOR_REVIEW: { wrap: "bg-amber-50/90 border-amber-300", pill: "bg-amber-500 text-white", label: "FLAGGED FOR HUMAN REVIEW", text: "text-amber-950" },
    REJECTED: { wrap: "bg-rose-50/90 border-rose-300", pill: "bg-rose-600 text-white", label: "REJECTED", text: "text-rose-950" },
  }[d.decision] || { wrap: "bg-slate-50 border-slate-300", pill: "bg-slate-700 text-white", label: d.decision, text: "text-slate-900" };

  const overrideHtml =
    d.decision !== "AUTO_APPROVED" && !run.human_override
      ? `
      <div class="mt-4 pt-4 border-t border-black/10 flex flex-col sm:flex-row sm:items-center gap-2.5">
        <input id="override-note-input" type="text" placeholder="Optional AP reviewer note (logged to audit trail)..."
          class="flex-1 px-3 py-1.5 text-xs rounded-lg border border-slate-300 bg-white focus:outline-none focus:ring-2 focus:ring-indigo-500" />
        <div class="flex items-center gap-2">
          <button onclick="submitHumanOverride('${run.run_id}', 'APPROVED_BY_HUMAN')"
            class="px-3 py-1.5 rounded-lg text-xs font-semibold bg-emerald-600 text-white hover:bg-emerald-700 transition">Approve Anyway</button>
          <button onclick="submitHumanOverride('${run.run_id}', 'REJECTED_BY_HUMAN')"
            class="px-3 py-1.5 rounded-lg text-xs font-semibold bg-rose-600 text-white hover:bg-rose-700 transition">Confirm Rejection</button>
        </div>
      </div>`
      : run.human_override
      ? `
      <div class="mt-4 pt-3 border-t border-black/10 text-xs flex items-center justify-between">
        <span><strong>Human Override:</strong> ${run.human_override.action.replace(/_/g, " ")} by ${escapeHtml(run.human_override.reviewer_name)} ${run.human_override.note ? `— "${escapeHtml(run.human_override.note)}"` : ""}</span>
        <span class="font-mono-num text-[11px] opacity-75">${run.human_override.timestamp}</span>
      </div>`
      : "";

  const unknownVendor =
    match.vendor && !match.vendor.matched && ext.vendor_name && d.decision === "FLAGGED_FOR_REVIEW";
  const addVendorHtml = unknownVendor
    ? `<button id="add-vendor-from-run" onclick="openVendorModal(currentRunData.extracted.vendor_name)"
        class="mt-3 px-3 py-1.5 rounded-lg text-xs font-semibold border border-indigo-300 bg-white text-indigo-700 hover:bg-indigo-50 transition">Add ${escapeHtml(ext.vendor_name)} to approved vendors</button>`
    : "";

  const banner = document.getElementById("decision-banner");
  banner.className = `rounded-2xl border p-5 shadow-sm ${styles.wrap}`;
  banner.innerHTML = `
    <div class="flex flex-wrap items-center justify-between gap-2 mb-2.5">
      <div class="flex items-center gap-2">
        <span class="px-2.5 py-1 rounded-full text-[11px] font-bold tracking-wide ${styles.pill}">${styles.label}</span>
        <span class="font-mono-num text-xs font-semibold ${styles.text} opacity-80">${run.run_id}</span>
      </div>
      <div class="flex items-center gap-1.5 text-xs font-semibold ${styles.text}">
        <span>Risk Score:</span>
        <span class="font-mono-num px-2 py-0.5 rounded-md bg-white/80 border border-black/10">${d.risk_score}/100</span>
      </div>
    </div>
    <h3 class="text-base font-bold ${styles.text}">${escapeHtml(d.headline)}</h3>
    <p class="text-xs sm:text-sm ${styles.text} opacity-90 mt-2 whitespace-pre-line leading-relaxed">${escapeHtml(d.plain_english_reasoning)}</p>
    <div class="mt-3 p-3 rounded-xl bg-white/75 border border-black/5 text-xs text-slate-800">
      <span class="font-bold text-slate-900">Recommended Next Step:</span> ${escapeHtml(d.recommended_action)}
    </div>
    ${addVendorHtml}
    ${overrideHtml}
  `;

  const poCard = document.getElementById("po-utilization-card");
  const tolRule = rules.find((r) => r.rule_id === "R6_TOLERANCE");
  const poMatch = match.po || {};
  if (poMatch.matched && tolRule && tolRule.details && tolRule.details.po_total) {
    const td = tolRule.details;
    const priorPct = Math.min(100, (td.prior_invoiced / td.po_total) * 100);
    const curPct = Math.min(100 - priorPct, (td.current_invoice / td.po_total) * 100);
    const isOver = td.overage_usd > td.max_allowed_overage_usd;
    poCard.classList.remove("hidden");
    poCard.innerHTML = `
      <div class="flex items-center justify-between mb-2">
        <div>
          <h4 class="text-xs font-bold text-slate-900 uppercase tracking-wide">PO Balance & Cumulative Spend Tracker (${poMatch.po_number})</h4>
          <p class="text-xs text-slate-500">Match type: <strong class="text-slate-700">${poMatch.match_method.toUpperCase()}</strong>${poMatch.match_method === "inferred" ? ` (${Math.round(poMatch.match_confidence * 100)}% confidence)` : ""}</p>
        </div>
        <div class="text-right font-mono-num">
          <div class="text-sm font-bold ${isOver ? "text-rose-600" : "text-slate-900"}">${formatMoney(td.cumulative_total, poMatch.po_currency)} / ${formatMoney(td.po_total, poMatch.po_currency)}</div>
          <div class="text-[11px] ${isOver ? "text-rose-600 font-semibold" : "text-emerald-700"}">${td.utilization_pct}% utilized ${td.overage_usd > 0 ? `(+${formatMoney(td.overage_usd, poMatch.po_currency)} / +${td.overage_pct}%)` : ""}</div>
        </div>
      </div>
      <div class="w-full h-3.5 bg-slate-100 rounded-full overflow-hidden flex border border-slate-200">
        <div style="width: ${priorPct}%" class="bg-slate-500 h-full"></div>
        <div style="width: ${curPct}%" class="${isOver ? "bg-rose-500" : "bg-emerald-500"} h-full"></div>
      </div>
      <div class="flex flex-wrap items-center justify-between gap-2 mt-2 text-[11px] text-slate-600 font-mono-num">
        <div class="flex items-center gap-4">
          <span class="flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-sm bg-slate-500 inline-block"></span> Prior Invoiced: ${formatMoney(td.prior_invoiced, poMatch.po_currency)}</span>
          <span class="flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-sm ${isOver ? "bg-rose-500" : "bg-emerald-500"} inline-block"></span> This Invoice: ${formatMoney(td.current_invoice, poMatch.po_currency)}</span>
        </div>
        <span>Policy Tolerance Ceiling: +${formatMoney(td.max_allowed_overage_usd, poMatch.po_currency)}</span>
      </div>
    `;
  } else {
    poCard.classList.add("hidden");
  }

  document.getElementById("extraction-engine-pill").textContent = ext.extraction_engine || "Extractor";
  const fields = [
    ["Vendor (Extracted)", ext.vendor_name || "MISSING", !ext.vendor_name],
    ["Invoice Number", ext.invoice_number || "MISSING", !ext.invoice_number],
    ["Invoice Date", ext.invoice_date || "MISSING", !ext.invoice_date],
    ["PO Reference", ext.po_number || (poMatch.matched ? `${poMatch.po_number} (Inferred)` : "MISSING"), !ext.po_number && !poMatch.matched],
    ["Subtotal / Tax", `${formatMoney(ext.subtotal, ext.currency)} / ${ext.tax_embedded ? "Bundled" : formatMoney(ext.tax_amount, ext.currency)}`, false],
    ["Printed Grand Total", formatMoney(ext.total_amount, ext.currency), ext.total_amount == null],
  ];
  document.getElementById("extracted-summary-grid").innerHTML = fields
    .map(
      ([k, v, isMiss]) => `
    <div class="p-2.5 rounded-xl border ${isMiss ? "border-rose-200 bg-rose-50/50" : "border-slate-200 bg-slate-50/50"}">
      <div class="text-[10px] font-semibold uppercase tracking-wider text-slate-500">${k}</div>
      <div class="text-xs font-bold mt-0.5 truncate ${isMiss ? "text-rose-700" : "text-slate-900"} font-mono-num" title="${escapeHtml(String(v))}">${escapeHtml(String(v))}</div>
    </div>
  `
    )
    .join("");

  const priceVariances = (tolRule && tolRule.details && tolRule.details.price_variances) || [];
  const varianceByDesc = {};
  priceVariances.forEach((pv) => (varianceByDesc[pv.description] = pv));

  const items = ext.line_items || [];
  document.getElementById("line-items-container").innerHTML = items.length
    ? `
    <table class="w-full text-left border-collapse text-xs border border-slate-200 rounded-xl overflow-hidden">
      <thead>
        <tr class="bg-slate-50 border-b border-slate-200 text-[10px] font-semibold text-slate-500 uppercase">
          <th class="py-2 px-3">Line Item Description</th>
          <th class="py-2 px-3 text-right">Qty</th>
          <th class="py-2 px-3 text-right">Unit Price</th>
          <th class="py-2 px-3 text-right">Amount</th>
        </tr>
      </thead>
      <tbody class="divide-y divide-slate-100">
        ${items
          .map((li) => {
            const pv = varianceByDesc[li.description];
            return `
            <tr class="${pv ? "bg-amber-50/70" : ""}">
              <td class="py-2 px-3 font-medium text-slate-800">
                ${escapeHtml(li.description)}
                ${pv ? `<div class="text-[11px] font-semibold text-amber-800 mt-0.5">⚠ Unit price hike: PO rate ${formatMoney(pv.po_unit_price, ext.currency)} → billed ${formatMoney(pv.invoice_unit_price, ext.currency)} (+${pv.variance_pct}%)</div>` : ""}
              </td>
              <td class="py-2 px-3 text-right font-mono-num">${li.quantity}</td>
              <td class="py-2 px-3 text-right font-mono-num ${pv ? "text-rose-700 font-bold" : ""}">${formatMoney(li.unit_price, ext.currency)}</td>
              <td class="py-2 px-3 text-right font-mono-num font-semibold">${formatMoney(li.amount, ext.currency)}</td>
            </tr>`;
          })
          .join("")}
      </tbody>
    </table>`
    : `<p class="text-xs text-slate-500 italic">No itemized line table extracted from document.</p>`;

  const notesBox = document.getElementById("extraction-notes-box");
  if (ext.extraction_notes && ext.extraction_notes.length) {
    notesBox.classList.remove("hidden");
    notesBox.innerHTML = `<div class="p-3 rounded-xl bg-slate-50 border border-slate-200 text-[11px] text-slate-600 space-y-1">
      <div class="font-bold text-slate-700">Extraction Notes:</div>
      ${ext.extraction_notes.map((n) => `<div>• ${escapeHtml(n)}</div>`).join("")}
    </div>`;
  } else {
    notesBox.classList.add("hidden");
  }

  document.getElementById("rules-audit-list").innerHTML = rules.map(renderRuleRow).join("");

  const emailCard = document.getElementById("vendor-email-card");
  if (d.vendor_email_body) {
    emailCard.classList.remove("hidden");
    document.getElementById("email-subject").textContent = d.vendor_email_subject || "";
    document.getElementById("email-body").textContent = d.vendor_email_body;
  } else {
    emailCard.classList.add("hidden");
  }
}

function renderChecklist(r) {
  const checks = (r.details && r.details.checks) || [];
  if (!checks.length) return "";
  return `
    <details class="mt-2">
      <summary class="text-[11px] font-semibold text-indigo-700 cursor-pointer">View all ${checks.length} checks</summary>
      <ul class="mt-1.5 space-y-1">
        ${checks
          .map(
            (c) => `
          <li class="flex items-start justify-between gap-3 text-[11px]">
            <span class="${c.ok ? "text-slate-600" : "text-amber-800 font-semibold"}">${c.ok ? "✓" : "⚠ Missing or wrong:"} ${escapeHtml(c.label)}</span>
            <span class="text-slate-500 shrink-0">${escapeHtml(c.ref)}</span>
          </li>`
          )
          .join("")}
      </ul>
    </details>`;
}

function renderRuleRow(r) {
  const map = {
    PASS: { badge: "bg-emerald-100 text-emerald-800 border-emerald-200", row: "border-slate-100 bg-white" },
    WARN: { badge: "bg-amber-100 text-amber-800 border-amber-200", row: "border-amber-200 bg-amber-50/40" },
    FAIL: { badge: "bg-rose-100 text-rose-800 border-rose-200", row: "border-rose-200 bg-rose-50/40" },
  }[r.status] || { badge: "bg-slate-100 text-slate-700", row: "border-slate-200" };

  return `
    <div class="p-3 rounded-xl border ${map.row} flex items-start gap-3">
      <span class="px-2 py-0.5 rounded-md text-[10px] font-bold border shrink-0 mt-0.5 ${map.badge}">${r.status}</span>
      <div class="min-w-0 flex-1">
        <div class="text-xs font-bold text-slate-900">${escapeHtml(r.rule_name)}</div>
        <div class="text-xs text-slate-600 mt-0.5 leading-snug">${escapeHtml(r.summary)}</div>
        ${renderChecklist(r)}
      </div>
    </div>
  `;
}

async function submitHumanOverride(runId, action) {
  const noteInput = document.getElementById("override-note-input");
  const note = noteInput ? noteInput.value.trim() : "";
  const res = await fetch(`/api/runs/${encodeURIComponent(runId)}/override`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action, reviewer_name: "AP Operations Manager", note }),
  });
  if (res.ok) {
    const updated = await res.json();
    currentRunData = updated;
    renderDecisionOutput(updated);
    showToast(`Audit trail updated: ${action.replace(/_/g, " ")}.`);
  }
}

function copyVendorEmail() {
  const subj = document.getElementById("email-subject").textContent;
  const body = document.getElementById("email-body").textContent;
  navigator.clipboard.writeText(`Subject: ${subj}\n\n${body}`);
  showToast("Vendor email draft copied to clipboard.");
}

async function loadDashboard() {
  const status = document.getElementById("dash-status-filter").value;
  const search = document.getElementById("dash-search").value.trim();
  const params = new URLSearchParams({ status });
  if (search) params.set("search", search);

  const res = await fetch(`/api/dashboard?${params.toString()}`);
  const data = await res.json();
  const m = data.metrics;

  document.getElementById("kpi-cards").innerHTML = `
    <div class="bg-white rounded-2xl border border-slate-200 p-4 shadow-sm">
      <div class="text-xs font-semibold text-slate-500">Total Invoices Processed</div>
      <div class="text-2xl font-bold text-slate-900 font-mono-num mt-1">${m.total_processed}</div>
      <div class="text-[11px] text-slate-500 mt-1">${formatTotals(m.total_value_processed_by_currency)} total volume</div>
    </div>
    <div class="bg-white rounded-2xl border border-slate-200 p-4 shadow-sm">
      <div class="text-xs font-semibold text-slate-500">Touchless Auto-Approval Rate</div>
      <div class="text-2xl font-bold text-emerald-600 font-mono-num mt-1">${m.auto_approval_rate_pct}%</div>
      <div class="text-[11px] text-slate-500 mt-1">${m.auto_approved_count} clean • ${m.flagged_count} flagged • ${m.rejected_count} rejected</div>
    </div>
    <div class="bg-white rounded-2xl border border-slate-200 p-4 shadow-sm">
      <div class="text-xs font-semibold text-slate-500">Spend Protected (Flagged / Blocked)</div>
      <div class="text-2xl font-bold text-indigo-700 font-mono-num mt-1">${formatTotals(m.value_protected_by_currency)}</div>
      <div class="text-[11px] text-slate-500 mt-1">Overruns, price hikes & duplicate catches</div>
    </div>
    <div class="bg-white rounded-2xl border border-slate-200 p-4 shadow-sm">
      <div class="text-xs font-semibold text-slate-500">Average End-to-End Speed</div>
      <div class="text-2xl font-bold text-slate-900 font-mono-num mt-1">${(m.avg_processing_ms / 1000).toFixed(2)}s</div>
      <div class="text-[11px] text-slate-500 mt-1">vs. ~12 min manual AP review</div>
    </div>
  `;

  const tbody = document.getElementById("dashboard-table-body");
  if (!data.runs.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="py-10 text-center text-slate-400">No runs match the current filter.</td></tr>`;
    return;
  }

  tbody.innerHTML = data.runs
    .map(
      (r) => `
    <tr class="hover:bg-slate-50 transition cursor-pointer" onclick="openAuditDrawer('${r.run_id}')">
      <td class="py-3 px-4">
        <div class="font-mono-num font-semibold text-slate-900">${r.run_id}</div>
        <div class="text-[11px] text-slate-400">${r.created_at.replace("T", " ").replace("Z", "")}</div>
      </td>
      <td class="py-3 px-4">
        <div class="font-semibold text-slate-800">${escapeHtml(r.vendor_name || "Unknown")}</div>
        <div class="text-[11px] text-slate-400">${escapeHtml(r.filename)} ${r.is_scanned ? "• Scanned" : ""}</div>
      </td>
      <td class="py-3 px-4 font-mono-num text-slate-700">${escapeHtml(r.invoice_number || "—")}</td>
      <td class="py-3 px-4 font-mono-num text-slate-700">${escapeHtml(r.po_number || "—")}</td>
      <td class="py-3 px-4 text-right font-mono-num font-semibold text-slate-900">${formatMoney(r.total_amount, r.currency)}</td>
      <td class="py-3 px-4 text-center font-mono-num">
        <span class="px-2 py-0.5 rounded text-[11px] font-semibold ${r.risk_score >= 50 ? "bg-rose-100 text-rose-700" : r.risk_score >= 20 ? "bg-amber-100 text-amber-800" : "bg-emerald-100 text-emerald-700"}">${r.risk_score}</span>
      </td>
      <td class="py-3 px-4">${statusPill(r.final_status)}</td>
      <td class="py-3 px-4 text-right">
        <button class="text-indigo-600 font-semibold hover:text-indigo-800">Inspect →</button>
      </td>
    </tr>
  `
    )
    .join("");
}

async function openAuditDrawer(runId) {
  const res = await fetch(`/api/runs/${encodeURIComponent(runId)}`);
  if (!res.ok) return;
  const run = await res.json();
  const d = run.decision_detail || {};

  document.getElementById("drawer-title").textContent = `${run.run_id} — ${run.vendor_name}`;
  document.getElementById("drawer-subtitle").textContent = `${run.filename} • Processed ${run.created_at} • ${run.extraction_engine || ""}`;

  document.getElementById("drawer-body").innerHTML = `
    <div class="flex flex-wrap items-center justify-between gap-2">
      ${statusPill(run.final_status)}
      <div class="flex items-center gap-3 text-xs">
        <span class="font-mono-num text-slate-600">Amount: <strong>${formatMoney(run.total_amount, run.currency)}</strong></span>
        ${run.file_path ? `<a href="/api/runs/${encodeURIComponent(run.run_id)}/pdf" target="_blank" class="text-indigo-600 font-semibold hover:underline">View Original PDF ↗</a>` : ""}
      </div>
    </div>
    <div class="p-4 rounded-xl bg-slate-50 border border-slate-200 space-y-2">
      <div class="text-xs font-bold text-slate-900">${escapeHtml(d.headline || "")}</div>
      <p class="text-xs text-slate-700 whitespace-pre-line leading-relaxed">${escapeHtml(d.plain_english_reasoning || "")}</p>
      <div class="text-xs text-slate-600 pt-1 border-t border-slate-200"><strong>Recommended Action:</strong> ${escapeHtml(d.recommended_action || "")}</div>
    </div>
    ${
      run.human_override
        ? `<div class="p-3.5 rounded-xl bg-indigo-50 border border-indigo-200 text-xs text-indigo-950">
            <strong>Human Reviewer Override:</strong> ${run.human_override.action.replace(/_/g, " ")} by ${escapeHtml(run.human_override.reviewer_name)} (${run.human_override.timestamp})
            ${run.human_override.note ? `<div class="mt-1">Note: "${escapeHtml(run.human_override.note)}"</div>` : ""}
           </div>`
        : ""
    }
    <div>
      <h4 class="text-xs font-bold text-slate-900 uppercase tracking-wide mb-2">Policy & Compliance Audit Trail</h4>
      <div class="space-y-2">${(run.rules || []).map(renderRuleRow).join("")}</div>
    </div>
    ${
      d.vendor_email_body
        ? `<div>
            <h4 class="text-xs font-bold text-slate-900 uppercase tracking-wide mb-2">Drafted Vendor Email</h4>
            <div class="p-4 rounded-xl bg-slate-50 border border-slate-200 text-xs">
              <div class="font-semibold text-slate-900 mb-2">Subject: ${escapeHtml(d.vendor_email_subject || "")}</div>
              <pre class="whitespace-pre-wrap font-sans text-slate-700 leading-relaxed">${escapeHtml(d.vendor_email_body)}</pre>
            </div>
           </div>`
        : ""
    }
  `;
  document.getElementById("audit-drawer-overlay").classList.remove("hidden");
}

function closeAuditDrawer() { document.getElementById("audit-drawer-overlay").classList.add("hidden"); }

async function loadMasterData() {
  const res = await fetch("/api/master-data");
  const data = await res.json();

  document.getElementById("master-po-body").innerHTML = (data.purchase_orders || [])
    .map((po) => {
      const pct = Math.min(100, po.utilization_pct);
      const statusBadge =
        po.status === "CLOSED" || po.status === "CANCELLED"
          ? "bg-slate-100 text-slate-700"
          : po.status === "PARTIALLY_INVOICED"
          ? "bg-indigo-50 text-indigo-700"
          : "bg-emerald-50 text-emerald-700";
      return `
      <tr>
        <td class="py-3 px-4 font-mono-num font-bold text-slate-900">${po.po_number}</td>
        <td class="py-3 px-4 font-medium text-slate-800">${escapeHtml(po.vendor_name)}</td>
        <td class="py-3 px-4 text-slate-600">
          ${po.line_items.map((li) => `<div>• ${escapeHtml(li.description)} (${li.quantity} × ${formatMoney(li.unit_price, po.currency)})</div>`).join("")}
        </td>
        <td class="py-3 px-4 text-right font-mono-num font-semibold text-slate-900">${formatMoney(po.po_total, po.currency)}</td>
        <td class="py-3 px-4 text-right font-mono-num text-slate-700">${formatMoney(po.prior_invoiced, po.currency)}</td>
        <td class="py-3 px-4 text-right font-mono-num font-semibold text-emerald-700">${formatMoney(po.remaining_balance, po.currency)}</td>
        <td class="py-3 px-4">
          <div class="flex items-center gap-2">
            <div class="flex-1 h-2 bg-slate-100 rounded-full overflow-hidden">
              <div style="width:${pct}%" class="h-full ${pct >= 100 ? "bg-slate-600" : "bg-indigo-600"}"></div>
            </div>
            <span class="font-mono-num text-[11px] text-slate-600 w-10 text-right">${po.utilization_pct}%</span>
          </div>
        </td>
        <td class="py-3 px-4"><span class="px-2 py-0.5 rounded-full text-[10px] font-bold ${statusBadge}">${po.status}</span>${
          po.status === "OPEN" && !po.prior_invoiced
            ? `<button onclick="cancelPo('${po.po_number}')" class="block mt-1 text-[11px] font-semibold text-slate-500 hover:text-slate-900 underline">Cancel PO</button>`
            : ""
        }</td>
      </tr>`;
    })
    .join("");

  document.getElementById("master-vendors-list").innerHTML = (data.vendors || [])
    .map(
      (v) => `
    <div class="p-4 flex items-center justify-between gap-3">
      <div>
        <div class="text-xs font-bold text-slate-900">${escapeHtml(v.name)}</div>
        <div class="text-[11px] text-slate-500 font-mono-num mt-0.5">${v.vendor_id} • Tax ID: ${escapeHtml(v.tax_id || "—")} • ${escapeHtml(v.payment_terms)}</div>
        <div class="text-[11px] text-slate-400">${escapeHtml(v.email || "No billing email")}</div>
      </div>
      <div class="flex flex-col items-end gap-1.5 shrink-0">
        <span class="px-2 py-0.5 rounded-full text-[10px] font-bold border ${v.status === "ACTIVE" ? "bg-emerald-50 text-emerald-700 border-emerald-200" : "bg-slate-100 text-slate-600 border-slate-200"}">${v.status}</span>
        <button onclick="setVendorStatus('${v.vendor_id}', '${v.status === "ACTIVE" ? "INACTIVE" : "ACTIVE"}')"
          class="text-[11px] font-semibold text-slate-500 hover:text-slate-900 underline">${v.status === "ACTIVE" ? "Deactivate" : "Reactivate"}</button>
      </div>
    </div>
  `
    )
    .join("");

  document.getElementById("master-assumptions-list").innerHTML = (data.assumptions || [])
    .map(
      (a) => `
    <div class="p-4">
      <div class="flex items-center justify-between gap-2">
        <span class="text-xs font-bold text-slate-900">${escapeHtml(a.rule)}</span>
        <span class="font-mono-num text-[11px] font-semibold px-2 py-0.5 rounded bg-indigo-50 text-indigo-700">${escapeHtml(a.setting)}</span>
      </div>
      <p class="text-xs text-slate-600 mt-1 leading-relaxed">${escapeHtml(a.rationale)}</p>
    </div>
  `
    )
    .join("");
}

function statusPill(status) {
  const styles = {
    AUTO_APPROVED: "bg-emerald-100 text-emerald-800 border-emerald-200",
    APPROVED_BY_HUMAN: "bg-teal-100 text-teal-800 border-teal-200",
    FLAGGED_FOR_REVIEW: "bg-amber-100 text-amber-800 border-amber-200",
    REJECTED: "bg-rose-100 text-rose-800 border-rose-200",
    REJECTED_BY_HUMAN: "bg-rose-100 text-rose-800 border-rose-200",
  }[status] || "bg-slate-100 text-slate-700 border-slate-200";
  return `<span class="inline-flex items-center px-2.5 py-0.5 rounded-full text-[10px] font-bold border ${styles}">${(status || "").replace(/_/g, " ")}</span>`;
}

const CURRENCY_SYMBOLS = { USD: "$", INR: "₹", EUR: "€", GBP: "£" };

function formatMoney(val, currency = "USD") {
  if (val === null || val === undefined || isNaN(Number(val))) return "—";
  const code = currency || "USD";
  const prefix = CURRENCY_SYMBOLS[code] || `${escapeHtml(code)} `;
  return prefix + Number(val).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function formatTotals(byCurrency) {
  const entries = Object.entries(byCurrency || {}).filter(([, v]) => v);
  return entries.length ? entries.map(([code, v]) => formatMoney(v, code)).join(" + ") : formatMoney(0);
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
