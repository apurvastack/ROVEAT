/* ROVEAT web front end. Talks to the FastAPI app on the same origin:
 *   GET  /metadata          form values (locations, cuisines, budget tiers, counts)
 *   GET  /top-picks         top-rated restaurants, no LLM (home page sections)
 *   POST /recommendations   filtered + LLM-ranked recommendations
 * Every value shown on a card comes from the API; photos are illustrative stock images.
 */
(() => {
  "use strict";

  // ------------------------------------------------------------------ config
  const API = ""; // same origin
  const TIMEOUT_MS = 90_000;
  const TOP_K = 6;

  const MOODS = [
    { label: "Date night", text: "romantic date night with a cosy ambience" },
    { label: "Breakfast darshini", text: "quick South Indian breakfast, idli, dosa and filter coffee" },
    { label: "Craft brewery", text: "craft beer brewery with good bar food" },
    { label: "Biryani run", text: "the best biryani" },
    { label: "Filter coffee", text: "cafe with great coffee to sit and chat" },
    { label: "Pure veg", text: "pure vegetarian food" },
    { label: "Late night", text: "late night food after 11pm" },
    { label: "Family dinner", text: "family-friendly dinner with space for kids" },
  ];

  const CRAVINGS = [
    ["🍛", "South Indian", "south indian"], ["🫓", "North Indian", "north indian"],
    ["🥡", "Chinese", "chinese"], ["🍝", "Continental", "continental"],
    ["☕", "Cafés", "cafe"], ["🍨", "Desserts", "desserts"],
    ["🌮", "Street Food", "street food"], ["🍚", "Biryani", "biryani"],
    ["🍕", "Pizza", "pizza"], ["🦐", "Seafood", "seafood"],
    ["🌶️", "Andhra", "andhra"], ["🥥", "Kerala", "kerala"],
  ];

  const HOODS = [
    { name: "Indiranagar", match: /^indiranagar$/i, img: "indiranagar", big: true },
    { name: "Koramangala", match: /^koramangala/i, img: "koramangala" },
    { name: "Jayanagar", match: /^jayanagar$/i, img: "jayanagar" },
    { name: "Malleshwaram", match: /^malleshwaram$/i, img: "malleshwaram" },
    { name: "HSR Layout", match: /^hsr$/i, img: "hsr" },
    { name: "Whitefield", match: /^whitefield$/i, img: "whitefield" },
    { name: "Church Street", match: /^church street$/i, img: "churchstreet" },
  ];

  const PLACEHOLDERS = [
    "rooftop dinner in Indiranagar under ₹2000",
    "quiet café to work from in HSR",
    "family biryani lunch in Jayanagar",
    "craft beer and live music in Koramangala",
    "filter coffee breakfast in Malleshwaram",
  ];

  const RATING_OPTIONS = [[0, "Any"], [3.5, "3.5+"], [4, "4.0+"], [4.5, "4.5+"]];
  const NO_MATCH_TIPS = ["Try a nearby neighbourhood", "Lower the minimum rating", "Pick a different budget", "Remove some cuisines"];

  // ------------------------------------------------------------------ state
  const state = {
    meta: null,
    q: "",
    location: "",
    budget: "medium",
    cuisines: [],
    minRating: 3.5,
    mood: null,
    requestSeq: 0,
  };
  const itemsById = new Map(); // every restaurant rendered, for the save button

  // ------------------------------------------------------------------ helpers
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const titleCase = (s) => String(s).replace(/\b\w/g, (c) => c.toUpperCase());
  const icon = (id) => `<svg aria-hidden="true"><use href="#${id}"/></svg>`;

  function formatINR(n) {
    if (n == null) return "";
    const d = String(Math.round(n));
    if (d.length <= 3) return "₹" + d;
    let head = d.slice(0, -3);
    const tail = d.slice(-3);
    const groups = [];
    while (head.length > 2) { groups.unshift(head.slice(-2)); head = head.slice(0, -2); }
    if (head) groups.unshift(head);
    return "₹" + [...groups, tail].join(",");
  }
  const costText = (c) => (c ? `${formatINR(c)} for two` : "Cost not listed");
  const votesText = (v) => `${Number(v || 0).toLocaleString("en-IN")} vote${v === 1 ? "" : "s"}`;
  function cuisineText(list, limit = 3) {
    if (!list || !list.length) return "Cuisine not listed";
    const shown = list.slice(0, limit).map(titleCase);
    if (list.length > limit) shown.push(`+${list.length - limit}`);
    return shown.join(" · ");
  }
  const ratingPill = (r) => r == null
    ? `<span class="rating rating--new">New</span>`
    : `<span class="rating">${icon("i-star")}${r.toFixed(1)}</span>`;
  const directionsUrl = (it) => "https://www.google.com/maps/search/?api=1&query=" +
    encodeURIComponent(`${it.name}, ${it.location}, Bangalore`);

  const IMG_RULES = [
    [/biryani|hyderabadi|mughlai|awadhi|lucknowi/, ["biryani"]],
    [/pizza|italian/, ["pizza"]],
    [/dessert|ice cream|bakery|mithai|waffle|sweet/, ["desserts"]],
    [/coffee|cafe|tea|beverages|juices/, ["coffee"]],
    [/bar food|drinks|brew|pub|finger food|bar\b/, ["beer"]],
    [/mangalorean|seafood|coastal|konkan|goan/, ["gheeroast"]],
    [/andhra|chettinad|kerala|thali|gujarati|rajasthani|maharashtrian|bengali/, ["thali"]],
    [/south indian|udupi|tamil|karnataka/, ["dosa", "idli"]],
  ];
  const FALLBACK_IMGS = ["rooftop", "koramangala", "churchstreet", "whitefield", "indiranagar", "malleshwaram", "hsr", "jayanagar"];
  const ALL_IMGS = [...new Set([...IMG_RULES.flatMap(([, imgs]) => imgs), ...FALLBACK_IMGS])];
  // Pick an illustrative photo from the restaurant type, then its cuisines. `used` (one Set per
  // list) keeps a list from repeating a photo while unused ones are left.
  function imageFor(item, i = 0, used = null) {
    const wanted = [];
    for (const text of [(item.rest_type || "").toLowerCase(), (item.cuisines || []).join(" ").toLowerCase()]) {
      for (const [re, imgs] of IMG_RULES) if (text && re.test(text)) wanted.push(...imgs);
    }
    const order = [...new Set([...wanted, ...FALLBACK_IMGS.slice(i % FALLBACK_IMGS.length), ...ALL_IMGS])];
    const pick = (used && order.find((n) => !used.has(n))) || order[0];
    if (used) used.add(pick);
    return `assets/${pick}.jpg`;
  }

  let toastTimer;
  function toast(msg) {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
  }

  // ------------------------------------------------------------------ API
  class ApiError extends Error {
    constructor(message, details = []) { super(message); this.details = details; }
  }

  async function api(path, options = {}) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS);
    let res;
    try {
      res = await fetch(API + path, { ...options, signal: ctrl.signal, headers: { "Content-Type": "application/json" } });
    } catch (e) {
      throw new ApiError(e.name === "AbortError"
        ? "The server took too long to answer. Please try again."
        : "Can't reach the ROVEAT server. Check that the API is running and try again.");
    } finally {
      clearTimeout(timer);
    }
    let body = null;
    try { body = await res.json(); } catch { /* handled below */ }
    if (res.status === 422) {
      const detail = body && body.detail;
      const details = typeof detail === "string" ? [detail]
        : (detail || []).map((d) => d.type === "unknown_location" ? d.msg : `${(d.loc || []).filter((p) => p !== "body").join(".")}: ${d.msg}`);
      throw new ApiError("Some of these preferences aren't valid.", details);
    }
    if (res.status === 413) throw new ApiError("That request is too long. Shorten your description.");
    if (!res.ok) throw new ApiError(`The server had a problem (HTTP ${res.status}). Please try again.`);
    if (body == null) throw new ApiError("The server sent an unreadable response.");
    return body;
  }

  // ------------------------------------------------------------------ saved
  const SAVED_KEY = "roveat:saved";
  function loadSaved() {
    try { return JSON.parse(localStorage.getItem(SAVED_KEY)) || {}; } catch { return {}; }
  }
  let saved = loadSaved();
  function persistSaved() {
    try { localStorage.setItem(SAVED_KEY, JSON.stringify(saved)); } catch { /* private mode */ }
    const n = Object.keys(saved).length;
    const badge = $("#saved-count");
    badge.hidden = n === 0;
    badge.textContent = n;
  }
  function heartBtn(item) {
    itemsById.set(item.id, item);
    const on = Boolean(saved[item.id]);
    return `<button class="icon-btn heart${on ? " is-on" : ""}" type="button" data-heart="${esc(item.id)}"
      aria-pressed="${on}" aria-label="${on ? "Remove from" : "Save to"} your list: ${esc(item.name)}">${icon("i-heart")}</button>`;
  }
  function toggleSave(id, btn) {
    const item = itemsById.get(id) || saved[id];
    if (!item) return;
    const on = !saved[id];
    if (on) {
      const { explanation, rank, ...rest } = item;
      saved[id] = rest;
    } else {
      delete saved[id];
    }
    persistSaved();
    $$(`[data-heart="${CSS.escape(id)}"]`).forEach((b) => {
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-pressed", String(on));
    });
    if (btn) { btn.classList.remove("pop"); void btn.offsetWidth; btn.classList.add("pop"); }
    toast(on ? `Saved ${item.name}` : `Removed ${item.name}`);
    if (!on && currentView === "saved") renderSaved();
  }

  // ------------------------------------------------------------------ rendering: cards
  function pickCard(item, i, used) {
    return `<article class="card pick-card">
      <div class="card__media">
        <img src="${imageFor(item, i, used)}" alt="" loading="lazy">
        <span class="pill pill--match">${icon("i-spark")} #${i + 1} in Bangalore</span>
        ${heartBtn(item)}
      </div>
      <div class="card__body">
        <div class="card__title"><h3>${esc(item.name)}</h3>${ratingPill(item.rating)}</div>
        <p class="meta">${esc(cuisineText(item.cuisines))} · ${esc(costText(item.cost_for_two))}</p>
        <div class="meta-row">
          <span class="where">${icon("i-pin")}${esc(item.location)}</span>
          <span>${esc(votesText(item.votes))}</span>
        </div>
        <a class="btn btn--primary btn--block" href="${directionsUrl(item)}" target="_blank" rel="noopener">${icon("i-nav")}Get Directions</a>
      </div>
    </article>`;
  }

  function rowCard(item, i, used) {
    const extra = item.dishes_liked && item.dishes_liked.length ? ` · Loved: ${item.dishes_liked.slice(0, 2).map(titleCase).join(", ")}` : "";
    return `<li class="row-card">
      <img src="${imageFor(item, i + 1, used)}" alt="" loading="lazy">
      <div class="row-card__body">
        <h3>${esc(item.name)}</h3>
        <p class="meta">${esc(cuisineText(item.cuisines, 2))}${esc(extra)}</p>
        <div class="row-card__stats">
          ${item.rating != null ? `<span class="r">${icon("i-star")}${item.rating.toFixed(1)}</span>` : "<span>New</span>"}
          <span>${esc(votesText(item.votes))}</span>
          <span>${esc(costText(item.cost_for_two))}</span>
        </div>
      </div>
      <a class="round-link" href="${directionsUrl(item)}" target="_blank" rel="noopener" aria-label="Directions to ${esc(item.name)}">${icon("i-arrow-ne")}</a>
    </li>`;
  }

  function resultCard(item, i, source, used) {
    const why = item.explanation
      ? `<p class="why">${icon("i-spark")}<span>${esc(item.explanation)}</span></p>`
      : source === "llm"
        ? `<p class="why why--muted">${icon("i-info")}<span>Added from the top-rated matches, so there's no AI note for this one.</span></p>`
        : "";
    return `<article class="card result">
      <div class="card__media">
        <img src="${imageFor(item, i, used)}" alt="" loading="lazy">
        ${source === "llm" ? `<span class="pill pill--match">${icon("i-spark")} AI pick</span>` : ""}
        ${heartBtn(item)}
        <span class="rank" aria-label="Rank ${item.rank}">${item.rank}</span>
      </div>
      <div class="card__body">
        <div class="card__title"><h3>${esc(item.name)}</h3>${ratingPill(item.rating)}</div>
        <p class="meta">${esc(cuisineText(item.cuisines))} · ${esc(costText(item.cost_for_two))}</p>
        ${why}
        <div class="meta-row">
          <span class="where">${icon("i-pin")}${esc(item.location)}</span>
          <span>${esc(item.rating == null ? "Not rated yet" : votesText(item.votes))}</span>
        </div>
        <div class="actions">
          <a class="btn btn--primary" href="${directionsUrl(item)}" target="_blank" rel="noopener">${icon("i-nav")}Get Directions</a>
        </div>
      </div>
    </article>`;
  }

  const skeletons = (cls, n) => Array.from({ length: n }, () => `<div class="skeleton ${cls}"></div>`).join("");

  // ------------------------------------------------------------------ rendering: chips & selects
  function fillLocationSelects() {
    const opts = state.meta.locations.map((l) => `<option value="${esc(l)}">${esc(l)}</option>`).join("");
    for (const sel of [$("#loc"), $("#loc2")]) {
      sel.innerHTML = `<option value="">Neighbourhood</option>${opts}`;
      sel.value = state.location;
    }
    const trend = $("#trend-loc");
    trend.innerHTML = opts;
    trend.value = state.meta.locations.includes("Indiranagar") ? "Indiranagar" : state.meta.locations[0];
  }

  function setLocation(loc) {
    state.location = loc || "";
    $("#loc").value = state.location;
    $("#loc2").value = state.location;
    $$(".loc-chip").forEach((c) => c.classList.remove("is-missing"));
    hideHints();
  }

  function renderBudgetChips() {
    const html = state.meta.budget_tiers.map((t) => {
      const label = t.max_cost == null ? `${formatINR(t.min_cost - 1)}+` : t.min_cost == null ? `Up to ${formatINR(t.max_cost)}` : `${formatINR(t.min_cost)}–${formatINR(t.max_cost)}`;
      return `<button type="button" class="chip" role="radio" data-budget="${t.tier}" aria-checked="${t.tier === state.budget}"
        title="${esc(titleCase(t.tier))}: ${esc(t.label)}">${esc(label)}</button>`;
    }).join("");
    $("#budget-chips-home").innerHTML = html;
    $("#budget-chips").innerHTML = html;
  }

  function renderRatingChips() {
    $("#rating-chips").innerHTML = RATING_OPTIONS.map(([v, label]) =>
      `<button type="button" class="chip" role="radio" data-rating="${v}" aria-checked="${v === state.minRating}">
        ${v ? icon("i-star") : ""}${label}</button>`).join("");
  }

  function renderCuisineChips() {
    $("#cuisine-chips").innerHTML = state.cuisines.length
      ? state.cuisines.map((c) => `<button type="button" class="chip is-on" data-remove-cuisine="${esc(c)}" aria-label="Remove ${esc(c)}">
          ${esc(titleCase(c))}<span class="x">${icon("i-x")}</span></button>`).join("")
      : `<span class="chip" aria-disabled="true">Any cuisine</span>`;
    const add = $("#cuisine-add");
    add.innerHTML = `<option value="">+ Add cuisine</option>` + state.meta.cuisines
      .filter((c) => !state.cuisines.includes(c))
      .map((c) => `<option value="${esc(c)}">${esc(titleCase(c))}</option>`).join("");
  }

  function renderMoods() {
    $("#mood-chips").innerHTML = MOODS.map((m, i) =>
      `<button type="button" class="chip${state.mood === i ? " is-on" : ""}" data-mood="${i}">${esc(m.label)}</button>`).join("");
  }

  function renderCravings() {
    const known = new Set(state.meta.cuisines);
    $("#craving-chips").innerHTML = CRAVINGS.filter(([, , c]) => known.has(c)).map(([emoji, label, c]) =>
      `<button type="button" class="chip chip--light" data-craving="${esc(c)}"><span class="emoji" aria-hidden="true">${emoji}</span>${esc(label)}</button>`).join("");
  }

  function renderHoods() {
    const counts = state.meta.location_counts || {};
    const tiles = HOODS.map((h) => {
      // The dataset location with the most restaurants that matches this tile.
      const loc = state.meta.locations.filter((l) => h.match.test(l)).sort((a, b) => (counts[b] || 0) - (counts[a] || 0))[0];
      if (!loc) return "";
      const n = counts[loc];
      const sub = n ? `${n.toLocaleString("en-IN")} restaurants` : "Explore";
      return `<button type="button" class="hood${h.big ? " hood--big" : ""}" data-hood="${esc(loc)}" aria-label="Explore ${esc(h.name)}">
        <img src="assets/${h.img}.jpg" alt="" loading="lazy">
        <span class="hood__text"><strong>${esc(h.name)}</strong><span>${esc(sub)}${h.name.toLowerCase().startsWith(loc.toLowerCase()) ? "" : ` · ${esc(loc)}`}</span></span>
        <span class="hood__go">${icon("i-arrow")}</span>
      </button>`;
    }).join("");
    $("#hood-grid").innerHTML = tiles;
    $("#hood-grid").classList.add("stagger");
  }

  function renderStats() {
    const m = state.meta;
    $("#stat-restaurants").textContent = m.restaurant_count.toLocaleString("en-IN");
    $("#stat-areas").textContent = m.locations.length;
    $("#stat-cuisines").textContent = m.cuisines.length;
  }

  // ------------------------------------------------------------------ home data
  async function loadPicks() {
    const row = $("#pick-row");
    row.innerHTML = skeletons("sk-card", 3);
    try {
      const picks = await api("/top-picks?limit=3&min_votes=500");
      const used = new Set();
      row.innerHTML = picks.length ? picks.map((p, i) => pickCard(p, i, used)).join("") : `<p class="section__aside">No picks available yet.</p>`;
      row.classList.add("stagger");
    } catch (e) {
      row.innerHTML = `<p class="section__aside">${esc(e.message)}</p>`;
    }
  }

  async function loadTrending() {
    const list = $("#trend-list");
    const loc = $("#trend-loc").value;
    list.innerHTML = skeletons("sk-row", 4);
    try {
      const picks = await api(`/top-picks?limit=5&min_votes=50&location=${encodeURIComponent(loc)}`);
      const used = new Set();
      list.classList.remove("stagger"); void list.offsetWidth; list.classList.add("stagger");
      list.innerHTML = picks.length ? picks.map((p, i) => rowCard(p, i, used)).join("")
        : `<li class="empty-inline">Not enough rated restaurants in ${esc(loc)} yet. Try searching instead.</li>`;
    } catch (e) {
      list.innerHTML = `<li class="empty-inline">${esc(e.message)}</li>`;
    }
  }

  // ------------------------------------------------------------------ search
  function parseQuery(text) {
    const out = { location: null, budget: null };
    const lower = text.toLowerCase();
    // Longest location name mentioned in the text wins ("Koramangala 5th Block" over "Koramangala").
    const locs = [...state.meta.locations].sort((a, b) => b.length - a.length);
    for (const l of locs) {
      const re = new RegExp(`(^|[^a-z0-9])${l.toLowerCase().replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}($|[^a-z0-9])`);
      if (re.test(lower)) { out.location = l; break; }
    }
    if (!out.location && /\bhsr layout\b/.test(lower)) out.location = state.meta.locations.find((l) => /^hsr$/i.test(l)) || null;

    const m = lower.match(/(?:under|below|less than|upto|up to|within|max|<)\s*(?:₹|rs\.?|inr)?\s*([\d,]+)\s*(k)?/);
    if (m) {
      let amount = Number(m[1].replace(/,/g, ""));
      if (m[2]) amount *= 1000;
      const tiers = state.meta.budget_tiers;
      out.budget = (tiers.find((t) => t.max_cost != null && amount <= t.max_cost + 1) || tiers[tiers.length - 1]).tier;
    } else if (/\b(cheap|budget|affordable|pocket[- ]friendly)\b/.test(lower)) out.budget = "low";
    else if (/\b(fine dining|luxury|splurge|premium|fancy)\b/.test(lower)) out.budget = "high";
    return out;
  }

  function hideHints() { $$(".form-hint").forEach((h) => { h.hidden = true; }); }
  function askForLocation(message) {
    const onResults = currentView === "results";
    const hint = onResults ? $("#search-hint-2") : $("#search-hint");
    hint.textContent = message || "Pick a neighbourhood from the 📍 chip so we know where to look.";
    hint.hidden = false;
    $$(".loc-chip").forEach((c) => { c.classList.remove("is-missing"); void c.offsetWidth; c.classList.add("is-missing"); });
    (onResults ? $("#loc2") : $("#loc")).focus();
  }

  function submitFrom(input) {
    const text = input.value.trim();
    state.q = text;
    $("#q").value = text;
    $("#q2").value = text;
    if (text) {
      const parsed = parseQuery(text);
      if (parsed.location) setLocation(parsed.location);
      if (parsed.budget) { state.budget = parsed.budget; renderBudgetChips(); }
    }
    runSearch();
  }

  function buildRequest() {
    return {
      location: state.location,
      budget: state.budget,
      cuisines: state.cuisines,
      min_rating: state.minRating,
      additional_preferences: state.q.slice(0, 300),
      top_k: TOP_K,
    };
  }

  async function runSearch() {
    if (!state.location) { askForLocation(); return; }
    hideHints();
    const request = buildRequest();
    try { sessionStorage.setItem("roveat:last", JSON.stringify({ ...request, q: state.q })); } catch { /* ignore */ }

    if (currentView !== "results") go("results");
    renderCuisineChips();
    renderRatingChips();
    const seq = ++state.requestSeq;
    $("#results-title").textContent = `Finding your table in ${state.location}…`;
    $("#results-banner").innerHTML = `<div class="ai-banner"><span class="ai-banner__icon">${icon("i-spark")}</span>
      <p class="loading-note">Shortlisting real restaurants and asking the AI to rank them. This can take a few seconds.</p></div>`;
    $("#results-notices").innerHTML = "";
    $("#result-list").innerHTML = skeletons("sk-result", 3);
    $("#search-panel").innerHTML = searchPanel(request);

    try {
      const response = await api("/recommendations", { method: "POST", body: JSON.stringify(request) });
      if (seq !== state.requestSeq) return; // a newer search has started
      renderResults(request, response);
    } catch (e) {
      if (seq !== state.requestSeq) return;
      $("#results-title").textContent = "Something went wrong";
      $("#results-banner").innerHTML = "";
      $("#result-list").innerHTML = `<div class="notice notice--error">${icon("i-info")}<div><p><strong>${esc(e.message)}</strong></p>
        ${e.details.length ? `<ul>${e.details.map((d) => `<li>${esc(d)}</li>`).join("")}</ul>` : ""}
        <p style="margin-top:10px"><button class="btn btn--primary btn--sm" type="button" data-retry>Try again</button></p></div></div>`;
    }
  }

  function budgetLabel(tier) {
    const t = state.meta.budget_tiers.find((b) => b.tier === tier);
    return t ? t.label.replace(/ for two$/, "") : tier;
  }

  function searchPanel(request, top) {
    const rows = [
      ["Neighbourhood", request.location],
      ["Budget for two", budgetLabel(request.budget)],
      ["Minimum rating", request.min_rating ? `${request.min_rating.toFixed(1)}★` : "Any"],
      ["Cuisines", request.cuisines.length ? request.cuisines.map(titleCase).join(", ") : "Any"],
    ];
    if (request.additional_preferences) rows.push(["Your wish", `“${request.additional_preferences}”`]);
    const topHtml = top ? `<div class="panel panel--top">
        <p class="eyebrow">${icon("i-spark")} Top pick</p>
        <h3>${esc(top.name)}</h3>
        <p class="meta">${esc(cuisineText(top.cuisines, 2))} · ${esc(costText(top.cost_for_two))}${top.rating != null ? ` · ${top.rating.toFixed(1)}★` : ""}</p>
        <a class="btn btn--primary btn--block" href="${directionsUrl(top)}" target="_blank" rel="noopener">${icon("i-nav")}Get Directions</a>
      </div>` : "";
    return `${topHtml}<div class="panel"><h2>Your search</h2><dl>
      ${rows.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl></div>`;
  }

  function renderResults(request, response) {
    const recs = response.recommendations || [];
    const source = response.source;
    const where = request.location;

    // Notices: fallback, loosened filters, notes.
    const notices = [];
    if (source === "fallback") {
      notices.push(`<div class="notice">${icon("i-info")}<p>AI explanations are unavailable right now (the AI service may be busy), so these are the top-rated matches.</p></div>`);
    }
    const relaxed = response.relaxed_constraints || [];
    if (relaxed.length) {
      notices.push(`<div class="notice">${icon("i-info")}<div><p><strong>We loosened some filters to find enough matches:</strong></p>
        <ul>${relaxed.map((r) => `<li>${esc(r)}</li>`).join("")}</ul></div></div>`);
    }
    for (const n of response.notes || []) notices.push(`<div class="notice">${icon("i-info")}<p>${esc(n)}</p></div>`);
    $("#results-notices").innerHTML = notices.join("");

    if (source === "none" || !recs.length) {
      $("#results-title").textContent = `No exact matches in ${where}`;
      $("#results-banner").innerHTML = "";
      $("#result-list").innerHTML = `<div class="empty-state">
        <div class="big" aria-hidden="true">🍽️</div>
        <h2>Nothing matched these preferences</h2>
        <p>${esc(response.message || "Try widening your search.")}</p>
        <div class="chips">${NO_MATCH_TIPS.map((t) => `<span class="chip chip--light">${esc(t)}</span>`).join("")}</div>
      </div>`;
      $("#search-panel").innerHTML = searchPanel(request);
      return;
    }

    const n = recs.length;
    $("#results-title").textContent = `${n} ${n === 1 ? "spot" : "spots"} in ${where}${request.budget ? ` · ${budgetLabel(request.budget)}` : ""}`;
    const heading = request.additional_preferences ? `Ranked for “${request.additional_preferences}”` : `Ranked for your taste in ${where}`;
    const summary = source === "llm" && response.summary ? response.summary : "Sorted by rating and number of diner votes.";
    $("#results-banner").innerHTML = `<div class="ai-banner">
      <span class="ai-banner__icon">${icon("i-spark")}</span>
      <div><strong>${esc(heading)}</strong><p>${esc(summary)}</p></div>
      <span class="ai-banner__count">${n} match${n === 1 ? "" : "es"}${n < request.top_k ? " found" : ""}</span>
    </div>`;

    const used = new Set();
    const list = $("#result-list");
    list.classList.remove("stagger"); void list.offsetWidth; list.classList.add("stagger");
    list.innerHTML = recs.map((r, i) => resultCard(r, i, source, used)).join("");
    $("#search-panel").innerHTML = searchPanel(request, recs[0]);
  }

  // ------------------------------------------------------------------ saved view
  function renderSaved() {
    const items = Object.values(saved);
    const used = new Set();
    $("#saved-grid").innerHTML = items.length
      ? items.map((it, i) => pickCard(it, i, used).replace(/<span class="pill pill--match">.*?<\/span>/, "")).join("")
      : `<div class="empty-state"><div class="big" aria-hidden="true">💛</div><h2>No saved places yet</h2>
          <p>Tap the heart on any restaurant to build your tasting list.</p>
          <a class="btn btn--primary" href="#/" data-route="home" data-scroll="search">Start exploring</a></div>`;
    $("#saved-grid").classList.add("stagger");
  }

  // ------------------------------------------------------------------ routing
  let currentView = "home";
  function go(view, scrollTo) {
    const target = `#/${view === "home" ? "" : view}`;
    if (location.hash !== target) history.pushState(null, "", target);
    show(view, scrollTo);
  }
  function show(view, scrollTo) {
    const changed = view !== currentView;
    currentView = view;
    for (const v of ["home", "results", "saved"]) {
      const el = $(`#view-${v}`);
      el.hidden = v !== view;
      if (v === view && changed) { el.classList.remove("view-enter"); void el.offsetWidth; el.classList.add("view-enter"); }
    }
    if (view === "saved") renderSaved();
    $$(".dock__item").forEach((d) => d.classList.toggle("is-active", d.dataset.dock === (view === "saved" ? "saved" : view === "home" ? (scrollTo || "home") : "")));
    $$(".nav__links a").forEach((a) => a.classList.toggle("is-active", view === "saved" && a.dataset.route === "saved"));
    if (scrollTo) {
      requestAnimationFrame(() => document.getElementById(scrollTo)?.scrollIntoView({ behavior: "smooth", block: "start" }));
    } else if (changed) {
      window.scrollTo(0, 0);
    }
    if (view === "home") observeReveals();
  }
  function routeFromHash() {
    const h = location.hash.replace(/^#\/?/, "");
    if (h === "saved") return show("saved");
    if (h === "results") {
      if (restoreLast()) return runSearchFromRoute();
      history.replaceState(null, "", "#/");
    }
    show("home");
  }
  function runSearchFromRoute() { show("results"); runSearch(); }
  function restoreLast() {
    try {
      const last = JSON.parse(sessionStorage.getItem("roveat:last"));
      if (!last || !state.meta.locations.includes(last.location)) return false;
      setLocation(last.location);
      state.budget = last.budget; state.cuisines = last.cuisines || []; state.minRating = last.min_rating ?? 3.5;
      state.q = last.q || ""; $("#q").value = state.q; $("#q2").value = state.q;
      renderBudgetChips();
      return true;
    } catch { return false; }
  }

  function focusSearch() {
    go("home", "search");
    setTimeout(() => $("#q").focus({ preventScroll: true }), 450);
  }

  // ------------------------------------------------------------------ reveal on scroll
  let revealObserver = null;
  function observeReveals() {
    const els = $$(".reveal:not(.in)");
    if (!("IntersectionObserver" in window)) { els.forEach((e) => e.classList.add("in")); return; }
    revealObserver ||= new IntersectionObserver((entries) => {
      for (const e of entries) if (e.isIntersecting) { e.target.classList.add("in"); revealObserver.unobserve(e.target); }
    }, { rootMargin: "0px 0px -8% 0px", threshold: 0.08 });
    els.forEach((e) => revealObserver.observe(e));
  }

  // ------------------------------------------------------------------ typing placeholder
  function typePlaceholders() {
    const input = $("#q");
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    let p = 0, c = 0, deleting = false;
    const tick = () => {
      if (document.activeElement === input || input.value) { setTimeout(tick, 1200); return; }
      const full = PLACEHOLDERS[p];
      c += deleting ? -1 : 1;
      input.placeholder = `Try '${full.slice(0, c)}${deleting || c < full.length ? "▍" : ""}'`;
      let delay = deleting ? 28 : 55;
      if (!deleting && c === full.length) { deleting = true; delay = 2200; }
      else if (deleting && c === 0) { deleting = false; p = (p + 1) % PLACEHOLDERS.length; delay = 350; }
      setTimeout(tick, delay);
    };
    setTimeout(tick, 1500);
  }

  // ------------------------------------------------------------------ events
  function bindEvents() {
    $("#search-form").addEventListener("submit", (e) => { e.preventDefault(); submitFrom($("#q")); });
    $("#search-form-2").addEventListener("submit", (e) => { e.preventDefault(); submitFrom($("#q2")); });
    $("#loc").addEventListener("change", (e) => setLocation(e.target.value));
    $("#loc2").addEventListener("change", (e) => setLocation(e.target.value));
    $("#trend-loc").addEventListener("change", loadTrending);
    $("#cuisine-add").addEventListener("change", (e) => {
      const c = e.target.value;
      if (c && !state.cuisines.includes(c)) { state.cuisines.push(c); runSearch(); }
    });

    document.addEventListener("click", (e) => {
      const t = e.target.closest("button, a");
      if (!t) return;
      const d = t.dataset;

      if (d.heart) { e.preventDefault(); toggleSave(d.heart, t); return; }
      if (d.route) { e.preventDefault(); go(d.route, d.scroll); return; }
      if ("focusSearch" in d) { focusSearch(); return; }
      if ("retry" in d) { runSearch(); return; }

      if (d.budget) {
        state.budget = d.budget;
        renderBudgetChips();
        if (currentView === "results") runSearch();
        return;
      }
      if (d.rating !== undefined) {
        state.minRating = Number(d.rating);
        renderRatingChips();
        runSearch();
        return;
      }
      if (d.removeCuisine) {
        state.cuisines = state.cuisines.filter((c) => c !== d.removeCuisine);
        runSearch();
        return;
      }
      if (d.mood !== undefined) {
        const i = Number(d.mood);
        state.mood = state.mood === i ? null : i;
        $("#q").value = state.mood === null ? "" : MOODS[i].text;
        renderMoods();
        if (state.mood !== null) {
          if (state.location) submitFrom($("#q"));
          else askForLocation(`“${MOODS[i].label}”, nice. Now pick a neighbourhood from the 📍 chip.`);
        }
        return;
      }
      if (d.craving) {
        state.cuisines = [d.craving];
        if (state.location) runSearch();
        else { go("home", "search"); setTimeout(() => askForLocation(`${titleCase(d.craving)} it is. Which neighbourhood?`), 500); }
        return;
      }
      if (d.hood) {
        setLocation(d.hood);
        toast(`Exploring ${d.hood}`);
        state.q = $("#q").value.trim();
        $("#q2").value = state.q;
        runSearch();
      }
    });

    window.addEventListener("popstate", routeFromHash);
  }

  // ------------------------------------------------------------------ boot
  async function boot() {
    persistSaved();
    bindEvents();
    observeReveals();
    typePlaceholders();
    $("#pick-row").innerHTML = skeletons("sk-card", 3);
    $("#trend-list").innerHTML = skeletons("sk-row", 4);
    try {
      state.meta = await api("/metadata");
    } catch (e) {
      $("#search-hint").textContent = `${e.message}`;
      $("#search-hint").hidden = false;
      $("#pick-row").innerHTML = `<p class="section__aside">${esc(e.message)}</p>`;
      $("#trend-list").innerHTML = "";
      return;
    }
    if (!state.meta.locations.length) {
      $("#search-hint").textContent = "The server has no restaurant data yet. Rebuild the dataset and restart the API.";
      $("#search-hint").hidden = false;
      return;
    }
    fillLocationSelects();
    renderBudgetChips();
    renderRatingChips();
    renderMoods();
    renderCravings();
    renderHoods();
    renderStats();
    loadPicks();
    loadTrending();
    if (!searchFromLink()) routeFromHash();
  }

  // Shareable search links: /?loc=Indiranagar&q=rooftop+dinner&budget=high&cuisine=italian&rating=4
  function searchFromLink() {
    const params = new URLSearchParams(location.search);
    const loc = params.get("loc");
    if (!loc) return false;
    const match = state.meta.locations.find((l) => l.toLowerCase() === loc.trim().toLowerCase());
    if (!match) { toast(`We don't know "${loc}" yet. Pick a neighbourhood.`); return false; }
    setLocation(match);
    state.q = (params.get("q") || "").slice(0, 300);
    $("#q").value = state.q; $("#q2").value = state.q;
    const budget = params.get("budget");
    if (state.meta.budget_tiers.some((t) => t.tier === budget)) state.budget = budget;
    else if (state.q) state.budget = parseQuery(state.q).budget || state.budget;
    state.cuisines = params.getAll("cuisine").map((c) => c.toLowerCase()).filter((c) => state.meta.cuisines.includes(c));
    const rating = Number(params.get("rating"));
    if (params.has("rating") && rating >= 0 && rating <= 5) state.minRating = rating;
    renderBudgetChips();
    history.replaceState(null, "", location.pathname + "#/results");
    show("results");
    runSearch();
    return true;
  }

  boot();
})();
