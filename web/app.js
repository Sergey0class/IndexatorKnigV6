/* FS Books — фронтенд (vanilla JS, без сборки) */
"use strict";

const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));

let STATE = null;

async function api(path, method = "GET", body = null) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body !== null) opts.body = JSON.stringify(body);
  let r;
  try {
    r = await fetch(path, opts);
  } catch (e) {
    throw new Error("нет связи с сервером (run.py запущен?)");
  }
  let js = {};
  try { js = await r.json(); } catch (e) { /* пусто */ }
  if (!r.ok) throw new Error(js.detail || `HTTP ${r.status}`);
  return js;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function out(el, msg, cls = "") {
  el.textContent = msg;
  el.className = "out " + cls;
}

/* ------------------------------------------------------------------ табы */
// v6.3.3 (FIX-D3): активная вкладка сохраняется — F5 больше не
// сбрасывает на «Книги и скачивание» (журнал багов 2026-11-20, п. 3)
const TAB_STORAGE_KEY = "fsbooks_active_tab";

function activateTab(tab, { save = true } = {}) {
  const btn = $(`#tabs button[data-tab="${tab}"]`);
  if (!btn) return;
  $$("#tabs button").forEach((x) => x.classList.remove("active"));
  btn.classList.add("active");
  $$(".tab").forEach((t) => t.classList.remove("active"));
  $("#tab-" + tab).classList.add("active");
  // v6.2.1 (баг 3): открытая страница книги принадлежит своему разделу:
  // при уходе на другую вкладку просмотрщик скрывается, при возврате —
  // восстанавливается (раньше «жил» во всех разделах сразу)
  syncPageCardVisibility(tab);
  if (tab === "settings") loadConfig();
  if (tab === "logs") loadLogs();
  if (save) {
    try { localStorage.setItem(TAB_STORAGE_KEY, tab); } catch (e) { /* приватный режим */ }
  }
}

// v6.3.3 (FIX-D3): восстановление вкладки при загрузке
try {
  const savedTab = localStorage.getItem(TAB_STORAGE_KEY);
  if (savedTab && $(`#tabs button[data-tab="${savedTab}"]`)) {
    activateTab(savedTab, { save: false });
  }
} catch (e) { /* localStorage недоступен — дефолтная вкладка */ }

$("#tabs").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  activateTab(b.dataset.tab);
});

// v6.2.1 (баг 3): видимость просмотрщика = активная вкладка-владелец
function syncPageCardVisibility(tab) {
  const card = $("#page_card");
  if (!card) return;
  if (!PAGE_DATA) { card.classList.add("hide"); return; }
  if (PAGE_OWNER_TAB && PAGE_OWNER_TAB === tab) {
    card.classList.remove("hide");   // вернулись в раздел-владелец
  } else {
    card.classList.add("hide");      // чужой раздел — не протекаем
  }
}

/* ------------------------------------------------------------ опрос состояния */
async function refreshState() {
  try {
    STATE = await api("/api/state");
    $("#conn").textContent = `книг: ${STATE.books.length}` +
      (STATE.index_job && STATE.index_job.state === "running" ? " · индексация идёт" : "");
    renderBooks();
    renderIndexStatus();
    renderIndexBooks();
    renderSearchBooks();
    if (!$("#gw_url").value) $("#gw_url").value = STATE.gateway_base_url || "";
    if (!$("#gw_model").dataset.touched) $("#gw_model").value = STATE.gateway_model || "a";
    // Problem 2 (п.2): URL туннеля вводится на вкладке «Книги и скачивание»;
    // здесь (Индексация) — только статус
    const gv = $("#gw_url_view");
    if (gv) gv.textContent = STATE.gateway_base_url
      ? STATE.gateway_base_url
      : "не задан — вставь URL туннеля на вкладке «Книги и скачивание»";
  } catch (e) {
    $("#conn").textContent = "нет связи";
  }
}

/* ------------------------------------------------------------------ книги */
function jobBadge(b) {
  const j = b.job;
  if (!j) return `<span class="muted">—</span>`;
  if (j.kind === "download" && j.state === "running")
    return `<span class="badge">качается ${j.n}/${j.count}</span>`;
  // v6.2.0: скачивание и нарезка идут одной задачей — фаза «нарезка»
  if (j.kind === "prepare" && j.state === "running")
    return `<span class="badge">${esc(j.message || "нарезаю страницы…")}</span>`;
  if (j.state === "needs_cookie")
    return `<span class="badge err">нужна новая КУКА</span>`;
  if (j.state === "needs_token")
    return `<span class="badge err">нужен новый ТОКЕН</span>`;
  if (j.state === "error") return `<span class="badge err">ошибка</span>`;
  if (j.state === "paused") return `<span class="badge warn">пауза — ждём шлюз</span>`;
  if (j.state === "done") return `<span class="badge ok">${esc(j.message || "готово")}</span>`;
  if (j.state === "stopped") return `<span class="badge warn">остановлено</span>`;
  return `<span class="badge">${esc(j.state)}</span>`;
}

let _booksHtml = "";   // FS-OPT-007/FS-BUG-011: последний отрисованный HTML

