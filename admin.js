(() => {
  const API = (window.PCR_CONFIG && window.PCR_CONFIG.API_BASE) || "";
  const TOKEN_KEY = "openporch_admin_token";
  const state = { token: localStorage.getItem(TOKEN_KEY) || "", tab: "add", houses: [], pending: [], apps: [], threads: [], activeThread: null, chatTimer: null, promptTemplate: "", copyTimer: null };

  const $ = (id) => document.getElementById(id);
  const HOUSE_FIELDS = ["title", "address", "city", "state", "zip_code", "neighborhood", "rent_price", "deposit", "beds", "baths", "sqft", "property_type", "year_built", "available_date", "pet_policy", "parking", "lease_term", "description", "amenities", "zillow_url", "virtual_tour_url", "ai_notes"];

  function escapeHtml(value) {
    return String(value || "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  }
  function photoUrl(path) {
    if (!path) return "";
    if (path.startsWith("http")) return path;
    return API + path;
  }
  async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (!(options.body instanceof FormData)) headers["Content-Type"] = "application/json";
    if (state.token) headers.Authorization = "Bearer " + state.token;
    const res = await fetch(API + path, { ...options, headers });
    const data = await res.json().catch(() => ({}));
    if (res.status === 401) {
      logout();
      throw new Error("Please sign in again.");
    }
    if (!res.ok) {
      const details = [];
      (data.errors || []).forEach((item) => {
        details.push(typeof item === "string" ? item : (item.error || JSON.stringify(item)));
      });
      ((data.diagnostics && data.diagnostics.errors) || []).forEach((item) => details.push(item));
      const extra = details.filter(Boolean).slice(0, 6).join(" ");
      throw new Error([data.error || "Request failed", extra].filter(Boolean).join(" "));
    }
    return data;
  }

  function showImportNotes(data) {
    const notes = $("import-notes");
    const items = [];
    (data.warnings || []).forEach((item) => items.push(item));
    (data.errors || []).forEach((item) => items.push(typeof item === "string" ? item : (item.error || "")));
    ((data.diagnostics && data.diagnostics.warnings) || []).forEach((item) => items.push(item));
    const unique = [...new Set(items.filter(Boolean))];
    notes.hidden = !unique.length;
    notes.innerHTML = unique.map((item) => `<li>${escapeHtml(item)}</li>`).join("");
  }

  function showApp(loggedIn) {
    $("login-screen").hidden = loggedIn;
    $("app-shell").hidden = !loggedIn;
  }

  function logout() {
    state.token = "";
    localStorage.removeItem(TOKEN_KEY);
    showApp(false);
    if (state.chatTimer) clearInterval(state.chatTimer);
  }

  function setBadge(id, count) {
    const node = $(id);
    node.hidden = !count;
    node.textContent = String(count);
  }

  async function refreshStats() {
    const stats = await api("/api/admin/stats");
    setBadge("badge-pending", stats.pending);
    setBadge("badge-apps", stats.new_applications);
    setBadge("badge-chat", stats.unread_chats);
  }

  function switchTab(tab) {
    state.tab = tab;
    document.querySelectorAll(".tab[data-tab]").forEach((btn) => {
      btn.setAttribute("aria-current", btn.getAttribute("data-tab") === tab ? "page" : "false");
    });
    document.querySelectorAll(".panel").forEach((panel) => { panel.hidden = true; });
    $("panel-" + tab).hidden = false;
    $("sidebar").classList.remove("open");
    if (tab === "pending") loadPending();
    if (tab === "houses") loadHouses();
    if (tab === "applications") loadApps();
    if (tab === "renters") loadRenters();
    if (tab === "chat") loadThreads();
    if (tab === "settings") loadSettings();
  }

  function fieldValue(house, field) {
    if (field === "amenities") return (house.amenities || []).join(", ");
    return house[field] == null ? "" : house[field];
  }

  function rentComparisonRows(house) {
    const rows = Array.isArray(house.rent_comparisons) ? house.rent_comparisons : [];
    if (!rows.length) {
      return `<p class="muted rent-compare-empty">No other-site rents yet. Add a website and monthly price if you want them to appear in Compare Rent.</p>`;
    }
    return rows.map((item, index) => rentComparisonRowHtml(item, index)).join("");
  }

  function rentComparisonRowHtml(item, index) {
    const source = item && item.source ? item.source : "";
    const price = item && item.price != null ? item.price : "";
    const url = item && item.url ? item.url : "";
    return `<div class="rent-compare-row" data-rent-row="${index}">
      <label class="field"><span>Website</span><input name="rent_source" value="${escapeHtml(source)}" placeholder="Zillow"></label>
      <label class="field"><span>Monthly rent</span><input name="rent_price_site" value="${escapeHtml(price)}" placeholder="3450"></label>
      <label class="field"><span>Listing URL (optional)</span><input name="rent_url" value="${escapeHtml(url)}" placeholder="https://"></label>
      <button class="btn btn-danger" type="button" data-remove-rent>Remove</button>
    </div>`;
  }

  function collectRentComparisons(form) {
    return [...form.querySelectorAll(".rent-compare-row")].map((row) => ({
      source: (row.querySelector('[name="rent_source"]') || {}).value || "",
      price: (row.querySelector('[name="rent_price_site"]') || {}).value || "",
      url: (row.querySelector('[name="rent_url"]') || {}).value || "",
    })).filter((item) => item.source.trim() && String(item.price).trim());
  }

  function editorHtml(house, pending) {
    const photos = house.photos || [];
    return `<article class="item" data-house="${house.id}">
      <div class="item-head">
        <label class="choice select-house">
          <input type="checkbox" data-select="${house.id}" data-select-group="${pending ? "pending" : "houses"}">
        </label>
        <div>
          <strong>${escapeHtml(house.title || house.address || "Untitled house")}</strong>
          <div class="muted">${escapeHtml([house.address, house.city, house.status].filter(Boolean).join(" · "))}</div>
          <div class="view-count">${Number(house.view_count || 0)} view${Number(house.view_count || 0) === 1 ? "" : "s"}</div>
          ${photos.length ? "" : `<div class="no-images-badge">No images found</div>`}
        </div>
        ${photos[0] ? `<img class="thumb" src="${photoUrl(photos[0].url)}" alt="">` : `<div class="thumb thumb-empty">No images found</div>`}
      </div>
      <form class="editor" data-edit="${house.id}">
        ${HOUSE_FIELDS.map((field) => {
          const full = ["description", "amenities", "ai_notes", "address"].includes(field) ? " full" : "";
          const tag = ["description", "ai_notes"].includes(field) ? "textarea" : "input";
          return `<label class="field${full}"><span>${field.replaceAll("_", " ")}</span>${
            tag === "textarea"
              ? `<textarea name="${field}">${escapeHtml(fieldValue(house, field))}</textarea>`
              : `<input name="${field}" value="${escapeHtml(fieldValue(house, field))}"${field === "virtual_tour_url" ? ' data-tour-url="' + house.id + '"' : ""}>`
          }</label>`;
        }).join("")}
        <label class="choice full tour-toggle">
          <input type="checkbox" name="virtual_tour_enabled" data-tour-toggle="${house.id}" ${house.has_virtual_tour ? "checked" : ""} ${house.virtual_tour_url ? "" : "disabled"}>
          Virtual tour available
        </label>
        <div class="full rent-compare-editor" data-rent-compare="${house.id}">
          <div class="photo-manager-head">
            <strong>Other website rent prices</strong>
            <span class="muted">Listed rents from Zillow, Redfin, Apartments.com, and other rental sites. These appear in Compare Rent on the public listing.</span>
          </div>
          <div class="rent-compare-rows" data-rent-rows="${house.id}">
            ${rentComparisonRows(house)}
          </div>
          <button class="btn btn-secondary" type="button" data-add-rent="${house.id}">Add rent comparison</button>
        </div>
        <div class="full photo-manager">
          <div class="photo-manager-head">
            <strong>Photos</strong>
            <span class="muted">Drag to rearrange, or use Move left / Move right. Position 1 is the cover photo.</span>
          </div>
          <div class="photos" data-photos="${house.id}">
            ${photos.map((photo, index) => `<div class="photo-tile${index === 0 ? " is-cover" : ""}" draggable="true" data-photo-tile="${photo.id}" data-house="${house.id}">
              <div class="photo-pos">${index === 0 ? "Cover · #1" : "#" + (index + 1)}</div>
              <img src="${photoUrl(photo.url)}" alt="">
              <div class="photo-actions">
                <button class="btn btn-secondary" type="button" data-move="${house.id}" data-photo="${photo.id}" data-dir="-1" ${index === 0 ? "disabled" : ""}>Move left</button>
                <button class="btn btn-secondary" type="button" data-move="${house.id}" data-photo="${photo.id}" data-dir="1" ${index === photos.length - 1 ? "disabled" : ""}>Move right</button>
                <button class="btn btn-secondary" type="button" data-cover="${house.id}" data-photo="${photo.id}">${index === 0 ? "Cover" : "Make Cover"}</button>
                <button class="btn btn-danger" type="button" data-delphoto="${house.id}" data-photo="${photo.id}">Remove</button>
              </div>
            </div>`).join("") || `<p class="muted">No photos yet. Upload files or paste image URLs below.</p>`}
          </div>
          <div class="photo-add">
            <label class="field"><span>Upload photos</span><input type="file" accept="image/*" multiple data-upload="${house.id}"></label>
            <label class="field"><span>Paste image URL(s), one per line</span><textarea data-url="${house.id}" placeholder="https://example.com/photo-1.jpg&#10;https://example.com/photo-2.jpg"></textarea></label>
            <button class="btn btn-secondary" type="button" data-addurl="${house.id}">Add photo URL(s)</button>
          </div>
        </div>
        <div class="full row">
          <button class="btn btn-primary" type="submit">Save changes</button>
          ${pending ? `
            <button class="btn btn-secondary" type="button" data-approve="${house.id}">Approve (unlisted)</button>
            <button class="btn btn-primary" type="button" data-publish="${house.id}">Approve & list publicly</button>
            <button class="btn btn-danger" type="button" data-discard="${house.id}">Discard</button>
          ` : `
            <button class="btn btn-secondary" type="button" data-toggle="${house.id}" data-status="${house.status}">${house.status === "public" ? "Delist" : "List Publicly"}</button>
            <button class="btn btn-secondary" type="button" data-share="${house.id}">Share Listing</button>
            <button class="btn btn-danger" type="button" data-delete="${house.id}">Delete</button>
          `}
        </div>
      </form>
    </article>`;
  }

  async function loadPending() {
    const data = await api("/api/admin/houses?status=pending");
    state.pending = data.houses || [];
    $("pending-list").innerHTML = state.pending.map((house) => editorHtml(house, true)).join("") || `<div class="card muted">No houses waiting for review.</div>`;
    await refreshStats();
  }

  async function loadHouses() {
    const q = $("house-search").value.trim();
    const status = $("house-status-filter").value;
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    const data = await api("/api/admin/houses?" + params.toString());
    state.houses = (data.houses || []).filter((house) => house.status !== "pending" && (!status || house.status === status));
    $("houses-list").innerHTML = state.houses.map((house) => editorHtml(house, false)).join("") || `<div class="card muted">No approved houses yet.</div>`;
  }

  async function loadApps() {
    const status = $("app-status-filter").value;
    const data = await api("/api/admin/applications" + (status ? "?status=" + encodeURIComponent(status) : ""));
    state.apps = data.applications || [];
    $("app-list").innerHTML = state.apps.map((item) => `<article class="item">
      <div class="item-head">
        <div>
          <strong>${escapeHtml(item.full_name)}</strong>
          <div class="muted">${escapeHtml(item.reference_id)} · ${escapeHtml(item.house_title || item.house_address || "No house selected")}</div>
        </div>
        <span class="muted">${escapeHtml(item.status)}</span>
      </div>
      <div>${escapeHtml(item.email)} · ${escapeHtml(item.phone)}</div>
      <div class="muted">Move-in ${escapeHtml(item.move_in_date || "n/a")} · ${escapeHtml(item.lease_term || "")} · Occupants ${item.occupants ?? "n/a"}</div>
      <div class="muted">Pets: ${escapeHtml(item.pets_details || "n/a")} · ${escapeHtml(item.employment || "")} · Income ${escapeHtml(item.monthly_income || "n/a")}</div>
      <div class="muted">${escapeHtml(item.current_address || "")}</div>
      <p>${escapeHtml(item.notes || "")}</p>
      <div class="row">
        <select data-app-status="${item.id}">
          ${["new", "reviewing", "approved", "declined"].map((status) => `<option ${item.status === status ? "selected" : ""}>${status}</option>`).join("")}
        </select>
        <input data-app-notes="${item.id}" value="${escapeHtml(item.admin_notes || "")}" placeholder="Admin notes">
        <button class="btn btn-primary" type="button" data-save-app="${item.id}">Save</button>
        <button class="btn btn-danger" type="button" data-del-app="${item.id}">Delete</button>
      </div>
    </article>`).join("") || `<div class="card muted">No applications yet.</div>`;
    await refreshStats();
  }

  async function loadThreads() {
    const data = await api("/api/admin/chat/threads");
    state.threads = data.threads || [];
    $("thread-list").innerHTML = state.threads.map((thread) => `<button class="thread-btn ${state.activeThread === thread.id ? "active" : ""}" type="button" data-thread="${thread.id}">
      <strong>${escapeHtml(thread.name || "Applicant")}</strong>
      <div class="muted">${escapeHtml(thread.house_title || thread.house_address || "General question")}</div>
      <div>${escapeHtml(thread.last_message || "No messages yet")}</div>
    </button>`).join("") || `<div class="muted">No conversations yet.</div>`;
    if (state.activeThread) await openThread(state.activeThread, false);
    await refreshStats();
  }

  async function openThread(id, mark) {
    state.activeThread = id;
    const data = await api("/api/admin/chat/threads/" + id);
    $("admin-messages").innerHTML = (data.thread.messages || []).map((msg) =>
      `<div class="bubble ${msg.sender}">${escapeHtml(msg.body)}</div>`
    ).join("") || `<p class="muted">No messages.</p>`;
    if (mark) loadThreads();
  }

  async function loadRenters() {
    const data = await api("/api/admin/renters");
    const renters = data.renters || [];
    $("renter-list").innerHTML = renters.map((item) => `<article class="item">
      <div class="item-head">
        <div>
          <strong>${escapeHtml(item.full_name)}</strong>
          <div class="muted">${escapeHtml(item.email)} · ${escapeHtml(item.phone || "No phone")}</div>
        </div>
        <span class="muted">${item.email_verified ? "Verified" : "Unverified"}</span>
      </div>
      <div class="muted">Move-in ${escapeHtml(item.move_in_date || "n/a")} · Joined ${escapeHtml((item.created_at || "").slice(0, 10))}</div>
    </article>`).join("") || `<div class="card muted">No registered renters yet.</div>`;
  }

  function checkedValue(form, name) {
    return form.elements[name] && form.elements[name].checked ? "1" : "0";
  }

  async function loadSettings() {
    const data = await api("/api/admin/settings");
    const settings = data.settings || {};
    const form = $("settings-form");
    Object.entries(settings).forEach(([key, value]) => {
      if (form.elements[key]) form.elements[key].value = value || "";
    });
    const discord = $("discord-form");
    discord.elements.discord_webhook_url.value = settings.discord_webhook_url || "";
    ["notify_visit", "notify_house_view", "notify_phone_view", "notify_application", "notify_signup"].forEach((key) => {
      discord.elements[key].checked = String(settings[key] ?? "1") !== "0";
    });
    const mode = settings.signup_verification_mode === "email" ? "email" : "robot";
    $("signup-mode-form").querySelectorAll('input[name="signup_verification_mode"]').forEach((input) => {
      input.checked = input.value === mode;
    });
    const showcase = settings.homepage_showcase_mode === "rotate_top_viewed" ? "rotate_top_viewed" : "standard";
    $("showcase-form").querySelectorAll('input[name="homepage_showcase_mode"]').forEach((input) => {
      input.checked = input.value === showcase;
    });
    const theme = settings.website_theme === "christmas" ? "christmas" : "default";
    $("theme-form").querySelectorAll('input[name="website_theme"]').forEach((input) => {
      input.checked = input.value === theme;
    });
    $("holiday-offer-form").elements.holiday_promo_banner.checked = String(settings.holiday_promo_banner ?? "1") !== "0";
  }

  function selectedIds(group) {
    return [...document.querySelectorAll(`[data-select-group="${group}"]:checked`)].map((input) => input.getAttribute("data-select"));
  }

  function setSelectAll(group, checked) {
    document.querySelectorAll(`[data-select-group="${group}"]`).forEach((input) => { input.checked = checked; });
  }

  async function saveHouse(form) {
    const id = form.getAttribute("data-edit");
    const payload = {};
    HOUSE_FIELDS.forEach((field) => {
      payload[field] = form.elements[field].value;
    });
    payload.amenities = payload.amenities.split(",").map((item) => item.trim()).filter(Boolean);
    payload.virtual_tour_enabled = Boolean(form.elements.virtual_tour_enabled && form.elements.virtual_tour_enabled.checked && payload.virtual_tour_url);
    payload.rent_comparisons = collectRentComparisons(form);
    await api("/api/admin/houses/" + id, { method: "PUT", body: JSON.stringify(payload) });
  }

  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("login-error").hidden = true;
    try {
      const res = await fetch(API + "/api/admin/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: $("login-password").value }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Login failed");
      state.token = data.token;
      localStorage.setItem(TOKEN_KEY, state.token);
      showApp(true);
      await refreshStats();
      await loadPromptTemplate().catch(() => {});
    } catch (err) {
      $("login-error").hidden = false;
      $("login-error").textContent = err.message;
    }
  });

  $("logout").addEventListener("click", logout);
  $("menu-btn").addEventListener("click", () => $("sidebar").classList.toggle("open"));
  document.querySelectorAll(".tab[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.getAttribute("data-tab")));
  });

  $("lookup-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("lookup-status").textContent = "Looking up address…";
    try {
      const data = await api("/api/admin/lookup", { method: "POST", body: JSON.stringify({ address: $("lookup-address").value.trim() }) });
      $("lookup-status").textContent = "Added to pending review. " + (data.image_status || ("Photos downloaded: " + data.photos_downloaded + ".")) + ((data.warnings || []).length ? " Warnings: " + data.warnings.join(" ") : "");
      await refreshStats();
    } catch (err) {
      $("lookup-status").textContent = err.message;
    }
  });

  $("batch-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const addresses = $("batch-addresses").value.split("\n").map((line) => line.trim()).filter(Boolean);
    $("batch-status").textContent = "Looking up " + addresses.length + " addresses…";
    try {
      const data = await api("/api/admin/lookup-batch", { method: "POST", body: JSON.stringify({ addresses }) });
      const failed = (data.results || []).filter((item) => !item.ok).map((item) => item.address + ": " + item.error);
      $("batch-status").textContent = data.succeeded + " succeeded, " + data.failed + " failed." + (failed.length ? " " + failed.join(" · ") : "");
      await refreshStats();
    } catch (err) {
      $("batch-status").textContent = err.message;
    }
  });

  function promptAddressValues() {
    return [...document.querySelectorAll(".prompt-address")].map((input) => input.value.trim()).filter(Boolean);
  }

  function fillPromptTemplate(addresses) {
    const template = state.promptTemplate || $("prompt-output").value || "";
    const lines = (addresses.length ? addresses : ["<Paste California Address 1 here>"]).map((address, index) => (index + 1) + ". " + address);
    const block = "[ADDRESSES_START]\n" + lines.join("\n") + "\n[ADDRESSES_END]";
    const start = template.lastIndexOf("[ADDRESSES_START]");
    const end = template.lastIndexOf("[ADDRESSES_END]");
    if (start >= 0 && end > start && template.slice(start, end).includes("\n")) {
      return (template.slice(0, start) + block + template.slice(end + "[ADDRESSES_END]".length)).trim();
    }
    return (template.trim() + "\n\n" + block).trim();
  }

  function renderPromptLive() {
    $("prompt-output").value = fillPromptTemplate(promptAddressValues());
  }

  function setAddressRows(addresses) {
    const list = $("prompt-address-list");
    const values = addresses.length ? addresses : [""];
    list.innerHTML = values.map((address, index) => `<div class="prompt-address-row">
      <label class="field"><span>Address ${index + 1}</span><input class="prompt-address" type="text" value="${escapeHtml(address)}" placeholder="123 Main St, Oakland, CA" autocomplete="street-address"></label>
      ${values.length > 1 ? `<button class="btn btn-secondary" type="button" data-remove-address="${index}">Remove</button>` : ""}
    </div>`).join("");
    $("prompt-addresses").value = values.filter(Boolean).join("\n");
    renderPromptLive();
  }

  async function loadPromptTemplate() {
    const data = await api("/api/admin/ai-prompt");
    state.promptTemplate = data.template || data.prompt || "";
    renderPromptLive();
  }

  $("prompt-add-address").addEventListener("click", () => {
    const addresses = [...document.querySelectorAll(".prompt-address")].map((input) => input.value);
    addresses.push("");
    setAddressRows(addresses);
    const inputs = document.querySelectorAll(".prompt-address");
    inputs[inputs.length - 1].focus();
  });
  $("prompt-address-list").addEventListener("input", (event) => {
    const input = event.target.closest(".prompt-address");
    if (!input) return;
    if (input.value.includes("\n")) {
      const pasted = input.value.split("\n").map((line) => line.trim()).filter(Boolean);
      const others = [...document.querySelectorAll(".prompt-address")].filter((node) => node !== input).map((node) => node.value.trim()).filter(Boolean);
      setAddressRows(others.concat(pasted));
      return;
    }
    $("prompt-addresses").value = promptAddressValues().join("\n");
    renderPromptLive();
  });
  $("prompt-address-list").addEventListener("click", (event) => {
    const remove = event.target.closest("[data-remove-address]");
    if (!remove) return;
    const index = Number(remove.getAttribute("data-remove-address"));
    const addresses = [...document.querySelectorAll(".prompt-address")].map((input) => input.value);
    addresses.splice(index, 1);
    setAddressRows(addresses);
  });
  $("prompt-addresses").addEventListener("input", () => {
    const addresses = $("prompt-addresses").value.split("\n").map((line) => line.trim()).filter(Boolean);
    setAddressRows(addresses.length ? addresses : [""]);
  });
  $("prompt-copy").addEventListener("click", async () => {
    renderPromptLive();
    const button = $("prompt-copy");
    try {
      await navigator.clipboard.writeText($("prompt-output").value);
      button.textContent = "Copied";
      $("prompt-copy-status").hidden = false;
    } catch (_err) {
      $("prompt-output").focus();
      $("prompt-output").select();
      button.textContent = "Select and copy";
      $("prompt-copy-status").hidden = false;
      $("prompt-copy-status").textContent = "Clipboard access was blocked. The prompt is selected so you can copy it.";
    }
    clearTimeout(state.copyTimer);
    state.copyTimer = setTimeout(() => {
      button.textContent = "Copy Prompt";
      $("prompt-copy-status").hidden = true;
      $("prompt-copy-status").textContent = "Copied. Paste this prompt into any AI, then import the .txt report below.";
    }, 2200);
  });
  function setImportMode(mode) {
    const report = mode !== "json";
    $("import-mode-report").setAttribute("aria-pressed", report ? "true" : "false");
    $("import-mode-json").setAttribute("aria-pressed", report ? "false" : "true");
    $("import-paste-label").textContent = report ? "Paste AI .txt report" : "Paste AI JSON";
    $("import-json").placeholder = report
      ? "Paste the California rental report, including ===BEGIN_CALIFORNIA_RENTAL_REPORT===. Markdown ```text fences are stripped automatically."
      : '{"title":"..."} or [{"title":"..."}]';
    $("import-file").disabled = !report;
  }
  $("import-mode-report").addEventListener("click", () => setImportMode("report"));
  $("import-mode-json").addEventListener("click", () => setImportMode("json"));

  $("import-houses").addEventListener("click", async () => {
    $("import-status").textContent = "Importing…";
    $("import-notes").hidden = true;
    const destination = $("import-destination").value;
    const file = $("import-file").files[0];
    try {
      let data;
      if (file && $("import-mode-report").getAttribute("aria-pressed") === "true") {
        const body = new FormData();
        body.append("file", file);
        body.append("status", destination);
        body.append("format", "report");
        data = await api("/api/admin/import", { method: "POST", body });
      } else {
        const reportMode = $("import-mode-report").getAttribute("aria-pressed") === "true";
        data = await api("/api/admin/import", {
          method: "POST",
          body: JSON.stringify({
            text: $("import-json").value,
            status: destination,
            format: reportMode ? "report" : "json",
          }),
        });
      }
      const where = data.status === "delisted" ? "the house list" : "pending review";
      const missing = data.houses_without_images || 0;
      $("import-status").textContent = data.count + " house" + (data.count === 1 ? "" : "s") + " imported to " + where + ". " + (data.image_status || "") + (missing ? " Add photos from the house editor." : "");
      showImportNotes(data);
      $("import-file").value = "";
      await refreshStats();
    } catch (err) {
      $("import-status").textContent = err.message;
    }
  });

  $("pending-select-all").addEventListener("change", () => setSelectAll("pending", $("pending-select-all").checked));
  $("houses-select-all").addEventListener("change", () => setSelectAll("houses", $("houses-select-all").checked));
  $("pending-bulk-approve").addEventListener("click", async () => {
    const ids = selectedIds("pending");
    if (!ids.length) return alert("Select at least one pending house.");
    try {
      await api("/api/admin/houses/bulk-approve", { method: "POST", body: JSON.stringify({ ids, publish: false }) });
      $("pending-select-all").checked = false;
      loadPending();
    } catch (err) {
      alert(err.message);
    }
  });
  $("pending-bulk-publish").addEventListener("click", async () => {
    const ids = selectedIds("pending");
    if (!ids.length) return alert("Select at least one pending house.");
    try {
      await api("/api/admin/houses/bulk-approve", { method: "POST", body: JSON.stringify({ ids, publish: true }) });
      $("pending-select-all").checked = false;
      loadPending();
    } catch (err) {
      alert(err.message);
    }
  });
  $("houses-bulk-list").addEventListener("click", async () => {
    const ids = selectedIds("houses");
    if (!ids.length) return alert("Select at least one house.");
    try {
      await api("/api/admin/houses/bulk-status", { method: "POST", body: JSON.stringify({ ids, status: "public" }) });
      $("houses-select-all").checked = false;
      loadHouses();
    } catch (err) {
      alert(err.message);
    }
  });

  $("showcase-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const mode = new FormData(event.target).get("homepage_showcase_mode");
    await api("/api/admin/settings", { method: "PUT", body: JSON.stringify({ homepage_showcase_mode: mode }) });
    $("showcase-status").hidden = false;
  });

  $("theme-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("theme-status").hidden = true;
    $("theme-error").hidden = true;
    const theme = new FormData(event.target).get("website_theme") === "christmas" ? "christmas" : "default";
    try {
      await api("/api/admin/site-settings", { method: "PUT", body: JSON.stringify({ website_theme: theme }) });
      $("theme-status").hidden = false;
    } catch (err) {
      $("theme-error").hidden = false;
      $("theme-error").textContent = err.message;
    }
  });

  $("holiday-offer-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("holiday-offer-status").hidden = true;
    $("holiday-offer-error").hidden = true;
    try {
      await api("/api/admin/site-settings", {
        method: "PUT",
        body: JSON.stringify({ holiday_promo_banner: checkedValue(event.target, "holiday_promo_banner") }),
      });
      $("holiday-offer-status").hidden = false;
    } catch (err) {
      $("holiday-offer-error").hidden = false;
      $("holiday-offer-error").textContent = err.message;
    }
  });

  $("manual-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    await api("/api/admin/houses", { method: "POST", body: JSON.stringify(Object.fromEntries(form.entries())) });
    event.target.reset();
    await refreshStats();
    switchTab("pending");
  });

  document.body.addEventListener("submit", async (event) => {
    const form = event.target.closest("form[data-edit]");
    if (!form) return;
    event.preventDefault();
    await saveHouse(form);
    if (state.tab === "pending") loadPending();
    if (state.tab === "houses") loadHouses();
  });

  document.body.addEventListener("click", async (event) => {
    const approve = event.target.closest("[data-approve]");
    const publish = event.target.closest("[data-publish]");
    const discard = event.target.closest("[data-discard]");
    const toggle = event.target.closest("[data-toggle]");
    const del = event.target.closest("[data-delete]");
    const share = event.target.closest("[data-share]");
    const cover = event.target.closest("[data-cover]");
    const move = event.target.closest("[data-move]");
    const delphoto = event.target.closest("[data-delphoto]");
    const addurl = event.target.closest("[data-addurl]");
    const addRent = event.target.closest("[data-add-rent]");
    const removeRent = event.target.closest("[data-remove-rent]");
    const saveApp = event.target.closest("[data-save-app]");
    const delApp = event.target.closest("[data-del-app]");
    const threadBtn = event.target.closest("[data-thread]");
    try {
      if (approve) {
        await api("/api/admin/houses/" + approve.getAttribute("data-approve") + "/approve", { method: "POST", body: JSON.stringify({ publish: false }) });
        loadPending();
      }
      if (publish) {
        await api("/api/admin/houses/" + publish.getAttribute("data-publish") + "/approve", { method: "POST", body: JSON.stringify({ publish: true }) });
        loadPending();
      }
      if (discard && confirm("Discard this pending house and delete its photos?")) {
        await api("/api/admin/houses/" + discard.getAttribute("data-discard") + "/discard", { method: "POST", body: "{}" });
        loadPending();
      }
      if (toggle) {
        const next = toggle.getAttribute("data-status") === "public" ? "delisted" : "public";
        await api("/api/admin/houses/" + toggle.getAttribute("data-toggle") + "/status", { method: "POST", body: JSON.stringify({ status: next }) });
        loadHouses();
      }
      if (del && confirm("Delete this house permanently?")) {
        await api("/api/admin/houses/" + del.getAttribute("data-delete"), { method: "DELETE" });
        loadHouses();
      }
      if (share) openShareListing(share.getAttribute("data-share"));
      if (cover) {
        const houseId = cover.getAttribute("data-cover");
        await api("/api/admin/houses/" + houseId + "/photos", { method: "PUT", body: JSON.stringify({ cover_id: cover.getAttribute("data-photo") }) });
        state.tab === "pending" ? loadPending() : loadHouses();
      }
      if (move) {
        await moveHousePhoto(move.getAttribute("data-move"), move.getAttribute("data-photo"), Number(move.getAttribute("data-dir")));
      }
      if (delphoto) {
        await api("/api/admin/houses/" + delphoto.getAttribute("data-delphoto") + "/photos/" + delphoto.getAttribute("data-photo"), { method: "DELETE" });
        state.tab === "pending" ? loadPending() : loadHouses();
      }
      if (addRent) {
        const houseId = addRent.getAttribute("data-add-rent");
        const rows = document.querySelector(`[data-rent-rows="${houseId}"]`);
        if (rows) {
          const empty = rows.querySelector(".rent-compare-empty");
          if (empty) empty.remove();
          rows.insertAdjacentHTML("beforeend", rentComparisonRowHtml({}, rows.querySelectorAll(".rent-compare-row").length));
        }
      }
      if (removeRent) {
        const row = removeRent.closest(".rent-compare-row");
        const wrap = removeRent.closest("[data-rent-rows]");
        if (row) row.remove();
        if (wrap && !wrap.querySelector(".rent-compare-row")) {
          wrap.innerHTML = `<p class="muted rent-compare-empty">No other-site rents yet. Add a website and monthly price if you want them to appear in Compare Rent.</p>`;
        }
      }
      if (addurl) {
        const houseId = addurl.getAttribute("data-addurl");
        const input = document.querySelector('[data-url="' + houseId + '"]');
        const urls = input.value.split(/\s+/).map((item) => item.trim()).filter(Boolean);
        await api("/api/admin/houses/" + houseId + "/photos", { method: "POST", body: JSON.stringify({ photo_urls: urls }) });
        state.tab === "pending" ? loadPending() : loadHouses();
      }
      if (saveApp) {
        const id = saveApp.getAttribute("data-save-app");
        await api("/api/admin/applications/" + id, {
          method: "PUT",
          body: JSON.stringify({
            status: document.querySelector('[data-app-status="' + id + '"]').value,
            admin_notes: document.querySelector('[data-app-notes="' + id + '"]').value,
          }),
        });
        loadApps();
      }
      if (delApp && confirm("Delete this application?")) {
        await api("/api/admin/applications/" + delApp.getAttribute("data-del-app"), { method: "DELETE" });
        loadApps();
      }
      if (threadBtn) openThread(threadBtn.getAttribute("data-thread"), true);
    } catch (err) {
      alert(err.message);
    }
  });

  function photoIdsForHouse(houseId) {
    return [...document.querySelectorAll('[data-photos="' + houseId + '"] [data-photo-tile]')].map((tile) => tile.getAttribute("data-photo-tile"));
  }

  async function persistPhotoOrder(houseId, order, coverId) {
    await api("/api/admin/houses/" + houseId + "/photos", {
      method: "PUT",
      body: JSON.stringify({ order, cover_id: coverId || order[0] }),
    });
    state.tab === "pending" ? loadPending() : loadHouses();
  }

  async function moveHousePhoto(houseId, photoId, direction) {
    const order = photoIdsForHouse(houseId);
    const index = order.indexOf(photoId);
    const next = index + direction;
    if (index < 0 || next < 0 || next >= order.length) return;
    [order[index], order[next]] = [order[next], order[index]];
    await persistPhotoOrder(houseId, order, order[0]);
  }

  document.body.addEventListener("change", async (event) => {
    const input = event.target.closest("[data-upload]");
    if (!input || !input.files.length) return;
    const body = new FormData();
    [...input.files].forEach((file) => body.append("photos", file));
    await api("/api/admin/houses/" + input.getAttribute("data-upload") + "/photos", { method: "POST", body });
    state.tab === "pending" ? loadPending() : loadHouses();
  });

  let draggedPhoto = null;
  document.body.addEventListener("dragstart", (event) => {
    const tile = event.target.closest("[data-photo-tile]");
    if (!tile) return;
    draggedPhoto = { houseId: tile.getAttribute("data-house"), photoId: tile.getAttribute("data-photo-tile") };
    tile.classList.add("dragging");
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", draggedPhoto.photoId);
  });
  document.body.addEventListener("dragend", (event) => {
    const tile = event.target.closest("[data-photo-tile]");
    if (tile) tile.classList.remove("dragging");
    document.querySelectorAll(".photo-tile.drop-target").forEach((node) => node.classList.remove("drop-target"));
    draggedPhoto = null;
  });
  document.body.addEventListener("dragover", (event) => {
    const tile = event.target.closest("[data-photo-tile]");
    if (!tile || !draggedPhoto || tile.getAttribute("data-house") !== draggedPhoto.houseId) return;
    event.preventDefault();
    tile.classList.add("drop-target");
  });
  document.body.addEventListener("dragleave", (event) => {
    const tile = event.target.closest("[data-photo-tile]");
    if (tile) tile.classList.remove("drop-target");
  });
  document.body.addEventListener("drop", async (event) => {
    const tile = event.target.closest("[data-photo-tile]");
    if (!tile || !draggedPhoto || tile.getAttribute("data-house") !== draggedPhoto.houseId) return;
    event.preventDefault();
    const houseId = draggedPhoto.houseId;
    const fromId = draggedPhoto.photoId;
    const toId = tile.getAttribute("data-photo-tile");
    const order = photoIdsForHouse(houseId);
    const from = order.indexOf(fromId);
    const to = order.indexOf(toId);
    if (from < 0 || to < 0 || from === to) return;
    order.splice(from, 1);
    order.splice(to, 0, fromId);
    try {
      await persistPhotoOrder(houseId, order, order[0]);
    } catch (err) {
      alert(err.message);
    }
  });

  document.body.addEventListener("input", (event) => {
    const input = event.target.closest("[data-tour-url]");
    if (!input) return;
    const toggle = document.querySelector('[data-tour-toggle="' + input.getAttribute("data-tour-url") + '"]');
    if (!toggle) return;
    const hasUrl = /^https?:\/\//i.test(input.value.trim());
    toggle.disabled = !hasUrl;
    toggle.checked = hasUrl;
  });

  function publicSiteUrl() {
    if (location.hostname === "localhost" || location.hostname === "127.0.0.1") {
      return location.origin + "/index.html";
    }
    return "https://quantumprotect.github.io/openporch-homes/";
  }

  function shareUrlFor(houseId) {
    return API + "/share/" + houseId + "?site=" + encodeURIComponent(publicSiteUrl());
  }

  function openShareListing(houseId) {
    const house = [...state.houses, ...state.pending].find((item) => item.id === houseId);
    if (!house) return;
    if (house.status !== "public") {
      alert("Publish this house before sharing it. Social previews only work for public listings.");
      return;
    }
    const photos = house.photos || [];
    const image = photos[0] ? photoUrl(photos[0].url) : "";
    const rent = house.rent_price == null ? "Rent on request" : ("$" + Number(house.rent_price).toLocaleString() + "/mo");
    $("share-preview").innerHTML = `
      ${image ? `<img src="${image}" alt="">` : `<div class="muted">No images found</div>`}
      <strong>${escapeHtml(house.title || house.address)}</strong>
      <div>${escapeHtml(rent)} · ${house.beds ?? "–"} bd · ${house.baths ?? "–"} ba · ${house.sqft ? house.sqft + " sqft" : "Sqft n/a"}</div>
      <div class="muted">${escapeHtml([house.city, house.neighborhood].filter(Boolean).join(" · "))}</div>
    `;
    $("share-link").value = shareUrlFor(houseId);
    $("share-status").hidden = true;
    $("share-modal").hidden = false;
  }

  $("share-close").addEventListener("click", () => { $("share-modal").hidden = true; });
  $("share-copy").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("share-link").value);
      $("share-status").hidden = false;
    } catch (_err) {
      $("share-link").select();
    }
  });
  $("share-open").addEventListener("click", () => {
    window.open($("share-link").value, "_blank", "noopener");
  });

  $("house-search").addEventListener("input", loadHouses);
  $("house-status-filter").addEventListener("change", loadHouses);
  $("app-status-filter").addEventListener("change", loadApps);

  $("admin-reply").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!state.activeThread) return;
    await api("/api/admin/chat/threads/" + state.activeThread + "/messages", {
      method: "POST",
      body: JSON.stringify({ message: $("admin-reply-input").value.trim() }),
    });
    $("admin-reply-input").value = "";
    openThread(state.activeThread, false);
  });
  $("resolve-thread").addEventListener("click", async () => {
    if (!state.activeThread) return;
    await api("/api/admin/chat/threads/" + state.activeThread, { method: "PUT", body: JSON.stringify({ status: "resolved" }) });
    loadThreads();
  });
  $("delete-thread").addEventListener("click", async () => {
    if (!state.activeThread || !confirm("Delete this conversation?")) return;
    await api("/api/admin/chat/threads/" + state.activeThread, { method: "DELETE" });
    state.activeThread = null;
    $("admin-messages").innerHTML = `<p class="muted" style="padding:12px">Select a conversation.</p>`;
    loadThreads();
  });

  $("settings-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const payload = Object.fromEntries(new FormData(event.target).entries());
    await api("/api/admin/settings", { method: "PUT", body: JSON.stringify(payload) });
    $("settings-status").hidden = false;
  });

  $("discord-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("discord-status").hidden = true;
    $("discord-error").hidden = true;
    const form = event.target;
    try {
      await api("/api/admin/settings", {
        method: "PUT",
        body: JSON.stringify({
          discord_webhook_url: form.elements.discord_webhook_url.value.trim(),
          notify_visit: checkedValue(form, "notify_visit"),
          notify_house_view: checkedValue(form, "notify_house_view"),
          notify_phone_view: checkedValue(form, "notify_phone_view"),
          notify_application: checkedValue(form, "notify_application"),
          notify_signup: checkedValue(form, "notify_signup"),
        }),
      });
      $("discord-status").hidden = false;
      $("discord-status").textContent = "Discord settings saved.";
    } catch (err) {
      $("discord-error").hidden = false;
      $("discord-error").textContent = err.message;
    }
  });

  $("test-discord").addEventListener("click", async () => {
    $("discord-status").hidden = true;
    $("discord-error").hidden = true;
    try {
      await api("/api/admin/test-discord", { method: "POST", body: "{}" });
      $("discord-status").hidden = false;
      $("discord-status").textContent = "Test notification sent.";
    } catch (err) {
      $("discord-error").hidden = false;
      $("discord-error").textContent = err.message;
    }
  });

  $("signup-mode-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const mode = new FormData(event.target).get("signup_verification_mode");
    await api("/api/admin/settings", { method: "PUT", body: JSON.stringify({ signup_verification_mode: mode }) });
    $("signup-mode-status").hidden = false;
  });

  $("password-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("password-status").hidden = true;
    $("password-error").hidden = true;
    const form = event.target;
    const current = form.elements.current_password.value;
    const next = form.elements.new_password.value;
    const confirm = form.elements.confirm_password.value;
    if (next !== confirm) {
      $("password-error").hidden = false;
      $("password-error").textContent = "New password and confirmation do not match.";
      return;
    }
    try {
      const data = await api("/api/admin/change-password", {
        method: "POST",
        body: JSON.stringify({ current_password: current, new_password: next }),
      });
      state.token = data.token;
      localStorage.setItem(TOKEN_KEY, state.token);
      form.reset();
      $("password-status").hidden = false;
    } catch (err) {
      $("password-error").hidden = false;
      $("password-error").textContent = err.message;
    }
  });

  async function boot() {
    if (!state.token) {
      showApp(false);
      return;
    }
    try {
      await refreshStats();
      showApp(true);
      await loadPromptTemplate().catch(() => {});
      state.chatTimer = setInterval(() => {
        refreshStats().catch(() => {});
        if (state.tab === "chat") loadThreads().catch(() => {});
      }, 3000);
    } catch (_err) {
      logout();
    }
  }

  boot();
})();
