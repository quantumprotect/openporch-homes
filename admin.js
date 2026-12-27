(() => {
  const API = (window.PCR_CONFIG && window.PCR_CONFIG.API_BASE) || "";
  const TOKEN_KEY = "openporch_admin_token";
  const state = { token: localStorage.getItem(TOKEN_KEY) || "", tab: "add", houses: [], pending: [], apps: [], threads: [], activeThread: null, chatTimer: null, promptTemplate: "", promptTemplates: { CA: "", FL: "" }, copyTimer: null, formSchema: null, defaultSchema: null, selectedFieldId: "", selectedApps: new Set(), applyPreviewUrls: [], geminiKeys: [], pushConfig: null, pushFilter: "pending", pushRequests: [], toastTimer: null, consumingPush: false, pendingVisible: 24, housesVisible: 24, openEditors: new Set(), houseDetails: {}, selectedPending: new Set(), selectedHouses: new Set(), photoPollTimer: null };
  const FETCH_TIMEOUT_MS = 60000;
  const FETCH_RETRIES = 2;
  const ADMIN_PAGE_SIZE = 24;
  const ADMIN_THUMB_WIDTH = 240;
  const ADMIN_PHOTO_WIDTH = 480;

  const $ = (id) => document.getElementById(id);
  let lockedScrollY = 0;

  function adminModals() {
    return [$("share-modal"), $("app-detail-modal")].filter(Boolean);
  }

  function anyAdminModalOpen() {
    return adminModals().some((node) => !node.hidden);
  }

  function lockAdminScroll() {
    if (document.body.classList.contains("scroll-locked")) return;
    lockedScrollY = window.scrollY || window.pageYOffset || 0;
    document.body.classList.add("scroll-locked");
    document.body.style.top = `-${lockedScrollY}px`;
  }

  function unlockAdminScroll() {
    if (anyAdminModalOpen()) return;
    document.body.classList.remove("scroll-locked");
    document.body.style.top = "";
    window.scrollTo(0, lockedScrollY);
  }

  function openAdminModal(node) {
    if (!node) return;
    node.hidden = false;
    lockAdminScroll();
  }

  function closeAdminModal(node) {
    if (!node) return;
    node.hidden = true;
    unlockAdminScroll();
  }
  const HOUSE_FIELDS = ["title", "address", "city", "state", "zip_code", "neighborhood", "rent_price", "deposit", "beds", "baths", "sqft", "property_type", "year_built", "available_date", "pet_policy", "parking", "lease_term", "description", "amenities", "zillow_url", "virtual_tour_url", "ai_notes"];
  const PET_POLICY_OPTIONS = [
    "Pets Allowed",
    "Cats & Dogs Allowed",
    "Small Dogs Allowed",
    "Cats Only",
    "Dogs Only",
    "No Pets Allowed",
    "Case-by-Case / Negotiable",
    "Pets Allowed (Deposit Required)",
  ];
  const PET_POLICY_ALIASES = {
    "pets allowed": "Pets Allowed",
    "pets allowed.": "Pets Allowed",
    "yes": "Pets Allowed",
    "allowed": "Pets Allowed",
    "pets welcome": "Pets Allowed",
    "cats & dogs allowed": "Cats & Dogs Allowed",
    "cats and dogs allowed": "Cats & Dogs Allowed",
    "small dogs allowed": "Small Dogs Allowed",
    "cats only": "Cats Only",
    "cats allowed": "Cats Only",
    "dogs only": "Dogs Only",
    "dogs allowed": "Dogs Only",
    "dogs welcome": "Dogs Only",
    "no pets": "No Pets Allowed",
    "no pets allowed": "No Pets Allowed",
    "none": "No Pets Allowed",
    "no": "No Pets Allowed",
    "case-by-case / negotiable": "Case-by-Case / Negotiable",
    "case-by-case": "Case-by-Case / Negotiable",
    "negotiable": "Case-by-Case / Negotiable",
    "pets allowed (deposit required)": "Pets Allowed (Deposit Required)",
  };

  function escapeHtml(value) {
    return String(value || "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  }
  function photoUrl(path, width) {
    if (!path) return "";
    let url = "";
    if (path.startsWith("/api/uploads/") || path.startsWith("/uploads/")) url = API + path;
    else if (path.startsWith("http://") || path.startsWith("https://")) {
      try {
        const parsed = new URL(path, API || location.origin);
        if (parsed.pathname.startsWith("/api/uploads/") || parsed.pathname.startsWith("/uploads/")) url = path;
      } catch (_err) { /* ignore invalid listing photo URLs */ }
      if (!url) return "";
    } else {
      url = API + path;
    }
    if (!width) return url;
    try {
      const parsed = new URL(url, API || location.origin);
      if (parsed.pathname.startsWith("/api/uploads/") || parsed.pathname.startsWith("/uploads/")) {
        parsed.searchParams.set("w", String(width));
        return parsed.toString();
      }
    } catch (_err) { /* keep original photo URL */ }
    return url;
  }
  function wait(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }
  async function api(path, options = {}) {
    const method = String(options.method || "GET").toUpperCase();
    const timeoutMs = options.timeoutMs || FETCH_TIMEOUT_MS;
    const retries = options.retries ?? (method === "GET" ? FETCH_RETRIES : 0);
    const headers = { ...(options.headers || {}) };
    if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
    if (state.token) headers.Authorization = "Bearer " + state.token;
    let lastError = null;
    for (let attempt = 0; attempt <= retries; attempt += 1) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      try {
        const res = await fetch(API + path, { ...options, headers, signal: controller.signal });
        const data = await res.json().catch(() => {
          throw new Error("The server returned an unreadable response.");
        });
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
          const err = new Error([data.error || "Request failed", extra].filter(Boolean).join(" "));
          err.status = res.status;
          if (attempt < retries && res.status >= 500) {
            lastError = err;
            await wait(400 * (attempt + 1));
            continue;
          }
          throw err;
        }
        return data;
      } catch (err) {
        lastError = err;
        if (err && err.message === "Please sign in again.") throw err;
        const aborted = err && (err.name === "AbortError" || err.name === "TimeoutError");
        if (attempt < retries && (aborted || !err.status)) {
          await wait(400 * (attempt + 1));
          continue;
        }
        if (aborted) throw new Error("The request took too long. Please try again.");
        throw err;
      } finally {
        clearTimeout(timer);
      }
    }
    throw lastError || new Error("Request failed");
  }
  async function ensureAdminHouse(houseId) {
    if (state.houseDetails[houseId] && state.houseDetails[houseId].photos) return state.houseDetails[houseId];
    const data = await api("/api/admin/houses/" + houseId);
    if (data.house) state.houseDetails[houseId] = data.house;
    return data.house;
  }
  function houseCoverUrl(house) {
    if (house && house.cover_url) return house.cover_url;
    const photos = (house && house.photos) || [];
    return photos[0] ? photos[0].url : "";
  }
  function housePhotoCount(house) {
    if (house && house.photo_count != null) return Number(house.photo_count) || 0;
    return ((house && house.photos) || []).length;
  }
  function houseIsCaching(house) {
    return Boolean(house && house.image_cache_status === "caching");
  }
  function photoCacheBadge(house) {
    if (!houseIsCaching(house)) return "";
    return `<div class="photo-cache-badge">Photos downloading</div>`;
  }
  function photoCacheSummary(houses) {
    const list = houses || [];
    const total = list.length;
    const caching = list.filter(houseIsCaching).length;
    const ready = total - caching;
    return { total, caching, ready };
  }
  function photoCacheBannerText(summary, kind) {
    if (!summary.total) return "";
    if (!summary.caching) {
      return "All " + summary.total + " home" + (summary.total === 1 ? "'s" : "s'") + " photos ready";
    }
    const action = kind === "houses"
      ? "you can list these homes now and photos will appear automatically as they finish"
      : "you can publish now and photos will appear automatically as they finish";
    return "Downloading photos in background: " + summary.ready + " of " + summary.total + " ready — " + action;
  }
  function renderPhotoCacheBanner(kind, houses) {
    const node = $(kind === "pending" ? "pending-photo-status" : "houses-photo-status");
    if (!node) return;
    const summary = photoCacheSummary(houses);
    const text = photoCacheBannerText(summary, kind);
    node.hidden = !text;
    node.textContent = text;
    node.classList.toggle("is-caching", summary.caching > 0);
  }
  function stopPhotoCachePolling() {
    if (state.photoPollTimer) {
      clearInterval(state.photoPollTimer);
      state.photoPollTimer = null;
    }
  }
  function currentListHasCachingPhotos() {
    const houses = state.tab === "pending" ? state.pending : state.tab === "houses" ? state.houses : [];
    return (houses || []).some(houseIsCaching);
  }
  function updatePhotoCacheCardsInPlace(kind) {
    const pending = kind === "pending";
    const houses = pending ? state.pending : state.houses;
    houses.forEach((house) => {
      const card = document.querySelector('.item[data-house="' + house.id + '"]');
      if (!card || state.openEditors.has(house.id)) return;
      const badge = card.querySelector(".photo-cache-badge");
      if (houseIsCaching(house)) {
        if (!badge) {
          const views = card.querySelector(".view-count");
          if (views) views.insertAdjacentHTML("afterend", photoCacheBadge(house));
        }
      } else if (badge) {
        badge.remove();
      }
    });
  }
  async function refreshPhotoCacheStatus() {
    try {
      if (state.tab === "pending") {
        const data = await api("/api/admin/houses?status=pending&compact=1");
        state.pending = data.houses || [];
        renderPhotoCacheBanner("pending", state.pending);
        if (state.openEditors.size) updatePhotoCacheCardsInPlace("pending");
        else renderAdminHouseList("pending");
      } else if (state.tab === "houses") {
        const q = $("house-search").value.trim();
        const status = $("house-status-filter").value;
        const params = new URLSearchParams();
        params.set("compact", "1");
        if (q) params.set("q", q);
        const data = await api("/api/admin/houses?" + params.toString());
        state.houses = (data.houses || []).filter((house) => house.status !== "pending" && (!status || house.status === status));
        renderPhotoCacheBanner("houses", state.houses);
        if (state.openEditors.size) updatePhotoCacheCardsInPlace("houses");
        else renderAdminHouseList("houses");
      }
      syncPhotoCachePolling();
    } catch (_err) {
      /* keep the current list if a background status refresh fails */
    }
  }
  function syncPhotoCachePolling() {
    if ((state.tab === "pending" || state.tab === "houses") && currentListHasCachingPhotos()) {
      if (!state.photoPollTimer) {
        state.photoPollTimer = setInterval(() => {
          refreshPhotoCacheStatus();
        }, 3000);
      }
      return;
    }
    stopPhotoCachePolling();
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
    stopPhotoCachePolling();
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
    setBadge("badge-push", stats.pending_push_requests || 0);
    setBadge("badge-push-inbox", stats.pending_push_requests || 0);
  }

  function switchTab(tab) {
    state.tab = tab;
    document.querySelectorAll(".tab[data-tab]").forEach((btn) => {
      btn.setAttribute("aria-current", btn.getAttribute("data-tab") === tab ? "page" : "false");
    });
    document.querySelectorAll(".panel").forEach((panel) => { panel.hidden = true; });
    $("panel-" + tab).hidden = false;
    $("sidebar").classList.remove("open");
    if (tab === "add") loadPushPanel().catch(() => {});
    if (tab === "pending") loadPending();
    if (tab === "houses") loadHouses();
    if (tab !== "pending" && tab !== "houses") stopPhotoCachePolling();
    if (tab === "applications") loadApps();
    if (tab === "form-builder") loadFormBuilder();
    if (tab === "renters") loadRenters();
    if (tab === "chat") loadThreads();
    if (tab === "settings") loadSettings();
  }

  function fieldValue(house, field) {
    if (field === "amenities") return (house.amenities || []).join(", ");
    return house[field] == null ? "" : house[field];
  }

  function padDatePart(value) {
    return String(value).padStart(2, "0");
  }

  function isoFromDate(date) {
    if (!(date instanceof Date) || Number.isNaN(date.getTime())) return "";
    return date.getFullYear() + "-" + padDatePart(date.getMonth() + 1) + "-" + padDatePart(date.getDate());
  }

  function parseAvailableDate(value) {
    const raw = String(value || "").trim();
    if (!raw) return { iso: "", raw: "", kind: "empty" };
    if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) return { iso: raw, raw, kind: "date" };
    const slash = raw.match(/^(\d{1,2})[\/\-.](\d{1,2})[\/\-.](\d{4})$/);
    if (slash) {
      const iso = slash[3] + "-" + padDatePart(slash[1]) + "-" + padDatePart(slash[2]);
      return { iso, raw, kind: "date" };
    }
    if (/^(available now|immediate|now|asap)$/i.test(raw)) return { iso: "", raw, kind: "now" };
    const parsed = new Date(raw);
    if (!Number.isNaN(parsed.getTime()) && /[a-z]/i.test(raw) && /\d/.test(raw)) {
      return { iso: isoFromDate(parsed), raw, kind: "date" };
    }
    return { iso: "", raw, kind: "custom" };
  }

  function matchPetPolicy(value) {
    const raw = String(value || "").trim();
    if (!raw) return { choice: "", custom: "", raw: "" };
    const exact = PET_POLICY_OPTIONS.find((item) => item.toLowerCase() === raw.toLowerCase());
    if (exact) return { choice: exact, custom: "", raw };
    const alias = PET_POLICY_ALIASES[raw.toLowerCase()];
    if (alias) return { choice: alias, custom: "", raw };
    return { choice: "__custom__", custom: raw, raw };
  }

  function availableDateFieldHtml(house) {
    const parsed = parseAvailableDate(fieldValue(house, "available_date"));
    const note = parsed.kind === "now" || parsed.kind === "custom"
      ? "Current value: " + parsed.raw
      : "";
    return `<label class="field available-date-field"><span>available date</span>
      <input type="date" data-available-picker value="${escapeHtml(parsed.iso)}" aria-label="Available date">
      <input type="hidden" name="available_date" value="${escapeHtml(parsed.raw)}">
      <div class="row available-date-actions">
        <button class="btn btn-secondary" type="button" data-available-now>Available Now</button>
        <span class="muted" data-available-note ${note ? "" : "hidden"}>${escapeHtml(note)}</span>
      </div>
    </label>`;
  }

  function petPolicyFieldHtml(house) {
    const matched = matchPetPolicy(fieldValue(house, "pet_policy"));
    const options = [`<option value="">Select pet policy</option>`]
      .concat(PET_POLICY_OPTIONS.map((item) => `<option value="${escapeHtml(item)}"${matched.choice === item ? " selected" : ""}>${escapeHtml(item)}</option>`))
      .concat([`<option value="__custom__"${matched.choice === "__custom__" ? " selected" : ""}>Custom...</option>`]);
    return `<label class="field pet-policy-field"><span>pet policy</span>
      <select name="pet_policy" data-pet-choice>${options.join("")}</select>
      <input data-pet-custom type="text" value="${escapeHtml(matched.custom)}" placeholder="Enter a custom pet policy" ${matched.choice === "__custom__" ? "" : "hidden"}>
    </label>`;
  }

  function openDatePicker(input) {
    if (!input || input.type !== "date") return;
    try {
      if (typeof input.showPicker === "function") input.showPicker();
    } catch (_err) {
      input.focus();
    }
  }

  function syncAvailableDateField(field, nextValue) {
    const hidden = field.querySelector('input[name="available_date"]');
    const picker = field.querySelector("[data-available-picker]");
    const note = field.querySelector("[data-available-note]");
    if (hidden) hidden.value = nextValue;
    if (picker && /^\d{4}-\d{2}-\d{2}$/.test(nextValue)) picker.value = nextValue;
    if (note) {
      const parsed = parseAvailableDate(nextValue);
      const show = parsed.kind === "now" || parsed.kind === "custom";
      note.hidden = !show;
      note.textContent = show ? "Current value: " + parsed.raw : "";
    }
  }

  function resolvedHouseField(form, field) {
    if (field === "available_date") {
      const hidden = form.elements.available_date;
      return hidden ? hidden.value : "";
    }
    if (field === "pet_policy") {
      const select = form.elements.pet_policy;
      if (select && select.value === "__custom__") {
        const custom = form.querySelector("[data-pet-custom]");
        return custom ? custom.value.trim() : "";
      }
      return select ? select.value : "";
    }
    return form.elements[field].value;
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

  function moneyLabel(value) {
    const amount = Number(value);
    if (!Number.isFinite(amount)) return "";
    return "$" + Math.abs(amount).toLocaleString();
  }

  function priceReviewNote(house) {
    if (!house || house.price_review_adjustment == null || Number(house.price_review_adjustment) === 0) return "";
    const adjustment = Number(house.price_review_adjustment);
    const base = Number(house.price_review_base_rent);
    if (Number.isFinite(base)) {
      const reviewed = base + adjustment;
      return `<div class="price-review-badge">Auto-reviewed: ${moneyLabel(base)} → ${moneyLabel(reviewed)}</div>`;
    }
    const sign = adjustment > 0 ? "+" : "-";
    return `<div class="price-review-badge">Auto-reviewed: ${sign}${moneyLabel(adjustment)}</div>`;
  }

  function duplicateListLabel(matches) {
    const lists = [...new Set((matches || []).map((item) => item.list_name).filter(Boolean))];
    if (!lists.length) return "";
    if (lists.length === 1) return lists[0];
    return lists.join(" and ");
  }

  function duplicateBannerHtml(data) {
    const results = Array.isArray(data && data.results) ? data.results.filter((item) => item.is_duplicate) : [];
    const matches = (data && (data.matches || data.existing_matches)) || [];
    if (!(data && data.is_duplicate) && !results.length && !matches.length) return "";
    const items = results.length ? results : [{ address: "", duplicate_warning: data.duplicate_warning, matches, duplicate_lists: data.duplicate_lists }];
    const lines = items.map((item) => {
      const itemMatches = item.matches || item.existing_matches || [];
      const listName = duplicateListLabel(itemMatches) || (item.duplicate_lists || []).join(" and ") || "House List or Review List";
      const match = itemMatches[0] || {};
      const detail = [match.address || item.address, match.list_name === "this batch" ? "same batch" : match.status].filter(Boolean).join(" · ");
      const where = listName === "this batch" ? "this batch" : listName;
      return `<li>Duplicate found: This address already exists in <strong>${escapeHtml(where)}</strong>${detail ? " (" + escapeHtml(detail) + ")" : ""}.</li>`;
    });
    return `<strong>Duplicate house warning</strong><ul>${lines.join("")}</ul>`;
  }

  function renderDuplicateBanner(id, data) {
    const node = $(id);
    if (!node) return;
    const html = duplicateBannerHtml(data);
    node.hidden = !html;
    node.innerHTML = html;
  }

  function duplicateBadge(house) {
    if (!house || !house.is_duplicate) return "";
    const listName = duplicateListLabel(house.matches || house.existing_matches) || (house.duplicate_lists || []).join(" and ") || "another list";
    const where = listName === "this batch" ? "this batch" : listName;
    return `<div class="duplicate-badge">Duplicate: already in ${escapeHtml(where)}</div>`;
  }

  const duplicateTimers = {};
  function scheduleDuplicateCheck(key, fn) {
    clearTimeout(duplicateTimers[key]);
    duplicateTimers[key] = setTimeout(fn, 350);
  }

  async function checkDuplicateAddresses(addresses, extra = {}) {
    const cleaned = (addresses || []).map((item) => String(item || "").trim()).filter(Boolean);
    if (!cleaned.length && !extra.text) return { is_duplicate: false, matches: [], results: [] };
    return api("/api/admin/houses/check-duplicate", {
      method: "POST",
      body: JSON.stringify({ addresses: cleaned, ...extra }),
    });
  }

  function houseHeadHtml(house, pending, expanded) {
    const selected = pending ? state.selectedPending.has(house.id) : state.selectedHouses.has(house.id);
    const cover = houseCoverUrl(house);
    const photoCount = housePhotoCount(house);
    return `<div class="item-head">
        <label class="choice select-house">
          <input type="checkbox" data-select="${house.id}" data-select-group="${pending ? "pending" : "houses"}"${selected ? " checked" : ""}>
        </label>
        <div>
          <strong>${escapeHtml(house.title || house.address || "Untitled house")}</strong>
          <div class="muted">${escapeHtml([house.address, house.city, house.status].filter(Boolean).join(" · "))}</div>
          <div class="view-count">${Number(house.view_count || 0)} view${Number(house.view_count || 0) === 1 ? "" : "s"}</div>
          ${priceReviewNote(house)}
          ${duplicateBadge(house)}
          ${photoCacheBadge(house)}
          ${photoCount ? `<div class="muted">${photoCount} photo${photoCount === 1 ? "" : "s"}</div>` : (houseIsCaching(house) ? "" : `<div class="no-images-badge">No images found</div>`)}
        </div>
        ${cover ? `<img class="thumb" src="${photoUrl(cover, ADMIN_THUMB_WIDTH)}" alt="" width="88" height="66" loading="lazy" decoding="async">` : `<div class="thumb thumb-empty">${houseIsCaching(house) ? "Photos downloading" : "No images found"}</div>`}
      </div>
      ${expanded ? "" : `<div class="row house-summary-actions">
        <button class="btn btn-secondary" type="button" data-edit-house="${house.id}">Edit house</button>
        ${pending ? `
          <button class="btn btn-secondary" type="button" data-approve="${house.id}">Approve (unlisted)</button>
          <button class="btn btn-primary" type="button" data-publish="${house.id}">Approve & list publicly</button>
          <button class="btn btn-danger" type="button" data-discard="${house.id}">Discard</button>
        ` : `
          <button class="btn btn-secondary" type="button" data-toggle="${house.id}" data-status="${house.status}">${house.status === "public" ? "Delist" : "List Publicly"}</button>
          <button class="btn btn-secondary" type="button" data-share="${house.id}">Share Listing</button>
          <button class="btn btn-danger" type="button" data-delete="${house.id}">Delete</button>
        `}
      </div>`}`;
  }

  function listItemHtml(house, pending) {
    const full = state.openEditors.has(house.id) ? (state.houseDetails[house.id] || house) : null;
    if (full && full.photos) return editorHtml(full, pending);
    return `<article class="item" data-house="${house.id}">${houseHeadHtml(house, pending, false)}</article>`;
  }

  function editorHtml(house, pending) {
    const photos = house.photos || [];
    return `<article class="item is-editing" data-house="${house.id}">
      ${houseHeadHtml(house, pending, true)}
      <form class="editor" data-edit="${house.id}">
        ${HOUSE_FIELDS.map((field) => {
          if (field === "available_date") return availableDateFieldHtml(house);
          if (field === "pet_policy") return petPolicyFieldHtml(house);
          if (field === "state") {
            const current = String(fieldValue(house, field) || "").toUpperCase();
            return `<label class="field"><span>state</span><select name="state">
              <option value="FL"${current === "FL" ? " selected" : ""}>Florida</option>
              <option value="CA"${current === "CA" || !current ? " selected" : ""}>California</option>
            </select></label>`;
          }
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
            <span class="muted">Listed rents from Zillow, Redfin, Rent.com, Apartments.com, Realtor.com, Trulia, and other rental sites. These appear in Compare Rent on the public listing. The listing source is never included here.</span>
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
              <img src="${photoUrl(photo.url, ADMIN_PHOTO_WIDTH)}" alt="" loading="lazy" decoding="async">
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

  function renderAdminHouseList(kind) {
    const pending = kind === "pending";
    const houses = pending ? state.pending : state.houses;
    const visibleCount = pending ? state.pendingVisible : state.housesVisible;
    const root = pending ? $("pending-list") : $("houses-list");
    const more = pending ? $("pending-more") : $("houses-more");
    renderPhotoCacheBanner(kind, houses);
    if (!houses.length) {
      root.innerHTML = pending ? `<div class="card muted">No houses waiting for review.</div>` : `<div class="card muted">No approved houses yet.</div>`;
      if (more) more.hidden = true;
      return;
    }
    const visible = houses.slice(0, visibleCount);
    root.innerHTML = visible.map((house) => listItemHtml(house, pending)).join("");
    if (more) {
      more.hidden = visible.length >= houses.length;
      const remaining = Math.max(0, houses.length - visible.length);
      more.textContent = remaining ? ("Show more houses (" + remaining + " left)") : "Show more houses";
    }
  }

  async function loadPending() {
    try {
      const data = await api("/api/admin/houses?status=pending&compact=1");
      state.pending = data.houses || [];
      state.pendingVisible = Math.max(ADMIN_PAGE_SIZE, state.pendingVisible || ADMIN_PAGE_SIZE);
      await refreshOpenEditors();
      renderAdminHouseList("pending");
      await refreshStats();
      syncPhotoCachePolling();
    } catch (err) {
      $("pending-list").innerHTML = `<div class="card err">${escapeHtml(err.message || "Pending houses could not be loaded.")}</div>`;
    }
  }

  async function loadHouses() {
    const q = $("house-search").value.trim();
    const status = $("house-status-filter").value;
    const params = new URLSearchParams();
    params.set("compact", "1");
    if (q) params.set("q", q);
    try {
      const data = await api("/api/admin/houses?" + params.toString());
      state.houses = (data.houses || []).filter((house) => house.status !== "pending" && (!status || house.status === status));
      state.housesVisible = Math.max(ADMIN_PAGE_SIZE, state.housesVisible || ADMIN_PAGE_SIZE);
      await refreshOpenEditors();
      renderAdminHouseList("houses");
      syncPhotoCachePolling();
    } catch (err) {
      $("houses-list").innerHTML = `<div class="card err">${escapeHtml(err.message || "Houses could not be loaded.")}</div>`;
    }
  }

  async function openHouseEditor(houseId) {
    const house = await ensureAdminHouse(houseId);
    if (!house) throw new Error("House not found.");
    state.openEditors.add(houseId);
    renderAdminHouseList(state.tab === "pending" ? "pending" : "houses");
  }

  async function refreshOpenEditors() {
    const ids = [...state.openEditors];
    for (const houseId of ids) {
      try {
        const data = await api("/api/admin/houses/" + houseId);
        if (data.house) state.houseDetails[houseId] = data.house;
      } catch (_err) {
        state.openEditors.delete(houseId);
        delete state.houseDetails[houseId];
      }
    }
  }

  async function downloadAdminFile(path, options, filename) {
    const headers = { ...(options.headers || {}) };
    if (!(options.body instanceof FormData) && options.body) headers["Content-Type"] = "application/json";
    if (state.token) headers.Authorization = "Bearer " + state.token;
    const res = await fetch(API + path, { ...options, headers });
    if (res.status === 401) {
      logout();
      throw new Error("Please sign in again.");
    }
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.error || "Download failed");
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }

  function formatStamp(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return value;
    return date.toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });
  }

  function formatAnswer(field, value, application) {
    if (!field) return value == null || value === "" ? "—" : String(value);
    if (field.type === "file_upload") {
      const files = (application.attachments || []).filter((item) => item.field_id === field.id);
      return files.length ? files.map((item) => item.original_name || item.filename).join(", ") : "—";
    }
    if (field.type === "multi_select") return Array.isArray(value) && value.length ? value.join(", ") : "—";
    if (field.type === "yes_no") return value === "yes" ? "Yes" : value === "no" ? "No" : "—";
    if (field.type === "checkbox") return value === "yes" || value === true ? "Yes" : "No";
    if (field.options_source === "houses") return application.house_title || application.house_address || value || "—";
    if (value == null || value === "" || (Array.isArray(value) && !value.length)) return "—";
    return String(value);
  }

  async function loadApps() {
    const status = $("app-status-filter").value;
    const data = await api("/api/admin/applications" + (status ? "?status=" + encodeURIComponent(status) : ""));
    state.apps = data.applications || [];
    $("app-list").innerHTML = state.apps.map((item) => `<article class="item">
      <div class="item-head">
        <label class="choice app-select"><input type="checkbox" data-app-select="${item.id}" ${state.selectedApps.has(item.id) ? "checked" : ""}> Select</label>
        <div>
          <strong>${escapeHtml(item.full_name || "Applicant")}</strong>
          <div class="muted">${escapeHtml(item.reference_id)} · ${escapeHtml(item.house_title || item.house_address || "No house selected")}</div>
        </div>
        <span class="muted">${escapeHtml(item.status)}</span>
      </div>
      <div>${escapeHtml(item.email || "No email")} · ${escapeHtml(item.phone || "No phone")}</div>
      <div class="muted">Move-in ${escapeHtml(item.move_in_date || "—")} · ${escapeHtml(item.lease_term || "Lease term n/a")}</div>
      <div class="muted">Submitted ${escapeHtml(formatStamp(item.created_at))} · Files ${item.file_count || 0}</div>
      <div class="row">
        <button class="btn btn-secondary" type="button" data-view-app="${item.id}">View Application</button>
        <button class="btn btn-secondary" type="button" data-pdf-app="${item.id}">Download PDF</button>
        <select data-app-status="${item.id}">
          ${["new", "reviewing", "approved", "declined"].map((status) => `<option ${item.status === status ? "selected" : ""}>${status}</option>`).join("")}
        </select>
        <input data-app-notes="${item.id}" value="${escapeHtml(item.admin_notes || "")}" placeholder="Admin notes">
        <button class="btn btn-primary" type="button" data-save-app="${item.id}">Save</button>
        <button class="btn btn-danger" type="button" data-del-app="${item.id}">Delete</button>
      </div>
    </article>`).join("") || `<div class="card muted">No applications yet.</div>`;
    $("apps-select-all").checked = state.apps.length > 0 && state.apps.every((item) => state.selectedApps.has(item.id));
    await refreshStats();
  }

  async function openApplicationDetail(appId) {
    const data = await api("/api/admin/applications/" + appId);
    const item = data.application;
    const snapshot = item.form_snapshot || { fields: [] };
    const answers = item.answers || {};
    state.applyPreviewUrls.forEach((url) => URL.revokeObjectURL(url));
    state.applyPreviewUrls = [];
    const answersHtml = (snapshot.fields || []).map((field) => `<div class="app-answer">
      <strong>${escapeHtml(field.label)}</strong>
      <div>${escapeHtml(formatAnswer(field, answers[field.id], item))}</div>
    </div>`).join("") || `<p class="muted">No saved answers.</p>`;
    $("app-detail-title").textContent = (item.full_name || "Applicant") + " · " + (item.reference_id || "");
    $("app-detail-body").innerHTML = `
      <p class="muted">${escapeHtml(item.email || "")} · ${escapeHtml(item.phone || "")}</p>
      <p class="muted">${escapeHtml(item.house_title || item.house_address || "No house selected")} · ${escapeHtml(formatStamp(item.created_at))} · ${escapeHtml(item.status)}</p>
      ${answersHtml}
      <div class="app-files" id="app-detail-files"></div>
      <div class="row" style="margin-top:12px">
        <button class="btn btn-primary" type="button" data-pdf-app="${item.id}">Download PDF</button>
      </div>`;
    openAdminModal($("app-detail-modal"));
    const filesWrap = $("app-detail-files");
    for (const file of item.attachments || []) {
      const card = document.createElement("div");
      card.className = "app-file-card no-preview";
      const link = document.createElement("a");
      link.href = "#";
      link.textContent = "Download " + (file.original_name || file.filename);
      link.addEventListener("click", async (event) => {
        event.preventDefault();
        await downloadAdminFile(file.url, { method: "GET" }, file.original_name || file.filename);
      });
      if ((file.kind === "image") || String(file.content_type || "").startsWith("image/")) {
        try {
          const headers = {};
          if (state.token) headers.Authorization = "Bearer " + state.token;
          const res = await fetch(API + file.url, { headers });
          if (res.ok) {
            const blob = await res.blob();
            const url = URL.createObjectURL(blob);
            state.applyPreviewUrls.push(url);
            const img = document.createElement("img");
            img.src = url;
            img.alt = file.original_name || "Uploaded image";
            card.classList.remove("no-preview");
            card.appendChild(img);
          }
        } catch (_err) {}
      }
      card.appendChild(link);
      filesWrap.appendChild(card);
    }
  }

  const FIELD_TYPES = [
    ["short_text", "Short text"],
    ["long_text", "Long text"],
    ["number", "Number"],
    ["date", "Date selection"],
    ["yes_no", "Yes or No"],
    ["dropdown", "Drop down menu"],
    ["single_select", "One option selection"],
    ["multi_select", "Multiple option selection"],
    ["file_upload", "Image & file upload"],
    ["checkbox", "Checkbox"],
  ];

  function fieldTypeLabel(type) {
    const found = FIELD_TYPES.find((item) => item[0] === type);
    return found ? found[1] : type;
  }

  function newFieldId(label) {
    const existing = new Set((state.formSchema.fields || []).map((field) => field.id));
    let base = String(label || "field").toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "") || "field";
    if (!/^[a-z]/.test(base)) base = "field_" + base;
    let candidate = base.slice(0, 64);
    let index = 2;
    while (existing.has(candidate)) {
      candidate = (base.slice(0, 60) + "_" + index).slice(0, 64);
      index += 1;
    }
    return candidate;
  }

  function blankField(type) {
    const label = fieldTypeLabel(type);
    const field = {
      id: newFieldId(label),
      type,
      label,
      required: false,
      placeholder: "",
      help_text: "",
      options: ["dropdown", "single_select", "multi_select"].includes(type) ? ["Option 1", "Option 2"] : [],
      multiple: type === "file_upload",
      accept: type === "file_upload" ? ["image", "pdf", "document"] : [],
      options_source: "",
      maps_to: "",
      section: "",
      default: "",
    };
    field.maps_to = field.id;
    return field;
  }

  function selectedField() {
    return (state.formSchema.fields || []).find((field) => field.id === state.selectedFieldId) || null;
  }

  function renderBuilderPreview() {
    const schema = state.formSchema || { fields: [] };
    let currentSection = "";
    $("builder-preview").innerHTML = `<strong>${escapeHtml(schema.title || "Rental application")}</strong>
      <p class="muted">${escapeHtml(schema.intro || "")}</p>` + (schema.fields || []).map((field) => {
      const section = field.section || "";
      const heading = section && section !== currentSection ? `<h4 class="builder-section">${escapeHtml(section)}</h4>` : "";
      currentSection = section || currentSection;
      if (field.type === "long_text") return `${heading}<label class="field"><span>${escapeHtml(field.label)}</span><textarea disabled placeholder="${escapeHtml(field.placeholder || "")}"></textarea></label>`;
      if (field.type === "dropdown") return `${heading}<label class="field"><span>${escapeHtml(field.label)}</span><select disabled><option>${escapeHtml(field.default || field.placeholder || "Select")}</option>${(field.options || []).map((option) => `<option>${escapeHtml(option)}</option>`).join("")}</select></label>`;
      if (field.type === "yes_no") return `${heading}<div class="field"><span>${escapeHtml(field.label)}</span><div>${field.default === "yes" ? "Yes" : field.default === "no" ? "No" : "Yes / No"}</div></div>`;
      if (field.type === "checkbox") return `${heading}<label class="choice"><input type="checkbox" disabled> ${escapeHtml(field.label)}</label>`;
      if (field.type === "single_select" || field.type === "multi_select") return `${heading}<div class="field"><span>${escapeHtml(field.label)}</span><div>${(field.options || []).map((option) => escapeHtml(option)).join(" · ")}</div></div>`;
      if (field.type === "file_upload") return `${heading}<div class="field"><span>${escapeHtml(field.label)}</span><div class="muted">${field.multiple ? "Multiple files" : "One file"} · ${(field.accept || []).join(", ")}</div></div>`;
      return `${heading}<label class="field"><span>${escapeHtml(field.label)}</span><input disabled placeholder="${escapeHtml(field.placeholder || field.type)}"></label>`;
    }).join("");
  }

  function renderBuilderEditor() {
    const field = selectedField();
    if (!field) {
      $("builder-editor").innerHTML = `<p class="muted">Select a field to edit its label, help text, required setting, and options.</p>`;
      return;
    }
    const optionEditor = ["dropdown", "single_select", "multi_select"].includes(field.type) && field.options_source !== "houses"
      ? `<div class="field"><span>Options</span>${(field.options || []).map((option, index) => `<div class="option-row">
          <input data-option-index="${index}" value="${escapeHtml(option)}">
          <button class="btn btn-secondary" type="button" data-option-up="${index}">Up</button>
          <button class="btn btn-secondary" type="button" data-option-down="${index}">Down</button>
          <button class="btn btn-danger" type="button" data-option-del="${index}">Remove</button>
        </div>`).join("")}
        <button class="btn btn-secondary" type="button" id="builder-add-option">Add option</button></div>`
      : field.options_source === "houses" ? `<p class="muted">This drop down lists currently published homes.</p>` : "";
    const fileEditor = field.type === "file_upload" ? `
      <label class="choice"><input type="checkbox" id="builder-multiple" ${field.multiple ? "checked" : ""}> Allow multiple images/files</label>
      <div class="field"><span>Accepted file types</span>
        <label class="choice"><input type="checkbox" data-accept="image" ${(field.accept || []).includes("image") ? "checked" : ""}> Images</label>
        <label class="choice"><input type="checkbox" data-accept="pdf" ${(field.accept || []).includes("pdf") ? "checked" : ""}> PDFs</label>
        <label class="choice"><input type="checkbox" data-accept="document" ${(field.accept || []).includes("document") ? "checked" : ""}> Documents</label>
      </div>` : "";
    $("builder-editor").innerHTML = `
      <label class="field"><span>Question / label</span><input id="builder-label" value="${escapeHtml(field.label)}"></label>
      <label class="field"><span>Section</span><input id="builder-section" value="${escapeHtml(field.section || "")}" placeholder="Applicant Information"></label>
      <label class="field"><span>Placeholder / help text</span><input id="builder-placeholder" value="${escapeHtml(field.placeholder || "")}"></label>
      <label class="field"><span>Help text</span><textarea id="builder-help">${escapeHtml(field.help_text || "")}</textarea></label>
      <label class="field"><span>Default value</span><input id="builder-default" value="${escapeHtml(field.default || "")}" placeholder="Optional default"></label>
      <label class="choice"><input type="checkbox" id="builder-required" ${field.required ? "checked" : ""}> Required</label>
      ${optionEditor}
      ${fileEditor}
      <div class="row">
        <button class="btn btn-secondary" type="button" id="builder-duplicate">Duplicate field</button>
        <button class="btn btn-danger" type="button" id="builder-delete">Delete field</button>
      </div>`;
  }

  function renderFormBuilder() {
    const schema = state.formSchema;
    if (!schema) return;
    $("builder-title").value = schema.title || "";
    $("builder-intro").value = schema.intro || "";
    $("builder-add-types").innerHTML = FIELD_TYPES.map(([type, label]) =>
      `<button class="chip" type="button" data-add-field="${type}">${escapeHtml(label)}</button>`
    ).join("");
    $("builder-fields").innerHTML = (schema.fields || []).map((field, index) => `<article class="builder-field ${field.id === state.selectedFieldId ? "active" : ""}" draggable="true" data-field-id="${field.id}">
      <div class="builder-field-head">
        <div>
          <div class="builder-type">${escapeHtml(fieldTypeLabel(field.type))}${field.section ? " · " + escapeHtml(field.section) : ""}</div>
          <strong>${escapeHtml(field.label)}</strong>
          <div class="muted">${field.required ? "Required" : "Optional"} · ${index + 1} of ${schema.fields.length}</div>
        </div>
      </div>
      <div class="row">
        <button class="btn btn-secondary" type="button" data-move-field="${field.id}" data-dir="-1">Move Up</button>
        <button class="btn btn-secondary" type="button" data-move-field="${field.id}" data-dir="1">Move Down</button>
        <button class="btn btn-secondary" type="button" data-select-field="${field.id}">Edit</button>
      </div>
    </article>`).join("") || `<p class="muted">No fields yet. Add a field to start.</p>`;
    renderBuilderEditor();
    renderBuilderPreview();
  }

  async function loadFormBuilder() {
    const data = await api("/api/admin/application-form");
    state.formSchema = data.schema;
    state.defaultSchema = data.default_schema;
    if (!state.selectedFieldId && state.formSchema.fields[0]) state.selectedFieldId = state.formSchema.fields[0].id;
    renderFormBuilder();
  }

  function moveField(fieldId, direction) {
    const fields = state.formSchema.fields;
    const index = fields.findIndex((field) => field.id === fieldId);
    const next = index + direction;
    if (index < 0 || next < 0 || next >= fields.length) return;
    const [item] = fields.splice(index, 1);
    fields.splice(next, 0, item);
    renderFormBuilder();
  }

  function syncEditorIntoField() {
    const field = selectedField();
    if (!field || !$("builder-label")) return;
    field.label = $("builder-label").value.trim() || field.label;
    if ($("builder-section")) field.section = $("builder-section").value.trim();
    field.placeholder = $("builder-placeholder").value;
    field.help_text = $("builder-help").value;
    if ($("builder-default")) field.default = $("builder-default").value.trim();
    field.required = $("builder-required").checked;
    if ($("builder-multiple")) field.multiple = $("builder-multiple").checked;
    const acceptBoxes = [...document.querySelectorAll("[data-accept]")];
    if (acceptBoxes.length) field.accept = acceptBoxes.filter((box) => box.checked).map((box) => box.getAttribute("data-accept"));
    document.querySelectorAll("[data-option-index]").forEach((input) => {
      field.options[Number(input.getAttribute("data-option-index"))] = input.value;
    });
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
    try {
      await loadGeminiKeys();
    } catch (err) {
      $("gemini-key-list").innerHTML = `<p class="muted">Gemini API keys could not be loaded right now.</p>`;
      $("gemini-key-error").hidden = false;
      $("gemini-key-error").textContent = err.message;
    }
    fillAutoPriceReviewForm(settings);
  }

  function geminiKeyRowHtml(item, index, total) {
    const quota = item.quota_exhausted_at
      ? `<span class="gemini-badge quota">Quota hit · ${escapeHtml(formatStamp(item.quota_exhausted_at))}</span>`
      : "";
    const active = item.is_active ? `<span class="gemini-badge active">Active</span>` : "";
    return `<article class="gemini-key-row${item.is_active ? " is-active" : ""}" data-gemini-key="${item.id}">
      <div class="gemini-key-head">
        <div>
          <strong>${escapeHtml(item.label || ("Key " + (index + 1)))}</strong>
          <div class="gemini-key-preview">${escapeHtml(item.masked_key || "••••")}</div>
          <div class="muted">Fallback position ${index + 1} of ${total}${item.last_used_at ? " · Last used " + escapeHtml(formatStamp(item.last_used_at)) : ""}</div>
          ${item.last_error ? `<div class="muted">${escapeHtml(item.last_error)}</div>` : ""}
        </div>
        <div class="gemini-key-meta">${active}${quota}</div>
      </div>
      <div class="row">
        <button class="btn btn-secondary" type="button" data-gemini-activate="${item.id}" ${item.is_active ? "disabled" : ""}>Set Active</button>
        <button class="btn btn-secondary" type="button" data-gemini-move="${item.id}" data-dir="-1" ${index === 0 ? "disabled" : ""}>Move Up</button>
        <button class="btn btn-secondary" type="button" data-gemini-move="${item.id}" data-dir="1" ${index === total - 1 ? "disabled" : ""}>Move Down</button>
        <button class="btn btn-danger" type="button" data-gemini-delete="${item.id}">Delete</button>
      </div>
    </article>`;
  }

  async function loadGeminiKeys() {
    const data = await api("/api/admin/gemini-keys");
    const keys = data.keys || [];
    state.geminiKeys = keys;
    $("gemini-key-list").innerHTML = keys.map((item, index) => geminiKeyRowHtml(item, index, keys.length)).join("")
      || `<p class="muted">No Gemini API keys yet. Add a key below to start address lookups.</p>`;
  }

  function selectedRadio(form, name, fallback) {
    const checked = form.querySelector(`input[name="${name}"]:checked`);
    return checked ? checked.value : fallback;
  }

  function snapReviewAmount(value, step) {
    const amount = Number(value);
    if (!Number.isFinite(amount) || amount <= 0) return step;
    return Math.max(step, Math.round(amount / step) * step);
  }

  function snapFloorAmount(value, step) {
    const amount = Number(value);
    if (!Number.isFinite(amount) || amount < 50) return 50;
    return Math.max(50, Math.round(amount / step) * step);
  }

  function reviewAmounts(step, minimum, maximum) {
    const amounts = [];
    for (let amount = minimum; amount <= maximum; amount += step) amounts.push(amount);
    return amounts;
  }

  function floorReviewAmounts(step, minimum, maximum) {
    if (!Number.isFinite(minimum) || !Number.isFinite(maximum) || minimum < 50 || maximum < minimum) return [];
    const start = Math.ceil(minimum / step) * step;
    const amounts = [];
    for (let amount = start; amount <= maximum; amount += step) amounts.push(amount);
    return amounts;
  }

  function formatAmountList(amounts) {
    const labels = amounts.map((amount) => "$" + Number(amount).toLocaleString());
    if (labels.length <= 1) return labels[0] || "";
    if (labels.length === 2) return labels.join(" or ");
    return labels.slice(0, -1).join(", ") + ", or " + labels[labels.length - 1];
  }

  function updateAutoPriceReviewPreview(snap) {
    const form = $("auto-price-review-form");
    if (!form) return;
    const enabled = form.elements.auto_price_review_enabled.checked;
    const mode = selectedRadio(form, "auto_price_review_mode", "subtract");
    const step = Number(selectedRadio(form, "auto_price_review_step", "50")) === 100 ? 100 : 50;
    const minInput = form.elements.auto_price_review_min;
    const maxInput = form.elements.auto_price_review_max;
    const floorMinInput = form.elements.auto_price_review_floor_min;
    const floorMaxInput = form.elements.auto_price_review_floor_max;
    minInput.step = String(step);
    maxInput.step = String(step);
    minInput.min = String(step);
    maxInput.min = String(step);
    if (floorMinInput) {
      floorMinInput.step = String(step);
      floorMinInput.min = "50";
    }
    if (floorMaxInput) {
      floorMaxInput.step = String(step);
      floorMaxInput.min = "50";
    }
    let minimum = Number(minInput.value);
    let maximum = Number(maxInput.value);
    let floorMin = Number(floorMinInput && floorMinInput.value);
    let floorMax = Number(floorMaxInput && floorMaxInput.value);
    if (snap) {
      minimum = snapReviewAmount(minInput.value, step);
      maximum = snapReviewAmount(maxInput.value, step);
      if (maximum < minimum) maximum = minimum;
      minInput.value = String(minimum);
      maxInput.value = String(maximum);
      if (floorMinInput && floorMaxInput) {
        floorMin = snapFloorAmount(floorMinInput.value, step);
        floorMax = snapFloorAmount(floorMaxInput.value, step);
        if (floorMax < floorMin) floorMax = floorMin;
        floorMinInput.value = String(floorMin);
        floorMaxInput.value = String(floorMax);
      }
    }
    const preview = $("auto-price-review-preview");
    if (!enabled) {
      preview.textContent = "Auto price review is off. Newly added homes keep the official rent from lookup, import, or manual add.";
      return;
    }
    if (!Number.isFinite(minimum) || !Number.isFinite(maximum) || minimum < step || maximum < minimum || minimum % step || maximum % step) {
      preview.textContent = `Enter a minimum and maximum in $${step} steps, with minimum no higher than maximum.`;
      return;
    }
    const floorAmounts = floorReviewAmounts(step, floorMin, floorMax);
    if (!Number.isFinite(floorMin) || !Number.isFinite(floorMax) || floorMin < 50 || floorMax < floorMin || !floorAmounts.length) {
      preview.textContent = `Enter a minimum rent fallback range of at least $50, with at least one clean $${step} amount between the min and max.`;
      return;
    }
    const amounts = reviewAmounts(step, minimum, maximum);
    const verb = mode === "add" ? "add" : "subtract";
    const prep = mode === "add" ? "to" : "from";
    preview.textContent = `When enabled, newly added homes will randomly ${verb} ${formatAmountList(amounts)} ${prep} the official rent before review. If the reviewed rent falls below ${moneyLabel(floorMin)}, a clean $${step} amount between ${moneyLabel(floorMin)} and ${moneyLabel(floorMax)} is picked instead.`;
  }

  function fillAutoPriceReviewForm(settings) {
    const form = $("auto-price-review-form");
    if (!form) return;
    form.elements.auto_price_review_enabled.checked = String(settings.auto_price_review_enabled ?? "0") === "1";
    const mode = settings.auto_price_review_mode === "add" ? "add" : "subtract";
    form.querySelectorAll('input[name="auto_price_review_mode"]').forEach((input) => {
      input.checked = input.value === mode;
    });
    const step = String(settings.auto_price_review_step) === "100" ? "100" : "50";
    form.querySelectorAll('input[name="auto_price_review_step"]').forEach((input) => {
      input.checked = input.value === step;
    });
    form.elements.auto_price_review_min.value = settings.auto_price_review_min || "50";
    form.elements.auto_price_review_max.value = settings.auto_price_review_max || "200";
    if (form.elements.auto_price_review_floor_min) {
      form.elements.auto_price_review_floor_min.value = settings.auto_price_review_floor_min || "1800";
    }
    if (form.elements.auto_price_review_floor_max) {
      form.elements.auto_price_review_floor_max.value = settings.auto_price_review_floor_max || "1950";
    }
    updateAutoPriceReviewPreview(true);
  }

  function selectedIds(group) {
    const selected = group === "pending" ? state.selectedPending : state.selectedHouses;
    if (selected.size) return [...selected];
    return [...document.querySelectorAll(`[data-select-group="${group}"]:checked`)].map((input) => input.getAttribute("data-select"));
  }

  function setSelectAll(group, checked) {
    const houses = group === "pending" ? state.pending : state.houses;
    const selected = group === "pending" ? state.selectedPending : state.selectedHouses;
    selected.clear();
    if (checked) houses.forEach((house) => selected.add(house.id));
    document.querySelectorAll(`[data-select-group="${group}"]`).forEach((input) => { input.checked = checked; });
  }

  async function saveHouse(form) {
    const id = form.getAttribute("data-edit");
    const payload = {};
    HOUSE_FIELDS.forEach((field) => {
      payload[field] = resolvedHouseField(form, field);
    });
    payload.amenities = payload.amenities.split(",").map((item) => item.trim()).filter(Boolean);
    payload.virtual_tour_enabled = Boolean(form.elements.virtual_tour_enabled && form.elements.virtual_tour_enabled.checked && payload.virtual_tour_url);
    payload.rent_comparisons = collectRentComparisons(form);
    if (payload.rent_price !== "" && payload.rent_price != null) payload.deposit = payload.rent_price;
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
      await loadPushPanel().catch(() => {});
      await consumeIncomingPushLink().catch(() => {});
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

  $("lookup-address").addEventListener("input", () => {
    scheduleDuplicateCheck("lookup", async () => {
      try {
        const data = await checkDuplicateAddresses([$("lookup-address").value]);
        renderDuplicateBanner("lookup-duplicate", data);
      } catch (_err) {
        renderDuplicateBanner("lookup-duplicate", null);
      }
    });
  });

  $("batch-addresses").addEventListener("input", () => {
    scheduleDuplicateCheck("batch", async () => {
      try {
        const addresses = $("batch-addresses").value.split("\n").map((line) => line.trim()).filter(Boolean);
        const data = await checkDuplicateAddresses(addresses);
        renderDuplicateBanner("batch-duplicate", data);
      } catch (_err) {
        renderDuplicateBanner("batch-duplicate", null);
      }
    });
  });

  $("lookup-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("lookup-status").textContent = "Looking up address…";
    try {
      const address = $("lookup-address").value.trim();
      const preview = await checkDuplicateAddresses([address]);
      renderDuplicateBanner("lookup-duplicate", preview);
      const data = await api("/api/admin/lookup", { method: "POST", body: JSON.stringify({ address }) });
      renderDuplicateBanner("lookup-duplicate", data);
      $("lookup-status").textContent = "Added to pending review. " + (data.image_status || ("Photos downloaded: " + data.photos_downloaded + ".")) + ((data.warnings || []).length ? " Warnings: " + data.warnings.join(" ") : "") + (data.is_duplicate ? " " + (data.duplicate_warning || "Duplicate address found.") : "");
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
      const preview = await checkDuplicateAddresses(addresses);
      renderDuplicateBanner("batch-duplicate", preview);
      const data = await api("/api/admin/lookup-batch", { method: "POST", body: JSON.stringify({ addresses }) });
      const failed = (data.results || []).filter((item) => !item.ok).map((item) => item.address + ": " + item.error);
      const dupes = (data.results || []).filter((item) => item.is_duplicate);
      renderDuplicateBanner("batch-duplicate", { is_duplicate: dupes.length > 0, results: dupes });
      $("batch-status").textContent = data.succeeded + " succeeded, " + data.failed + " failed." + (failed.length ? " " + failed.join(" · ") : "") + (dupes.length ? " " + dupes.length + " duplicate address" + (dupes.length === 1 ? "" : "es") + " found." : "");
      await refreshStats();
    } catch (err) {
      $("batch-status").textContent = err.message;
    }
  });

  function promptAddressValues() {
    return [...document.querySelectorAll(".prompt-address")].map((input) => input.value.trim()).filter(Boolean);
  }

  function inferPromptStateFromAddress(address) {
    const text = String(address || "");
    if (/\b(FL|Florida)\b/i.test(text) || /\b3[2-4]\d{3}\b/.test(text)) return "FL";
    if (/\b(CA|California)\b/i.test(text) || /\b9[0-6]\d{3}\b/.test(text)) return "CA";
    return "";
  }

  function selectedPromptState() {
    const selected = ($("prompt-state") && $("prompt-state").value) || "auto";
    if (selected === "FL" || selected === "CA") return selected;
    const found = [];
    promptAddressValues().forEach((address) => {
      const stateCode = inferPromptStateFromAddress(address);
      if (stateCode && !found.includes(stateCode)) found.push(stateCode);
    });
    return found.length === 1 ? found[0] : "CA";
  }

  function promptStateLabel(stateCode) {
    return stateCode === "FL" ? "Florida — AMH Homes" : "California — Standard / Previous version";
  }

  function promptLeadText(stateCode) {
    if (stateCode === "FL") {
      return "Florida prompt: take property details, photos, and the 3D tour link only from the matching amh.com listing, use that listing’s rent as the official rent, and record Zillow, Redfin, Rent.com, Apartments.com, Realtor.com, Trulia, and similar sites only for Compare Rent. Renter-facing text must never name the listing source.";
    }
    return "California prompt: previous standard lookup. Report the official rent — typically Zillow, Redfin, Rent.com, or the top real estate website — record other sites’ rents, and collect accurate photo URLs from one source only, preferring Zillow, then Redfin, then Rent.com.";
  }

  function fillPromptTemplate(addresses) {
    const promptState = selectedPromptState();
    const template = (state.promptTemplates && state.promptTemplates[promptState]) || state.promptTemplate || $("prompt-output").value || "";
    const placeholder = promptState === "FL" ? "<Paste Florida Address 1 here>" : "<Paste California Address 1 here>";
    const lines = (addresses.length ? addresses : [placeholder]).map((address, index) => (index + 1) + ". " + address);
    const block = "[ADDRESSES_START]\n" + lines.join("\n") + "\n[ADDRESSES_END]";
    const start = template.lastIndexOf("[ADDRESSES_START]");
    const end = template.lastIndexOf("[ADDRESSES_END]");
    if (start >= 0 && end > start && template.slice(start, end).includes("\n")) {
      return (template.slice(0, start) + block + template.slice(end + "[ADDRESSES_END]".length)).trim();
    }
    return (template.trim() + "\n\n" + block).trim();
  }

  function promptPushInstructions() {
    if (!$("prompt-include-push") || !$("prompt-include-push").checked) return "";
    const config = state.pushConfig || {};
    const endpoint = config.endpoint_url || "https://realty-api.axionswap.com/api/ingest/<token>";
    const headerEndpoint = endpoint.replace(/\/api\/ingest\/[^/]+$/, "/api/ingest");
    const adminBase = (config.admin_push_base_url || "https://openporch.homes/admin/").replace(/\/?$/, "/");
    const mode = (document.querySelector('input[name="prompt_push_mode"]:checked') || {}).value || "webhook";
    if (mode === "link") {
      return [
        "",
        "OPENPORCH 1-CLICK PUSH DELIVERY",
        "After you finish the Florida and California rental report, keep the exact report text unchanged.",
        "The only extra content allowed after the report is one clickable Markdown link at the end of your reply:",
        "[Push these homes to OpenPorch for admin review](" + adminBase + "#push=<url-safe-base64-json>)",
        "Encode a JSON object as URL-safe Base64 with no padding: {\"report_text\":\"<the exact report>\",\"source_label\":\"<your AI name>\"}.",
        "If the encoded report is too long for one URL, do not truncate the report. Output the full report clearly so it can be pasted into a public Pastebin/Gist/raw link or directly into OpenPorch Admin.",
        "Do not claim the homes are published. An OpenPorch admin must Accept or Reject the Incoming Push Request before any house enters Review.",
      ].join("\n");
    }
    return [
      "",
      "OPENPORCH DIRECT WEBHOOK PUSH",
      "After you finish the Florida and California rental report, POST the exact formatted report text to:",
      endpoint,
      "Use Content-Type: text/plain, or JSON {\"report_text\":\"<the exact report>\",\"source_label\":\"<your AI name>\"}.",
      "You may also send header X-OpenPorch-Push-Token or Authorization: Bearer <token> to POST " + headerEndpoint + ".",
      "Do not change the report schema. A successful push only queues Incoming Push Requests. An OpenPorch admin must Accept or Reject before any house enters Review.",
    ].join("\n");
  }

  function renderPromptLive() {
    const promptState = selectedPromptState();
    if ($("prompt-state-label")) $("prompt-state-label").textContent = promptStateLabel(promptState);
    if ($("prompt-lead")) $("prompt-lead").textContent = promptLeadText(promptState);
    $("prompt-output").value = (fillPromptTemplate(promptAddressValues()) + promptPushInstructions()).trim();
  }

  function setAddressRows(addresses) {
    const list = $("prompt-address-list");
    const values = addresses.length ? addresses : [""];
    list.innerHTML = values.map((address, index) => `<div class="prompt-address-row">
      <label class="field"><span>Address ${index + 1}</span><input class="prompt-address" type="text" value="${escapeHtml(address)}" placeholder="1200 Brickell Ave, Miami, FL" autocomplete="street-address"></label>
      ${values.length > 1 ? `<button class="btn btn-secondary" type="button" data-remove-address="${index}">Remove</button>` : ""}
    </div>`).join("");
    $("prompt-addresses").value = values.filter(Boolean).join("\n");
    renderPromptLive();
  }

  async function loadPromptTemplate() {
    const data = await api("/api/admin/ai-prompt");
    state.promptTemplates = data.templates || { CA: data.template || data.prompt || "", FL: data.template || data.prompt || "" };
    state.promptTemplate = state.promptTemplates.CA || data.template || data.prompt || "";
    if (!state.pushConfig) {
      try { state.pushConfig = await api("/api/admin/push-config"); } catch (_err) { state.pushConfig = null; }
    }
    renderPromptLive();
  }

  if ($("prompt-state")) $("prompt-state").addEventListener("change", renderPromptLive);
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
      ? "Paste the Florida or California rental report, including ===BEGIN_CALIFORNIA_RENTAL_REPORT===. Markdown ```text fences are stripped automatically."
      : '{"title":"..."} or [{"title":"..."}]';
    $("import-file").disabled = !report;
  }
  $("import-mode-report").addEventListener("click", () => setImportMode("report"));
  $("import-mode-json").addEventListener("click", () => setImportMode("json"));

  async function previewImportDuplicates() {
    const reportMode = $("import-mode-report").getAttribute("aria-pressed") === "true";
    const file = $("import-file").files[0];
    let text = $("import-json").value;
    if (file && reportMode) text = await file.text();
    if (!String(text || "").trim()) {
      renderDuplicateBanner("import-duplicate", null);
      return;
    }
    const data = await checkDuplicateAddresses([], { text, format: reportMode ? "report" : "json" });
    renderDuplicateBanner("import-duplicate", data);
  }

  $("import-json").addEventListener("input", () => {
    scheduleDuplicateCheck("import", () => previewImportDuplicates().catch(() => renderDuplicateBanner("import-duplicate", null)));
  });
  $("import-file").addEventListener("change", () => {
    previewImportDuplicates().catch(() => renderDuplicateBanner("import-duplicate", null));
  });

  $("import-houses").addEventListener("click", async () => {
    $("import-status").textContent = "Importing…";
    $("import-notes").hidden = true;
    $("import-duplicate-results").hidden = true;
    const destination = $("import-destination").value;
    const file = $("import-file").files[0];
    try {
      await previewImportDuplicates().catch(() => {});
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
      const dupes = (data.created || []).filter((item) => item.is_duplicate);
      $("import-status").textContent = data.count + " house" + (data.count === 1 ? "" : "s") + " imported to " + where + ". " + (data.image_status || "") + (missing ? " Add photos from the house editor." : "") + (dupes.length ? " " + dupes.length + " duplicate" + (dupes.length === 1 ? "" : "s") + " found." : "");
      showImportNotes(data);
      renderDuplicateBanner("import-duplicate", { is_duplicate: dupes.length > 0, results: dupes });
      const results = $("import-duplicate-results");
      results.hidden = !dupes.length;
      results.innerHTML = dupes.map((item) => {
        const listName = duplicateListLabel(item.matches || item.existing_matches) || "House List or Review List";
        const address = (item.house && (item.house.address || item.house.title)) || "Imported house";
        return `<li>${escapeHtml(address)} already exists in the ${escapeHtml(listName)}.</li>`;
      }).join("");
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
      state.selectedPending.clear();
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
      state.selectedPending.clear();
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
      state.selectedHouses.clear();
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

  $("auto-price-review-form").addEventListener("input", () => updateAutoPriceReviewPreview(false));
  $("auto-price-review-form").addEventListener("change", () => updateAutoPriceReviewPreview(true));
  $("auto-price-review-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("auto-price-review-status").hidden = true;
    $("auto-price-review-error").hidden = true;
    updateAutoPriceReviewPreview(true);
    const form = event.target;
    try {
      await api("/api/admin/site-settings", {
        method: "PUT",
        body: JSON.stringify({
          auto_price_review_enabled: form.elements.auto_price_review_enabled.checked ? "1" : "0",
          auto_price_review_mode: selectedRadio(form, "auto_price_review_mode", "subtract"),
          auto_price_review_step: selectedRadio(form, "auto_price_review_step", "50"),
          auto_price_review_min: form.elements.auto_price_review_min.value,
          auto_price_review_max: form.elements.auto_price_review_max.value,
          auto_price_review_floor_min: form.elements.auto_price_review_floor_min.value,
          auto_price_review_floor_max: form.elements.auto_price_review_floor_max.value,
        }),
      });
      $("auto-price-review-status").hidden = false;
    } catch (err) {
      $("auto-price-review-error").hidden = false;
      $("auto-price-review-error").textContent = err.message;
    }
  });

  function scheduleManualDuplicateCheck() {
    scheduleDuplicateCheck("manual", async () => {
      try {
        const data = await checkDuplicateAddresses([$("manual-address").value], {
          city: $("manual-city").value,
          zip_code: $("manual-zip").value,
          state: $("manual-state") ? $("manual-state").value : "",
        });
        renderDuplicateBanner("manual-duplicate", data);
      } catch (_err) {
        renderDuplicateBanner("manual-duplicate", null);
      }
    });
  }
  ["manual-address", "manual-city", "manual-zip", "manual-state"].forEach((id) => {
    if ($(id)) $(id).addEventListener("input", scheduleManualDuplicateCheck);
    if ($(id)) $(id).addEventListener("change", scheduleManualDuplicateCheck);
  });

  $("manual-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    const payload = Object.fromEntries(form.entries());
    const preview = await checkDuplicateAddresses([payload.address], { city: payload.city, zip_code: payload.zip_code, state: payload.state });
    renderDuplicateBanner("manual-duplicate", preview);
    const data = await api("/api/admin/houses", { method: "POST", body: JSON.stringify(payload) });
    event.target.reset();
    if (event.target.elements.lease_term) event.target.elements.lease_term.value = "1 year";
    renderDuplicateBanner("manual-duplicate", data);
    await refreshStats();
    switchTab(payload.status === "delisted" ? "houses" : "pending");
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
    const editHouse = event.target.closest("[data-edit-house]");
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
    const viewApp = event.target.closest("[data-view-app]");
    const pdfApp = event.target.closest("[data-pdf-app]");
    const threadBtn = event.target.closest("[data-thread]");
    try {
      if (editHouse) {
        await openHouseEditor(editHouse.getAttribute("data-edit-house"));
        return;
      }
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
      if (share) await openShareListing(share.getAttribute("data-share"));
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
      if (viewApp) await openApplicationDetail(viewApp.getAttribute("data-view-app"));
      if (pdfApp) {
        const id = pdfApp.getAttribute("data-pdf-app");
        const item = state.apps.find((app) => app.id === id);
        await downloadAdminFile("/api/admin/applications/" + id + "/pdf", { method: "GET" }, ((item && item.reference_id) || id) + ".pdf");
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
    const rentInput = event.target.closest('form[data-edit] input[name="rent_price"]');
    if (rentInput) {
      const form = rentInput.closest("form[data-edit]");
      if (form && form.elements.deposit) form.elements.deposit.value = rentInput.value;
    }
    const input = event.target.closest("[data-tour-url]");
    if (!input) return;
    const toggle = document.querySelector('[data-tour-toggle="' + input.getAttribute("data-tour-url") + '"]');
    if (!toggle) return;
    const hasUrl = /^https?:\/\//i.test(input.value.trim());
    toggle.disabled = !hasUrl;
    toggle.checked = hasUrl;
  });

  document.body.addEventListener("click", (event) => {
    const picker = event.target.closest("[data-available-picker]");
    if (picker) openDatePicker(picker);
    const nowBtn = event.target.closest("[data-available-now]");
    if (nowBtn) {
      const field = nowBtn.closest(".available-date-field");
      const pickerInput = field && field.querySelector("[data-available-picker]");
      if (pickerInput) pickerInput.value = "";
      if (field) syncAvailableDateField(field, "Available Now");
    }
  });
  document.body.addEventListener("focusin", (event) => {
    const picker = event.target.closest("[data-available-picker]");
    if (picker) openDatePicker(picker);
  });
  document.body.addEventListener("change", (event) => {
    const picker = event.target.closest("[data-available-picker]");
    if (picker) {
      const field = picker.closest(".available-date-field");
      if (field) syncAvailableDateField(field, picker.value || "");
    }
    const petChoice = event.target.closest("[data-pet-choice]");
    if (petChoice) {
      const custom = petChoice.closest(".pet-policy-field") && petChoice.closest(".pet-policy-field").querySelector("[data-pet-custom]");
      if (!custom) return;
      const isCustom = petChoice.value === "__custom__";
      custom.hidden = !isCustom;
      if (isCustom) custom.focus();
      else custom.value = "";
    }
  });

  function publicSiteUrl() {
    if (location.hostname === "localhost" || location.hostname === "127.0.0.1") {
      return location.origin + "/";
    }
    return "https://openporch.homes/";
  }

  function shareUrlFor(houseId) {
    return API + "/share/" + houseId + "?site=" + encodeURIComponent(publicSiteUrl());
  }

  async function openShareListing(houseId) {
    let house = [...state.houses, ...state.pending].find((item) => item.id === houseId);
    if (!house) return;
    if (house.status !== "public") {
      alert("Publish this house before sharing it. Social previews only work for public listings.");
      return;
    }
    if (!houseCoverUrl(house) || !house.photos) {
      try { house = await ensureAdminHouse(houseId) || house; } catch (_err) { /* share with the compact summary */ }
    }
    const image = houseCoverUrl(house) ? photoUrl(houseCoverUrl(house), ADMIN_THUMB_WIDTH) : "";
    const rent = house.rent_price == null ? "Rent on request" : ("$" + Number(house.rent_price).toLocaleString() + "/mo");
    $("share-preview").innerHTML = `
      ${image ? `<img src="${image}" alt="">` : `<div class="muted">No images found</div>`}
      <strong>${escapeHtml(house.title || house.address)}</strong>
      <div>${escapeHtml(rent)} · ${house.beds ?? "–"} bd · ${house.baths ?? "–"} ba · ${house.sqft ? house.sqft + " sqft" : "Sqft n/a"}</div>
      <div class="muted">${escapeHtml([house.city, house.neighborhood].filter(Boolean).join(" · "))}</div>
    `;
    $("share-link").value = shareUrlFor(houseId);
    $("share-status").hidden = true;
    openAdminModal($("share-modal"));
  }

  $("share-close").addEventListener("click", () => { closeAdminModal($("share-modal")); });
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

  $("house-search").addEventListener("input", () => {
    state.housesVisible = ADMIN_PAGE_SIZE;
    loadHouses();
  });
  $("house-status-filter").addEventListener("change", () => {
    state.housesVisible = ADMIN_PAGE_SIZE;
    loadHouses();
  });
  if ($("pending-more")) $("pending-more").addEventListener("click", () => {
    state.pendingVisible += ADMIN_PAGE_SIZE;
    renderAdminHouseList("pending");
  });
  if ($("houses-more")) $("houses-more").addEventListener("click", () => {
    state.housesVisible += ADMIN_PAGE_SIZE;
    renderAdminHouseList("houses");
  });
  document.body.addEventListener("change", (event) => {
    const box = event.target.closest("[data-select]");
    if (!box) return;
    const group = box.getAttribute("data-select-group");
    const selected = group === "pending" ? state.selectedPending : state.selectedHouses;
    if (box.checked) selected.add(box.getAttribute("data-select"));
    else selected.delete(box.getAttribute("data-select"));
  });
  $("app-status-filter").addEventListener("change", loadApps);
  $("apps-select-all").addEventListener("change", () => {
    if ($("apps-select-all").checked) state.apps.forEach((item) => state.selectedApps.add(item.id));
    else state.apps.forEach((item) => state.selectedApps.delete(item.id));
    loadApps();
  });
  $("app-list").addEventListener("change", (event) => {
    const box = event.target.closest("[data-app-select]");
    if (!box) return;
    const id = box.getAttribute("data-app-select");
    if (box.checked) state.selectedApps.add(id);
    else state.selectedApps.delete(id);
    $("apps-select-all").checked = state.apps.length > 0 && state.apps.every((item) => state.selectedApps.has(item.id));
  });
  $("apps-download-selected").addEventListener("click", async () => {
    const ids = [...state.selectedApps];
    if (!ids.length) {
      alert("Select at least one application.");
      return;
    }
    try {
      await downloadAdminFile("/api/admin/applications/export-zip", { method: "POST", body: JSON.stringify({ ids }) }, "openporch-applications-selected.zip");
    } catch (err) {
      alert(err.message);
    }
  });
  $("apps-download-all").addEventListener("click", async () => {
    try {
      await downloadAdminFile("/api/admin/applications/export-zip", { method: "POST", body: JSON.stringify({ all: true }) }, "openporch-applications-all.zip");
    } catch (err) {
      alert(err.message);
    }
  });
  $("app-detail-close").addEventListener("click", () => { closeAdminModal($("app-detail-modal")); });
  $("app-detail-modal").addEventListener("click", (event) => {
    if (event.target.id === "app-detail-modal") closeAdminModal($("app-detail-modal"));
  });

  $("builder-save").addEventListener("click", async () => {
    $("builder-error").hidden = true;
    $("builder-status").hidden = true;
    syncEditorIntoField();
    state.formSchema.title = $("builder-title").value.trim() || "Rental application";
    state.formSchema.intro = $("builder-intro").value;
    try {
      const data = await api("/api/admin/application-form", { method: "PUT", body: JSON.stringify({ schema: state.formSchema }) });
      state.formSchema = data.schema;
      $("builder-status").hidden = false;
      renderFormBuilder();
    } catch (err) {
      $("builder-error").hidden = false;
      $("builder-error").textContent = err.message;
    }
  });
  $("builder-reset").addEventListener("click", async () => {
    if (!confirm("Reset the application form to the default template?")) return;
    const data = await api("/api/admin/application-form", { method: "POST", body: JSON.stringify({ reset: true }) });
    state.formSchema = data.schema;
    state.selectedFieldId = state.formSchema.fields[0] ? state.formSchema.fields[0].id : "";
    $("builder-status").hidden = false;
    $("builder-status").textContent = "Default template restored.";
    renderFormBuilder();
  });
  $("builder-title").addEventListener("input", () => {
    if (!state.formSchema) return;
    state.formSchema.title = $("builder-title").value;
    renderBuilderPreview();
  });
  $("builder-intro").addEventListener("input", () => {
    if (!state.formSchema) return;
    state.formSchema.intro = $("builder-intro").value;
    renderBuilderPreview();
  });
  $("panel-form-builder").addEventListener("click", (event) => {
    const add = event.target.closest("[data-add-field]");
    const select = event.target.closest("[data-select-field], [data-field-id]");
    const move = event.target.closest("[data-move-field]");
    if (add) {
      syncEditorIntoField();
      const field = blankField(add.getAttribute("data-add-field"));
      state.formSchema.fields.push(field);
      state.selectedFieldId = field.id;
      renderFormBuilder();
      return;
    }
    if (move) {
      syncEditorIntoField();
      moveField(move.getAttribute("data-move-field"), Number(move.getAttribute("data-dir")));
      return;
    }
    if (event.target.closest("[data-option-up], [data-option-down], [data-option-del], #builder-add-option, #builder-duplicate, #builder-delete")) {
      syncEditorIntoField();
      const field = selectedField();
      if (!field) return;
      const up = event.target.closest("[data-option-up]");
      const down = event.target.closest("[data-option-down]");
      const del = event.target.closest("[data-option-del]");
      if (up) {
        const index = Number(up.getAttribute("data-option-up"));
        if (index > 0) {
          const [item] = field.options.splice(index, 1);
          field.options.splice(index - 1, 0, item);
        }
      }
      if (down) {
        const index = Number(down.getAttribute("data-option-down"));
        if (index < field.options.length - 1) {
          const [item] = field.options.splice(index, 1);
          field.options.splice(index + 1, 0, item);
        }
      }
      if (del) field.options.splice(Number(del.getAttribute("data-option-del")), 1);
      if (event.target.closest("#builder-add-option")) field.options.push("Option " + (field.options.length + 1));
      if (event.target.closest("#builder-duplicate")) {
        const copy = JSON.parse(JSON.stringify(field));
        copy.id = newFieldId(field.label + " copy");
        copy.maps_to = copy.id;
        copy.label = field.label + " copy";
        const index = state.formSchema.fields.findIndex((item) => item.id === field.id);
        state.formSchema.fields.splice(index + 1, 0, copy);
        state.selectedFieldId = copy.id;
      }
      if (event.target.closest("#builder-delete") && confirm("Delete this field?")) {
        state.formSchema.fields = state.formSchema.fields.filter((item) => item.id !== field.id);
        state.selectedFieldId = state.formSchema.fields[0] ? state.formSchema.fields[0].id : "";
      }
      renderFormBuilder();
      return;
    }
    if (select && event.target.closest(".builder-field")) {
      syncEditorIntoField();
      state.selectedFieldId = select.getAttribute("data-select-field") || select.getAttribute("data-field-id");
      renderFormBuilder();
    }
  });
  $("panel-form-builder").addEventListener("input", (event) => {
    if (!event.target.closest("#builder-editor")) return;
    syncEditorIntoField();
    renderBuilderPreview();
    const field = selectedField();
    const card = field && document.querySelector(`[data-field-id="${field.id}"] strong`);
    if (card) card.textContent = field.label;
  });
  $("panel-form-builder").addEventListener("change", (event) => {
    if (!event.target.closest("#builder-editor")) return;
    syncEditorIntoField();
    renderBuilderPreview();
  });
  let dragFieldId = "";
  $("builder-fields").addEventListener("dragstart", (event) => {
    const card = event.target.closest("[data-field-id]");
    if (!card) return;
    dragFieldId = card.getAttribute("data-field-id");
    card.classList.add("dragging");
  });
  $("builder-fields").addEventListener("dragend", (event) => {
    const card = event.target.closest("[data-field-id]");
    if (card) card.classList.remove("dragging");
    document.querySelectorAll(".builder-field.drop-target").forEach((node) => node.classList.remove("drop-target"));
  });
  $("builder-fields").addEventListener("dragover", (event) => {
    const card = event.target.closest("[data-field-id]");
    if (!card) return;
    event.preventDefault();
    card.classList.add("drop-target");
  });
  $("builder-fields").addEventListener("drop", (event) => {
    const card = event.target.closest("[data-field-id]");
    if (!card || !dragFieldId) return;
    event.preventDefault();
    const targetId = card.getAttribute("data-field-id");
    if (targetId === dragFieldId) return;
    const fields = state.formSchema.fields;
    const from = fields.findIndex((field) => field.id === dragFieldId);
    const to = fields.findIndex((field) => field.id === targetId);
    if (from < 0 || to < 0) return;
    const [item] = fields.splice(from, 1);
    fields.splice(to, 0, item);
    dragFieldId = "";
    renderFormBuilder();
  });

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

  $("gemini-key-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("gemini-key-status").hidden = true;
    $("gemini-key-error").hidden = true;
    try {
      await api("/api/admin/gemini-keys", {
        method: "POST",
        body: JSON.stringify({
          api_key: $("gemini-key-value").value,
          label: $("gemini-key-label").value.trim(),
          set_active: $("gemini-key-set-active").checked,
        }),
      });
      event.target.reset();
      $("gemini-key-status").hidden = false;
      $("gemini-key-status").textContent = "Gemini API key added.";
      await loadGeminiKeys();
    } catch (err) {
      $("gemini-key-error").hidden = false;
      $("gemini-key-error").textContent = err.message;
    }
  });
  $("gemini-key-list").addEventListener("click", async (event) => {
    const activate = event.target.closest("[data-gemini-activate]");
    const move = event.target.closest("[data-gemini-move]");
    const del = event.target.closest("[data-gemini-delete]");
    $("gemini-key-status").hidden = true;
    $("gemini-key-error").hidden = true;
    try {
      if (activate) {
        await api("/api/admin/gemini-keys/" + activate.getAttribute("data-gemini-activate") + "/activate", {
          method: "PUT",
          body: JSON.stringify({ clear_quota: true }),
        });
        await loadGeminiKeys();
      }
      if (move) {
        const ids = (state.geminiKeys || []).map((item) => item.id);
        const index = ids.indexOf(Number(move.getAttribute("data-gemini-move")));
        const next = index + Number(move.getAttribute("data-dir"));
        if (index < 0 || next < 0 || next >= ids.length) return;
        [ids[index], ids[next]] = [ids[next], ids[index]];
        await api("/api/admin/gemini-keys/reorder", { method: "PUT", body: JSON.stringify({ ids }) });
        await loadGeminiKeys();
      }
      if (del && confirm("Delete this Gemini API key?")) {
        await api("/api/admin/gemini-keys/" + del.getAttribute("data-gemini-delete"), { method: "DELETE" });
        await loadGeminiKeys();
      }
    } catch (err) {
      $("gemini-key-error").hidden = false;
      $("gemini-key-error").textContent = err.message;
    }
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

  function showToast(message) {
    const toast = $("admin-toast");
    if (!toast) return;
    toast.hidden = false;
    toast.textContent = message;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => { toast.hidden = true; }, 5200);
  }

  function sourceBadgeLabel(sourceType) {
    if (sourceType === "public_url") return "Public URL";
    if (sourceType === "prompt_link") return "1-Click Prompt Link";
    return "AI Webhook";
  }

  function moneyOrDash(value) {
    if (value == null || value === "") return "Rent n/a";
    const number = Number(value);
    if (!Number.isFinite(number)) return String(value);
    return "$" + Math.round(number).toLocaleString() + "/mo";
  }

  function renderPushInbox() {
    const inbox = $("push-inbox");
    const rows = state.pushRequests || [];
    if (!rows.length) {
      inbox.innerHTML = `<p class="muted">No ${escapeHtml(state.pushFilter === "all" ? "" : state.pushFilter + " ")}push requests yet.</p>`;
      return;
    }
    inbox.innerHTML = rows.map((item) => {
      const houses = item.houses || (item.parsed_summary && item.parsed_summary.houses) || [];
      const pending = item.status === "pending";
      return `<article class="push-card" data-push-id="${escapeHtml(item.id)}">
        <div class="push-card-head">
          <div>
            <span class="push-source-badge">${escapeHtml(sourceBadgeLabel(item.source_type))}</span>
            <strong>${escapeHtml(item.source_label || "Incoming push")}</strong>
            <div class="muted">${escapeHtml(formatStamp(item.created_at) || item.created_at || "")}${item.source_url ? " · " + escapeHtml(item.source_url) : ""}</div>
          </div>
          <div class="muted">${houses.length} house${houses.length === 1 ? "" : "s"} · ${escapeHtml(item.status)}</div>
        </div>
        ${houses.map((house) => `<details class="push-house">
          <summary>${escapeHtml(house.address || house.title || "Parsed house")} · ${escapeHtml(moneyOrDash(house.rent_price))}${house.is_duplicate ? ' <span class="duplicate-badge">Duplicate</span>' : ""}</summary>
          <div class="muted">${escapeHtml([house.beds != null ? house.beds + " bd" : "", house.baths != null ? house.baths + " ba" : "", (house.photo_count || 0) + " photo URL" + ((house.photo_count || 0) === 1 ? "" : "s")].filter(Boolean).join(" · "))}</div>
          ${house.duplicate_warning ? `<div class="muted">${escapeHtml(house.duplicate_warning)}</div>` : ""}
        </details>`).join("")}
        ${item.note ? `<p class="muted">Note: ${escapeHtml(item.note)}</p>` : ""}
        <div class="row">
          ${pending ? `<button class="btn btn-primary" type="button" data-push-accept="${escapeHtml(item.id)}">Accept to Review</button>
          <button class="btn btn-danger" type="button" data-push-reject="${escapeHtml(item.id)}">Reject</button>` : ""}
          <button class="btn btn-secondary" type="button" data-push-delete="${escapeHtml(item.id)}">Delete</button>
        </div>
      </article>`;
    }).join("");
  }

  async function loadPushConfig() {
    const data = await api("/api/admin/push-config");
    state.pushConfig = data;
    $("push-endpoint").value = data.endpoint_url || "";
    $("push-enabled").checked = !!data.enabled;
    renderPromptLive();
    return data;
  }

  async function loadPushRequests() {
    const data = await api("/api/admin/push-requests?status=" + encodeURIComponent(state.pushFilter || "pending"));
    state.pushRequests = data.requests || [];
    setBadge("badge-push", data.pending_count || 0);
    setBadge("badge-push-inbox", data.pending_count || 0);
    renderPushInbox();
    return data;
  }

  async function loadPushPanel() {
    if (!$("incoming-push")) return;
    await loadPushConfig();
    await loadPushRequests();
  }

  function currentPushParam() {
    const hash = (location.hash || "").replace(/^#/, "");
    if (hash.startsWith("push=")) return hash.slice(5);
    const query = new URLSearchParams(location.search || "");
    return query.get("push") || "";
  }

  function clearPushParam() {
    const url = new URL(location.href);
    url.searchParams.delete("push");
    if ((url.hash || "").replace(/^#/, "").startsWith("push=")) url.hash = "";
    history.replaceState(null, "", url.pathname + url.search + url.hash);
  }

  async function consumeIncomingPushLink() {
    const raw = currentPushParam();
    if (!raw || !state.token || state.consumingPush) return;
    state.consumingPush = true;
    try {
      switchTab("add");
      const data = await api("/api/admin/push-requests/from-link", {
        method: "POST",
        body: JSON.stringify({ push: raw }),
      });
      clearPushParam();
      state.pushFilter = "pending";
      document.querySelectorAll("[data-push-filter]").forEach((btn) => {
        btn.setAttribute("aria-pressed", btn.getAttribute("data-push-filter") === "pending" ? "true" : "false");
      });
      await loadPushPanel();
      await refreshStats();
      const inbox = $("incoming-push");
      if (inbox) inbox.scrollIntoView({ behavior: "smooth", block: "start" });
      showToast("Queued " + (data.houses_detected || 0) + " house" + ((data.houses_detected || 0) === 1 ? "" : "s") + " in Incoming Push Requests. Click Accept to Review or Reject.");
    } catch (err) {
      showToast(err.message || "Could not queue that push link.");
    } finally {
      state.consumingPush = false;
    }
  }

  $("push-copy-endpoint").addEventListener("click", async () => {
    const value = $("push-endpoint").value;
    try {
      await navigator.clipboard.writeText(value);
      $("push-config-status").textContent = "Endpoint URL copied.";
    } catch (_err) {
      $("push-endpoint").focus();
      $("push-endpoint").select();
      $("push-config-status").textContent = "Clipboard access was blocked. The URL is selected so you can copy it.";
    }
  });
  $("push-enabled").addEventListener("change", async () => {
    try {
      await api("/api/admin/push-config", { method: "POST", body: JSON.stringify({ enabled: $("push-enabled").checked }) });
      await loadPushConfig();
      $("push-config-status").textContent = $("push-enabled").checked ? "Incoming Push is enabled." : "Incoming Push is disabled.";
    } catch (err) {
      $("push-config-status").textContent = err.message;
    }
  });
  $("push-rotate-token").addEventListener("click", async () => {
    if (!confirm("Rotate the push token now? The old ingest URL will stop working immediately.")) return;
    try {
      await api("/api/admin/push-config", { method: "POST", body: JSON.stringify({ rotate: true }) });
      await loadPushConfig();
      $("push-config-status").textContent = "Push token rotated. Copy the new endpoint URL.";
    } catch (err) {
      $("push-config-status").textContent = err.message;
    }
  });
  $("push-fetch-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("push-fetch-status").textContent = "Pulling report…";
    try {
      const data = await api("/api/admin/push-requests/fetch-url", {
        method: "POST",
        body: JSON.stringify({ url: $("push-fetch-url").value.trim() }),
      });
      $("push-fetch-status").textContent = "Queued " + data.houses_detected + " house" + (data.houses_detected === 1 ? "" : "s") + " for Accept or Reject.";
      $("push-fetch-url").value = "";
      state.pushFilter = "pending";
      await loadPushRequests();
      await refreshStats();
    } catch (err) {
      $("push-fetch-status").textContent = err.message;
    }
  });
  $("push-filter-tabs").addEventListener("click", (event) => {
    const btn = event.target.closest("[data-push-filter]");
    if (!btn) return;
    state.pushFilter = btn.getAttribute("data-push-filter");
    document.querySelectorAll("[data-push-filter]").forEach((item) => {
      item.setAttribute("aria-pressed", item === btn ? "true" : "false");
    });
    loadPushRequests().catch((err) => { $("push-inbox").innerHTML = `<p class="err">${escapeHtml(err.message)}</p>`; });
  });
  $("push-inbox").addEventListener("click", async (event) => {
    const accept = event.target.closest("[data-push-accept]");
    const reject = event.target.closest("[data-push-reject]");
    const remove = event.target.closest("[data-push-delete]");
    try {
      if (accept) {
        const data = await api("/api/admin/push-requests/" + accept.getAttribute("data-push-accept") + "/accept", {
          method: "POST",
          body: JSON.stringify({ skip_duplicates: $("push-skip-duplicates").checked }),
        });
        showToast((data.count || 0) + " house" + ((data.count || 0) === 1 ? "" : "s") + " accepted into Pending Review." + (data.created && data.created.some((item) => item.image_cache_status === "caching") ? " Photos are caching in the background." : ""));
        await loadPushRequests();
        await refreshStats();
      } else if (reject) {
        const note = prompt("Optional reject note", "") || "";
        await api("/api/admin/push-requests/" + reject.getAttribute("data-push-reject") + "/reject", {
          method: "POST",
          body: JSON.stringify({ note }),
        });
        showToast("Push request rejected. No houses were added.");
        await loadPushRequests();
        await refreshStats();
      } else if (remove) {
        if (!confirm("Delete this push request record?")) return;
        await api("/api/admin/push-requests/" + remove.getAttribute("data-push-delete"), { method: "DELETE" });
        await loadPushRequests();
        await refreshStats();
      }
    } catch (err) {
      showToast(err.message);
    }
  });
  $("prompt-include-push").addEventListener("change", () => {
    $("prompt-push-options").hidden = !$("prompt-include-push").checked;
    renderPromptLive();
  });
  document.querySelectorAll('input[name="prompt_push_mode"]').forEach((input) => {
    input.addEventListener("change", renderPromptLive);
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
      await loadPushPanel().catch(() => {});
      await consumeIncomingPushLink().catch(() => {});
      state.chatTimer = setInterval(() => {
        refreshStats().catch(() => {});
        if (state.tab === "chat") loadThreads().catch(() => {});
        if (state.tab === "add") loadPushRequests().catch(() => {});
      }, 3000);
    } catch (_err) {
      logout();
    }
  }

  boot();
})();
