(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const els = {
    month: $("#month-label"), days: $("#calendar-days"), prev: $("#month-prev"), next: $("#month-next"),
    times: $("#time-slots"), timeHint: $("#time-hint"), availabilityNote: $("#availability-note"), selectedTime: $("#selected-time-label"),
    seats: $("#seat-grid"), seatAction: $("#seat-action"), reservationDate: $("#reservation-date"),
    reservations: $("#reservation-list"), toast: $("#toast-region"), chatToggle: $("#chat-toggle"), chat: $("#sheriff-chat"),
    chatClose: $("#chat-close"), chatForm: $("#chat-form"), chatInput: $("#chat-input"), chatMessages: $("#chat-messages"),
    chatChips: $(".chat-chips"), chatSubmit: $("#chat-form button[type='submit']")
  };
  const DAY_MS = 86400000;
  const nowDate = new Date();
  const today = new Date(Date.UTC(nowDate.getUTCFullYear(), nowDate.getUTCMonth(), nowDate.getUTCDate()));
  const maxDay = new Date(today.getTime() + 60 * DAY_MS);
  const state = {
    date: dateKey(today), month: new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), 1)),
    time: null, selectedSeat: null, availability: null, loadingDate: null, requestPromise: null,
    busy: false, expired: new Set(), toastId: 0, eventSource: null, pollTimer: null, availabilityRequestId: 0,
    chatHistory: [], chatBusy: false
  };

  function dateKey(date) {
    return `${date.getUTCFullYear()}-${String(date.getUTCMonth() + 1).padStart(2, "0")}-${String(date.getUTCDate()).padStart(2, "0")}`;
  }
  function parseDate(key) {
    const [y, m, d] = key.split("-").map(Number);
    return new Date(Date.UTC(y, m - 1, d));
  }
  function utcDateLabel(key, options = { weekday: "long", day: "numeric", month: "long" }) {
    return new Intl.DateTimeFormat("es-ES", { ...options, timeZone: "UTC" }).format(parseDate(key));
  }
  function apiError(payload, fallback) {
    const detail = payload && payload.detail;
    if (typeof detail === "string") return detail;
    if (detail && typeof detail === "object") return detail.message || detail.error || fallback;
    return payload && typeof payload.message === "string" ? payload.message : fallback;
  }
  async function request(url, options = {}) {
    const response = await fetch(url, { ...options, headers: { Accept: "application/json", ...(options.body ? { "Content-Type": "application/json" } : {}), ...(options.headers || {}) } });
    let data = {};
    try { data = await response.json(); } catch (_) { /* error fallback below */ }
    if (!response.ok) throw new Error(apiError(data, `No se pudo completar la solicitud (${response.status}).`));
    return data;
  }
  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }
  function showToast(message, isError = false) {
    const id = ++state.toastId;
    const toast = node("div", `toast${isError ? " is-error" : ""}`, message);
    toast.setAttribute("role", isError ? "alert" : "status");
    els.toast.append(toast);
    window.setTimeout(() => { if (id <= state.toastId) toast.remove(); }, 4400);
  }
  function utcIso(date, hhmm) {
    const [hour, minute] = hhmm.split(":").map(Number);
    const [year, month, day] = date.split("-").map(Number);
    return new Date(Date.UTC(year, month - 1, day, hour, minute)).toISOString();
  }
  function renderCalendar() {
    els.month.textContent = new Intl.DateTimeFormat("es-ES", { month: "long", year: "numeric", timeZone: "UTC" }).format(state.month);
    els.days.replaceChildren();
    const year = state.month.getUTCFullYear(), month = state.month.getUTCMonth();
    const firstWeekday = (new Date(Date.UTC(year, month, 1)).getUTCDay() + 6) % 7;
    const count = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
    for (let i = 0; i < firstWeekday; i++) els.days.append(node("span", "calendar-blank", ""));
    for (let day = 1; day <= count; day++) {
      const date = new Date(Date.UTC(year, month, day));
      const key = dateKey(date);
      const button = node("button", "day-button", String(day));
      button.type = "button";
      button.disabled = date < today || date > maxDay;
      button.setAttribute("aria-label", utcDateLabel(key));
      if (key === state.date) {
        button.classList.add("is-selected");
        button.setAttribute("aria-pressed", "true");
      } else button.setAttribute("aria-pressed", "false");
      if (key === dateKey(today)) button.classList.add("is-today");
      button.addEventListener("click", () => chooseDate(key));
      els.days.append(button);
    }
    const minMonth = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), 1));
    const maxMonth = new Date(Date.UTC(maxDay.getUTCFullYear(), maxDay.getUTCMonth(), 1));
    els.prev.disabled = state.month <= minMonth;
    els.next.disabled = state.month >= maxMonth;
  }
  function renderTimes() {
    els.times.replaceChildren();
    let enabledCount = 0;
    for (let minutes = 9 * 60; minutes < 19 * 60; minutes += 30) {
      const hour = String(Math.floor(minutes / 60)).padStart(2, "0");
      const minute = String(minutes % 60).padStart(2, "0");
      const time = `${hour}:${minute}`;
      const button = node("button", "time-button", time);
      button.type = "button";
      button.disabled = !isTimeBookable(time);
      if (!button.disabled) enabledCount++;
      button.setAttribute("aria-pressed", String(state.time === time));
      if (state.time === time) button.classList.add("is-selected");
      button.addEventListener("click", () => {
        state.time = time;
        state.selectedSeat = null;
        renderTimes();
        renderSeats();
      });
      els.times.append(button);
    }
    if (enabledCount === 0 && state.date === dateKey(today)) {
      els.timeHint.textContent = "La estación cerró por hoy. Elige otro día.";
    } else if (enabledCount === 0) {
      els.timeHint.textContent = "No quedan franjas disponibles en este día.";
    } else {
      els.timeHint.textContent = "";
    }
  }
  function isTimeBookable(time) {
    const start = Date.parse(utcIso(state.date, time));
    return start >= Date.now() && start <= Date.now() + 60 * DAY_MS;
  }
  function chooseDate(key) {
    if (key === state.date) return;
    state.date = key;
    state.month = new Date(Date.UTC(parseDate(key).getUTCFullYear(), parseDate(key).getUTCMonth(), 1));
    state.time = null;
    state.selectedSeat = null;
    state.expired.clear();
    state.availability = null;
    renderCalendar();
    renderTimes();
    renderSeats();
    renderReservations();
    loadAvailability();
  }
  function reservationStatus(reservation) {
    return String(reservation.status || "").toLowerCase();
  }
  function isConfirmed(reservation) {
    return ["confirmed", "paid", "occupied", "booked"].includes(reservationStatus(reservation));
  }
  function isHold(reservation) {
    return ["hold", "held", "pending", "pending_payment", "registered", "registered_unpaid", "reserved", "locked"].includes(reservationStatus(reservation)) && !isConfirmed(reservation);
  }
  function holdActive(reservation) {
    if (state.expired.has(String(reservation.id))) return false;
    const expiresAt = reservation.expires_at ? Date.parse(reservation.expires_at) : NaN;
    return !Number.isFinite(expiresAt) || expiresAt > Date.now();
  }
  function isMine(reservation) { return reservation.is_mine === true; }
  function allSeats() { return state.availability && Array.isArray(state.availability.seats) ? state.availability.seats : []; }
  function allReservations() { return state.availability && Array.isArray(state.availability.reservations) ? state.availability.reservations : []; }
  function intervalOverlaps(reservation, start, end) {
    const rStart = Date.parse(reservation.start_at), rEnd = Date.parse(reservation.end_at);
    return Number.isFinite(rStart) && Number.isFinite(rEnd) && rStart < end && rEnd > start;
  }
  function reservationsForSelectedSlot() {
    if (!state.time) return [];
    const start = Date.parse(utcIso(state.date, state.time));
    return allReservations().filter(r => intervalOverlaps(r, start, start + 30 * 60000) && (isConfirmed(r) || (isHold(r) && holdActive(r))));
  }
  function seatOccupant(seatId) {
    return reservationsForSelectedSlot().find(r => String(r.seat_id) === String(seatId));
  }
  function setSeatAction(content) {
    els.seatAction.replaceChildren(content);
  }
  function renderSeats() {
    els.seats.replaceChildren();
    els.selectedTime.textContent = state.time ? `${utcDateLabel(state.date, { day: "numeric", month: "short" })} · ${state.time} UTC` : "Elige una hora";
    if (!state.time) {
      setSeatAction(node("p", "", "Selecciona una hora para ver los asientos libres."));
      return;
    }
    if (!state.availability) {
      setSeatAction(node("p", "", "Consultando asientos…"));
      return;
    }
    const seats = allSeats();
    if (!seats.length) {
      setSeatAction(node("p", "", "No hay asientos configurados para este día."));
      return;
    }
    if (state.selectedSeat && state.selectedSeat.reservation && isHold(state.selectedSeat.reservation) && !holdActive(state.selectedSeat.reservation)) {
      state.selectedSeat = null;
    }
    for (const seat of seats) {
      const occupant = seatOccupant(seat.id);
      const mine = occupant && isMine(occupant) && isHold(occupant);
      const button = node("button", "seat-button");
      button.type = "button";
      const seatIcon = node("span", "seat-icon", "♜");
      seatIcon.setAttribute("aria-hidden", "true");
      const name = node("span", "seat-name", String(seat.name || `Asiento ${seat.id}`));
      let stateLabel = "Libre";
      if (occupant && isConfirmed(occupant)) {
        button.classList.add("is-confirmed");
        button.disabled = true;
        stateLabel = "Confirmado";
      } else if (occupant && isHold(occupant)) {
        button.classList.add("is-held");
        if (mine) button.classList.add("is-mine"); else button.disabled = true;
        stateLabel = mine ? "Tu apartado" : `Apartado · libera ${clockTime(occupant.expires_at)}`;
      }
      if (state.selectedSeat && String(state.selectedSeat.id) === String(seat.id)) button.classList.add("is-selected");
      button.append(seatIcon, name, node("span", "seat-state", stateLabel));
      button.setAttribute("aria-label", `${seat.name || `Asiento ${seat.id}`}: ${stateLabel}`);
      button.addEventListener("click", () => {
        if (mine) {
          state.selectedSeat = { ...seat, reservation: occupant };
          showReservationActions(occupant, seat);
        } else if (!occupant) {
          state.selectedSeat = seat;
          renderSeats();
        }
      });
      els.seats.append(button);
    }
    if (state.selectedSeat && !state.selectedSeat.reservation) {
      const selectedOccupant = seatOccupant(state.selectedSeat.id);
      if (selectedOccupant && isMine(selectedOccupant) && isHold(selectedOccupant)) state.selectedSeat.reservation = selectedOccupant;
    }
    if (state.selectedSeat && state.selectedSeat.reservation) showReservationActions(state.selectedSeat.reservation, state.selectedSeat);
    else if (state.selectedSeat) showCreateHoldAction();
    else setSeatAction(node("p", "", "Toca un asiento libre para apartarlo."));
  }
  function showCreateHoldAction() {
    const wrapper = node("div", "action-row");
    wrapper.append(node("p", "", `Apartar ${state.selectedSeat.name || `asiento ${state.selectedSeat.id}`} durante 3 minutos. No se realiza ningún pago.`));
    const button = node("button", "primary-button", "Apartar este asiento");
    button.type = "button";
    button.disabled = state.busy;
    button.addEventListener("click", createHold);
    wrapper.append(button);
    setSeatAction(wrapper);
  }
  function showReservationActions(reservation, seat) {
    const wrapper = node("div", "action-row");
    wrapper.append(node("p", "", `Este es tu apartado para ${seat.name || `asiento ${seat.id}`}. Confirma antes de que venza.`));
    if (isHold(reservation)) {
      const confirm = node("button", "primary-button", "Confirmar (demo, sin pago)");
      confirm.type = "button";
      confirm.disabled = state.busy;
      confirm.addEventListener("click", () => confirmReservation(reservation.id));
      const release = node("button", "danger-button", "Liberar asiento");
      release.type = "button";
      release.disabled = state.busy;
      release.addEventListener("click", () => releaseReservation(reservation.id));
      wrapper.append(confirm, release);
    } else {
      wrapper.append(node("p", "", "Reserva confirmada. Esta demostración no cobra ni procesa pagos."));
    }
    setSeatAction(wrapper);
  }
  async function mutateReservation(fn, successMessage) {
    if (state.busy) return;
    state.busy = true;
    renderSeats();
    try {
      await fn();
      showToast(successMessage);
      await loadAvailability(true);
    } catch (error) {
      showToast(error.message || "No se pudo completar la acción. Inténtalo de nuevo.", true);
      await loadAvailability(true).catch(() => {});
    } finally {
      state.busy = false;
      renderSeats();
      renderReservations();
    }
  }
  async function createHold() {
    if (state.busy || !state.selectedSeat || !state.time) return;
    const start = utcIso(state.date, state.time);
    const endDate = new Date(Date.parse(start) + 30 * 60000).toISOString();
    const seat = state.selectedSeat;
    await mutateReservation(async () => {
      const result = await request("/api/holds", { method: "POST", body: JSON.stringify({ seat_id: seat.id, start_at: start, end_at: endDate }) });
      if (result.reservation && state.date === start.slice(0, 10) && state.time === start.slice(11, 16)) state.selectedSeat = { ...seat, reservation: result.reservation };
    }, "Asiento apartado por 3 minutos. Confirma antes de que se libere.");
  }
  async function confirmReservation(id) {
    if (!id || !state.availability) return;
    const reservation = allReservations().find(r => String(r.id) === String(id));
    if (!reservation || !isMine(reservation) || !isHold(reservation)) return;
    if (!holdActive(reservation)) return showToast("El apartado venció y el asiento ya no está reservado para ti.", true);
    await mutateReservation(async () => {
      await request(`/api/reservations/${encodeURIComponent(id)}/confirm`, { method: "POST" });
      state.selectedSeat = null;
    }, "Reserva confirmada. No se ha realizado ningún pago.");
  }
  async function releaseReservation(id) {
    if (!id || state.busy) return;
    const reservation = allReservations().find(r => String(r.id) === String(id));
    if (!reservation || !isMine(reservation)) return;
    await mutateReservation(async () => {
      await request(`/api/reservations/${encodeURIComponent(id)}`, { method: "DELETE" });
      state.selectedSeat = null;
    }, "Asiento liberado.");
  }
  function remainingText(reservation) {
    const expiry = reservation.expires_at ? Date.parse(reservation.expires_at) : NaN;
    if (!Number.isFinite(expiry)) return "vencimiento no informado";
    const seconds = Math.max(0, Math.ceil((expiry - Date.now()) / 1000));
    return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
  }
  function clockTime(value) {
    const timestamp = value ? Date.parse(value) : NaN;
    if (!Number.isFinite(timestamp)) return "vencimiento no informado";
    return new Intl.DateTimeFormat("es-ES", { hour: "2-digit", minute: "2-digit", timeZone: "UTC" }).format(new Date(timestamp));
  }
  function reservationTime(reservation) {
    return new Intl.DateTimeFormat("es-ES", { hour: "2-digit", minute: "2-digit", timeZone: "UTC" }).format(new Date(reservation.start_at));
  }
  function renderReservations() {
    els.reservationDate.textContent = utcDateLabel(state.date);
    els.reservations.replaceChildren();
    const mine = allReservations().filter(r => isMine(r) && dateKey(new Date(r.start_at)) === state.date).sort((a, b) => Date.parse(a.start_at) - Date.parse(b.start_at));
    if (!mine.length) {
      els.reservations.append(node("p", "empty-state", "Todavía no hay reservas para este día. Elige una franja para empezar."));
      return;
    }
    for (const reservation of mine) {
      const item = node("article", "reservation-item");
      item.dataset.reservationId = String(reservation.id);
      const top = node("div", "reservation-item-top");
      const seat = allSeats().find(s => String(s.id) === String(reservation.seat_id));
      top.append(node("span", "", `${reservationTime(reservation)} UTC`));
      const expired = isHold(reservation) && !holdActive(reservation);
      const status = node("span", `reservation-status${isHold(reservation) ? " is-hold" : ""}${expired ? " is-expired" : ""}`, expired ? "Vencido" : isHold(reservation) ? "Apartado" : isConfirmed(reservation) ? "Confirmado" : "Registrado");
      top.append(status);
      item.append(top, node("p", "reservation-item-meta", seat ? String(seat.name) : `Asiento ${reservation.seat_id}`));
      if (isHold(reservation) && !expired) {
        const hasExpiry = Number.isFinite(Date.parse(reservation.expires_at || ""));
        const timer = node("p", "timer-copy", hasExpiry ? `Se libera en ${remainingText(reservation)}` : "Vencimiento no informado por el servidor.");
        if (hasExpiry) timer.dataset.expires = reservation.expires_at;
        item.append(timer);
        const actions = node("div", "reservation-actions");
        const confirm = node("button", "primary-button", "Confirmar (demo)");
        confirm.type = "button";
        confirm.disabled = state.busy;
        confirm.addEventListener("click", () => confirmReservation(reservation.id));
        const release = node("button", "danger-button", "Liberar");
        release.type = "button";
        release.disabled = state.busy;
        release.addEventListener("click", () => releaseReservation(reservation.id));
        actions.append(confirm, release);
        item.append(actions);
      } else if (expired) {
        item.append(node("p", "reservation-item-meta", "El tiempo para confirmar terminó. Este asiento está libre para reservar de nuevo."));
      } else if (isConfirmed(reservation)) {
        item.append(node("p", "reservation-item-meta", "Confirmada · sin pago en esta demostración"));
      }
      els.reservations.append(item);
    }
  }
  async function loadAvailability(force = false) {
    const requestedDate = state.date;
    if (state.requestPromise && !force && state.loadingDate === requestedDate) return state.requestPromise;
    if (force) state.requestPromise = null;
    state.loadingDate = requestedDate;
    const requestId = ++state.availabilityRequestId;
    els.availabilityNote.textContent = "Consultando disponibilidad…";
    const promise = request(`/api/availability?date=${encodeURIComponent(requestedDate)}`)
      .then(data => {
        if (state.date !== requestedDate || requestId !== state.availabilityRequestId) return;
        state.availability = { seats: Array.isArray(data.seats) ? data.seats : [], reservations: Array.isArray(data.reservations) ? data.reservations : [] };
        els.availabilityNote.textContent = "Disponibilidad actualizada en tiempo real · UTC";
        renderSeats();
        renderReservations();
      })
      .catch(error => {
        if (state.date !== requestedDate || requestId !== state.availabilityRequestId) return;
        els.availabilityNote.textContent = "No se pudo cargar la disponibilidad.";
        setSeatAction(node("p", "", error.message || "No se pudo consultar. Comprueba tu conexión e inténtalo de nuevo."));
      })
      .finally(() => {
        if (requestId === state.availabilityRequestId) {
          state.requestPromise = null;
          state.loadingDate = null;
        }
      });
    state.requestPromise = promise;
    return promise;
  }
  function addChatMessage(text, kind) {
    const bubble = node("p", `chat-bubble ${kind === "user" ? "user-bubble" : "sheriff-bubble"}`, text);
    els.chatMessages.append(bubble);
    els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
    return bubble;
  }
  function applyChatAction(action) {
    if (typeof action !== "string") return;
    if (action === "calendar") {
      document.querySelector("#booking").scrollIntoView({ behavior: "smooth", block: "start" });
      $("#booking-title").focus?.();
    } else if (action === "availability") {
      loadAvailability(true);
      document.querySelector("#seat-title").scrollIntoView({ behavior: "smooth", block: "center" });
    } else if (action === "my-reservations") {
      document.querySelector("#my-reservations").scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }
  async function submitChat(message) {
    message = message.trim();
    if (state.chatBusy || !message || message.length > 500) return;

    // Copy only completed turns; the current message is sent separately.
    const history = state.chatHistory.slice(-8).map(turn => ({ role: turn.role, content: turn.content.slice(0, 1000) }));
    state.chatBusy = true;
    addChatMessage(message, "user");
    els.chatInput.value = "";
    const thinking = node("p", "chat-bubble sheriff-bubble chat-thinking", "El sheriff está pensando…");
    thinking.setAttribute("role", "status");
    thinking.setAttribute("aria-live", "polite");
    els.chatMessages.append(thinking);
    els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
    els.chatInput.disabled = true;
    els.chatSubmit.disabled = true;
    els.chatChips.querySelectorAll("button").forEach(button => { button.disabled = true; });
    try {
      const data = await request("/api/chat", { method: "POST", body: JSON.stringify({ message, history }) });
      const reply = typeof data.reply === "string" ? data.reply : "El asistente IA no tiene respuesta para eso todavía.";
      addChatMessage(reply, "sheriff");
      state.chatHistory.push({ role: "user", content: message }, { role: "assistant", content: reply });
      state.chatHistory = state.chatHistory.slice(-8);
      applyChatAction(data.action);
    } catch (error) {
      addChatMessage(error.message || "No pude comunicarme con la oficina. Inténtalo otra vez.", "sheriff");
    } finally {
      thinking.remove();
      state.chatBusy = false;
      els.chatInput.disabled = false;
      els.chatSubmit.disabled = false;
      els.chatChips.querySelectorAll("button").forEach(button => { button.disabled = false; });
    }
  }
  function initChat() {
    function setOpen(open) {
      els.chat.hidden = !open;
      els.chatToggle.setAttribute("aria-expanded", String(open));
      if (open) els.chatInput.focus(); else els.chatToggle.focus();
    }
    els.chatToggle.addEventListener("click", () => setOpen(els.chat.hidden));
    els.chatClose.addEventListener("click", () => setOpen(false));
    els.chatForm.addEventListener("submit", event => {
      event.preventDefault();
      const message = els.chatInput.value.trim();
      if (message) submitChat(message);
    });
    document.querySelectorAll(".chat-chips button").forEach(button => button.addEventListener("click", () => submitChat(button.dataset.message || "")));
    document.addEventListener("keydown", event => { if (event.key === "Escape" && !els.chat.hidden) setOpen(false); });
  }
  function beginLiveUpdates() {
    if ("EventSource" in window) {
      try {
        const source = new EventSource("/api/events");
        state.eventSource = source;
        source.addEventListener("open", () => {
          els.availabilityNote.textContent = "Conectado · disponibilidad en tiempo real · UTC";
          if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = null; }
        });
        source.addEventListener("availability", () => loadAvailability(true));
        source.onerror = () => {
          if (!state.pollTimer) state.pollTimer = window.setInterval(() => loadAvailability(true), 5000);
        };
      } catch (_) {
        state.pollTimer = window.setInterval(() => loadAvailability(true), 5000);
      }
    } else state.pollTimer = window.setInterval(() => loadAvailability(true), 5000);
  }
  function updateTimers() {
    let justExpired = false;
    document.querySelectorAll("[data-expires]").forEach(element => {
      const expiry = element.dataset.expires;
      const expiryTime = Date.parse(expiry);
      if (!Number.isFinite(expiryTime)) return;
      const left = expiryTime - Date.now();
      if (left <= 0) {
        element.textContent = "Apartado vencido · actualizando asientos";
        const card = element.closest(".reservation-item");
        const id = card && card.dataset.reservationId;
        if (id && !state.expired.has(id)) {
          state.expired.add(id);
          justExpired = true;
        }
      } else {
        const seconds = Math.ceil(left / 1000);
        element.textContent = `Se libera en ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
      }
    });
    if (state.availability) {
      if (justExpired) {
        renderReservations();
        renderSeats();
        loadAvailability(true);
      }
    }
  }
  function changeMonth(delta) {
    state.month = new Date(Date.UTC(state.month.getUTCFullYear(), state.month.getUTCMonth() + delta, 1));
    renderCalendar();
  }
  function initParticles() {
    const canvas = $(".dust-canvas");
    const landscape = $(".desert-scene");
    if (!canvas || window.matchMedia("(prefers-reduced-motion: reduce)").matches || !window.THREE) return;
    try {
      const renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
      const scene = new THREE.Scene();
      const camera = new THREE.PerspectiveCamera(52, 1, .1, 100);
      camera.position.z = 11;
      const count = 135;
      const positions = new Float32Array(count * 3);
      const speeds = new Float32Array(count);
      for (let i = 0; i < count; i++) {
        positions[i * 3] = (Math.random() - .5) * 18;
        positions[i * 3 + 1] = (Math.random() - .5) * 8;
        positions[i * 3 + 2] = (Math.random() - .5) * 4;
        speeds[i] = .002 + Math.random() * .009;
      }
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
      const material = new THREE.PointsMaterial({ color: 0xffedc5, size: .045, transparent: true, opacity: .67, depthWrite: false });
      const dust = new THREE.Points(geometry, material);
      scene.add(dust);
      let width = 0, height = 0, frame = 0, pointerX = 0, pointerY = 0, targetX = 0, targetY = 0;
      const resize = () => {
        const rect = canvas.getBoundingClientRect();
        width = rect.width; height = rect.height;
        if (!width || !height) return;
        renderer.setSize(width, height, false);
        camera.aspect = width / height;
        camera.updateProjectionMatrix();
      };
      resize();
      const onPointer = event => {
        const rect = canvas.getBoundingClientRect();
        targetX = ((event.clientX - rect.left) / rect.width - .5) * .7;
        targetY = ((event.clientY - rect.top) / rect.height - .5) * -.45;
      };
      const onLeave = () => { targetX = 0; targetY = 0; };
      canvas.parentElement.addEventListener("pointermove", onPointer, { passive: true });
      canvas.parentElement.addEventListener("pointerleave", onLeave, { passive: true });
      window.addEventListener("resize", resize, { passive: true });
      const animate = () => {
        frame = requestAnimationFrame(animate);
        const current = geometry.attributes.position.array;
        for (let i = 0; i < count; i++) {
          const yIndex = i * 3 + 1;
          current[yIndex] += speeds[i];
          if (current[yIndex] > 4.3) current[yIndex] = -4.3;
        }
        geometry.attributes.position.needsUpdate = true;
        pointerX += (targetX - pointerX) * .025;
        pointerY += (targetY - pointerY) * .025;
        dust.position.x = pointerX;
        dust.position.y = pointerY;
        if (landscape) landscape.style.transform = `translate(${(pointerX * 8).toFixed(2)}px, ${(pointerY * 8).toFixed(2)}px) scale(1.03)`;
        renderer.render(scene, camera);
      };
      animate();
      document.addEventListener("visibilitychange", () => {
        if (document.hidden && frame) { cancelAnimationFrame(frame); frame = 0; }
        else if (!document.hidden && !frame) animate();
      });
    } catch (_) {
      canvas.hidden = true;
    }
  }
  function init() {
    els.prev.addEventListener("click", () => changeMonth(-1));
    els.next.addEventListener("click", () => changeMonth(1));
    renderCalendar();
    renderTimes();
    renderReservations();
    initChat();
    loadAvailability();
    beginLiveUpdates();
    window.setInterval(updateTimers, 1000);
    initParticles();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, { once: true });
  else init();
})();
