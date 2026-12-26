const $ = (id) => document.getElementById(id);
const REFRESH_MS = 5000;

const state = {
  data: null,
  loading: false,
  printing: false,
  toastTimer: null,
};

function toast(message, kind = "ok") {
  const el = $("toast");
  el.textContent = message;
  el.className = `toast ${kind}`;
  el.classList.remove("hidden");
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => el.classList.add("hidden"), 4200);
}

function fmtTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const ss = String(d.getSeconds()).padStart(2, "0");
  return sameDay
    ? `${hh}:${mm}:${ss}`
    : `${String(d.getDate()).padStart(2, "0")}/${String(d.getMonth() + 1).padStart(2, "0")} ${hh}:${mm}`;
}

function fmtNumber(n) {
  if (n === null || n === undefined) return "—";
  return Number(n).toLocaleString("en-US");
}

function fmtPct(n) {
  if (n === null || n === undefined) return "—";
  return `${Math.round(n)} %`;
}

function setText(id, value) {
  const el = $(id);
  if (el) el.textContent = value ?? "—";
}

function supplyClass(pct) {
  if (pct === null || pct === undefined) return "";
  if (pct <= 10) return "bad";
  if (pct <= 25) return "warn";
  return "";
}

function summaryState(data) {
  const p = data.printer || {};
  if (!data.ok) return "Offline";
  if (p.state_text && p.state_text !== "Unknown") return p.state_text;
  return "Online";
}