function renderBooks() {
  const tb = $("#books_tbody");
  if (!STATE) return;
  const html = STATE.books.map((b) => {
    const imgs = b.images_ok >= b.images && b.images > 0
      ? `<span class="badge ok">${b.images_ok}/${b.images}</span>`
      : `<span class="badge">${b.images_ok}/${b.images || "?"}</span>` +
        (b.images_broken ? ` <span class="badge err">битых ${b.images_broken}</span>` : "");
    const idx = b.cards_ok > 0
      ? `<span class="badge ok">${b.cards_ok}/${b.pages || "?"}</span>`
      : `<span class="muted">нет</span>`;
    const recs = b.records
      ? `<span class="badge">${b.records}</span>` +
        (b.flagged_lines ? ` <span class="badge warn">⚑ ${b.flagged_lines}</span>` : "")
      : `<span class="muted">—</span>`;
    return `<tr>
      <td><b>${esc(b.name)}</b><div class="muted">${esc(b.year)} · ${esc(b.folder)}</div></td>
      <td>${esc(b.doc_type)}</td>
      <td>${imgs}<div class="muted">в фильме: ${b.image_count || "?"}</div></td>
      <td>${b.pages || 0}</td>
      <td>${idx}</td>
      <td>${recs}</td>
      <td>${jobBadge(b)}</td>
      <td>
        ${b.job ? `<button class="mini danger" data-act="stop" data-id="${b.id}">⛔ Стоп</button>` : ""}
        <button class="mini" data-act="dl" data-id="${b.id}">⬇ Докачать</button>
        <button class="mini" data-act="dlrange" data-id="${b.id}" title="скачать только заданные номера образов">⬇ диапазон…</button>
        <button class="mini" data-act="prepforce" data-id="${b.id}" title="аварийная перенарезка (обычная нарезка происходит автоматически)">✂ заново</button>
        <button class="mini danger" data-act="del" data-id="${b.id}" title="удалить папку книги и записи из базы">🗑</button>
      </td></tr>`;
  }).join("") || `<tr><td colspan="8" class="muted">книг пока нет — добавь выше</td></tr>`;
  // FS-OPT-007/FS-BUG-011: DOM трогаем только если содержимое REALLY изменилось.
  // Раньше innerHTML пересобирался каждые 3 с — сбивались фокус/выделение/
  // скролл в таблице книг. index_books/search_books/rev_book уже имели такую
  // защиту по ключу; здесь — по полному HTML.
  if (html === _booksHtml) return;
  _booksHtml = html;
  tb.innerHTML = html;
}

$("#books_tbody").addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  const id = +b.dataset.id;
  try {
    if (b.dataset.act === "stop") {
      // FS-BUG-001: стоп ТОЛЬКО этой книги (скачивание/нарезка);
      // индексация останавливается своим «Стоп» во вкладке «Индексация»
      await api(`/api/books/${id}/stop`, "POST");
      out($("#add_book_out"), "остановка запрошена — задача закончит текущий шаг", "ok");
    } else if (b.dataset.act === "dl") {
      await api(`/api/books/${id}/download`, "POST");
      out($("#add_book_out"), "скачивание запущено", "ok");
    } else if (b.dataset.act === "dlrange") {
      // Problem 2 (п.4): диапазон скачивания — «20-100» или «5»; пусто = всё
      // v6.3.3 (FIX-C4): в подсказке — сколько всего образов в книге,
      // чтобы диапазон был осмысленным (а не «68 вместо 688»)
      const bk = (STATE && STATE.books.find((x) => x.id === id)) || null;
      const total = bk && bk.image_count ? `В книге образов: ${bk.image_count}.\n` : "";
      const rng = prompt(`${total}Какие номера образов качать?\nНапример: 20-100 или 5\nПусто или «все» — книга целиком`, "");
      if (rng === null) return;   // отмена — ничего не делаем
      try {
        const r = await api(`/api/books/${id}/download`, "POST", { range: rng });
        out($("#add_book_out"), "скачивание запущено" +
          (r.range ? ` (диапазон ${r.range})` : " (вся книга)"), "ok");
      } catch (err) {
        out($("#add_book_out"), "Ошибка: " + err.message, "err");
      }
      setTimeout(refreshState, 500);
      return;
    } else if (b.dataset.act === "del") {
      // Problem 2 (п.1): удалить книгу — папка с диска + записи из базы
      if (!confirm("Удалить книгу полностью?\nПапка на диске (images/pages/index) и все записи из базы будут удалены.")) return;
      try {
        const r = await api(`/api/books/${id}`, "DELETE");
        out($("#add_book_out"), "книга удалена: " + r.folder, "ok");
      } catch (err) {
        out($("#add_book_out"), "Ошибка: " + err.message, "err");
      }
      setTimeout(refreshState, 500);
      return;
    } else if (b.dataset.act === "prepforce") {
      if (!confirm("Перерезать ВСЕ страницы заново (существующие будут перезаписаны)?")) return;
      await api(`/api/books/${id}/prepare`, "POST", { force: true });
      out($("#add_book_out"), "перенарезка запущена", "ok");
    }
    setTimeout(refreshState, 500);
  } catch (err) { out($("#add_book_out"), "Ошибка: " + err.message, "err"); }
});

$("#btn_secrets").addEventListener("click", async () => {
  try {
    // Problem 2 (п.2): всё в одном месте — кука/токен/ключ (secrets.yaml)
    // и URL туннеля (config.yaml → ai.base_url) сохраняются одной кнопкой
    const url = $("#gw_url").value.trim();
    if (url) {
      await api("/api/config/patch", "POST",
        { updates: { "ai.base_url": url } });
    }
    await api("/api/secrets", "POST", {
      fs_cookie: $("#fs_cookie").value,
      fs_token: $("#fs_token").value,
      gateway_api_key: $("#gw_api_key").value,
    });
    $("#fs_cookie").value = ""; $("#fs_token").value = ""; $("#gw_api_key").value = "";
    out($("#fs_check_out"), "сохранено" + (url ? " (кука/токен/ключ + URL туннеля)" : ""), "ok");
  } catch (e) { out($("#fs_check_out"), e.message, "err"); }
});

