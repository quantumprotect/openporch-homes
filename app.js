(() => {
  const API = (window.PCR_CONFIG && window.PCR_CONFIG.API_BASE) || "";
  const FAV_KEY = "openporch_favorites";
  const CHAT_KEY = "openporch_chat_token";
  const RENTER_TOKEN_KEY = "openporch_renter_token";
  const RENTER_USER_KEY = "openporch_renter_user";
  const USER_TOKEN_KEY = "openporch_user_token";
  const USER_KEY = "openporch_user";
  const PENDING_SAVE_KEY = "openporch_pending_save";
  const VISIT_KEY = "openporch_visit_tracked";
  const THEME_KEY = "openporch_website_theme";
  const HOLIDAY_BANNER_KEY = "openporch_holiday_promo_banner";
  const FALLBACK_PHOTO = "https://images.unsplash.com/photo-1564013799919-ab600027ffc6?auto=format&fit=crop&w=1200&q=80";
  const AREAS = [
    { id: "miami", name: "Miami", state: "FL", cities: ["Miami", "Miami Beach", "Coral Gables", "Hialeah", "Doral"] },
    { id: "orlando", name: "Orlando", state: "FL", cities: ["Orlando", "Kissimmee", "Winter Park"] },
    { id: "tampa", name: "Tampa", state: "FL", cities: ["Tampa", "St. Petersburg", "Saint Petersburg", "Clearwater", "Brandon"] },
    { id: "jacksonville", name: "Jacksonville", state: "FL", cities: ["Jacksonville", "Jacksonville Beach", "St. Augustine", "Saint Augustine"] },
    { id: "fort-lauderdale", name: "Fort Lauderdale", state: "FL", cities: ["Fort Lauderdale", "Hollywood", "Pompano Beach", "Plantation"] },
    { id: "west-palm-beach", name: "West Palm Beach", state: "FL", cities: ["West Palm Beach", "Boca Raton", "Jupiter", "Delray Beach"] },
    { id: "naples-sarasota", name: "Naples / Sarasota", state: "FL", cities: ["Naples", "Sarasota", "Fort Myers", "Bradenton"] },
    { id: "los-angeles", name: "Los Angeles", state: "CA", cities: ["Los Angeles", "Pasadena", "Santa Monica", "Long Beach"] },
    { id: "bay-area", name: "San Francisco / Bay Area", state: "CA", cities: ["San Francisco", "Oakland", "Berkeley"] },
    { id: "san-diego", name: "San Diego", state: "CA", cities: ["San Diego"] },
    { id: "orange-county", name: "Orange County", state: "CA", cities: ["Irvine", "Newport Beach", "Anaheim", "Costa Mesa", "Huntington Beach"] },
    { id: "sacramento", name: "Sacramento", state: "CA", cities: ["Sacramento"] },
    { id: "santa-barbara", name: "Santa Barbara", state: "CA", cities: ["Santa Barbara"] },
    { id: "silicon-valley", name: "Silicon Valley / San Jose", state: "CA", cities: ["San Jose", "Palo Alto", "Mountain View", "Sunnyvale", "Cupertino"] },
    { id: "palm-springs", name: "Palm Springs", state: "CA", cities: ["Palm Springs", "Palm Desert", "Cathedral City"] },
    { id: "fresno", name: "Fresno", state: "CA", cities: ["Fresno", "Clovis"] },
    { id: "inland-empire", name: "Inland Empire", state: "CA", cities: ["Riverside", "San Bernardino", "Ontario", "Rancho Cucamonga"] },
  ];
  const STATES = [
    { id: "FL", name: "Florida" },
    { id: "CA", name: "California" },
  ];
  const state = {
    houses: [],
    areas: [],
    settings: {},
    favorites: new Set(JSON.parse(localStorage.getItem(FAV_KEY) || "[]")),
    filters: { q: "", state: "", area: "", min_rent: "", max_rent: "", beds: "", baths: "", property_type: "", pet: false, tour: false, saved: false, sort: "newest" },
    detail: null,
    photoIndex: 0,
    chatHouseId: "",
    chatTimer: null,
    renter: JSON.parse(localStorage.getItem(RENTER_USER_KEY) || "null"),
    renterToken: localStorage.getItem(RENTER_TOKEN_KEY) || "",
    user: JSON.parse(localStorage.getItem(USER_KEY) || "null"),
    userToken: localStorage.getItem(USER_TOKEN_KEY) || "",
    pendingSave: JSON.parse(sessionStorage.getItem(PENDING_SAVE_KEY) || "null"),
    robot: { challengeId: "", answer: "", passed: false },
    pendingVerifyEmail: "",
    resendTimer: null,
    revealedPhones: {},
    apiHouseIds: new Set(),
    design: null,
    showcase: [],
    showcaseIndex: 0,
    showcaseTimer: null,
    applicationForm: null,
    applyFiles: {},
    pendingApplyHouseId: "",
    visibleCount: 18,
    houseDetails: {},
    savedHouses: [],
  };
  const FETCH_TIMEOUT_MS = 60000;
  const FETCH_RETRIES = 2;
  const CARD_THUMB_WIDTH = 600;
  const GALLERY_THUMB_WIDTH = 240;

  const $ = (id) => document.getElementById(id);
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function money(value) {
    if (value === null || value === undefined || value === "") return "Rent on request";
    return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 }).format(value);
  }

  function photoUrl(path) {
    if (!path) return "";
    if (path.startsWith("http://") || path.startsWith("https://") || path.startsWith("data:")) return path;
    return API + path;
  }

  function listingPhotoUrl(path, width) {
    if (!path) return "";
    let url = "";
    if (path.startsWith("/api/uploads/") || path.startsWith("/uploads/")) url = API + path;
    else if (path.startsWith("http://") || path.startsWith("https://")) {
      try {
        const parsed = new URL(path, API || location.origin);
        if (parsed.pathname.startsWith("/api/uploads/") || parsed.pathname.startsWith("/uploads/")) url = path;
      } catch (_err) { /* ignore invalid listing photo URLs */ }
    }
    if (!url) return "";
    if (!width) return url;
    try {
      const parsed = new URL(url, API || location.origin);
      if (parsed.pathname.startsWith("/api/uploads/") || parsed.pathname.startsWith("/uploads/")) {
        parsed.searchParams.set("w", String(width));
        return parsed.toString();
      }
    } catch (_err) { /* keep original listing photo URL */ }
    return url;
  }

  function listingPageSize() {
    return window.matchMedia("(max-width: 720px)").matches ? 12 : 18;
  }

  function authHeaders(path, extra = {}, hasBody = false) {
    const headers = { ...extra };
    if (hasBody && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
    if (path.startsWith("/api/renter") && state.renterToken) headers.Authorization = "Bearer " + state.renterToken;
    else if (state.userToken) headers.Authorization = "Bearer " + state.userToken;
    else if (state.renterToken) headers.Authorization = "Bearer " + state.renterToken;
    return headers;
  }

  function wait(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function api(path, options = {}) {
    const method = String(options.method || "GET").toUpperCase();
    const timeoutMs = options.timeoutMs || FETCH_TIMEOUT_MS;
    const retries = options.retries ?? (method === "GET" ? FETCH_RETRIES : 0);
    const headers = authHeaders(path, options.headers || {}, Boolean(options.body));
    if (options.body instanceof FormData) delete headers["Content-Type"];
    let lastError = null;
    for (let attempt = 0; attempt <= retries; attempt += 1) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      try {
        const res = await fetch(API + path, {
          ...options,
          headers,
          signal: controller.signal,
        });
        const data = await res.json().catch(() => {
          throw new Error("The server returned an unreadable response.");
        });
        if (!res.ok) {
          const err = new Error(data.error || "Request failed");
          err.status = res.status;
          err.data = data;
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
        const aborted = err && (err.name === "AbortError" || err.name === "TimeoutError");
        const retryable = aborted || !err.status;
        if (attempt < retries && retryable) {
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

  async function ensureHouseDetail(houseId) {
    if (!houseId) return null;
    if (state.houseDetails[houseId] && state.houseDetails[houseId].photos) return state.houseDetails[houseId];
    const data = await api("/api/houses/" + houseId);
    if (data.house) state.houseDetails[houseId] = data.house;
    return data.house || null;
  }

  function saveFavorites() {
    localStorage.setItem(FAV_KEY, JSON.stringify([...state.favorites]));
    $("saved-count").textContent = String(state.favorites.size);
  }

  function isSignedIn() {
    return Boolean((state.user && state.userToken) || (state.renter && state.renterToken));
  }

  function rememberPendingSave(houseId, keepDetail) {
    state.pendingSave = { houseId, keepDetail: Boolean(keepDetail) };
    sessionStorage.setItem(PENDING_SAVE_KEY, JSON.stringify(state.pendingSave));
  }

  function clearPendingSave() {
    state.pendingSave = null;
    sessionStorage.removeItem(PENDING_SAVE_KEY);
  }

  function setUser(user, token) {
    state.user = user;
    state.userToken = token || "";
    if (user && token) {
      localStorage.setItem(USER_TOKEN_KEY, token);
      localStorage.setItem(USER_KEY, JSON.stringify(user));
    } else {
      localStorage.removeItem(USER_TOKEN_KEY);
      localStorage.removeItem(USER_KEY);
    }
    renderAuthChrome();
  }

  async function loadSavedHouses() {
    if (!isSignedIn()) {
      state.favorites = new Set();
      saveFavorites();
      return;
    }
    try {
      const data = await api("/api/users/saved-houses?compact=1");
      state.savedHouses = data.houses || [];
      state.favorites = new Set(data.ids || state.savedHouses.map((house) => house.id));
      saveFavorites();
    } catch (_err) {
      state.savedHouses = [];
      state.favorites = new Set();
      saveFavorites();
    }
  }

  function showSaveAuth(tab) {
    openOverlay($("save-auth-modal"));
    $("save-login-form").hidden = tab !== "login";
    $("save-signup-form").hidden = tab !== "signup";
    $("save-auth-tab-login").setAttribute("aria-pressed", String(tab === "login"));
    $("save-auth-tab-signup").setAttribute("aria-pressed", String(tab === "signup"));
  }

  async function finishPendingSave() {
    const pending = state.pendingSave;
    clearPendingSave();
    closeOverlay($("save-auth-modal"));
    await loadSavedHouses();
    if (!pending || !pending.houseId) {
      renderListings();
      return;
    }
    if (!state.favorites.has(pending.houseId)) {
      await api("/api/users/saved-houses", { method: "POST", body: JSON.stringify({ house_id: pending.houseId }) });
      state.favorites.add(pending.houseId);
      saveFavorites();
    }
    renderListings();
    const house = state.houses.find((item) => item.id === pending.houseId) || state.detail;
    if (pending.keepDetail && house) openDetail(house);
    else if (state.detail && state.detail.id === pending.houseId) renderDetail();
  }

  async function toggleSave(houseId) {
    const house = state.houses.find((item) => item.id === houseId) || (state.detail && state.detail.id === houseId ? state.detail : null);
    if (!house) return;
    const keepDetail = Boolean(state.detail && state.detail.id === houseId && !$("detail-modal").hidden);
    if (!isSignedIn()) {
      rememberPendingSave(houseId, keepDetail || Boolean(state.detail && state.detail.id === houseId));
      showSaveAuth("login");
      return;
    }
    if (state.favorites.has(houseId)) {
      await api("/api/users/saved-houses/" + houseId, { method: "DELETE" });
      state.favorites.delete(houseId);
    } else {
      await api("/api/users/saved-houses", { method: "POST", body: JSON.stringify({ house_id: houseId }) });
      state.favorites.add(houseId);
    }
    saveFavorites();
    renderListings();
    if (state.detail && state.detail.id === houseId) renderDetail();
  }

  function openDeepLinkedHouse() {
    const houseId = new URLSearchParams(location.search).get("house");
    if (!houseId) return;
    const house = state.houses.find((item) => item.id === houseId);
    if (house) openDetail(house);
  }

  function applySearchFromUrl() {
    const query = (new URLSearchParams(location.search).get("q") || "").trim();
    if (!query) return;
    state.filters.q = query;
    if ($("q")) $("q").value = query;
    if ($("dq")) $("dq").value = query;
  }

  function applySettings(settings) {
    state.settings = settings || {};
    document.querySelectorAll("[data-setting]").forEach((node) => {
      const key = node.getAttribute("data-setting");
      if (key === "phone") return;
      const value = settings[key];
      if (value === undefined || value === null || value === "") return;
      if (node.tagName === "A" && node.hasAttribute("data-setting-href")) {
        node.textContent = value;
        node.setAttribute("href", "mailto:" + value);
      } else {
        node.textContent = value;
      }
    });
    if (settings.brand_name) document.title = settings.brand_name + " — Florida and California House Rentals at Direct Owner-Negotiated Prices";
    applySiteAppearance(settings);
    renderAllPhoneReveals();
    applySignupMode();
  }

  function settingOn(value, defaultOn) {
    if (value === undefined || value === null || value === "") return Boolean(defaultOn);
    return !["0", "false", "off", "no"].includes(String(value).trim().toLowerCase());
  }

  function applySiteAppearance(settings) {
    const theme = (settings && settings.website_theme) === "christmas" ? "christmas" : "default";
    if (theme === "christmas") document.documentElement.setAttribute("data-theme", "christmas");
    else document.documentElement.removeAttribute("data-theme");
    try { localStorage.setItem(THEME_KEY, theme); } catch (_err) { /* ignore */ }
    const ambience = $("winter-ambience");
    if (ambience) {
      ambience.hidden = theme !== "christmas";
      if (theme === "christmas") ensureSnow(ambience);
      else {
        ambience.innerHTML = "";
        delete ambience.dataset.ready;
      }
    }
    const bannerOn = settingOn(settings && settings.holiday_promo_banner, true);
    try { localStorage.setItem(HOLIDAY_BANNER_KEY, bannerOn ? "1" : "0"); } catch (_err) { /* ignore */ }
    document.querySelectorAll("[data-holiday-offer]").forEach((node) => {
      node.hidden = !bannerOn;
    });
  }

  function ensureSnow(root) {
    if (root.dataset.ready === "1") return;
    const flakes = [];
    for (let i = 0; i < 26; i += 1) {
      const size = 3 + (i % 5);
      const left = (i * 37) % 100;
      const delay = ((i * 0.47) % 8).toFixed(2);
      const duration = (11 + (i % 7) * 1.4).toFixed(2);
      const drift = (i % 2 === 0 ? 18 : -14) + (i % 5);
      flakes.push(`<span class="snowflake" style="--x:${left}%;--s:${size}px;--d:${duration}s;--delay:${delay}s;--drift:${drift}px"></span>`);
    }
    root.innerHTML = flakes.join("");
    root.dataset.ready = "1";
  }

  function houseState(house) {
    const raw = String(house.state || "").trim();
    const upper = raw.toUpperCase();
    if (upper === "FL" || upper === "CA") return upper;
    const lowered = raw.toLowerCase();
    if (lowered === "florida") return "FL";
    if (lowered === "california") return "CA";
    const hay = [house.address, house.city, house.zip_code].filter(Boolean).join(" ");
    if (/\b(FL|Florida)\b/i.test(hay)) return "FL";
    if (/\b(CA|California)\b/i.test(hay)) return "CA";
    const zip = String(house.zip_code || house.address || "").match(/\b(\d{5})\b/);
    if (zip) {
      const number = Number(zip[1]);
      if (number >= 32000 && number <= 34999) return "FL";
      if (number >= 90000 && number <= 96199) return "CA";
    }
    return upper;
  }

  function houseArea(house) {
    if (house.area) return house.area;
    const hay = [house.city, house.neighborhood].filter(Boolean).join(" ").toLowerCase();
    const wanted = houseState(house);
    const match = AREAS.find((area) => (!wanted || !area.state || area.state === wanted) && area.cities.some((city) => hay.includes(city.toLowerCase())));
    return match ? match.id : "";
  }

  function visibleAreas() {
    if (!state.filters.state) return AREAS;
    return AREAS.filter((area) => area.state === state.filters.state);
  }

  function matches(house) {
    const f = state.filters;
    const stateCode = houseState(house);
    const stateName = stateCode === "FL" ? "Florida" : stateCode === "CA" ? "California" : "";
    const hay = [house.title, house.address, house.city, house.neighborhood, house.zip_code, house.state, stateName].join(" ").toLowerCase();
    if (f.q && !hay.includes(f.q.toLowerCase())) return false;
    if (f.state && stateCode !== f.state) return false;
    if (f.area && houseArea(house) !== f.area) return false;
    if (f.min_rent && (house.rent_price == null || house.rent_price < Number(f.min_rent))) return false;
    if (f.max_rent && (house.rent_price == null || house.rent_price > Number(f.max_rent))) return false;
    if (f.beds && (house.beds == null || house.beds < Number(f.beds))) return false;
    if (f.baths && (house.baths == null || house.baths < Number(f.baths))) return false;
    if (f.property_type && (house.property_type || "") !== f.property_type) return false;
    if (f.pet && !house.pet_friendly) return false;
    if (f.tour && !house.has_virtual_tour) return false;
    if (f.saved && !state.favorites.has(house.id)) return false;
    return true;
  }

  function sorted(list) {
    const copy = [...list];
    const sort = state.filters.sort;
    if (sort === "rent_asc") copy.sort((a, b) => (a.rent_price ?? 1e12) - (b.rent_price ?? 1e12));
    else if (sort === "rent_desc") copy.sort((a, b) => (b.rent_price ?? -1) - (a.rent_price ?? -1));
    else if (sort === "beds") copy.sort((a, b) => (b.beds ?? -1) - (a.beds ?? -1));
    return copy;
  }

  function imgTag(src, alt, extra = "") {
    const url = photoUrl(src) || FALLBACK_PHOTO;
    return `<img src="${escapeHtml(url)}" alt="${escapeHtml(alt || "")}" decoding="async" referrerpolicy="no-referrer" ${extra}>`;
  }

  function cardMedia(house, index = 0) {
    const src = listingPhotoUrl(house.cover_url, CARD_THUMB_WIDTH);
    if (!src) return `<div class="placeholder">Photos coming soon</div>`;
    const loading = index < 4 ? "eager" : "lazy";
    const priority = index < 2 ? ` fetchpriority="high"` : "";
    return `<img src="${escapeHtml(src)}" alt="${escapeHtml(house.title || house.address)}" width="600" height="450" loading="${loading}" decoding="async"${priority} referrerpolicy="no-referrer">`;
  }

  function escapeHtml(value) {
    return String(value || "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  }

  function phoneKey(houseId) {
    return houseId || "site";
  }

  function phoneRevealHtml(houseId, prominent) {
    const key = phoneKey(houseId);
    const phone = state.revealedPhones[key];
    if (!phone) {
      return `<button class="btn ${prominent ? "btn-primary" : "btn-secondary"} phone-view-btn" type="button" data-phone-view="${escapeHtml(houseId || "")}">View Phone Number</button>`;
    }
    const tel = phone.replace(/[^\d+]/g, "");
    return `<div class="phone-revealed">
      <a class="phone-number" href="tel:${escapeHtml(tel)}">${escapeHtml(phone)}</a>
      <button class="btn btn-secondary" type="button" data-copy-phone="${escapeHtml(phone)}">Copy</button>
    </div>`;
  }

  function renderPhoneReveal(node) {
    const houseId = node.getAttribute("data-phone-house") || "";
    const prominent = node.hasAttribute("data-prominent");
    node.innerHTML = phoneRevealHtml(houseId, prominent);
  }

  function renderAllPhoneReveals() {
    document.querySelectorAll(".phone-reveal").forEach(renderPhoneReveal);
  }

  function badges(house) {
    return `<div class="badge-row">
      <span class="pill pill-available">Available</span>
      ${house.is_new ? '<span class="pill pill-new">New</span>' : ""}
      ${house.featured ? '<span class="pill pill-featured">Featured</span>' : ""}
      ${house.pet_friendly ? '<span class="pill pill-pet">Pet-friendly</span>' : ""}
      ${house.has_virtual_tour ? '<span class="pill pill-tour">3D Tour Available</span>' : ""}
    </div>`;
  }

  function bindImages(root = document) {
    root.querySelectorAll("img").forEach((img) => {
      if (img.dataset.bound === "1") return;
      img.dataset.bound = "1";
      const mark = () => img.classList.add("is-loaded");
      if (img.complete && img.naturalWidth) mark();
      else img.addEventListener("load", mark, { once: true });
      img.addEventListener("error", () => {
        if (img.dataset.fallback === "1") {
          const placeholder = document.createElement("div");
          placeholder.className = "placeholder";
          placeholder.textContent = "Photo unavailable";
          img.replaceWith(placeholder);
          return;
        }
        img.dataset.fallback = "1";
        img.src = FALLBACK_PHOTO;
      }, { once: true });
    });
  }

  function listingCard(house, index = 0) {
    const saved = state.favorites.has(house.id);
    return `<article class="card" data-id="${house.id}">
      <div class="card-media">
        ${cardMedia(house, index)}
        ${badges(house)}
        <button class="heart" type="button" data-fav="${house.id}" aria-pressed="${saved}" aria-label="${saved ? "Saved" : "Save"}">${saved ? "Saved" : "Save"}</button>
      </div>
      <div class="card-body">
        <div class="price">${money(house.rent_price)}<span class="meta"> / month</span></div>
        <div class="addr">${escapeHtml(house.title || house.address)}</div>
        <div class="meta">${escapeHtml([house.neighborhood, house.city, house.zip_code].filter(Boolean).join(" · "))}</div>
        <div class="meta">${house.beds ?? "–"} bd · ${house.baths ?? "–"} ba · ${house.sqft ? house.sqft + " sqft" : "Sqft n/a"} · ${escapeHtml(house.property_type || "Home")}</div>
        ${house.has_virtual_tour ? `<a class="btn btn-tour" href="${escapeHtml(house.virtual_tour_url)}" target="_blank" rel="noopener" data-tour-link="${house.id}">Open 3D Tour</a>` : ""}
        <button class="btn-compare" type="button" data-compare-rent="${house.id}">Compare Rent</button>
        <div class="card-actions phone-reveal" data-phone-house="${house.id}"></div>
      </div>
    </article>`;
  }

  function renderSkeletons() {
    $("listing-grid").innerHTML = Array.from({ length: 6 }, () => `<div class="skeleton-card" aria-hidden="true"></div>`).join("");
  }

  function renderListings() {
    const grid = $("listing-grid");
    grid.classList.add("is-filtering");
    const list = sorted(state.houses.filter(matches));
    $("result-count").textContent = list.length === 1 ? "1 home" : list.length + " homes";
    $("empty-state").hidden = list.length > 0;
    if (!list.length) {
      const area = AREAS.find((item) => item.id === state.filters.area);
      $("empty-title").textContent = state.houses.length
        ? "No homes match those filters yet"
        : "No homes are available yet";
      $("empty-copy").textContent = state.houses.length
        ? (area
          ? ("No homes in " + area.name + " match these filters. Try another area or a wider search.")
          : "Try a wider search, or chat with an agent for help finding a home.")
        : "New homes will show up here with photos, rent, and neighborhood details. Chat with an agent if you would like help finding a place.";
    }
    const visible = list.slice(0, state.visibleCount);
    grid.innerHTML = visible.map((house, index) => listingCard(house, index)).join("");
    const more = $("listing-more");
    if (more) {
      more.hidden = visible.length >= list.length;
      const remaining = Math.max(0, list.length - visible.length);
      more.textContent = remaining ? ("Show more homes (" + remaining + " left)") : "Show more homes";
    }
    renderAllPhoneReveals();
    fillHouseSelect();
    bindImages(grid);
    syncAreaControls();
    renderShowcase();
    requestAnimationFrame(() => grid.classList.remove("is-filtering"));
  }

  function resetListingPage() {
    state.visibleCount = listingPageSize();
  }

  function applyHouseSelect() {
    return $("apply-house") || document.querySelector('#apply-fields [data-options-source="houses"]');
  }

  function fillHouseSelect() {
    const select = applyHouseSelect();
    if (!select) return;
    const current = select.value || state.pendingApplyHouseId;
    select.innerHTML = `<option value="">Select a home</option>` + state.houses.map((house) =>
      `<option value="${house.id}">${escapeHtml(house.title || house.address)} — ${money(house.rent_price)}</option>`
    ).join("");
    if (current) select.value = current;
  }

  function fieldInputName(field) {
    return field.id;
  }

  function fileAcceptAttr(field) {
    const groups = field.accept || ["image", "pdf", "document"];
    const parts = [];
    if (groups.includes("image")) parts.push("image/*");
    if (groups.includes("pdf")) parts.push(".pdf,application/pdf");
    if (groups.includes("document")) parts.push(".pdf,.doc,.docx,.txt,.rtf,.odt");
    return parts.join(",");
  }

  function applyAutocomplete(field) {
    const map = {
      full_name: "name",
      first_name: "given-name",
      last_name: "family-name",
      email: "email",
      phone: "tel",
      dob: "bday",
      current_address: "street-address",
      current_street: "street-address",
      current_city: "address-level2",
      current_state: "address-level1",
      current_zip: "postal-code",
      emergency_phone: "tel",
      reference_phone: "tel",
    };
    return map[field.id] || "on";
  }

  function applyInputType(field) {
    if (field.id === "email" || /(^|_)email$/.test(field.id) || /^email$/i.test(field.label)) return "email";
    if (field.id === "phone" || /_phone$/.test(field.id) || /^(phone|mobile|telephone)$/i.test(field.label.trim())) return "tel";
    return "text";
  }

  function renderApplyField(field) {
    const required = field.required ? " required" : "";
    const help = field.help_text ? `<small class="help">${escapeHtml(field.help_text)}</small>` : "";
    const label = `${escapeHtml(field.label)}${field.required ? " *" : ""}`;
    const full = ["long_text", "multi_select", "single_select", "yes_no", "file_upload", "checkbox"].includes(field.type) ? " full" : "";
    const defaultValue = field.default || "";
    if (field.type === "long_text") {
      return `<label class="field${full}"><span>${label}</span><textarea name="${escapeHtml(field.id)}" placeholder="${escapeHtml(field.placeholder || "")}"${required}></textarea>${help}</label>`;
    }
    if (field.type === "number") {
      const min = field.min != null ? ` min="${escapeHtml(field.min)}"` : "";
      const value = field.id === "occupants" ? ` value="1"` : (defaultValue ? ` value="${escapeHtml(defaultValue)}"` : "");
      return `<label class="field${full}"><span>${label}</span><input name="${escapeHtml(field.id)}" type="number"${min}${value} placeholder="${escapeHtml(field.placeholder || "")}"${required}>${help}</label>`;
    }
    if (field.type === "date") {
      return `<label class="field${full}"><span>${label}</span><input name="${escapeHtml(field.id)}" type="date"${required}>${help}</label>`;
    }
    if (field.type === "yes_no") {
      const yesChecked = defaultValue === "yes" ? " checked" : "";
      const noChecked = defaultValue === "no" ? " checked" : "";
      return `<div class="field${full}"><span>${label}</span><div class="apply-choice-list apply-choice-row">
        <label><input type="radio" name="${escapeHtml(field.id)}" value="no"${noChecked}${required}> No</label>
        <label><input type="radio" name="${escapeHtml(field.id)}" value="yes"${yesChecked}> Yes</label>
      </div>${help}</div>`;
    }
    if (field.type === "checkbox") {
      return `<label class="field${full} apply-check"><input type="checkbox" name="${escapeHtml(field.id)}" value="yes"${required}><span>${label}</span>${help}</label>`;
    }
    if (field.type === "dropdown" || field.options_source === "houses") {
      const source = field.options_source === "houses" || field.id === "house_id" ? ` id="apply-house" data-options-source="houses"` : "";
      const options = field.options_source === "houses"
        ? `<option value="">${escapeHtml(field.placeholder || "Select a home")}</option>`
        : `<option value="">${escapeHtml(field.placeholder || "Select an option")}</option>` + (field.options || []).map((option) => `<option value="${escapeHtml(option)}"${option === defaultValue ? " selected" : ""}>${escapeHtml(option)}</option>`).join("");
      return `<label class="field${full}"><span>${label}</span><select name="${escapeHtml(field.id)}"${source}${required}>${options}</select>${help}</label>`;
    }
    if (field.type === "single_select") {
      return `<div class="field${full}"><span>${label}</span><div class="apply-choice-list">${(field.options || []).map((option, index) =>
        `<label><input type="radio" name="${escapeHtml(field.id)}" value="${escapeHtml(option)}"${option === defaultValue || (!defaultValue && required && index === 0) ? " checked" : ""}${required && index === 0 ? " required" : ""}> ${escapeHtml(option)}</label>`
      ).join("")}</div>${help}</div>`;
    }
    if (field.type === "multi_select") {
      return `<div class="field${full}"><span>${label}</span><div class="apply-choice-list">${(field.options || []).map((option) =>
        `<label><input type="checkbox" name="${escapeHtml(field.id)}" value="${escapeHtml(option)}"> ${escapeHtml(option)}</label>`
      ).join("")}</div>${help}</div>`;
    }
    if (field.type === "file_upload") {
      const multiple = field.multiple ? " multiple" : "";
      return `<div class="field${full}" data-file-field="${escapeHtml(field.id)}"><span>${label}</span>
        <input type="file" data-file-input="${escapeHtml(field.id)}" accept="${escapeHtml(fileAcceptAttr(field))}"${multiple}${required}>
        ${help}<div class="apply-file-list" data-file-list="${escapeHtml(field.id)}"></div></div>`;
    }
    return `<label class="field${full}"><span>${label}</span><input name="${escapeHtml(field.id)}" type="${applyInputType(field)}" autocomplete="${applyAutocomplete(field)}" placeholder="${escapeHtml(field.placeholder || "")}"${required}>${help}</label>`;
  }

  function renderApplyFileList(fieldId) {
    const list = document.querySelector(`[data-file-list="${fieldId}"]`);
    if (!list) return;
    const files = state.applyFiles[fieldId] || [];
    list.innerHTML = files.map((file, index) => {
      const preview = file.type.startsWith("image/")
        ? `<img src="${URL.createObjectURL(file)}" alt="">`
        : `<div class="apply-file-fallback">${escapeHtml((file.name.split(".").pop() || "file").toUpperCase())}</div>`;
      return `<div class="apply-file-item">${preview}<div><strong>${escapeHtml(file.name)}</strong><div class="muted">${Math.round(file.size / 1024)} KB</div></div>
        <button class="btn btn-secondary" type="button" data-remove-file="${escapeHtml(fieldId)}" data-file-index="${index}">Remove</button></div>`;
    }).join("");
  }

  function renderApplicationForm() {
    const schema = state.applicationForm;
    const wrap = $("apply-fields");
    if (!wrap) return;
    if (!schema || !(schema.fields || []).length) {
      wrap.innerHTML = `<p class="help">The application form is not available right now.</p>`;
      return;
    }
    if (schema.title) $("apply-title").textContent = schema.title;
    if (schema.intro) $("apply-intro").textContent = schema.intro;
    let currentSection = "";
    wrap.innerHTML = schema.fields.map((field) => {
      const section = field.section || "";
      const heading = section && section !== currentSection
        ? `<div class="apply-section"><h3>${escapeHtml(section)}</h3></div>`
        : "";
      currentSection = section || currentSection;
      return heading + renderApplyField(field);
    }).join("");
    fillHouseSelect();
    Object.keys(state.applyFiles).forEach(renderApplyFileList);
    prefillRenterForms();
  }

  async function loadApplicationForm() {
    try {
      const data = await api("/api/application-form");
      state.applicationForm = data.schema;
    } catch (_err) {
      state.applicationForm = null;
    }
    renderApplicationForm();
  }

  function collectApplyAnswers() {
    const schema = state.applicationForm || { fields: [] };
    const answers = {};
    schema.fields.forEach((field) => {
      if (field.type === "file_upload") {
        answers[field.id] = (state.applyFiles[field.id] || []).map((file) => file.name);
        return;
      }
      if (field.type === "multi_select") {
        answers[field.id] = [...document.querySelectorAll(`#apply-form [name="${field.id}"]:checked`)].map((input) => input.value);
        return;
      }
      if (field.type === "yes_no" || field.type === "single_select") {
        const checked = document.querySelector(`#apply-form [name="${field.id}"]:checked`);
        answers[field.id] = checked ? checked.value : "";
        return;
      }
      if (field.type === "checkbox") {
        const input = document.querySelector(`#apply-form [name="${field.id}"]`);
        answers[field.id] = input && input.checked ? "yes" : "";
        return;
      }
      const input = document.querySelector(`#apply-form [name="${field.id}"]`);
      answers[field.id] = input ? input.value : "";
    });
    return answers;
  }

  function validateApplyAnswers(answers) {
    const schema = state.applicationForm || { fields: [] };
    for (const field of schema.fields) {
      if (!field.required) continue;
      if (field.type === "file_upload") {
        if (!(state.applyFiles[field.id] || []).length) return field.label + " is required.";
        continue;
      }
      const value = answers[field.id];
      if (field.type === "checkbox" && value !== "yes") return field.label + " is required.";
      if (value == null || value === "" || (Array.isArray(value) && !value.length)) return field.label + " is required.";
    }
    return "";
  }

  function areaStats() {
    return visibleAreas().map((area) => {
      const matched = state.houses.filter((house) => houseArea(house) === area.id);
      const rents = matched.map((house) => house.rent_price).filter((value) => value != null).sort((a, b) => a - b);
      const fromApi = (state.areas || []).find((item) => item.id === area.id) || {};
      return {
        ...area,
        ...fromApi,
        count: matched.length,
        median_rent: rents.length ? rents[Math.floor(rents.length / 2)] : fromApi.median_rent,
        image: fromApi.image || area.image || FALLBACK_PHOTO,
        blurb: fromApi.blurb || area.blurb || area.name,
      };
    });
  }

  function setInputValue(id, value) {
    const node = $(id);
    if (!node || document.activeElement === node) return;
    if (node.value !== String(value ?? "")) node.value = value ?? "";
  }

  function syncSearchClear() {
    const clear = $("q-clear");
    if (clear) clear.hidden = !state.filters.q;
  }

  function syncAreaControls() {
    const areas = visibleAreas();
    if (state.filters.area && !areas.some((area) => area.id === state.filters.area)) {
      state.filters.area = "";
    }
    const options = `<option value="">All areas</option>` + areas.map((area) =>
      `<option value="${area.id}">${escapeHtml(area.name)}</option>`
    ).join("");
    ["area", "darea"].forEach((id) => {
      const node = $(id);
      if (!node) return;
      node.innerHTML = options;
      node.value = state.filters.area;
    });
    ["state", "dstate"].forEach((id) => {
      const node = $(id);
      if (node) node.value = state.filters.state;
    });
    setInputValue("q", state.filters.q);
    setInputValue("dq", state.filters.q);
    syncSearchClear();
    const stateChips = `<button class="chip" type="button" data-state="" aria-pressed="${!state.filters.state}">All States</button>` + STATES.map((item) =>
      `<button class="chip" type="button" data-state="${item.id}" aria-pressed="${state.filters.state === item.id}">${escapeHtml(item.name)}</button>`
    ).join("");
    if ($("hero-state-chips")) $("hero-state-chips").innerHTML = stateChips;
  }

  function showcaseModeOn() {
    return (state.settings.homepage_showcase_mode || "standard") === "rotate_top_viewed";
  }

  function featuredHouses() {
    if (showcaseModeOn() && state.showcase.length) return state.showcase;
    const featured = state.houses.filter((house) => house.featured).slice(0, 6);
    return featured.length ? featured : state.houses.slice(0, 6);
  }

  function visibleFeatured() {
    const list = featuredHouses();
    if (!showcaseModeOn() || list.length <= 3) return list;
    const start = state.showcaseIndex % list.length;
    return [0, 1, 2].map((offset) => list[(start + offset) % list.length]);
  }

  function renderFeatured() {
    const featuredList = visibleFeatured();
    $("featured-empty").hidden = featuredHouses().length > 0;
    $("featured-row").hidden = featuredList.length === 0;
    $("featured-lead").textContent = showcaseModeOn() && featuredHouses().length
      ? "Top viewed homes near you, rotating every 10 seconds."
      : "A few homes worth a closer look, with rent, photos, and neighborhood details.";
    $("featured-row").classList.toggle("is-rotating", showcaseModeOn());
    $("featured-row").innerHTML = featuredList.map((house, index) => `
      <button class="feature-card" type="button" data-id="${house.id}">
        ${house.cover_url ? imgTag(listingPhotoUrl(house.cover_url, CARD_THUMB_WIDTH), house.title, `width="600" height="150" loading="${index < 3 ? "eager" : "lazy"}"${index === 0 ? ' fetchpriority="high"' : ""}`) : `<div class="placeholder">Photos coming soon</div>`}
        <div class="pad">
          <h3>${escapeHtml(house.title || house.address)}</h3>
          <p>${money(house.rent_price)} · ${escapeHtml(house.city)}</p>
        </div>
      </button>`).join("");
    const dots = $("showcase-dots");
    if (showcaseModeOn() && featuredHouses().length > 1) {
      dots.hidden = false;
      dots.innerHTML = featuredHouses().map((_, index) =>
        `<span class="dot${index === state.showcaseIndex % featuredHouses().length ? " is-active" : ""}"></span>`
      ).join("");
    } else {
      dots.hidden = true;
      dots.innerHTML = "";
    }
    bindImages($("featured-row"));
  }

  function startShowcaseRotation() {
    if (state.showcaseTimer) clearInterval(state.showcaseTimer);
    if (!showcaseModeOn() || featuredHouses().length < 2 || reduceMotion) return;
    state.showcaseTimer = setInterval(() => {
      const row = $("featured-row");
      row.classList.add("is-fading");
      setTimeout(() => {
        state.showcaseIndex = (state.showcaseIndex + 1) % featuredHouses().length;
        renderFeatured();
        row.classList.remove("is-fading");
      }, 220);
    }, 10000);
  }

  function renderShowcase() {
    renderFeatured();

    const stats = areaStats();
    $("area-grid").innerHTML = stats.map((area) => `
      <button class="area-card" type="button" data-area="${area.id}">
        ${imgTag(area.image, area.name)}
        <div class="pad">
          <h3>${escapeHtml(area.name)}</h3>
          <p>${escapeHtml(area.blurb || "")}</p>
          <p>${area.count} home${area.count === 1 ? "" : "s"}</p>
        </div>
      </button>`).join("");

    $("hood-grid").innerHTML = stats.map((area) => `
      <button class="hood-card" type="button" data-area="${area.id}">
        <div class="pad">
          <h3>${escapeHtml(area.name)}</h3>
          <p>${area.count} home${area.count === 1 ? "" : "s"} available</p>
          <p>${area.median_rent != null ? ("Median rent " + money(area.median_rent)) : "Typical rent coming soon"}</p>
        </div>
      </button>`).join("");

    const rents = state.houses.map((house) => house.rent_price).filter((value) => value != null).sort((a, b) => a - b);
    const median = rents.length ? rents[Math.floor(rents.length / 2)] : null;
    const pets = state.houses.filter((house) => house.pet_friendly).length;
    const tours = state.houses.filter((house) => house.has_virtual_tour).length;
    $("market-grid").innerHTML = `
      <article class="market-card"><h3>Available homes</h3><strong>${state.houses.length}</strong><p>Homes currently available on this site.</p></article>
      <article class="market-card"><h3>Median rent</h3><strong>${median != null ? money(median) : "—"}</strong><p>${median != null ? "From the homes currently shown." : "Typical rent will appear once homes are listed."}</p></article>
      <article class="market-card"><h3>Pet-friendly</h3><strong>${pets}</strong><p>Homes that welcome pets or will consider them.</p></article>
      <article class="market-card"><h3>Tours available</h3><strong>${tours}</strong><p>Ask an agent to schedule a visit or walkthrough.</p></article>`;
    bindImages(document);
  }

  function readFiltersFromHero() {
    state.filters.q = $("q") ? $("q").value.trim() : "";
  }

  function applyQuery(query) {
    state.filters.q = (query || "").trim();
    setInputValue("q", state.filters.q);
    setInputValue("dq", state.filters.q);
    syncSearchClear();
    resetListingPage();
    renderListings();
  }

  function suggestionCatalog() {
    const items = [];
    const seen = new Set();
    const seenLabels = new Set();
    const add = (label, hint, value, kind) => {
      const key = (kind + ":" + value).toLowerCase();
      const labelKey = String(label || "").trim().toLowerCase();
      if (!label || seen.has(key) || seenLabels.has(labelKey)) return;
      seen.add(key);
      seenLabels.add(labelKey);
      items.push({ label, hint, value, kind });
    };
    STATES.forEach((item) => add(item.name, "State", item.id, "state"));
    AREAS.forEach((area) => {
      add(area.name, area.state === "FL" ? "Florida area" : "California area", area.id, "area");
      area.cities.forEach((city) => add(city, area.name, city, "query"));
    });
    state.houses.forEach((house) => {
      if (house.neighborhood) add(house.neighborhood, [house.city, house.state].filter(Boolean).join(", "), house.neighborhood, "query");
      if (house.city) add(house.city, house.state || "City", house.city, "query");
      if (house.zip_code) add(String(house.zip_code), [house.city, house.state].filter(Boolean).join(", "), String(house.zip_code), "query");
      if (house.address) add(house.address, [house.city, house.zip_code].filter(Boolean).join(" · "), house.address, "query");
    });
    return items;
  }

  function matchingSuggestions(query) {
    const needle = query.trim().toLowerCase();
    if (needle.length < 1) return [];
    return suggestionCatalog().filter((item) =>
      [item.label, item.hint, item.value].join(" ").toLowerCase().includes(needle)
    ).slice(0, 8);
  }

  function hideSuggestions() {
    const box = $("hero-suggest");
    const input = $("q");
    if (box) {
      box.hidden = true;
      box.innerHTML = "";
    }
    if (input) input.setAttribute("aria-expanded", "false");
  }

  function renderSuggestions() {
    const box = $("hero-suggest");
    const input = $("q");
    if (!box || !input) return;
    const matches = matchingSuggestions(input.value);
    if (!matches.length) {
      hideSuggestions();
      return;
    }
    box.hidden = false;
    input.setAttribute("aria-expanded", "true");
    box.innerHTML = matches.map((item, index) => `
      <button type="button" role="option" data-suggest-kind="${escapeHtml(item.kind)}" data-suggest-value="${escapeHtml(item.value)}" aria-selected="${index === 0 ? "true" : "false"}">
        <strong>${escapeHtml(item.label)}</strong>
        <span>${escapeHtml(item.hint)}</span>
      </button>`).join("");
  }

  function applySuggestion(kind, value) {
    hideSuggestions();
    if (kind === "state") {
      applyQuery("");
      setStateFilter(value);
      return;
    }
    if (kind === "area") {
      applyQuery("");
      setArea(value, false);
      return;
    }
    applyQuery(value);
  }

  function setArea(areaId, scroll = true) {
    state.filters.area = areaId || "";
    const area = AREAS.find((item) => item.id === state.filters.area);
    if (area && area.state) state.filters.state = area.state;
    resetListingPage();
    renderListings();
    renderShowcase();
    if (scroll) document.getElementById("listings").scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth" });
  }

  function setStateFilter(stateId) {
    state.filters.state = stateId || "";
    const area = AREAS.find((item) => item.id === state.filters.area);
    if (area && state.filters.state && area.state !== state.filters.state) state.filters.area = "";
    resetListingPage();
    renderListings();
    renderShowcase();
  }

  function mapsLink(house) {
    const q = encodeURIComponent([house.address, house.city, house.state, house.zip_code].filter(Boolean).join(", "));
    return "https://www.google.com/maps/search/?api=1&query=" + q;
  }

  function tourEmbed(url) {
    if (!url) return "";
    try {
      const parsed = new URL(url);
      if (parsed.hostname.includes("youtube.com") || parsed.hostname.includes("youtu.be")) {
        let id = parsed.searchParams.get("v");
        if (!id && parsed.hostname.includes("youtu.be")) id = parsed.pathname.slice(1);
        if (id) return `<iframe title="Virtual tour" src="https://www.youtube.com/embed/${id}" allowfullscreen style="width:100%;aspect-ratio:16/10;border:0;border-radius:12px"></iframe>`;
      }
    } catch (_err) { /* open as link */ }
    return "";
  }

  let lockedScrollY = 0;

  function overlayNodes() {
    return [...document.querySelectorAll(".modal, .lightbox, .drawer")];
  }

  function anyOverlayOpen() {
    return overlayNodes().some((node) => !node.hidden);
  }

  function lockPageScroll() {
    if (document.body.classList.contains("scroll-locked")) return;
    lockedScrollY = window.scrollY || window.pageYOffset || 0;
    document.body.classList.add("scroll-locked", "modal-open");
    document.body.style.top = `-${lockedScrollY}px`;
  }

  function unlockPageScroll() {
    if (anyOverlayOpen()) return;
    document.body.classList.remove("scroll-locked", "modal-open");
    document.body.style.top = "";
    window.scrollTo(0, lockedScrollY);
  }

  function openOverlay(node) {
    node.hidden = false;
    lockPageScroll();
    requestAnimationFrame(() => node.classList.add("is-open"));
  }

  function closeOverlay(node) {
    node.classList.remove("is-open");
    const finish = () => {
      node.hidden = true;
      unlockPageScroll();
    };
    if (reduceMotion) finish();
    else setTimeout(finish, 240);
  }

  function isListingSourceComparison(item) {
    const hay = [item && item.source, item && item.url].filter(Boolean).join(" ").toLowerCase();
    return /\bamh\b|amh homes|american homes 4 rent|ah4r|amh\.com/.test(hay);
  }

  function rentComparisons(house) {
    return Array.isArray(house && house.rent_comparisons)
      ? house.rent_comparisons.filter((item) => item && item.source && item.price != null && !isListingSourceComparison(item))
      : [];
  }

  function lowestOtherRent(house) {
    const prices = rentComparisons(house).map((item) => Number(item.price)).filter((value) => Number.isFinite(value));
    return prices.length ? Math.min(...prices) : null;
  }

  async function openCompareRent(house) {
    if (!house) return;
    if (!Array.isArray(house.rent_comparisons)) {
      try {
        house = await ensureHouseDetail(house.id) || house;
      } catch (_err) { /* show the empty comparison state if details fail */ }
    }
    const others = rentComparisons(house);
    const ours = house.rent_price;
    const lowest = lowestOtherRent(house);
    const savings = ours != null && lowest != null && Number(ours) < lowest ? lowest - Number(ours) : 0;
    $("compare-rent-title").textContent = "Compare Rent";
    $("compare-rent-content").innerHTML = `
      <p class="lead">${escapeHtml(house.title || house.address)}${house.city ? " · " + escapeHtml(house.city) : ""}</p>
      <div class="compare-hero">
        <span class="meta">OpenPorch Owner-Listed Rent Price</span>
        <div class="price">${money(ours)}<span class="meta"> / month</span></div>
        ${savings > 0 ? `<span class="compare-save">Save ${money(savings)} / month vs. the lowest other listed rent</span>` : ""}
      </div>
      ${others.length ? `<div class="compare-list">${others.map((item) => {
        const diff = ours != null && item.price != null ? Number(item.price) - Number(ours) : null;
        const note = diff == null ? "" : (diff > 0 ? money(diff) + " higher than Openporch" : (diff < 0 ? money(Math.abs(diff)) + " lower than Openporch" : "Same as Openporch"));
        const link = item.url ? `<a href="${escapeHtml(item.url)}" target="_blank" rel="noopener">View listing</a>` : "";
        return `<div class="compare-row">
          <div>
            <strong>${escapeHtml(item.source)}</strong>
            <div class="meta">${escapeHtml(note)}</div>
            ${link}
          </div>
          <b>${money(item.price)}<span class="meta"> / mo</span></b>
        </div>`;
      }).join("")}</div>` : `<div class="compare-empty"><p>Openporch Homes lists this house at the owner-negotiated rent. No external rental website prices were found for comparison yet.</p></div>`}
    `;
    openOverlay($("compare-rent-modal"));
  }

  function findHouseById(houseId) {
    return state.houses.find((item) => item.id === houseId)
      || (state.showcase || []).find((item) => item.id === houseId)
      || (state.detail && state.detail.id === houseId ? state.detail : null);
  }

  function relatedHouses(house) {
    if (!house) return [];
    const area = houseArea(house);
    const city = String(house.city || "").toLowerCase();
    return state.houses.filter((item) => {
      if (item.id === house.id) return false;
      if (area && houseArea(item) === area) return true;
      return city && String(item.city || "").toLowerCase() === city;
    }).slice(0, 6);
  }

  async function openDetail(house) {
    if (!house) return;
    state.detail = house;
    state.photoIndex = 0;
    $("detail-title").textContent = house.title || house.address;
    renderDetail();
    openOverlay($("detail-modal"));
    trackHouseView(house.id);
    if (!house.photos || !house.description) {
      try {
        const full = await ensureHouseDetail(house.id);
        if (full && state.detail && state.detail.id === house.id) {
          state.detail = full;
          renderDetail();
        }
      } catch (_err) { /* keep the compact listing preview if details fail */ }
    }
  }

  function renderDetail() {
    const house = state.detail;
    if (!house) return;
    const photos = house.photos && house.photos.length ? house.photos : (house.cover_url ? [{ url: house.cover_url }] : []);
    const current = photos[state.photoIndex];
    const embed = tourEmbed(house.virtual_tour_url);
    const related = relatedHouses(house);
    $("detail-content").innerHTML = `
      <div class="gallery">
        <div class="gallery-main">
          ${current ? `<img id="gallery-image" src="${listingPhotoUrl(current.url)}" alt="" decoding="async" fetchpriority="high">` : `<div class="placeholder">Photos coming soon</div>`}
          ${photos.length > 1 ? `<button class="gallery-nav prev" type="button" data-gallery="-1" aria-label="Previous photo">‹</button>
          <button class="gallery-nav next" type="button" data-gallery="1" aria-label="Next photo">›</button>` : ""}
        </div>
        ${photos.length ? `<div class="thumbs">${photos.map((photo, i) =>
          `<button type="button" data-thumb="${i}" aria-current="${i === state.photoIndex}"><img src="${listingPhotoUrl(photo.url, GALLERY_THUMB_WIDTH)}" alt="" loading="lazy" decoding="async"></button>`
        ).join("")}</div>` : ""}
      </div>
      <div class="detail-body">
        <div class="price">${money(house.rent_price)} / month</div>
        <button class="btn-compare" type="button" data-compare-rent="${house.id}">Compare Rent</button>
        <div>${escapeHtml(house.address)}, ${escapeHtml(house.city)}, ${escapeHtml(house.state)} ${escapeHtml(house.zip_code)}</div>
        <div class="facts">
          <div class="fact"><span class="meta">Beds</span><b>${house.beds ?? "–"}</b></div>
          <div class="fact"><span class="meta">Baths</span><b>${house.baths ?? "–"}</b></div>
          <div class="fact"><span class="meta">Sqft</span><b>${house.sqft ?? "–"}</b></div>
          <div class="fact"><span class="meta">Deposit</span><b>${house.deposit != null ? money(house.deposit) : "–"}</b></div>
          <div class="fact"><span class="meta">Year</span><b>${house.year_built ?? "–"}</b></div>
          <div class="fact"><span class="meta">Parking</span><b>${escapeHtml(house.parking || "–")}</b></div>
          <div class="fact"><span class="meta">Pets</span><b>${escapeHtml(house.pet_policy || "Ask")}</b></div>
          <div class="fact"><span class="meta">Available</span><b>${escapeHtml(house.available_date || "Now")}</b></div>
        </div>
        <p>${escapeHtml(house.description || "Contact the office for more details about this home.")}</p>
        <div class="amenities">${(house.amenities || []).map((item) => `<span class="pill">${escapeHtml(item)}</span>`).join("")}</div>
        ${house.has_virtual_tour ? `<div class="tour-banner"><strong>3D Tour Available</strong><span>Walk through this home online before you apply.</span><a class="btn btn-primary" href="${escapeHtml(house.virtual_tour_url)}" target="_blank" rel="noopener">Open Virtual Tour</a></div>` : ""}
        ${embed}
        <div class="phone-panel">
          <strong>Reach Property Owner / Agent</strong>
          <div class="phone-reveal" data-phone-house="${house.id}" data-prominent="1"></div>
        </div>
        <div class="detail-actions">
          <button class="btn btn-secondary" type="button" data-fav="${house.id}" aria-pressed="${state.favorites.has(house.id)}">${state.favorites.has(house.id) ? "Saved" : "Save"}</button>
          <button class="btn-compare" type="button" data-compare-rent="${house.id}">Compare Rent</button>
          ${house.has_virtual_tour ? `<a class="btn btn-primary" href="${escapeHtml(house.virtual_tour_url)}" target="_blank" rel="noopener">Open Virtual Tour</a>` : ""}
          <a class="btn btn-secondary" href="${mapsLink(house)}" target="_blank" rel="noopener">Google Maps</a>
          <button class="btn btn-primary" type="button" id="detail-apply">Apply Now</button>
          <button class="btn btn-secondary" type="button" id="detail-chat">Chat with an Agent</button>
        </div>
        ${related.length ? `<div class="related-homes">
          <h3>More homes nearby</h3>
          <div class="related-row">${related.map((item, index) => `
            <button class="related-card" type="button" data-related="${item.id}">
              ${item.cover_url ? `<img src="${escapeHtml(listingPhotoUrl(item.cover_url, CARD_THUMB_WIDTH))}" alt="${escapeHtml(item.title || item.address)}" width="600" height="450" loading="lazy" decoding="async">` : `<div class="placeholder">Photos coming soon</div>`}
              <span>${escapeHtml(item.title || item.address)}</span>
              <small>${money(item.rent_price)} · ${escapeHtml(item.city || "")}</small>
            </button>`).join("")}</div>
        </div>` : ""}
      </div>`;
    renderAllPhoneReveals();
    bindImages($("detail-content"));
  }

  function stepPhoto(delta) {
    const photos = (state.detail && state.detail.photos) || [];
    if (!photos.length) return;
    state.photoIndex = (state.photoIndex + delta + photos.length) % photos.length;
    renderDetail();
  }

  async function revealPhone(houseId) {
    const key = phoneKey(houseId);
    try {
      const data = await api("/api/track/phone-view", {
        method: "POST",
        body: JSON.stringify({ house_id: houseId || null }),
      });
      state.revealedPhones[key] = data.phone || state.settings.phone || "";
      renderAllPhoneReveals();
      if (state.detail) renderDetail();
      else renderListings();
    } catch (err) {
      if (state.settings.phone) {
        state.revealedPhones[key] = state.settings.phone;
        renderAllPhoneReveals();
        if (state.detail) renderDetail();
        else renderListings();
        return;
      }
      alert(err.message);
    }
  }

  async function copyPhone(phone, button) {
    try {
      await navigator.clipboard.writeText(phone);
      const original = button.textContent;
      button.textContent = "Copied!";
      setTimeout(() => { button.textContent = original; }, 1600);
    } catch (_err) {
      button.textContent = "Copy failed";
    }
  }

  function setRenter(user, token) {
    state.renter = user;
    state.renterToken = token || "";
    if (user && token) {
      localStorage.setItem(RENTER_TOKEN_KEY, token);
      localStorage.setItem(RENTER_USER_KEY, JSON.stringify(user));
    } else {
      localStorage.removeItem(RENTER_TOKEN_KEY);
      localStorage.removeItem(RENTER_USER_KEY);
    }
    renderAuthChrome();
    prefillRenterForms();
  }

  function renderAuthChrome() {
    const signedIn = isSignedIn();
    $("nav-auth").hidden = signedIn;
    $("renter-chip").hidden = !signedIn;
    $("renter-name").textContent = signedIn ? ((state.renter && state.renter.full_name) || (state.user && state.user.email) || "Account") : "";
  }

  function prefillRenterForms() {
    if (!state.renter) return;
    const apply = $("apply-form");
    const named = (name) => apply.querySelector(`[name="${name}"]`);
    const renterName = (state.renter.full_name || "").trim();
    const nameParts = renterName.split(/\s+/).filter(Boolean);
    if (named("full_name") && !named("full_name").value) named("full_name").value = renterName;
    if (named("first_name") && !named("first_name").value) named("first_name").value = nameParts[0] || "";
    if (named("last_name") && !named("last_name").value) named("last_name").value = nameParts.slice(1).join(" ");
    if (named("email") && !named("email").value) named("email").value = state.renter.email || "";
    if (named("phone") && !named("phone").value) named("phone").value = state.renter.phone || "";
    if (named("move_in_date") && !named("move_in_date").value) named("move_in_date").value = state.renter.move_in_date || "";
    if ($("chat-name") && !$("chat-name").value) $("chat-name").value = state.renter.full_name || "";
    if ($("chat-email") && !$("chat-email").value) $("chat-email").value = state.renter.email || "";
  }

  function isRobotMode() {
    return (state.settings.signup_verification_mode || "robot") === "robot";
  }

  function applySignupMode() {
    $("robot-widget-wrap").hidden = !isRobotMode();
    $("register-submit").disabled = isRobotMode() && !state.robot.passed;
  }

  function setProtectState(next) {
    const el = $("op-protect");
    el.classList.remove("idle", "verifying", "challenge", "passed", "error");
    el.classList.add(next);
    el.dataset.state = next;
    $("op-protect-label").textContent = next === "passed" ? "Verified" : next === "verifying" ? "Verifying…" : "I'm not a robot";
  }

  function resetRobot() {
    state.robot = { challengeId: "", answer: "", passed: false };
    setProtectState("idle");
    $("op-protect-answer").value = "";
    applySignupMode();
  }

  async function refreshRobotChallenge() {
    setProtectState("verifying");
    state.robot.passed = false;
    applySignupMode();
    try {
      const data = await api("/api/auth/robot-challenge");
      state.robot.challengeId = data.challenge_id;
      $("op-protect-q").textContent = data.question || "";
      $("op-protect-answer").value = "";
      setProtectState("challenge");
      $("op-protect-answer").focus();
    } catch (err) {
      setProtectState("error");
      $("register-error").hidden = false;
      $("register-error").textContent = err.message;
    }
  }

  function showAuth(tab) {
    openOverlay($("auth-modal"));
    $("login-form").hidden = tab !== "login";
    $("register-form").hidden = tab !== "register";
    $("verify-form").hidden = tab !== "verify";
    $("auth-tab-login").setAttribute("aria-pressed", String(tab === "login"));
    $("auth-tab-register").setAttribute("aria-pressed", String(tab === "register"));
    $("auth-title").textContent = tab === "verify" ? "Verify your email" : tab === "register" ? "Create a renter account" : "Sign in";
    applySignupMode();
    if (tab === "register") resetRobot();
  }

  function startResendCountdown(seconds) {
    const btn = $("resend-code");
    let left = seconds;
    btn.disabled = true;
    btn.textContent = "Resend code in " + left + "s";
    if (state.resendTimer) clearInterval(state.resendTimer);
    state.resendTimer = setInterval(() => {
      left -= 1;
      if (left <= 0) {
        clearInterval(state.resendTimer);
        btn.disabled = false;
        btn.textContent = "Resend code";
        return;
      }
      btn.textContent = "Resend code in " + left + "s";
    }, 1000);
  }

  function otpValue() {
    return [...document.querySelectorAll("#otp-grid input")].map((input) => input.value.trim()).join("");
  }

  async function trackVisit() {
    if (location.pathname.toLowerCase().includes("admin")) return;
    try {
      if (sessionStorage.getItem(VISIT_KEY) === "1" && !state.renter) return;
    } catch (_err) { /* ignore */ }
    try {
      await api("/api/track/visit", {
        method: "POST",
        body: JSON.stringify({
          path: location.pathname + location.hash,
          referrer: document.referrer || "",
          user_agent: navigator.userAgent,
        }),
      });
      sessionStorage.setItem(VISIT_KEY, "1");
    } catch (_err) { /* tracking should not block the page */ }
  }

  async function trackHouseView(houseId) {
    try {
      await api("/api/track/house-view", { method: "POST", body: JSON.stringify({ house_id: houseId }) });
    } catch (_err) { /* ignore */ }
  }

  async function loadDesign() {
    try {
      const res = await fetch("site-design.json");
      if (!res.ok) return;
      const design = await res.json();
      state.design = design;
      if (design.hero_image && $("hero-image")) $("hero-image").src = design.hero_image;
      if (design.empty_image && $("empty-image")) $("empty-image").src = design.empty_image;
      (design.areas || []).forEach((area) => {
        let current = AREAS.find((item) => item.id === area.id);
        if (!current) {
          current = { id: area.id, name: area.name, state: area.state || "", cities: area.cities || [] };
          AREAS.push(current);
        }
        current.image = area.image;
        current.blurb = area.blurb;
        current.name = area.name || current.name;
        current.state = area.state || current.state;
        if (area.cities && area.cities.length) current.cities = area.cities;
      });
    } catch (_err) { /* design photos are decorative */ }
  }

  function applyCatalog(houses, areas) {
    state.houses = houses || [];
    state.areas = areas || [];
    resetListingPage();
    renderShowcase();
    renderListings();
  }

  async function load() {
    renderSkeletons();
    syncAreaControls();
    resetListingPage();
    await loadDesign();
    try {
      const [settings, houses, areas] = await Promise.all([
        api("/api/settings").catch(() => ({ settings: {} })),
        api("/api/houses?compact=1"),
        api("/api/areas").catch(() => ({ areas: [] })),
      ]);
      applySettings(settings.settings || {});
      const apiHouses = houses.houses || [];
      state.apiHouseIds = new Set(apiHouses.map((house) => house.id));
      $("status").hidden = true;
      if (showcaseModeOn()) {
        try {
          const showcase = await api("/api/houses/showcase?compact=1");
          state.showcase = showcase.houses || [];
        } catch (_err) {
          state.showcase = [...apiHouses].sort((a, b) => (b.view_count || 0) - (a.view_count || 0)).slice(0, 6);
        }
      } else {
        state.showcase = [];
      }
      applyCatalog(apiHouses, areas.areas || []);
      await loadApplicationForm();
      startShowcaseRotation();
    } catch (_err) {
      $("status").hidden = false;
      $("status").textContent = "Homes could not be loaded right now. Please try again in a moment, or chat with an agent.";
      applyCatalog([], []);
      await loadApplicationForm();
    }

    if (state.userToken) {
      try {
        const me = await api("/api/users/me");
        setUser(me.user, state.userToken);
      } catch (_err) {
        setUser(null, "");
      }
    }
    if (state.renterToken) {
      try {
        const me = await api("/api/renter/me");
        setRenter(me.user, state.renterToken);
      } catch (_err) {
        setRenter(null, "");
      }
    } else {
      renderAuthChrome();
    }
    await loadSavedHouses();
    renderListings();
    openDeepLinkedHouse();
    trackVisit();
    bindImages(document);
  }

  function openChat(house) {
    state.chatHouseId = house && state.apiHouseIds.has(house.id) ? house.id : "";
    $("chat-house-label").textContent = house ? ("Asking about " + (house.title || house.address)) : "Ask about any available home.";
    $("chat-panel").hidden = false;
    requestAnimationFrame(() => $("chat-panel").classList.add("is-open"));
    prefillRenterForms();
    pollChat();
    if (state.chatTimer) clearInterval(state.chatTimer);
    state.chatTimer = setInterval(pollChat, 3000);
  }

  function closeChat() {
    $("chat-panel").classList.remove("is-open");
    const finish = () => { $("chat-panel").hidden = true; };
    if (reduceMotion) finish();
    else setTimeout(finish, 220);
    if (state.chatTimer) clearInterval(state.chatTimer);
  }

  function renderMessages(messages) {
    $("chat-log").innerHTML = (messages || []).map((msg) =>
      `<div class="bubble ${msg.sender}">${escapeHtml(msg.body)}</div>`
    ).join("") || `<div class="help">Send a message and an agent will reply here.</div>`;
    $("chat-log").scrollTop = $("chat-log").scrollHeight;
  }

  async function pollChat() {
    const token = localStorage.getItem(CHAT_KEY);
    if (!token) return;
    try {
      const data = await api("/api/chat/threads/" + encodeURIComponent(token) + "/messages");
      renderMessages(data.messages);
    } catch (_err) {
      localStorage.removeItem(CHAT_KEY);
    }
  }

  async function sendChat(event) {
    event.preventDefault();
    const message = $("chat-input").value.trim();
    if (!message) return;
    const name = $("chat-name").value.trim();
    const email = $("chat-email").value.trim();
    let token = localStorage.getItem(CHAT_KEY);
    try {
      if (!token) {
        const created = await api("/api/chat/threads", {
          method: "POST",
          body: JSON.stringify({ name, email, house_id: state.chatHouseId, message }),
        });
        token = created.thread.token;
        localStorage.setItem(CHAT_KEY, token);
        renderMessages(created.thread.messages);
      } else {
        await api("/api/chat/threads/" + encodeURIComponent(token) + "/messages", {
          method: "POST",
          body: JSON.stringify({ name, email, message }),
        });
        await pollChat();
      }
      $("chat-input").value = "";
    } catch (err) {
      $("chat-log").insertAdjacentHTML("beforeend", `<div class="help">${escapeHtml(err.message)}</div>`);
    }
  }

  function observeReveals() {
    if (reduceMotion || !("IntersectionObserver" in window)) {
      document.querySelectorAll(".reveal").forEach((node) => node.classList.add("is-visible"));
      return;
    }
    const observer = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          observer.unobserve(entry.target);
        }
      });
    }, { threshold: 0.16 });
    document.querySelectorAll(".reveal").forEach((node) => observer.observe(node));
  }

  document.addEventListener("click", (event) => {
    const fav = event.target.closest("[data-fav]");
    if (fav) {
      event.stopPropagation();
      toggleSave(fav.getAttribute("data-fav")).catch((err) => alert(err.message));
      return;
    }
    const phoneBtn = event.target.closest("[data-phone-view]");
    if (phoneBtn) {
      event.stopPropagation();
      revealPhone(phoneBtn.getAttribute("data-phone-view"));
      return;
    }
    const copyBtn = event.target.closest("[data-copy-phone]");
    if (copyBtn) {
      event.stopPropagation();
      copyPhone(copyBtn.getAttribute("data-copy-phone"), copyBtn);
      return;
    }
    if (event.target.closest(".phone-revealed")) {
      event.stopPropagation();
      return;
    }
    const tourLink = event.target.closest("[data-tour-link]");
    if (tourLink) {
      event.stopPropagation();
      return;
    }
    const compareBtn = event.target.closest("[data-compare-rent]");
    if (compareBtn) {
      event.stopPropagation();
      openCompareRent(findHouseById(compareBtn.getAttribute("data-compare-rent")));
      return;
    }
    const relatedBtn = event.target.closest("[data-related]");
    if (relatedBtn) {
      event.stopPropagation();
      const house = findHouseById(relatedBtn.getAttribute("data-related"));
      if (house) openDetail(house);
      return;
    }
    const suggestBtn = event.target.closest("[data-suggest-kind]");
    if (suggestBtn) {
      applySuggestion(suggestBtn.getAttribute("data-suggest-kind"), suggestBtn.getAttribute("data-suggest-value"));
      document.getElementById("listings").scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth" });
      return;
    }
    const stateBtn = event.target.closest("[data-state]");
    if (stateBtn) {
      setStateFilter(stateBtn.getAttribute("data-state"));
      return;
    }
    const areaBtn = event.target.closest("[data-area]");
    if (areaBtn) {
      setArea(areaBtn.getAttribute("data-area"));
      return;
    }
    const feature = event.target.closest(".feature-card");
    if (feature) {
      const house = state.houses.find((item) => item.id === feature.getAttribute("data-id"))
        || state.showcase.find((item) => item.id === feature.getAttribute("data-id"));
      if (house) openDetail(house);
      return;
    }
    const card = event.target.closest(".card");
    if (card) {
      const house = state.houses.find((item) => item.id === card.getAttribute("data-id"));
      if (house) openDetail(house);
    }
    const gallery = event.target.closest("[data-gallery]");
    if (gallery) stepPhoto(Number(gallery.getAttribute("data-gallery")));
    const thumb = event.target.closest("[data-thumb]");
    if (thumb) {
      state.photoIndex = Number(thumb.getAttribute("data-thumb"));
      renderDetail();
    }
    if (event.target.id === "gallery-image") {
      $("lightbox-img").src = event.target.src;
      openOverlay($("lightbox"));
    }
    if (event.target.id === "detail-apply" && state.detail) {
      state.pendingApplyHouseId = state.detail.id;
      const houseSelect = applyHouseSelect();
      if (houseSelect) houseSelect.value = state.detail.id;
      closeOverlay($("detail-modal"));
      prefillRenterForms();
      openOverlay($("apply-modal"));
    }
    if (event.target.id === "detail-chat" && state.detail) {
      const house = state.detail;
      closeOverlay($("detail-modal"));
      openChat(house);
    }
    const chip = event.target.closest("[data-filter]");
    if (chip) {
      const key = chip.getAttribute("data-filter");
      state.filters[key] = !state.filters[key];
      chip.setAttribute("aria-pressed", String(state.filters[key]));
      resetListingPage();
      renderListings();
    }
  });

  $("search-form").addEventListener("submit", (event) => {
    event.preventDefault();
    hideSuggestions();
    readFiltersFromHero();
    resetListingPage();
    renderListings();
    document.getElementById("listings").scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth" });
  });
  if ($("q")) {
    $("q").addEventListener("input", () => {
      readFiltersFromHero();
      syncSearchClear();
      renderSuggestions();
      resetListingPage();
      renderListings();
    });
    $("q").addEventListener("focus", () => renderSuggestions());
    $("q").addEventListener("keydown", (event) => {
      if (event.key === "Escape") hideSuggestions();
    });
  }
  if ($("q-clear")) {
    $("q-clear").addEventListener("click", () => {
      applyQuery("");
      hideSuggestions();
      $("q").focus();
    });
  }
  document.addEventListener("click", (event) => {
    if (!event.target.closest(".hero-search")) hideSuggestions();
  });
  ["state", "area"].forEach((id) => {
    if (!$(id)) return;
    $(id).addEventListener("change", () => {
      if (id === "state") setStateFilter($("state").value);
      else setArea($("area").value, false);
    });
  });
  if ($("dstate")) {
    $("dstate").addEventListener("change", () => {
      const nextState = $("dstate").value;
      const areas = nextState ? AREAS.filter((area) => area.state === nextState) : AREAS;
      const current = $("darea").value;
      $("darea").innerHTML = `<option value="">All areas</option>` + areas.map((area) =>
        `<option value="${area.id}">${escapeHtml(area.name)}</option>`
      ).join("");
      $("darea").value = areas.some((area) => area.id === current) ? current : "";
    });
  }

  $("filter-open").addEventListener("click", () => {
    $("dq").value = state.filters.q;
    if ($("dstate")) $("dstate").value = state.filters.state;
    $("darea").value = state.filters.area;
    $("dmin").value = state.filters.min_rent;
    $("dmax").value = state.filters.max_rent;
    $("dbeds").value = state.filters.beds;
    $("dbaths").value = state.filters.baths;
    $("dtype").value = state.filters.property_type;
    $("dsort").value = state.filters.sort;
    openOverlay($("filter-drawer"));
  });
  $("filter-close").addEventListener("click", () => closeOverlay($("filter-drawer")));
  $("drawer-form").addEventListener("submit", (event) => {
    event.preventDefault();
    state.filters.q = $("dq").value.trim();
    state.filters.state = $("dstate") ? $("dstate").value : "";
    state.filters.area = $("darea").value;
    state.filters.min_rent = $("dmin").value;
    state.filters.max_rent = $("dmax").value;
    state.filters.beds = $("dbeds").value;
    state.filters.baths = $("dbaths").value;
    state.filters.property_type = $("dtype").value;
    state.filters.sort = $("dsort").value;
    closeOverlay($("filter-drawer"));
    resetListingPage();
    renderListings();
  });

  if ($("listing-more")) {
    $("listing-more").addEventListener("click", () => {
      state.visibleCount += listingPageSize();
      renderListings();
    });
  }
  $("detail-close").addEventListener("click", () => closeOverlay($("detail-modal")));
  $("detail-modal").addEventListener("click", (event) => { if (event.target.id === "detail-modal") closeOverlay($("detail-modal")); });
  $("compare-rent-close").addEventListener("click", () => closeOverlay($("compare-rent-modal")));
  $("compare-rent-modal").addEventListener("click", (event) => { if (event.target.id === "compare-rent-modal") closeOverlay($("compare-rent-modal")); });
  $("lightbox").addEventListener("click", () => closeOverlay($("lightbox")));
  $("auth-close").addEventListener("click", () => closeOverlay($("auth-modal")));
  $("auth-modal").addEventListener("click", (event) => { if (event.target.id === "auth-modal") closeOverlay($("auth-modal")); });
  $("nav-auth").addEventListener("click", () => showAuth("login"));
  $("auth-tab-login").addEventListener("click", () => showAuth("login"));
  $("auth-tab-register").addEventListener("click", () => showAuth("register"));
  $("nav-signout").addEventListener("click", async () => {
    try {
      if (state.userToken || state.renterToken) await api("/api/users/logout", { method: "POST", body: "{}" });
    } catch (_err) { /* still clear local session */ }
    setUser(null, "");
    setRenter(null, "");
    state.favorites = new Set();
    saveFavorites();
    renderListings();
  });

  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("login-error").hidden = true;
    const form = new FormData(event.target);
    try {
      const data = await api("/api/renter/login", { method: "POST", body: JSON.stringify(Object.fromEntries(form.entries())) });
      setRenter(data.user, data.token);
      closeOverlay($("auth-modal"));
      if (state.pendingSave) await finishPendingSave();
      else {
        await loadSavedHouses();
        renderListings();
      }
      trackVisit();
    } catch (err) {
      if (err.data && err.data.needs_verification) {
        state.pendingVerifyEmail = err.data.email || form.get("email");
        $("verify-email-display").textContent = state.pendingVerifyEmail;
        showAuth("verify");
        startResendCountdown(60);
        return;
      }
      $("login-error").hidden = false;
      $("login-error").textContent = err.message;
    }
  });

  $("op-protect-toggle").addEventListener("click", async () => {
    if (state.robot.passed || $("op-protect").dataset.state === "challenge") return;
    await refreshRobotChallenge();
  });
  $("op-protect-refresh").addEventListener("click", refreshRobotChallenge);
  $("op-protect-verify").addEventListener("click", () => {
    const answer = $("op-protect-answer").value.trim();
    if (!state.robot.challengeId) {
      refreshRobotChallenge();
      return;
    }
    if (!answer) return;
    state.robot.answer = answer;
    state.robot.passed = true;
    setProtectState("passed");
    applySignupMode();
  });
  $("op-protect-answer").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      $("op-protect-verify").click();
    }
  });

  $("register-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("register-error").hidden = true;
    const payload = Object.fromEntries(new FormData(event.target).entries());
    if (isRobotMode()) {
      if (!state.robot.passed) {
        $("register-error").hidden = false;
        $("register-error").textContent = "Complete the I'm not a robot challenge first.";
        return;
      }
      payload.robot_challenge_id = state.robot.challengeId;
      payload.robot_answer = state.robot.answer;
    }
    try {
      const data = await api("/api/renter/register", { method: "POST", body: JSON.stringify(payload) });
      if (data.email_verification_required) {
        state.pendingVerifyEmail = data.email;
        $("verify-email-display").textContent = data.email;
        showAuth("verify");
        startResendCountdown(60);
        if (data.mail_warning) {
          $("verify-error").hidden = false;
          $("verify-error").textContent = data.mail_warning;
        }
        return;
      }
      setRenter(data.user, data.token);
      closeOverlay($("auth-modal"));
      if (state.pendingSave) await finishPendingSave();
      else {
        await loadSavedHouses();
        renderListings();
      }
      trackVisit();
    } catch (err) {
      $("register-error").hidden = false;
      $("register-error").textContent = err.message;
      if (isRobotMode()) resetRobot();
    }
  });

  $("verify-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("verify-error").hidden = true;
    try {
      const data = await api("/api/renter/verify-email", {
        method: "POST",
        body: JSON.stringify({ email: state.pendingVerifyEmail, code: otpValue() }),
      });
      setRenter(data.user, data.token);
      closeOverlay($("auth-modal"));
      if (state.pendingSave) await finishPendingSave();
      else {
        await loadSavedHouses();
        renderListings();
      }
      trackVisit();
    } catch (err) {
      $("verify-error").hidden = false;
      $("verify-error").textContent = err.message;
    }
  });

  $("resend-code").addEventListener("click", async () => {
    $("verify-error").hidden = true;
    try {
      await api("/api/renter/resend-verification", {
        method: "POST",
        body: JSON.stringify({ email: state.pendingVerifyEmail }),
      });
      startResendCountdown(60);
    } catch (err) {
      $("verify-error").hidden = false;
      $("verify-error").textContent = err.message;
    }
  });

  $("otp-grid").addEventListener("input", (event) => {
    const input = event.target.closest("input");
    if (!input) return;
    input.value = input.value.replace(/\D/g, "").slice(0, 1);
    if (input.value && input.nextElementSibling) input.nextElementSibling.focus();
  });
  $("otp-grid").addEventListener("keydown", (event) => {
    if (event.key === "Backspace" && !event.target.value && event.target.previousElementSibling) {
      event.target.previousElementSibling.focus();
    }
  });

  function openApply(houseId) {
    if (houseId) state.pendingApplyHouseId = houseId;
    const houseSelect = applyHouseSelect();
    if (houseSelect && state.pendingApplyHouseId) houseSelect.value = state.pendingApplyHouseId;
    prefillRenterForms();
    openOverlay($("apply-modal"));
  }
  $("apply-open").addEventListener("click", () => openApply());
  document.addEventListener("click", (event) => {
    const applyBtn = event.target.closest("[data-holiday-apply]");
    if (applyBtn) {
      if (!$("saved-modal").hidden) closeOverlay($("saved-modal"));
      document.getElementById("apply").scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth" });
      openApply();
      return;
    }
    const browse = event.target.closest("[data-holiday-browse]");
    if (browse && !$("saved-modal").hidden) closeOverlay($("saved-modal"));
  });
  $("apply-close").addEventListener("click", () => closeOverlay($("apply-modal")));
  $("apply-modal").addEventListener("click", (event) => { if (event.target.id === "apply-modal") closeOverlay($("apply-modal")); });
  document.querySelectorAll('a[href="#apply"]').forEach((link) => {
    link.addEventListener("click", (event) => {
      event.preventDefault();
      document.getElementById("apply").scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth" });
      openApply();
    });
  });

  $("apply-form").addEventListener("change", (event) => {
    const input = event.target.closest("[data-file-input]");
    if (!input) return;
    const fieldId = input.getAttribute("data-file-input");
    const field = ((state.applicationForm && state.applicationForm.fields) || []).find((item) => item.id === fieldId);
    const incoming = [...(input.files || [])];
    const current = field && field.multiple ? [...(state.applyFiles[fieldId] || []), ...incoming] : incoming.slice(0, 1);
    state.applyFiles[fieldId] = current;
    input.value = "";
    renderApplyFileList(fieldId);
  });
  $("apply-form").addEventListener("click", (event) => {
    const remove = event.target.closest("[data-remove-file]");
    if (!remove) return;
    const fieldId = remove.getAttribute("data-remove-file");
    const index = Number(remove.getAttribute("data-file-index"));
    state.applyFiles[fieldId] = (state.applyFiles[fieldId] || []).filter((_, itemIndex) => itemIndex !== index);
    renderApplyFileList(fieldId);
  });

  $("apply-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("apply-error").hidden = true;
    const answers = collectApplyAnswers();
    const problem = validateApplyAnswers(answers);
    if (problem) {
      $("apply-error").hidden = false;
      $("apply-error").textContent = problem;
      return;
    }
    const body = new FormData();
    body.append("answers", JSON.stringify(answers));
    if (answers.house_id) body.append("house_id", answers.house_id);
    Object.entries(state.applyFiles).forEach(([fieldId, files]) => {
      (files || []).forEach((file) => body.append("file__" + fieldId, file, file.name));
    });
    try {
      const result = await api("/api/applications", { method: "POST", body });
      $("apply-confirm").hidden = false;
      $("apply-confirm").textContent = "Application received. Your reference ID is " + result.reference_id + ".";
      event.target.reset();
      state.applyFiles = {};
      renderApplicationForm();
      prefillRenterForms();
    } catch (err) {
      $("apply-error").hidden = false;
      $("apply-error").textContent = err.message;
    }
  });

  function closeMobileNav() {
    const nav = $("site-nav");
    nav.classList.remove("open");
    $("nav-toggle").setAttribute("aria-expanded", "false");
  }
  $("nav-toggle").addEventListener("click", () => {
    const nav = $("site-nav");
    const open = !nav.classList.contains("open");
    nav.classList.toggle("open", open);
    $("nav-toggle").setAttribute("aria-expanded", String(open));
  });
  $("site-nav").addEventListener("click", (event) => {
    if (event.target.closest("a, button")) closeMobileNav();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!$("lightbox").hidden) closeOverlay($("lightbox"));
    else if (!$("compare-rent-modal").hidden) closeOverlay($("compare-rent-modal"));
    else if (!$("detail-modal").hidden) closeOverlay($("detail-modal"));
    else if (!$("apply-modal").hidden) closeOverlay($("apply-modal"));
    else if (!$("auth-modal").hidden) closeOverlay($("auth-modal"));
    else if (!$("filter-drawer").hidden) closeOverlay($("filter-drawer"));
    else if (!$("chat-panel").hidden) closeChat();
    else closeMobileNav();
  });
  $("saved-link").addEventListener("click", async () => {
    if (!isSignedIn()) {
      rememberPendingSave("", false);
      showSaveAuth("login");
      return;
    }
    await loadSavedHouses();
    const houses = (state.savedHouses.length ? state.savedHouses : state.houses.filter((house) => state.favorites.has(house.id)));
    $("saved-list").innerHTML = houses.map((house, index) => `<article class="saved-item">
      ${house.cover_url ? `<img class="saved-thumb" src="${escapeHtml(listingPhotoUrl(house.cover_url, CARD_THUMB_WIDTH))}" alt="" width="120" height="90" loading="${index < 4 ? "eager" : "lazy"}" decoding="async">` : ""}
      <div>
        <strong>${escapeHtml(house.title || house.address)}</strong>
        <div class="muted">${escapeHtml([house.city, money(house.rent_price)].filter(Boolean).join(" · "))}</div>
        <button class="btn btn-secondary" type="button" data-open-saved="${house.id}">View house</button>
      </div>
    </article>`).join("") || `<p class="muted">No saved houses yet.</p>`;
    bindImages($("saved-list"));
    openOverlay($("saved-modal"));
  });
  $("saved-close").addEventListener("click", () => closeOverlay($("saved-modal")));
  $("save-auth-close").addEventListener("click", () => {
    clearPendingSave();
    closeOverlay($("save-auth-modal"));
  });
  $("save-auth-tab-login").addEventListener("click", () => showSaveAuth("login"));
  $("save-auth-tab-signup").addEventListener("click", () => showSaveAuth("signup"));
  $("save-login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("save-login-error").hidden = true;
    try {
      const data = await api("/api/users/login", { method: "POST", body: JSON.stringify(Object.fromEntries(new FormData(event.target).entries())) });
      setUser(data.user, data.token);
      await finishPendingSave();
    } catch (err) {
      $("save-login-error").hidden = false;
      $("save-login-error").textContent = err.message;
    }
  });
  $("save-signup-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("save-signup-error").hidden = true;
    try {
      const data = await api("/api/users/signup", { method: "POST", body: JSON.stringify(Object.fromEntries(new FormData(event.target).entries())) });
      setUser(data.user, data.token);
      await finishPendingSave();
    } catch (err) {
      $("save-signup-error").hidden = false;
      $("save-signup-error").textContent = err.message;
    }
  });
  $("saved-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-open-saved]");
    if (!button) return;
    const house = state.houses.find((item) => item.id === button.getAttribute("data-open-saved"));
    closeOverlay($("saved-modal"));
    if (house) openDetail(house);
  });
  $("nav-chat").addEventListener("click", () => openChat(null));
  $("contact-chat").addEventListener("click", () => openChat(null));
  $("empty-chat").addEventListener("click", () => openChat(null));
  $("chat-launch").addEventListener("click", () => openChat(state.detail));
  $("chat-close").addEventListener("click", closeChat);
  $("chat-form").addEventListener("submit", sendChat);

  let touchX = null;
  document.addEventListener("touchstart", (event) => {
    if (event.target.id === "gallery-image") touchX = event.changedTouches[0].clientX;
  }, { passive: true });
  document.addEventListener("touchend", (event) => {
    if (touchX == null) return;
    const dx = event.changedTouches[0].clientX - touchX;
    if (Math.abs(dx) > 40) stepPhoto(dx < 0 ? 1 : -1);
    touchX = null;
  });

  saveFavorites();
  renderAuthChrome();
  renderAllPhoneReveals();
  observeReveals();
  applySearchFromUrl();
  try {
    applySiteAppearance({
      website_theme: localStorage.getItem(THEME_KEY) || "default",
      holiday_promo_banner: localStorage.getItem(HOLIDAY_BANNER_KEY),
    });
  } catch (_err) {
    applySiteAppearance({ website_theme: "default", holiday_promo_banner: "1" });
  }
  load();
})();