function renderStatus(data) {
  state.data = data;
  const ok = !!data.ok;
  const p = data.printer || {};
  const net = data.network || {};
  const toner = data.toner;
  const events = data.events || [];

  const pill = $("status-pill");
  pill.className = `pill ${ok ? "pill-ok" : "pill-bad"}`;
  $("status-pill-text").textContent = ok ? summaryState(data) : "Offline";

  const banner = $("offline-banner");
  if (ok) {
    banner.classList.add("hidden");
  } else {
    banner.classList.remove("hidden");
    const detail = p.snmp_error || p.ipp_error || "Check that the printer is on and on the same network.";
    $("offline-detail").textContent = `Detalle: ${detail}`;
  }

  const title = summaryState(data);
  setText("state-title", title);
  const msg = p.state_message || (ok ? "Printer available" : "Could not query the printer");
  setText("state-message", msg);
  setText("ip-value", net.ip || p.ip || "—");
  setText(
    "latency",
    p.latency_ms !== null && p.latency_ms !== undefined
      ? `TCP 9100 latency: ${p.latency_ms} ms`
      : "Latency: no response on 9100"
  );

  const chips = $("reasons-chips");
  chips.replaceChildren();
  const reasons = p.state_reasons || [];
  if (ok && reasons.length === 0) {
    const c = document.createElement("span");
    c.className = "chip";
    c.textContent = "No alerts";
    chips.appendChild(c);
  } else {
    for (const reason of reasons) {
      const c = document.createElement("span");
      const lower = String(reason).toLowerCase();
      c.className = "chip " + (/error|jam|empty|door|toner/.test(lower) ? "warn" : "");
      c.textContent = reason;
      chips.appendChild(c);
    }
  }

  // Toner
  if (toner && toner.percent !== null && toner.percent !== undefined) {
    const pct = Math.max(0, Math.min(100, Number(toner.percent)));
    const cls = supplyClass(pct);
    const color = cls === "bad" ? "var(--bad)" : cls === "warn" ? "var(--warn)" : "var(--ok)";
    const ring = $("toner-ring");
    ring.style.setProperty("--pct", pct.toFixed(0));
    ring.style.setProperty("--ring-color", color);
    setText("toner-pct", `${Math.round(pct)}%`);
    const badge = $("toner-badge");
    badge.textContent = cls === "bad" ? "Critical" : cls === "warn" ? "Low" : "Normal";
    badge.className = `badge ${cls}`;
    setText(
      "toner-fraction",
      toner.level !== null && toner.level !== undefined && toner.max
        ? `${toner.level} / ${toner.max}`
        : fmtPct(pct)
    );
    const bar = $("toner-bar");
    bar.style.width = `${pct}%`;
    bar.className = `progress-fill ${cls}`;
    setText("toner-model", toner.model || "Not reported");
    setText("toner-vendor", toner.vendor || "—");
    setText("toner-serial", toner.serial || "—");
  } else {
    const ring = $("toner-ring");
    ring.style.setProperty("--pct", 0);
    setText("toner-pct", "—");
    setText("toner-badge", "No data");
    $("toner-badge").className = "badge badge-muted";
    setText("toner-fraction", "—");
    setText("toner-model", "Not reported");
    setText("toner-vendor", "—");
    setText("toner-serial", "—");
    $("toner-bar").style.width = "0%";
  }

  // Other supplies
  const other = $("other-supplies");
  other.replaceChildren();
  for (const s of data.other_supplies || []) {
    const row = document.createElement("div");
    row.className = "supply-row";
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = s.name || "Consumible";
    const pct = document.createElement("span");
    pct.className = "pct";
    pct.textContent = s.percent !== null && s.percent !== undefined ? `${s.percent.toFixed(1)}%` : "—";
    const prog = document.createElement("div");
    prog.className = "progress";
    const fill = document.createElement("div");
    fill.className = `progress-fill ${supplyClass(s.percent)}`;
    fill.style.width = `${Math.max(0, Math.min(100, s.percent || 0))}%`;
    prog.appendChild(fill);
    row.append(name, pct, prog);
    other.appendChild(row);
  }
  if (!other.children.length) {
    const empty = document.createElement("p");
    empty.className = "muted small";
    empty.textContent = "No additional supplies reported over SNMP.";
    other.appendChild(empty);
  }

  // Device details
  setText("kv-model", p.model || "—");
  setText("kv-serial", p.serial || "—");
  const fw = p.firmware ? `${p.firmware}${p.firmware_date ? ` · ${p.firmware_date}` : ""}` : "—";
  setText("kv-firmware", fw);
  const eng = p.engine ? `${p.engine}${p.engine_date ? ` · ${p.engine_date}` : ""}` : "—";
  setText("kv-engine", eng);
  const nic = p.nic ? `${p.nic}${p.nic_model ? ` (${p.nic_model})` : ""}` : "—";
  setText("kv-nic", nic);
  setText("kv-hostname", p.hostname || "—");
  setText("kv-mac", p.mac || "—");

  // Metrics
  setText("metric-pages", p.page_count !== null && p.page_count !== undefined ? fmtNumber(p.page_count) : "—");
  setText("metric-queued", p.queued_jobs !== null && p.queued_jobs !== undefined ? fmtNumber(p.queued_jobs) : "—");
  setText("metric-uptime", p.uptime || "—");

  // Network
  setText("net-ipp", net.ipp_uri || "—");
  setText("net-raw", net.raw_uri || "—");
  const mdns = net.mdns || (p.hostname ? `${p.hostname.toLowerCase()}.local` : "—");
  setText("net-mdns", mdns);
  const formats = p.formats && p.formats.length ? p.formats.join(", ") : "—";
  setText("net-formats", formats);
  const sync = $("sync-thru-link");
  sync.href = net.sync_thru || `http://${p.ip || "192.168.1.50"}/sws/index.html`;
  const cups = $("cups-link");
  cups.href = `http://${location.hostname || "localhost"}:631/printers`;

  // Eventos
  const list = $("events-list");
  list.replaceChildren();
  for (const ev of events.slice(0, 20)) {
    const li = document.createElement("li");
    li.className = ev.level || "info";
    const marker = document.createElement("span");
    marker.className = "marker";
    const body = document.createElement("div");
    const t = document.createElement("div");
    t.className = "event-title";
    t.textContent = ev.title || "Evento";
    const d = document.createElement("div");
    d.className = "event-detail";
    d.textContent = ev.detail || "";
    body.append(t, d);
    const time = document.createElement("time");
    time.textContent = fmtTime(ev.time);
    time.dateTime = ev.time || "";
    li.append(marker, body, time);
    list.appendChild(li);
  }
  if (!events.length) {
    const li = document.createElement("li");
    const d = document.createElement("div");
    d.className = "event-detail";
    d.textContent = "No events yet.";
    li.appendChild(d);
    list.appendChild(li);
  }
  setText("events-count", String(events.length));
  setText("last-update", fmtTime(data.timestamp));
}

function renderNetworkError(err) {
  const pill = $("status-pill");
  pill.className = "pill pill-bad";
  $("status-pill-text").textContent = "Panel offline";
  $("offline-banner").classList.remove("hidden");
  $("offline-detail").textContent = `Could not reach the panel server: ${err.message || err}`;
  setText("last-update", fmtTime(new Date().toISOString()));
}