$("#btn_fs_check").addEventListener("click", async () => {
  out($("#fs_check_out"), "проверяю…");
  try {
    const r = await api("/api/fs/check", "POST");
    out($("#fs_check_out"),
      `Токен: ${r.token.status} — ${r.token.msg}\nКука: ${r.cookie.status} — ${r.cookie.msg}`,
      r.token.ok && r.cookie.ok ? "ok" : "err");
  } catch (e) { out($("#fs_check_out"), e.message, "err"); }
});

$("#btn_auth_url").addEventListener("click", async () => {
  try {
    const r = await api("/api/fs/auth_url", "POST");
    $("#auth_url_box").classList.remove("hide");
    $("#auth_url_hint").textContent = r.hint;
    $("#auth_url_link").href = r.url;
    $("#auth_url_link").textContent = r.url;
  } catch (e) { out($("#fs_check_out"), e.message, "err"); }
});

$("#btn_auth_code").addEventListener("click", async () => {
  try {
    const r = await api("/api/fs/auth_code", "POST",
      { callback: $("#auth_callback").value });
    out($("#fs_check_out"), "токен получен и сохранён ✓\n" +
      JSON.stringify(r.token_check), "ok");
    $("#auth_callback").value = "";
  } catch (e) { out($("#fs_check_out"), e.message, "err"); }
});

$("#btn_add_book").addEventListener("click", async () => {
  try {
    const r = await api("/api/books/add", "POST", {
      link: $("#book_link").value,
      name: $("#book_name").value,
      year: $("#book_year").value,
      doc_type: $("#book_type").value,
    });
    out($("#add_book_out"), `книга добавлена: ${r.folder}. Жми «⬇ Докачать»`, "ok");
    $("#book_link").value = ""; $("#book_name").value = ""; $("#book_year").value = "";
    refreshState();
  } catch (e) { out($("#add_book_out"), e.message, "err"); }
});

/* --------------------------------------------- ручная загрузка книги (v6.2.0, п.7 ТЗ) */
// Третий способ добавления: файлы образов прямо с сайта (multipart).
// Файлы попадают в images/, книга сразу в библиотеке, страницы
// нарезаются автоматически (кнопка «Нарезать» больше не нужна).
$("#btn_book_upload").addEventListener("click", async () => {
  const filesEl = $("#book_upload_files");
  const files = Array.from(filesEl.files || []);
  if (!$("#book_upload_name").value.trim() || !files.length) {
    out($("#book_upload_out"), "укажи название и выбери хотя бы один файл (jpg/png)", "err");
    return;
  }
  const fd = new FormData();
  fd.append("name", $("#book_upload_name").value.trim());
  fd.append("year", $("#book_upload_year").value.trim());
  fd.append("doc_type", $("#book_upload_type").value);
  for (const f of files) fd.append("files", f, f.name);
  out($("#book_upload_out"), "загружаю…");
  try {
    const r = await fetch("/api/books/upload", { method: "POST", body: fd });
    const js = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(js.detail || `HTTP ${r.status}`);
    out($("#book_upload_out"),
      `книга загружена: ${js.folder} — страницы нарезаются автоматически`, "ok");
    $("#book_upload_name").value = ""; $("#book_upload_year").value = "";
    filesEl.value = "";
    refreshState();
  } catch (e) { out($("#book_upload_out"), e.message, "err"); }
});

/* ------------------------------------------------------------------ индексация */
function renderIndexBooks() {
  if (!STATE) return;
  const box = $("#index_books");
  // v6.3.3 (FIX-D1): подпись включает СЧЁТЧИКИ (страниц/карточек) —
  // раньше ключом был только список id, список строился один раз и
  // «страниц 0, проиндексировано 0» висел до F5 (журнал багов
  // 2026-11-20, п. 2). Галочки переживают перерисовку.
  const sig = STATE.books.map((b) =>
    `${b.id}:${b.pages || 0}:${b.cards_ok || 0}:${b.images_ok || 0}`
  ).join(",");
  if (box.dataset.built === sig) return;  // не перерисовываем — не сбиваем галочки
  const checked = new Set($$(".idx_book:checked").map((c) => +c.value));
  box.dataset.built = sig;
  box.innerHTML = STATE.books.map((b) =>
    `<label><input type="checkbox" class="idx_book" value="${b.id}"${checked.has(b.id) ? " checked" : ""}>
     <b>${esc(b.name)}</b> <span class="muted">${esc(b.year)} ·
     страниц ${b.pages}, проиндексировано ${b.cards_ok}</span></label>`).join("") ||
    '<span class="muted">сначала скачай хотя бы одну книгу</span>';
}

function renderIndexStatus() {
  const j = STATE && STATE.index_job;
  const wrap = $("#index_progress_wrap");
  if (!j) { wrap.classList.add("hide"); return; }
  wrap.classList.remove("hide");
  const pct = j.total ? Math.round(100 * j.done / j.total) : 0;
  $("#index_bar").style.width = pct + "%";
  // v6.3.2 (S-2): пауза — туннель умер, ждём восстановления/нового URL
  const paused = j.state === "paused";
  if (paused) $("#index_bar").classList.add("paused");
  else $("#index_bar").classList.remove("paused");
  $("#index_progress_text").textContent =
    `${j.state}: ${j.done}/${j.total} (ok ${j.ok}, ошибок ${j.errors}) — ${j.current || j.message || ""}`;
  $("#index_progress_text").classList.toggle("warn", paused);
  $("#index_log").textContent = (j.log || []).join("\n");
}

