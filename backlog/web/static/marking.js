(() => {
  const element = id => document.getElementById(id);
  const dialog = element("marking");
  const form = element("marking-fields");
  const next = element("marking-next"), prev = element("marking-prev");
  const finish = element("marking-finish");
  const start = element("start-marking"), close = element("marking-close");
  const card = element("marking-card"), review = element("marking-review");
  const cover = element("marking-cover"), message = element("marking-error");
  const loading = element("marking-loading"), retry = element("marking-retry");
  const notice = element("marking-notice");
  const profile = JSON.parse(document.body.getAttribute("hx-headers"))["X-Profile"];
  const headings = {
    hype: "Хайп", status: "Статус", hours_override: "Часы",
    score_override: "Оценка", started_override: "Начата", hw_override: "Доступность",
  };

  let queue = [], position = 0, reviewFrom = 0, loadingCard, saving = false;
  const cards = new Map();
  const drafts = new Map();
  const end = () => position === queue.length;
  const currentId = () => queue[position];
  const control = name => form.elements.namedItem(name);

  function displayError(text) {
    message.textContent = text;
    message.hidden = !text;
  }

  async function request(url, options = {}) {
    const response = await fetch(url, {
      cache: "no-store", ...options, headers: {"X-Profile": profile, ...options.headers},
    });
    if (response.headers.has("HX-Refresh")) {
      throw new Error("Текущий профиль изменился. Обновите страницу и начните разметку заново.");
    }
    if (response.redirected) {
      throw new Error("Сеанс завершён. Войдите снова, чтобы продолжить.");
    }
    if (!response.ok) {
      if (response.status === 404) throw new Error("Игра больше не доступна в текущей библиотеке.");
      const body = await response.json().catch(() => ({}));
      if (typeof body.detail === "string") throw new Error(body.detail);
      if (response.status === 422) throw new Error("Проверьте введённые значения.");
      throw new Error("Запрос не выполнен. Попробуйте ещё раз.");
    }
    return response.json();
  }

  function changes() {
    const result = [];
    for (const id of queue) {
      if (!drafts.has(id)) continue;
      const original = cards.get(id).values;
      const draft = drafts.get(id);
      const keys = Object.keys(headings).filter(name => draft[name] !== original[name]);
      if (keys.length) result.push({
        id,
        before: Object.fromEntries(keys.map(name => [name, original[name]])),
        after: Object.fromEntries(keys.map(name => [name, draft[name]])),
      });
    }
    return result;
  }

  function updateDraftCount() {
    element("marking-drafts").textContent = queue.length
      ? `Изменено ${changes().length} из ${queue.length}` : "";
  }

  function readDraft() {
    if (card.hidden || !form.checkValidity()) return;
    const fields = new FormData(form);
    const values = {};
    for (const name of Object.keys(headings)) {
      const value = fields.get(name);
      if (value === "" || value == null) values[name] = null;
      else if (name === "hours_override" || name === "score_override") values[name] = Number(value);
      else if (name === "started_override") values[name] = value === "true";
      else values[name] = value;
    }
    drafts.set(currentId(), values);
    updateDraftCount();
  }

  function showGame(game, id) {
    element("marking-game").textContent = game.title;
    element("marking-platform").textContent = game.platform;
    const description = element("marking-description");
    description.textContent = game.description || "";
    description.hidden = !game.description;
    cover.hidden = !game.cover;
    if (game.cover) cover.src = game.cover;
    else cover.removeAttribute("src");

    const values = drafts.get(id) || game.values;
    for (const name of Object.keys(headings)) {
      if (name === "hype") {
        for (const radio of control(name)) radio.checked = radio.value === (values.hype ?? "");
      } else {
        control(name).value = String(values[name] ?? "");
      }
    }
    const auto = game.automatic;
    control("hours_override").placeholder = auto.hours_override == null ? "Авто · —" : `Авто · ${auto.hours_override} ч`;
    control("score_override").placeholder = auto.score_override == null ? "Авто · —" : `Авто · ${auto.score_override}`;
    control("started_override").options[0].textContent = `Авто · ${auto.started_override ? "да" : "нет"}`;
    control("hw_override").options[0].textContent = `Авто · ${auto.hw_override}`;
    card.hidden = false;
  }

  function valueLabel(name, value, game) {
    if (name === "hype") {
      const radio = [...control("hype")].find(input => input.value === (value ?? ""));
      return radio.labels[0].textContent.trim();
    }
    if (value == null && name in game.automatic) {
      const auto = game.automatic[name];
      const label = typeof auto === "boolean" ? (auto ? "да" : "нет") : auto;
      return label == null ? "Авто · —" : `Авто · ${label}`;
    }
    if (control(name) instanceof HTMLSelectElement) {
      return [...control(name).options].find(option => option.value === String(value))?.textContent || String(value);
    }
    return String(value);
  }

  function showReview() {
    review.hidden = false;
    const entries = changes();
    element("marking-review-text").textContent = !queue.length
      ? "В текущем списке нет игр. Измените фильтр и начните разметку снова."
      : entries.length ? "Нажмите на игру, чтобы вернуться к её правкам." : "Изменений нет.";
    const list = element("marking-review-items");
    list.replaceChildren();
    for (const edit of entries) {
      const game = cards.get(edit.id);
      const row = element("marking-review-item").content.cloneNode(true);
      const button = row.querySelector("button");
      button.querySelector("b").textContent = game.title;
      button.querySelector("span").textContent = Object.entries(edit.after).map(([name, value]) =>
        `${headings[name]}: ${valueLabel(name, edit.before[name], game)} → ${valueLabel(name, value, game)}`
      ).join(" · ");
      button.onclick = () => navigate(queue.indexOf(edit.id));
      list.append(row);
    }
  }

  async function showStep(index) {
    loadingCard?.abort();
    position = index;
    displayError("");
    retry.hidden = card.hidden = review.hidden = loading.hidden = true;
    element("marking-position").textContent = end()
      ? (queue.length ? "Проверка" : "") : `Игра ${position + 1} из ${queue.length}`;
    const progress = element("marking-progress");
    progress.hidden = !queue.length;
    progress.max = queue.length || 1;
    progress.value = queue.length ? (end() ? reviewFrom : position) + 1 : 0;
    prev.disabled = position === 0;
    finish.hidden = end();
    next.textContent = end() ? (queue.length ? "Подтвердить" : "Закрыть")
      : position === queue.length - 1 ? "Проверить →" : "Следующая →";
    next.disabled = !end();
    updateDraftCount();
    if (end()) {
      showReview();
      next.focus();
      return;
    }

    const id = currentId();
    if (cards.has(id)) {
      showGame(cards.get(id), id);
      next.disabled = false;
      next.focus();
      return;
    }

    loading.hidden = false;
    const controller = new AbortController();
    loadingCard = controller;
    try {
      const game = await request(`/games/${id}/marking`, {signal: controller.signal});
      if (controller.signal.aborted) return;
      cards.set(id, game);
      showGame(game, id);
      next.disabled = false;
      next.focus();
    } catch (error) {
      if (controller.signal.aborted) return;
      displayError(error.message);
      retry.hidden = false;
      retry.focus();
      next.textContent = position === queue.length - 1 ? "К проверке →" : "Пропустить →";
    } finally {
      if (!controller.signal.aborted) {
        loading.hidden = true;
        next.disabled = false;
      }
    }
  }

  function navigate(index) {
    if (saving || index < 0 || index > queue.length) return;
    if (!card.hidden && !form.reportValidity()) return;
    readDraft();
    if (index === queue.length && !end()) reviewFrom = position;
    showStep(index);
  }

  function back() {
    navigate(end() ? reviewFrom : position - 1);
  }

  async function confirm() {
    if (saving) return;
    if (!end()) {
      navigate(position + 1);
      return;
    }
    const edits = changes();
    if (!edits.length) {
      dialog.close();
      return;
    }
    saving = true;
    displayError("");
    close.disabled = prev.disabled = next.disabled = true;
    dialog.setAttribute("aria-busy", "true");
    next.textContent = "Сохранение…";
    try {
      const {saved} = await request("/games/marking", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(edits),
      });
      dialog.close();
      notice.textContent = `Изменения сохранены. Игр обновлено: ${saved}.`;
      notice.hidden = false;
      document.getElementById("panel").replaceChildren();
      htmx.trigger(document.body, "recalc");
    } catch (error) {
      displayError(error.message);
    } finally {
      saving = false;
      close.disabled = next.disabled = false;
      prev.disabled = position === 0;
      next.textContent = "Подтвердить";
      dialog.removeAttribute("aria-busy");
    }
  }

  function cancel() {
    if (saving) return;
    if (!changes().length || window.confirm("Закрыть разметку и сбросить изменения?")) dialog.close();
  }

  start.onclick = () => {
    queue = [...document.querySelectorAll("#table tr[data-title]:not([hidden])")]
      .map(row => Number(row.id.slice(1)));
    notice.hidden = true;
    dialog.showModal();
    showStep(0);
  };
  close.onclick = cancel;
  prev.onclick = back;
  finish.onclick = () => navigate(queue.length);
  next.onclick = confirm;
  retry.onclick = () => showStep(position);
  cover.onerror = () => { cover.hidden = true; };
  form.addEventListener("input", readDraft);
  form.addEventListener("submit", event => {
    event.preventDefault();
    confirm();
  });
  dialog.addEventListener("cancel", event => {
    event.preventDefault();
    cancel();
  });
  dialog.addEventListener("close", () => {
    loadingCard?.abort();
    cards.clear();
    drafts.clear();
    start.focus();
  });
  dialog.addEventListener("keydown", event => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
        event.target.closest("input, select, textarea, [contenteditable]")) return;
    if (event.key === "ArrowLeft" && !prev.disabled) {
      event.preventDefault();
      back();
    } else if (event.key === "ArrowRight" && !next.disabled && !end()) {
      event.preventDefault();
      navigate(position + 1);
    }
  });
})();