async function fetchStatus(force = false) {
  if (state.loading) return;
  state.loading = true;
  const btn = $("refresh-btn");
  btn.disabled = true;
  btn.classList.add("spinning");
  try {
    const res = await fetch(`/api/status?ts=${Date.now()}`, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderStatus(data);
  } catch (err) {
    renderNetworkError(err);
  } finally {
    state.loading = false;
    btn.disabled = false;
    btn.classList.remove("spinning");
  }
}

async function sendTestPage() {
  if (state.printing) return;
  state.printing = true;
  const btn = $("test-print-btn");
  const label = btn.querySelector("span") || btn;
  const oldLabel = label.textContent;
  btn.disabled = true;
  label.textContent = "Sending page…";
  try {
    const res = await fetch("/api/test-page", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || `Error HTTP ${res.status}`);
    toast(`Test page sent: ${data.bytes} bytes in ${data.elapsed_ms} ms. Check the printer.`, "ok");
    fetchStatus(true);
  } catch (err) {
    toast(`Could not send test page: ${err.message || err}`, "bad");
  } finally {
    state.printing = false;
    btn.disabled = false;
    label.textContent = oldLabel;
  }
}

async function copyFrom(elementId) {
  const el = $(elementId);
  const text = el ? el.textContent.trim() : "";
  if (!text || text === "—") return;
  try {
    await navigator.clipboard.writeText(text);
    toast(`Copied: ${text}`, "ok");
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      toast(`Copied: ${text}`, "ok");
    } catch {
      toast("Could not copy to clipboard", "bad");
    }
    ta.remove();
  }
}

function init() {
  $("refresh-btn").addEventListener("click", () => fetchStatus(true));
  $("test-print-btn").addEventListener("click", sendTestPage);
  $("copy-ip").addEventListener("click", () => copyFrom("ip-value"));
  document.querySelectorAll("[data-copy]").forEach((btn) => {
    btn.addEventListener("click", () => copyFrom(btn.dataset.copy));
  });

  initWifiControls();
  fetchStatus(true);
  fetchWifiStatus();
  setInterval(() => {
    if (!document.hidden) fetchStatus(false);
  }, REFRESH_MS);
  setInterval(() => {
    if (!document.hidden && !wifiState.busy) fetchWifiStatus();
  }, 10000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      fetchStatus(false);
      if (!wifiState.busy) fetchWifiStatus();
    }
  });
}

const wifiState = {
  status: null,
  networks: [],
  busy: false,
  selectedSsid: null,
};

const SECURITY_ALIASES = {
  wpa2: "WPA2",
  "wpa2-psk": "WPA2",
  wpa: "WPA",
  "wpa-psk": "WPA",
  wep: "WEP",
  none: "None",
  "": "None",
};

function updateWifiButtons() {
  const available = !!(wifiState.status && wifiState.status.usb_present);
  const busy = wifiState.busy;
  for (const id of ["wifi-scan-btn", "wps-start-btn", "wps-cancel-btn", "wifi-apply-btn", "usb-test-page-btn"]) {
    const el = $(id);
    if (el) el.disabled = busy || !available;
  }
  const sec = $("wifi-security").value;
  const pw = $("wifi-password");
  if (pw) {
    pw.disabled = sec === "None";
    pw.placeholder = sec === "None" ? "Not required for open network" : "Network key";
  }
}

function renderWifiStatus(res) {
  wifiState.status = res;
  const pill = $("usb-wifi-pill");
  const pillText = $("usb-wifi-pill-text");
  const hint = $("wifi-usb-hint");
  if (res.ok) {
    pill.className = "pill pill-ok";
    pillText.textContent = "USB connected";
    hint.classList.add("hidden");
  } else if (res.usb_present) {
    pill.className = "pill pill-muted";
    pillText.textContent = "USB present · no response";
    hint.textContent = res.error || "The printer is connected over USB but did not respond.";
    hint.classList.remove("hidden");
  } else {
    pill.className = "pill pill-muted";
    pillText.textContent = "USB not detected";
    hint.textContent =
      res.error ||
      "Connect the ML-2165W to this Mac with a USB cable to configure Wi‑Fi from here.";
    hint.classList.remove("hidden");
  }

  const st = res.status || {};
  const linkEl = $("wifi-link");
  const link = st.link_status || "—";
  linkEl.textContent = link;
  linkEl.className = st.connected ? "ok" : (st.link_status ? "bad" : "");
  setText("wifi-current-ssid", st.ssid || "—");
  setText("wifi-current-ip", st.ip || "—");
  setText("wifi-current-quality", st.link_quality || "—");
  setText("wifi-current-channel", st.channel || "—");
  const direct = st.wifi_direct;
  setText(
    "wifi-current-direct",
    direct
      ? direct.enabled
        ? `ON · ${direct.ssid || "—"}`
        : "OFF"
      : "—"
  );
  updateWifiButtons();
}