// v6.3.2 (S-3): живая смена URL туннеля без перезапуска бэкенда —
// ядро Kaggle перезапущено, trycloudflare выдал новое имя, индексация
// на паузе (S-2). Кнопка будит health-watcher, он проверит новый URL.
$("#btn_gw_live").addEventListener("click", async () => {
  const url = $("#gw_url_live").value.trim();
  const o = $("#gw_live_out");
  if (!url) { out(o, "вставь новый адрес туннеля из ячейки ноутбука", "err"); return; }
  out(o, "обновляю…");
  try {
    const r = await api("/api/index/gateway", "POST", { url });
    let msg = "URL сохранён в config.yaml";
    if (r.applied_to_running_job) {
      msg += r.job_state === "paused"
        ? " и передан индексации на паузе — проверяю шлюз, продолжится сама"
        : " и передан идущей индексации";
    } else {
      msg += " (индексация сейчас не идёт — подействует при следующем старте)";
    }
    out(o, msg, "ok");
    $("#gw_url_live").value = "";
    refreshState();
  } catch (e) { out(o, e.message, "err"); }
});

$("#gw_model").addEventListener("change", () => { $("#gw_model").dataset.touched = "1"; });

// Problem 2 (п.2): URL вводится на вкладке «Книги» — здесь только модель
$("#btn_gw_save").addEventListener("click", async () => {
  try {
    await api("/api/config/patch", "POST", {
      updates: { "ai.model": $("#gw_model").value },
    });
    out($("#gw_check_out"), "модель сохранена в config.yaml", "ok");
  } catch (e) { out($("#gw_check_out"), e.message, "err"); }
});

// Проверка туннеля с вкладки «Книги и скачивание» — по значению поля
$("#btn_gw_check").addEventListener("click", async () => {
  out($("#fs_check_out"), "проверяю туннель…");
  try {
    const r = await api("/api/gateway/health?url=" +
      encodeURIComponent($("#gw_url").value.trim()));
    out($("#fs_check_out"),
      (r.ok ? "✓ " : "✗ ") + r.msg +
      (r.version ? " (шлюз " + r.version + ")" : ""),
      r.ok ? "ok" : "err");
  } catch (e) { out($("#fs_check_out"), e.message, "err"); }
});

// Проверка шлюза с вкладки «Индексация» — по сохранённому в конфиге URL
$("#btn_gw_check_idx").addEventListener("click", async () => {
  out($("#gw_check_out"), "проверяю…");
  try {
    const r = await api("/api/gateway/health");
    out($("#gw_check_out"), r.ok ? "✓ " + r.msg : "✗ " + r.msg, r.ok ? "ok" : "err");
  } catch (e) { out($("#gw_check_out"), e.message, "err"); }
});

$("#btn_index_start").addEventListener("click", async () => {
  const ids = $$(".idx_book:checked").map((c) => +c.value);
  if (!ids.length) { out($("#index_out"), "выбери книгу(и)", "err"); return; }
  try {
    await api("/api/index/start", "POST", {
      book_ids: ids,
      mode: $("#index_mode").value,
      ranges: $("#index_ranges").value,
      base_url: $("#gw_url").value.trim(),
      ai_mode: $("#index_ai_mode").value,
    });
    out($("#index_out"), "индексация запущена", "ok");
  } catch (e) { out($("#index_out"), e.message, "err"); }
});

$("#btn_index_stop").addEventListener("click", async () => {
  try { await api("/api/index/stop", "POST"); } catch (e) {}
});

/* ------------------------------------------------------------------ поиск */
function renderSearchBooks() {
  if (!STATE) return;
  const box = $("#search_books");
  // v6.3.3 (FIX-D1): подпись со счётчиками — «N стр.» обновляется
  // без F5; галочки переживают перерисовку (журнал багов 2026-11-20, п. 2)
  const sig = STATE.books.map((b) =>
    `${b.id}:${b.cards_ok || 0}:${b.name}:${b.year}`
  ).join(",");
  if (box.dataset.built === sig) return;
  const checked = new Set($$(".srch_book:checked").map((c) => +c.value));
  box.dataset.built = sig;
  box.innerHTML = STATE.books.map((b) =>
    `<label><input type="checkbox" class="srch_book" value="${b.id}"${checked.has(b.id) ? " checked" : ""}>
     ${esc(b.name)} <span class="muted">${esc(b.year)} · ${b.cards_ok} стр.</span></label>`).join("");
}

$("#s_all_books").addEventListener("change", () => {
  $("#search_books").classList.toggle("hide", $("#s_all_books").checked);
});

$("#s_fuzzy").addEventListener("input", () => {
  $("#s_fuzzy_val").textContent = $("#s_fuzzy").value;
});

// Enter в едином поле поиска запускает поиск
$("#s_q").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("#btn_search").click();
});

function pageUrl(folder, file) {
  return `/files/books/${encodeURIComponent(folder)}/${file}`;
}

let LAST_ROWS = [];

// v6.1 (P3): подсветка найденного — цвет по номеру терма (до 6)
const MATCH_COLORS = 6;
// v6.2.1 (баги 5/6): вхождения искомого на текущей странице.
// PAGE_OCC строится из hits поиска: каждый элемент — ОДНО вхождение
// терма ({line_n, t, term, s, e, kind:"word"|"line", bbox, text}),
// где s/e — [начало, конец) по сырому тексту строки с сервера.
let PAGE_OCC = [];      // вхождения искомого на открытой странице
let PAGE_TERMS = [];    // легенда термов
let PAGE_OWNER_TAB = null;  // v6.2.1 (баг 3): раздел-владелец просмотрщика
let LAST_QUERY = "";    // сырой запрос — показываем слово как набрали

// v6.2.1 (баг 5): чистая геометрия пословного бокса — доля ширины
// строки по позициям символов искомого слова
function computeWordBox(bbox, text, s, e) {
  if (!Array.isArray(bbox) || bbox.length !== 4) return null;
  const [x1, y1, x2, y2] = bbox;
  if (![x1, y1, x2, y2].every((v) => typeof v === "number"
      && isFinite(v) && v >= 0 && v <= 1.05)) return null;
  const len = (text || "").length;
  if (!len) return null;
  if (typeof s !== "number" || typeof e !== "number" || e <= s) return null;
  const a = Math.max(0, Math.min(len, s)) / len;
  const b = Math.max(a, Math.max(0, Math.min(len, e)) / len);
  return {
    x1: x1 + (x2 - x1) * a,
    x2: x1 + (x2 - x1) * b,
    y1, y2,
  };
}

