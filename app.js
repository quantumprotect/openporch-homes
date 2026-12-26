(() => {
  const API = (window.PCR_CONFIG && window.PCR_CONFIG.API_BASE) || "";
  const FAV_KEY = "openporch_favorites";
  const CHAT_KEY = "openporch_chat_token";
  const state = {
    houses: [],
    settings: {},
    favorites: new Set(JSON.parse(localStorage.getItem(FAV_KEY) || "[]")),
    filters: { q: "", min_rent: "", max_rent: "", beds: "", baths: "", property_type: "", pet: false, tour: false, saved: false, sort: "newest" },
    detail: null,
    photoIndex: 0,
    chatHouseId: "",
    chatTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  function money(value) {
    if (value === null || value === undefined || value === "") return "Rent on request";
    return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 }).format(value);
  }

  function photoUrl(path) {
    if (!path) return "";
    if (path.startsWith("http://") || path.startsWith("https://") || path.startsWith("data:")) return path;
    return API + path;
  }

  async function api(path, options = {}) {
    const res = await fetch(API + path, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || "Request failed");
    return data;
  }

  function saveFavorites() {
    localStorage.setItem(FAV_KEY, JSON.stringify([...state.favorites]));
    $("saved-count").textContent = String(state.favorites.size);
  }

  function applySettings(settings) {
    state.settings = settings || {};
    document.querySelectorAll("[data-setting]").forEach((node) => {
      const key = node.getAttribute("data-setting");
      const value = settings[key];
      if (value === undefined || value === null || value === "") {
        if (key === "phone") node.textContent = "Available on request";
        return;
      }
      if (node.tagName === "A" && node.hasAttribute("data-setting-href")) {
        node.textContent = value;
        node.setAttribute("href", "mailto:" + value);
      } else {
        node.textContent = value;
      }
    });
    if (settings.brand_name) document.title = settings.brand_name + " — California Rentals";
  }

  function matches(house) {
    const f = state.filters;
    const hay = [house.title, house.address, house.city, house.neighborhood, house.zip_code].join(" ").toLowerCase();
    if (f.q && !hay.includes(f.q.toLowerCase())) return false;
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

  function cardMedia(house) {
    const src = photoUrl(house.cover_url);
    if (!src) return `<div class="placeholder">Photos coming soon</div>`;
    return `<img src="${src}" alt="${escapeHtml(house.title || house.address)}">`;
  }

  function escapeHtml(value) {
    return String(value || "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  }

  function renderListings() {
    const list = sorted(state.houses.filter(matches));
    $("result-count").textContent = list.length === 1 ? "1 home" : list.length + " homes";
    $("empty-state").hidden = list.length > 0;
    $("listing-grid").innerHTML = list.map((house) => {
      const saved = state.favorites.has(house.id);
      return `<article class="card" data-id="${house.id}">
        <div class="card-media">
          ${cardMedia(house)}
          <div class="badge-row">
            <span class="pill pill-available">Available</span>
            ${house.is_new ? '<span class="pill pill-new">New</span>' : ""}
          </div>
          <button class="heart" type="button" data-fav="${house.id}" aria-pressed="${saved}" aria-label="Save home">${saved ? "♥" : "♡"}</button>
        </div>
        <div class="card-body">
          <div class="price">${money(house.rent_price)}<span class="meta"> / month</span></div>
          <div class="addr">${escapeHtml(house.title || house.address)}</div>
          <div class="meta">${escapeHtml([house.neighborhood, house.city, house.zip_code].filter(Boolean).join(" · "))}</div>
          <div class="meta">${house.beds ?? "–"} bd · ${house.baths ?? "–"} ba · ${house.sqft ? house.sqft + " sqft" : "Sqft n/a"}</div>
        </div>
      </article>`;
    }).join("");
    fillHouseSelect();
  }

  function fillHouseSelect() {
    const select = $("apply-house");
    const current = select.value;
    select.innerHTML = `<option value="">Select a home</option>` + state.houses.map((house) =>
      `<option value="${house.id}">${escapeHtml(house.title || house.address)} — ${money(house.rent_price)}</option>`
    ).join("");
    if (current) select.value = current;
  }

  function readFiltersFromHero() {
    state.filters.q = $("q").value.trim();
    state.filters.min_rent = $("min_rent").value;
    state.filters.max_rent = $("max_rent").value;
    state.filters.beds = $("beds").value;
    state.filters.sort = $("sort").value;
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

  function openDetail(house) {
    state.detail = house;
    state.photoIndex = 0;
    $("detail-title").textContent = house.title || house.address;
    renderDetail();
    $("detail-modal").hidden = false;
  }

  function renderDetail() {
    const house = state.detail;
    if (!house) return;
    const photos = house.photos && house.photos.length ? house.photos : (house.cover_url ? [{ url: house.cover_url }] : []);
    const current = photos[state.photoIndex];
    const embed = tourEmbed(house.virtual_tour_url);
    $("detail-content").innerHTML = `
      <div class="gallery">
        <div class="gallery-main">
          ${current ? `<img id="gallery-image" src="${photoUrl(current.url)}" alt="">` : `<div class="placeholder">Photos coming soon</div>`}
          ${photos.length > 1 ? `<button class="gallery-nav prev" type="button" data-gallery="-1" aria-label="Previous photo">‹</button>
          <button class="gallery-nav next" type="button" data-gallery="1" aria-label="Next photo">›</button>` : ""}
        </div>
        ${photos.length ? `<div class="thumbs">${photos.map((photo, i) =>
          `<button type="button" data-thumb="${i}" aria-current="${i === state.photoIndex}"><img src="${photoUrl(photo.url)}" alt=""></button>`
        ).join("")}</div>` : ""}
      </div>
      <div class="detail-body">
        <div class="price">${money(house.rent_price)} / month</div>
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
        ${embed}
        <div class="detail-actions">
          ${house.virtual_tour_url ? `<a class="btn btn-secondary" href="${escapeHtml(house.virtual_tour_url)}" target="_blank" rel="noopener">Virtual Tour</a>` : ""}
          <a class="btn btn-secondary" href="${mapsLink(house)}" target="_blank" rel="noopener">Google Maps</a>
          <button class="btn btn-primary" type="button" id="detail-apply">Apply Now</button>
          <button class="btn btn-secondary" type="button" id="detail-chat">Chat with an Agent</button>
        </div>
      </div>`;
  }

  function stepPhoto(delta) {
    const photos = (state.detail && state.detail.photos) || [];
    if (!photos.length) return;
    state.photoIndex = (state.photoIndex + delta + photos.length) % photos.length;
    renderDetail();
  }

  async function load() {
    try {
      const [settings, houses] = await Promise.all([api("/api/settings"), api("/api/houses")]);
      applySettings(settings.settings);
      state.houses = houses.houses || [];
      $("status").hidden = true;
      renderListings();
    } catch (err) {
      $("status").hidden = false;
      $("status").textContent = "Listings could not be loaded. Check that the Openporch Homes API is running.";
      $("result-count").textContent = "Unavailable";
    }
  }

  function openChat(house) {
    state.chatHouseId = house ? house.id : "";
    $("chat-house-label").textContent = house ? ("Asking about " + (house.title || house.address)) : "Ask about any available home.";
    $("chat-panel").hidden = false;
    pollChat();
    if (state.chatTimer) clearInterval(state.chatTimer);
    state.chatTimer = setInterval(pollChat, 3000);
  }

  function closeChat() {
    $("chat-panel").hidden = true;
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

  document.addEventListener("click", (event) => {
    const fav = event.target.closest("[data-fav]");
    if (fav) {
      event.stopPropagation();
      const id = fav.getAttribute("data-fav");
      if (state.favorites.has(id)) state.favorites.delete(id);
      else state.favorites.add(id);
      saveFavorites();
      renderListings();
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
      $("lightbox").hidden = false;
    }
    if (event.target.id === "detail-apply" && state.detail) {
      $("apply-house").value = state.detail.id;
      $("detail-modal").hidden = true;
      document.getElementById("apply").scrollIntoView({ behavior: "smooth" });
    }
    if (event.target.id === "detail-chat" && state.detail) {
      const house = state.detail;
      $("detail-modal").hidden = true;
      openChat(house);
    }
    const chip = event.target.closest("[data-filter]");
    if (chip) {
      const key = chip.getAttribute("data-filter");
      state.filters[key] = !state.filters[key];
      chip.setAttribute("aria-pressed", String(state.filters[key]));
      renderListings();
    }
  });

  $("search-form").addEventListener("submit", (event) => {
    event.preventDefault();
    readFiltersFromHero();
    renderListings();
  });
  ["q", "min_rent", "max_rent", "beds", "sort"].forEach((id) => {
    $(id).addEventListener("input", () => { readFiltersFromHero(); renderListings(); });
    $(id).addEventListener("change", () => { readFiltersFromHero(); renderListings(); });
  });

  $("filter-open").addEventListener("click", () => { $("filter-drawer").hidden = false; });
  $("filter-close").addEventListener("click", () => { $("filter-drawer").hidden = true; });
  $("drawer-form").addEventListener("submit", (event) => {
    event.preventDefault();
    state.filters.q = $("dq").value.trim();
    state.filters.min_rent = $("dmin").value;
    state.filters.max_rent = $("dmax").value;
    state.filters.beds = $("dbeds").value;
    state.filters.baths = $("dbaths").value;
    state.filters.property_type = $("dtype").value;
    state.filters.sort = $("dsort").value;
    $("q").value = state.filters.q;
    $("filter-drawer").hidden = true;
    renderListings();
  });

  $("detail-close").addEventListener("click", () => { $("detail-modal").hidden = true; });
  $("detail-modal").addEventListener("click", (event) => { if (event.target.id === "detail-modal") $("detail-modal").hidden = true; });
  $("lightbox").addEventListener("click", () => { $("lightbox").hidden = true; });

  $("apply-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("apply-error").hidden = true;
    const form = new FormData(event.target);
    const payload = Object.fromEntries(form.entries());
    try {
      const result = await api("/api/applications", { method: "POST", body: JSON.stringify(payload) });
      $("apply-confirm").hidden = false;
      $("apply-confirm").textContent = "Application received. Your reference ID is " + result.reference_id + ".";
      event.target.reset();
    } catch (err) {
      $("apply-error").hidden = false;
      $("apply-error").textContent = err.message;
    }
  });

  $("nav-toggle").addEventListener("click", () => {
    const nav = $("site-nav");
    const open = !nav.classList.contains("open");
    nav.classList.toggle("open", open);
    $("nav-toggle").setAttribute("aria-expanded", String(open));
  });
  $("saved-link").addEventListener("click", () => {
    state.filters.saved = true;
    document.querySelector('[data-filter="saved"]').setAttribute("aria-pressed", "true");
    renderListings();
    document.getElementById("listings").scrollIntoView({ behavior: "smooth" });
  });
  $("nav-chat").addEventListener("click", () => openChat(null));
  $("contact-chat").addEventListener("click", () => openChat(null));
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
  load();
})();