async function fetchWifiStatus() {
  try {
    const res = await fetch(`/api/wifi/status?ts=${Date.now()}`, { cache: "no-store" });
    const data = await res.json();
    renderWifiStatus(data);
  } catch (err) {
    $("usb-wifi-pill").className = "pill pill-bad";
    setText("usb-wifi-pill-text", "Panel offline");
    const hint = $("wifi-usb-hint");
    hint.textContent = `Could not query USB status: ${err.message || err}`;
    hint.classList.remove("hidden");
    updateWifiButtons();
  }
}

function securityBadgeClass(sec) {
  const s = String(sec || "").toLowerCase();
  if (s === "none" || s === "") return "badge badge-muted";
  if (s === "wep") return "badge warn";
  return "badge";
}

function renderNetworks(networks) {
  wifiState.networks = networks || [];
  const count = $("wifi-scan-count");
  count.textContent = networks && networks.length ? `${networks.length} redes` : "0 redes";
  count.className = `badge ${networks && networks.length ? "" : "badge-muted"}`;
  const list = $("wifi-networks");
  list.replaceChildren();
  if (!networks || !networks.length) {
    const p = document.createElement("p");
    p.className = "muted small";
    p.textContent = "No networks found. Move the printer closer to the router or scan again.";
    list.appendChild(p);
    return;
  }
  for (const net of networks) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "net-btn" + (wifiState.selectedSsid === net.ssid ? " selected" : "");
    const main = document.createElement("span");
    main.className = "net-main";
    const ssid = document.createElement("span");
    ssid.className = "net-ssid";
    ssid.textContent = net.ssid;
    const meta = document.createElement("span");
    meta.className = "net-meta";
    meta.textContent = `${net.opmode || "—"} · Channel ${net.channel || "—"} · ${net.link_quality || "—"}`;
    main.append(ssid, meta);
    const badges = document.createElement("span");
    badges.className = "net-badges";
    const secBadge = document.createElement("span");
    secBadge.className = securityBadgeClass(net.security);
    secBadge.textContent = `${net.security || "?"}${net.encryption ? ` · ${net.encryption}` : ""}`;
    badges.appendChild(secBadge);
    btn.append(main, badges);
    btn.addEventListener("click", () => {
      wifiState.selectedSsid = net.ssid;
      document.querySelectorAll(".net-btn").forEach((b) => b.classList.remove("selected"));
      btn.classList.add("selected");
      $("wifi-ssid").value = net.ssid;
      const sec = SECURITY_ALIASES[String(net.security || "").toLowerCase()] || "WPA2";
      $("wifi-security").value = sec;
      const encSel = $("wifi-encryption");
      const enc = net.encryption || (sec === "None" ? "None" : "AES");
      if (![...encSel.options].some((o) => o.value === enc)) {
        const opt = document.createElement("option");
        opt.value = enc;
        opt.textContent = enc;
        encSel.appendChild(opt);
      }
      encSel.value = enc;
      $("wifi-channel").value = net.channel || "";
      $("wifi-password").value = "";
      updateWifiButtons();
      $("wifi-password").focus();
      updateWifiButtons();
      if (sec === "None") toast(`Open network selected: ${net.ssid}`, "ok");
    });
    list.appendChild(btn);
  }
}

async function runWifiScan() {
  if (wifiState.busy) return;
  wifiState.busy = true;
  updateWifiButtons();
  const btn = $("wifi-scan-btn");
  const label = btn.querySelector("span") || btn;
  const oldLabel = label.textContent;
  label.textContent = "Scanning…";
  try {
    const res = await fetch("/api/wifi/scan", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || `Error HTTP ${res.status}`);
    renderNetworks(data.networks || []);
    toast(`Scan complete: ${(data.networks || []).length} networks found.`, "ok");
  } catch (err) {
    toast(`Could not scan: ${err.message || err}`, "bad");
  } finally {
    wifiState.busy = false;
    label.textContent = oldLabel;
    updateWifiButtons();
  }
}