// v6.2.1 (баги 5/6): hits поиска [{line_n,t,term,s,e}] + строки страницы →
// вхождения. kind="word" — пословный бокс; kind="line" — терм в тексте
// не виден (совпадение через запись/FTS) — запасная рамка строки.
function occurrencesFromHits(hits, lines) {
  const byN = {};
  (lines || []).forEach((l) => { byN[l.line_n] = l; });
  const occ = [];
  (hits || []).forEach((h) => {
    const line = byN[h.line_n];
    if (!line) return;             // строки нет на странице — не рисуем
    const word = typeof h.s === "number" && typeof h.e === "number"
      && h.e > h.s;
    occ.push({
      line_n: h.line_n,
      t: h.t || 0,
      term: h.term || "",
      s: word ? h.s : null,
      e: word ? h.e : null,
      kind: word ? "word" : "line",
      bbox: line.bbox,
      text: line.text || "",
    });
  });
  return occ;
}

// Problem 2 (п.6): одно поле — токены ищутся везде (персоны/места/годы/текст)
$("#btn_search").addEventListener("click", async () => {
  const info = $("#search_info");
  info.textContent = "ищу…";
  try {
    const body = {
      q: $("#s_q").value,
      fuzzy: +$("#s_fuzzy").value,
      book_ids: $("#s_all_books").checked ? null :
        $$(".srch_book:checked").map((c) => +c.value),
    };
    const r = await api("/api/search", "POST", body);
    LAST_ROWS = r.rows;
    LAST_QUERY = String($("#s_q").value || "");
    info.textContent = r.hint || `найдено страниц: ${r.total}`;
    $("#results_tbody").innerHTML = r.rows.map((row) => {
      const who = row.persons.map((p) =>
        [p.f, p.i, p.o].filter(Boolean).join(" ")).slice(0, 4).join("; ");
      const snip = (row.snippets || []).length
        ? `<div class="muted snippet">${esc(row.snippets.join(" ⏐ ").slice(0, 160))}</div>` : "";
      const nHits = (row.hits || []).length;
      const hitBadge = nHits ? ` <span class="badge ok">◆${nHits}</span>` : "";
      // v6.3.2 (F-2/F-3): частичное совпадение — в конце списка, помечено;
      // пояснение — почему страница без слов-квадратов
      const partBadge = row.partial
        ? ` <span class="badge warn" title="${esc(row.match_note || "частичное совпадение")}">~частичное</span>` : "";
      const note = row.match_note && !row.partial
        ? `<div class="muted snippet">ℹ ${esc(row.match_note)}</div>` : "";
      return `<tr data-folder="${esc(row.folder)}" data-file="${esc(row.file)}" data-page="${esc(row.page_id)}" data-book="${row.book_id}">
        <td><b>${esc(row.book)}</b><div class="muted">${esc(row.book_year)}</div></td>
        <td><b>${esc(row.page_id)}</b>${hitBadge}${partBadge}</td>
        <td>${esc(who)}${snip}${note}</td>
        <td>${esc(row.places.join("; "))}</td>
        <td>${esc(row.years.join(", "))}</td>
        <td><button class="mini" data-act="open" title="развернуть страницу — найденное подсвечено">открыть</button></td></tr>`;
    }).join("") || `<tr><td colspan="6" class="muted">пусто</td></tr>`;
  } catch (e) { info.textContent = "ошибка: " + e.message; }
});

$("#results_tbody").addEventListener("click", (e) => {
  const tr = e.target.closest("tr");
  if (!tr || !tr.dataset.folder) return;
  const folder = tr.dataset.folder, file = tr.dataset.file, page = tr.dataset.page;
  const bookId = +tr.dataset.book;
  // v6.1 (P3): открываем просмотрщик с подсветкой найденного — цветные
  // квадратики на скане по строкам-совпадениям (hits из /api/search)
  const row = LAST_ROWS.find((x) => x.folder === folder && x.file === file);
  if (bookId && row) {
    setNavRows(LAST_ROWS.map((r) => ({ book: r.book_id, page: r.page_id })));
    openPageViewer(bookId, page, null, row.hits || [], row.terms || [],
      row.match_note || "");
    return;
  }
  $("#detail_card").classList.remove("hide");
  $("#detail_title").textContent = `${folder} — страница ${page}`;
  $("#detail_img").src = pageUrl(folder, file);
  $("#detail_text").textContent = row ? row.transcription :
    "(запусти поиск заново, чтобы увидеть транскрипцию)";
  $("#detail_records").innerHTML = "";
  if (bookId) renderRecordsBrief(bookId, page);
  $("#detail_card").scrollIntoView({ behavior: "smooth" });
});

async function renderRecordsBrief(bookId, pageId) {
  try {
    const d = await api(`/api/page/${bookId}/${encodeURIComponent(pageId)}`);
    if (!d.records || !d.records.length) return;
    $("#detail_records").innerHTML =
      `<h3 style="margin:10px 0 6px">Записи</h3>` +
      d.records.map((r) => {
        const ppl = (r.persons || []).map((p) =>
          [p.f, p.i, p.o].filter(Boolean).join(" ") +
          (p.age !== null && p.age !== undefined ? ` (${p.age})` : ""));
        return `<div class="rec">двор ${esc(r.household_no || "—")}` +
          (r.settlement ? ` · ${esc(r.settlement)}` : "") +
          ` <span class="muted">строки ${esc((r.source_lines || []).join(","))}</span>` +
          `<div>${esc(ppl.join("; "))}</div></div>`;
      }).join("");
  } catch (e) { /* страница v1 — записей нет, и ладно */ }
}

/* ------------------------------------------------------------------ просмотр страницы (v6.2.0: вне вкладок — BUG-OPEN-1) */
let PAGE_DATA = null;
let PAGE_NAV = [];      // навигация: страницы текущей выборки (выдача поиска)
let PAGE_POS = -1;

// источник навигации — уникальные страницы текущей выдачи поиска
function setNavRows(rows) {
  const seen = new Set();
  PAGE_NAV = [];
  for (const r of rows || []) {
    const key = r.book + "\u0000" + r.page;
    if (seen.has(key)) continue;
    seen.add(key);
    PAGE_NAV.push({ book: r.book, page: r.page });
  }
}

function buildPageNav(bookId, pageId) {
  PAGE_POS = PAGE_NAV.findIndex((p) => p.book === bookId && p.page === pageId);
}

function updatePageNav() {
  const bar = $("#page_navbar");
  if (!PAGE_NAV.length || PAGE_POS < 0) {
    bar.classList.add("hide");
    return;
  }
  bar.classList.remove("hide");
  $("#pg_pos").textContent = `страница ${PAGE_POS + 1} из ${PAGE_NAV.length}`;
  $("#pg_prev").disabled = PAGE_POS <= 0;
  $("#pg_next").disabled = PAGE_POS >= PAGE_NAV.length - 1;
}

function navToPage(delta) {
  const np = PAGE_POS + delta;
  if (np < 0 || np >= PAGE_NAV.length) return;
  openPageViewer(PAGE_NAV[np].book, PAGE_NAV[np].page, null);
}

$("#pg_prev").addEventListener("click", () => navToPage(-1));
$("#pg_next").addEventListener("click", () => navToPage(1));

// листание страниц стрелками ←/→ (когда открыт просмотрщик и фокус
// не в поле ввода)
document.addEventListener("keydown", (e) => {
  if ($("#page_card").classList.contains("hide")) return;
  const t = e.target;
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA"
            || t.tagName === "SELECT" || t.isContentEditable)) return;
  if (e.key === "ArrowLeft") { navToPage(-1); e.preventDefault(); }
  else if (e.key === "ArrowRight") { navToPage(1); e.preventDefault(); }
});

async function openPageViewer(bookId, pageId, focusLine, hits, terms, matchNote) {
  // v6.2.1 (баг 3): владелец — вкладка, активная В МОМЕНТ клика «открыть».
  // Читаем ДО await: fetch может резолвиться уже после переключения
  // вкладки — тогда просмотрщик приписывался ЧУЖОМУ разделу (гонка).
  const activeBtn = $("#tabs button.active");
  const ownerTab = (activeBtn && activeBtn.dataset.tab) || "search";
  let d;
  try {
    d = await api(`/api/page/${bookId}/${encodeURIComponent(pageId)}`);
  } catch (e) { alert("страница не открывается: " + e.message); return; }
  PAGE_DATA = d;
  // v6.2.1 (баги 5/6): вхождения искомого — пословно, точно на слове.
  // Раньше хранились строчные хиты и рамки рисовались на все строки.
  PAGE_OCC = occurrencesFromHits(hits || [], d.lines || []);
  PAGE_TERMS = terms || [];
  // v6.2.1 (баг 3): просмотрщик принадлежит разделу, где его открыли
  PAGE_OWNER_TAB = ownerTab;
  // показываем ТОЛЬКО если пользователь всё ещё в разделе-владельце:
  // за время fetch он мог уйти на другую вкладку — не протекаем туда
  const nowBtn = $("#tabs button.active");
  const nowTab = (nowBtn && nowBtn.dataset.tab) || "search";
  if (nowTab === ownerTab) $("#page_card").classList.remove("hide");
  $("#page_title").textContent =
    `${d.page.book_name} — страница ${d.page.page_id}`;
  $("#page_img").src = d.image_url;
  const meta = (d.card && d.card.data && d.card.data.meta) || {};
  const htr = meta.htr || {}, vlm = meta.vlm || {}, models = meta.models || {};
  // легенда термов: цветной кружок + терм
  const legend = PAGE_TERMS.length
    ? `<div class="hits-legend">${
      PAGE_TERMS.map((t, i) =>
        `<span class="hl-chip c${i % MATCH_COLORS}">${esc(t)}</span>`).join(" ")
    }<span class="muted"> — найденное на странице</span></div>` : "";
  // v6.3.2 (F-3): баннер — почему на странице нет слов-квадратов
  // (CASE-2/3 пользователя: страница найдена, а квадратов нет)
  const nWord = PAGE_OCC.filter((o) => o.kind === "word").length;
  const nLine = PAGE_OCC.length - nWord;
  let occBanner = "";
  if (!PAGE_TERMS.length) {
    occBanner = "";
  } else if (!PAGE_OCC.length) {
    occBanner = `<div class="occ-banner warn">Искомое слово на этой странице не подсвечено: ${
      esc(matchNote || "совпадение пришло из записи/индекса, а не из строк")}. ` +
      `Квадратиков нет — возможно, слово написано с опечаткой или разбито переносом.</div>`;
  } else if (!nWord) {
    occBanner = `<div class="occ-banner">Слово в строках страницы не видно: ${
      esc(matchNote || "совпадение по записи")}. ` +
      `Рамки стоят на строках записи — слово могло быть разорвано переносом или прочитано иначе.</div>`;
  }
  // v6.1 (P2-10): словарь книги — вероятные опечатки (редкая сущность
  // похожа на частую): подсказка, НЕ автоправка
  const lex = (d.lexicon_hints || []).map((h) =>
    `<div class="muted">✎ ${esc(h.kind === "settlement" ? "селение" : "фамилия")}: ` +
    `«${esc(h.value)}» → вероятно, «${esc(h.suggestion)}» ` +
    `(в книге ${h.freq}×)</div>`).join("");
  $("#page_meta").innerHTML =
    occBanner + legend + lex +
    (htr.n_lines ? `строк: ${htr.n_lines} · ср. уверенность ${htr.avg_conf} · расхождение ${htr.avg_disagreement}<br>` : "") +
    (vlm.ok !== undefined ? `записей: ${vlm.n_records} · VLM ${vlm.ok ? "ок" : "НЕ работал"}<br>` : "") +
    (models.reader_a ? `читатель A: ${esc(models.reader_a)}<br>` : "") +
    (models.reader_b ? `читатель B: ${esc(models.reader_b)}<br>` : "") +
    (models.structurer ? `структурировщик: ${esc(models.structurer)}` : "");
  renderPageLines(d.lines || [], focusLine);
  renderOccurrences();
  buildPageNav(bookId, pageId);
  updatePageNav();
  $("#page_card").scrollIntoView({ behavior: "smooth" });
  // подсветка после загрузки картинки
  $("#page_img").onload = () => renderPageOverlay(d.lines || [], focusLine);
  renderPageOverlay(d.lines || [], focusLine);
}