async function runWifiConfigure(e) {
  e.preventDefault();
  if (!wifiState.status || !wifiState.status.usb_present) {
    toast("Connect the printer over USB to apply the Wi‑Fi configuration.", "bad");
    return;
  }
  if (wifiState.busy) return;
  const ssid = $("wifi-ssid").value.trim();
  const security = $("wifi-security").value;
  const password = $("wifi-password").value;
  const ipMode = $("wifi-ipmode").value;
  if (!ssid) {
    toast("Enter or select an SSID.", "bad");
    $("wifi-ssid").focus();
    return;
  }
  if ((security === "WPA2" || security === "WPA" || security === "WEP") && !password) {
    toast("Wi‑Fi password is missing.", "bad");
    $("wifi-password").focus();
    return;
  }
  const params = {
    ssid,
    security,
    encryption: $("wifi-encryption").value,
    channel: $("wifi-channel").value.trim(),
    password,
    ip_mode: ipMode,
    ip: $("wifi-ip").value.trim(),
    subnet: $("wifi-subnet").value.trim(),
    gateway: $("wifi-gateway").value.trim(),
  };
  if (ipMode === "Static" && (!params.ip || !params.subnet || !params.gateway)) {
    toast("Complete IP, netmask and gateway for static mode.", "bad");
    return;
  }
  wifiState.busy = true;
  updateWifiButtons();
  const btn = $("wifi-apply-btn");
  const label = btn.querySelector("span") || btn;
  const oldLabel = label.textContent;
  label.textContent = "Applying…";
  try {
    const res = await fetch("/api/wifi/configure", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || `Error HTTP ${res.status}`);
    toast(`Configuration sent to the printer (SSID: ${ssid}). Waiting for it to reconnect…`, "ok");
    $("wifi-password").value = "";
    fetchStatus(true);
    setTimeout(() => { if (!wifiState.busy) fetchWifiStatus(); }, 4000);
    setTimeout(() => { fetchStatus(true); if (!wifiState.busy) fetchWifiStatus(); }, 10000);
  } catch (err) {
    toast(`Could not configure: ${err.message || err}`, "bad");
  } finally {
    wifiState.busy = false;
    label.textContent = oldLabel;
    updateWifiButtons();
  }
}

async function runWps(action) {
  if (wifiState.busy) return;
  wifiState.busy = true;
  updateWifiButtons();
  try {
    const res = await fetch("/api/wifi/wps", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || `Error HTTP ${res.status}`);
    if (action === "cancel") {
      toast("WPS cancelled.", "ok");
    } else {
      toast("WPS started. Press the router WPS button NOW (you have ~2 minutes).", "ok");
      setTimeout(() => { if (!wifiState.busy) fetchWifiStatus(); }, 3000);
    }
  } catch (err) {
    toast(`WPS failed: ${err.message || err}`, "bad");
  } finally {
    wifiState.busy = false;
    updateWifiButtons();
  }
}

async function sendUsbTestPage() {
  if (wifiState.busy) return;
  wifiState.busy = true;
  updateWifiButtons();
  const btn = $("usb-test-page-btn");
  const oldText = btn.textContent;
  btn.textContent = "Sending…";
  try {
    const res = await fetch("/api/usb/test-page", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || `Error HTTP ${res.status}`);
    toast(`Test page sent over USB (${data.bytes} bytes, ${data.elapsed_ms} ms).`, "ok");
    setTimeout(() => fetchStatus(true), 1500);
  } catch (err) {
    toast(`USB test failed: ${err.message || err}`, "bad");
  } finally {
    wifiState.busy = false;
    btn.textContent = oldText;
    updateWifiButtons();
  }
}

function initWifiControls() {
  $("wifi-scan-btn").addEventListener("click", runWifiScan);
  $("wifi-form").addEventListener("submit", runWifiConfigure);
  $("wps-start-btn").addEventListener("click", () => runWps("start"));
  $("wps-cancel-btn").addEventListener("click", () => runWps("cancel"));
  $("usb-test-page-btn").addEventListener("click", sendUsbTestPage);
  $("wifi-security").addEventListener("change", () => {
    const sec = $("wifi-security").value;
    const defaults = { WPA2: "AES", WPA: "TKIP", WEP: "WEP128", None: "None" };
    const enc = defaults[sec] || "AES";
    const sel = $("wifi-encryption");
    if ([...sel.options].some((o) => o.value === enc)) sel.value = enc;
    updateWifiButtons();
  });
  $("wifi-ipmode").addEventListener("change", () => {
    const isStatic = $("wifi-ipmode").value === "Static";
    for (const id of ["wifi-ip-label", "wifi-subnet-label", "wifi-gateway-label"]) {
      $(id).classList.toggle("hidden", !isStatic);
    }
  });
  $("wifi-toggle-pw").addEventListener("click", () => {
    const inp = $("wifi-password");
    const show = inp.type === "password";
    inp.type = show ? "text" : "password";
    $("wifi-toggle-pw").textContent = show ? "Ocultar" : "Mostrar";
  });
  updateWifiButtons();
}

document.addEventListener("DOMContentLoaded", init);