function renderPageOverlay(lines, focusLine) {
  const ov = $("#page_overlay");
  // v6.2.1 (баг 5): боксы ТОЛЬКО по вхождениям искомого, пословно и
  // точно на слове. Раньше рамка рисовалась на КАЖДУЮ строку
  // (синие .lbox по умолчанию) и «выделяла всё подряд» — мусор убран.
  const okBox = (bb) => Array.isArray(bb) && bb.length === 4 &&
    bb.every((v) => typeof v === "number" && isFinite(v) && v >= 0 && v <= 1.05);
  ov.innerHTML = PAGE_OCC.map((o, i) => {
    let st, cls;
    if (o.kind === "word") {
      const box = computeWordBox(o.bbox, o.text, o.s, o.e);
      if (!box) return "";
      st = `left:${(box.x1 * 100).toFixed(2)}%;top:${(box.y1 * 100).toFixed(2)}%;` +
        `width:${((box.x2 - box.x1) * 100).toFixed(2)}%;height:${((box.y2 - box.y1) * 100).toFixed(2)}%;`;
      cls = "wbox";
    } else {
      if (!okBox(o.bbox)) return "";      // фолбэк: рамка строки
      const [x1, y1, x2, y2] = o.bbox;
      st = `left:${(x1 * 100).toFixed(2)}%;top:${(y1 * 100).toFixed(2)}%;` +
        `width:${((x2 - x1) * 100).toFixed(2)}%;height:${((y2 - y1) * 100).toFixed(2)}%;`;
      cls = "wbox line";
    }
    const c = `c${o.t % MATCH_COLORS}`;
    const hl = focusLine && o.line_n === focusLine ? " hl" : "";
    const chip = `<i class="pin ${c}"></i>`;
    return `<div class="${cls} ${c}${hl}" style="${st}" data-line="${o.line_n}" data-occ="${i}" title="${esc(o.term)}">${chip}</div>`;
  }).join("");
}

// v6.2.1 (баг 5): клик по квадратику вхождения — фокус на строку
$("#page_overlay").addEventListener("click", (e) => {
  const box = e.target.closest(".wbox");
  if (!box || !PAGE_DATA) return;
  const n = +box.dataset.line;
  renderPageOverlay(PAGE_DATA.lines || [], n);
  renderPageLines(PAGE_DATA.lines || [], n);
  const pl = document.querySelector(`#page_lines .pline[data-line="${n}"]`);
  if (pl) pl.scrollIntoView({ block: "center", behavior: "smooth" });
});

function renderPageLines(lines, focusLine) {
  $("#page_lines").innerHTML = (lines || []).map((l) => {
    // v6.2.1 (баг 5): цвета строк — по вхождениям искомого; сами
    // вхождения дополнительно подчёркнуты в тексте строки (.wmatch)
    const occs = PAGE_OCC.filter((o) => o.line_n === l.line_n);
    const tset = [...new Set(occs.map((o) => o.t % MATCH_COLORS))];
    const matchCls = tset.map((c) => `match c${c}`).join(" ");
    let textHtml = esc(l.text);
    const wordOccs = occs.filter((o) => o.kind === "word" && o.s !== null)
      .sort((a, b) => a.s - b.s);
    if (wordOccs.length) {
      let out = "", pos = 0;
      wordOccs.forEach((o) => {
        if (o.s < pos) return;          // перекрытия не сшиваем
        out += esc(l.text.slice(pos, o.s)) +
          `<span class="wmatch c${o.t % MATCH_COLORS}">` +
          esc(l.text.slice(o.s, o.e)) + `</span>`;
        pos = o.e;
      });
      out += esc(l.text.slice(pos));
      textHtml = out;
    }
    return `<div class="pline${l.flag ? " flagged" : ""}${matchCls ? " " + matchCls : ""}${focusLine && l.line_n === focusLine ? " hl" : ""}" data-line="${l.line_n}">
      <span class="ln">${l.line_n}</span>
      <span class="lt">${textHtml}</span>
      <span class="lc">${l.conf !== null && l.conf !== undefined ? l.conf.toFixed(2) : ""}</span>
      ${l.flag ? `<span class="lf" title="${esc((l.flag_reasons || []).join("; "))}">⚑</span>` : ""}
    </div>`; }).join("") || '<span class="muted">строк нет (страница v1?)</span>';
}

// v6.2.1 (баг 6): панель «Найденное» — ТОЛЬКО вхождения искомого слова.
// Раньше сюда вываливались все записи страницы («куча всех слов без
// структуры"). Каждое вхождение кликабельно и привязано к своему
// квадратику на скане (data-occ) — клик подсвечивает и скроллит к нему.
function renderOccurrences() {
  const box = $("#page_records");
  if (!PAGE_OCC.length) {
    box.innerHTML = '<span class="muted">запусти поиск — здесь появятся вхождения искомого слова</span>';
    return;
  }
  // показываем слово как его набрал пользователь (не нормализованную форму)
  const raw = LAST_QUERY.split(/[\s,;]+/).filter(Boolean);
  box.innerHTML = PAGE_OCC.map((o, i) => {
    const low = (o.term || "").toLowerCase();
    const disp = raw.find((w) => w.toLowerCase().indexOf(low) >= 0) || o.term;
    const ctx = o.kind === "word"
      ? o.text.slice(Math.max(0, o.s - 14), Math.min(o.text.length, o.e + 14))
      : o.text.slice(0, 30);
    return `<div class="occ" data-occ="${i}" data-line="${o.line_n}" title="строка ${o.line_n}">
      <b>${esc(disp)}</b> <span class="muted">· строка ${o.line_n}${o.kind === "line" ? " (рамка строки)" : ""}</span>
      <div class="muted">${esc(ctx)}</div></div>`;
  }).join("");
}

// v6.2.1 (баг 6): клик по вхождению — подсветить СВОЙ квадратик и
// проскроллить к нему: «вот найденный Андрей тут, а вот — в другом месте»
$("#page_records").addEventListener("click", (e) => {
  const el = e.target.closest(".occ");
  if (!el || !PAGE_DATA) return;
  const i = +el.dataset.occ;
  const o = PAGE_OCC[i];
  if (!o) return;
  $$("#page_overlay .wbox").forEach((b) => b.classList.remove("hl"));
  const boxEl = document.querySelector(`#page_overlay .wbox[data-occ="${i}"]`);
  if (boxEl) {
    boxEl.classList.add("hl");
    boxEl.scrollIntoView({ block: "center", behavior: "smooth" });
  }
  $$("#page_records .occ").forEach((x) =>
    x.classList.toggle("active", x === el));
  renderPageLines(PAGE_DATA.lines || [], o.line_n);
  const pl = document.querySelector(`#page_lines .pline[data-line="${o.line_n}"]`);
  if (pl) pl.scrollIntoView({ block: "center", behavior: "smooth" });
});

$("#page_lines").addEventListener("click", (e) => {
  const pl = e.target.closest(".pline");
  if (!pl || !PAGE_DATA) return;
  const n = +pl.dataset.line;
  renderPageOverlay(PAGE_DATA.lines || [], n);
  renderPageLines(PAGE_DATA.lines || [], n);
});

/* ------------------------------------------------------------------ настройки */
async function loadConfig() {
  try {
    const r = await api("/api/config");
    $("#config_text").value = r.text;
  } catch (e) { out($("#settings_out"), e.message, "err"); }
}

$("#btn_config_save").addEventListener("click", async () => {
  try {
    await api("/api/config", "POST", { text: $("#config_text").value });
    out($("#settings_out"), "config.yaml сохранён ✓", "ok");
  } catch (e) { out($("#settings_out"), e.message, "err"); }
});

$("#btn_db_rebuild").addEventListener("click", async () => {
  try {
    const r = await api("/api/db/rebuild", "POST");
    out($("#settings_out"), "база пересобрана: " +
      JSON.stringify(r.stats), "ok");
  } catch (e) { out($("#settings_out"), e.message, "err"); }
});

/* ------------------------------------------------------------------ логи */
async function loadLogs() {
  try {
    const r = await api("/api/logs");
    const sel = $("#log_file");
    const cur = sel.value;
    sel.innerHTML = r.files.map((f) =>
      `<option value="${esc(f.name)}">${esc(f.name)} (${(f.size / 1024).toFixed(0)} КБ)</option>`).join("");
    if (cur && r.files.some((f) => f.name === cur)) sel.value = cur;
    loadLogTail();
  } catch (e) {}
}

async function loadLogTail() {
  const name = $("#log_file").value;
  if (!name) return;
  try {
    const r = await api(`/api/logs/tail?name=${encodeURIComponent(name)}&lines=250`);
    $("#log_tail").textContent = r.text || "(пусто)";
  } catch (e) { $("#log_tail").textContent = e.message; }
}

$("#btn_log_refresh").addEventListener("click", loadLogTail);
$("#log_file").addEventListener("change", loadLogTail);

/* ------------------------------------------- телеметрия: экспорт (v6.3.1) */
$("#btn_telemetry_export").addEventListener("click", async () => {
  const btn = $("#btn_telemetry_export");
  btn.disabled = true;
  btn.textContent = "Собираю…";
  try {
    const r = await api("/api/telemetry/export");
    const kb = ((r.size || 0) / 1024).toFixed(0);
    alert(`Телеметрия собрана: ${r.files} файлов, ${kb} КБ.\n` +
          `Файл: ${r.path}\nПришли его вместе с telemetry.zip ` +
          `из ячейки 9 ноутбука Kaggle.`);
    window.open("/files/logs/telemetry_local.zip", "_blank");
  } catch (e) {
    alert("Не удалось собрать телеметрию: " + e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Скачать телеметрию (zip)";
  }
});

/* ------------------------------------------------------------------ старт */
function init() {
  refreshState();
  loadConfig();
  loadLogs();
  setInterval(refreshState, 3000);
  setInterval(() => { if ($("#log_auto").checked && $("#tab-logs").classList.contains("active")) loadLogTail(); }, 4000);
}
init();