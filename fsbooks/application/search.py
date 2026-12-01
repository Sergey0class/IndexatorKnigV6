"""Поиск по проиндексированному. 1:1 с app.search.do_search (characterization).

Принимает SearchQuery (Phase 1b) вместо сырого dict; FTS — через FtsRepo
(Phase 2b2). Все остальные правила совпадают:
  • Ф/И/О — все заполненные части должны найтись у ОДНОГО человека;
  • место/уезд/губерния — каждая запрошенная категория должна быть найдена;
  • год — только годы со страницы (FS-QUALITY-001);
  • текст — FTS5 с LIKE fallback + фильтр book_ids до LIMIT (FS-BUG-004);
  • нечёткость — match() из fsbooks.domain.normalization;
  • q (Problem 2, п.6) — единое поле «что искать»: токены ищутся ВЕЗДЕ
    (персоны/места/годы/текст транскрипции).

v6.1 (P3): в каждой строке выдачи — hits: [{line_n, t}] и terms (легенда
цветов). UI подсвечивает строки цветными квадратиками на скане.

v6.2.1: hits стали ПОСЛОВНЫМИ: {line_n, t, term, s, e}, где s/e —
[начало, конец) по СЫРОМУ тексту строки с дореволюционной нормализацией.

v6.3.2 (F-1/F-2/F-3, разбор полного прогона 2026-11-17):
  • F-1 СИММЕТРИЯ ПОДСВЕТКИ С match(): _word_hit — зеркало
    _word_match из normalization (прямой префикс >= 4, ОБРАТНЫЙ
    префикс >= 5 («нижне» по терму «нижнее»), fuzzy при обоих >= 4).
    Подслова по дефисам: «Нижне-Никиткиной» — один \\S+-токен, чья
    нормформа «нижне никиткиной» никогда не равна терму — теперь
    каждое подслово сравнивается отдельно (17-L). Кросс-строчные
    переносы «Констан-/тина» — виртуальное слово из двух строк
    (120-R). Прежняя асимметрия давала страницы БЕЗ квадратов при
    найденном слове (27-R «Утяшкина» по терму «утяшкино», fuzzy 87).
  • F-2 AND-РАНЖИРОВАНИЕ многословного q: полное совпадение = найдены
    ВСЕ токены. Частичные (>= 1 токена, но не все — HTR-опечатки
    «Никне» вместо «Нижне» на 21-L) не выбрасываются, а ранжируются
    ПОСЛЕ полных с match_note «частичное совпадение». Прежняя
    ANY-семантика находила «Нижне-Петра Иларионова» по запросу
    «нижнее никиткино» (12-L) — 26 ложных страниц в прогоне.
  • F-3 match_note: почему страница в выдаче, если слово не видно
    в строках (запись VLM / место / транскрипция) — и UI-баннер в
    просмотрщике, когда слов-квадратов нет.
"""
from __future__ import annotations

import re
import time

from fsbooks.domain.normalization import _CHAR_MAP, match, norm, ratio
from fsbooks.domain.search_query import SearchQuery
from fsbooks.infra.telemetry import get_writer as _tel_writer
from fsbooks.ports.repositories_v21 import FtsRepo
from fsbooks.ports.search import SearchIndexPort

# v6.3.1 (K-TEL-008): тихая телеметрия поиска — реальные запросы и
# размер выдачи для калибровки порогов (K-SRCH). No-op без init.
_TEL = _tel_writer("search_telemetry")

# v6.1 (P3): потолок подсвечиваемых ВХОЖДЕНИЙ на страницу (легенда
# остаётся полной — просто не рисуем сотни рамок на плотной странице)
_HITS_CAP = 30
# guard rapidfuzz-асимметрии (находка I.5): короткие термы матчатся кем
# попало — префикс-правило только для нормализованных >= 4 символов
_PREFIX_MIN = 4
# v6.3.2 (F-1): пороги зеркала _word_match (см. normalization._word_match)
_REV_PREFIX_MIN = 5
_FUZZY_MIN = 4


# ── v6.2.1: нормализация с картой позиций сырого текста ──

def _plain_norm_indexed(s: str) -> tuple[str, list[int]]:
    """Нормализация БЕЗ словаря вариантов, с картой позиций.

    Повторяет шаги norm() (lower + _CHAR_MAP, [-_]+→ пробел,
    \\s+→ пробел, тримминг) и возвращает (нормализованная строка, idx),
    где idx[i] — позиция символа s, из которого получен i-й символ
    результата. Словарь вариантов (_variants из norm()) НЕ применяется:
    подставленные слова не имеют координат в сыром тексте, подсветка по
    ним невозможна (UI покажет рамку строки).
    """
    res: list[str] = []
    idx: list[int] = []
    for i, ch in enumerate(s):
        if ch in ("-", "_") or ch.isspace():
            if res and res[-1] != " ":
                res.append(" ")
                idx.append(i)
            continue
        c = ch.lower().translate(_CHAR_MAP)
        if not c:
            continue                      # удалённые (ъ, пунктуация)
        res.append(c)
        idx.append(i)
    while res and res[-1] == " ":
        res.pop()
        idx.pop()
    return "".join(res), idx


def _word_hit(w_n: str, term: str, fuzzy: int) -> bool:
    """v6.3.2 (F-1): слово w_n соответствует терму — ЗЕРКАЛО
    _word_match из fsbooks.domain.normalization.

    Поиск (match) и подсветка (_line_hit/_term_spans) обязаны видеть
    одно и то же: точное слово; прямой префикс при len(term) >= 4
    (падежи); ОБРАТНЫЙ префикс при len(w_n) >= 5 («нижне» по терму
    «нижнее» — прогон 2026-11-17, 17-L); нечёткость при обоих >= 4
    («утяшкина» по терму «утяшкино», ratio 87 — 27-R). Прежняя
    подсветка умела только точное/прямой префикс — страницы
    находились, квадратов не было (CASE-2 пользователя).
    """
    if w_n == term:
        return True
    if len(term) >= _PREFIX_MIN and w_n.startswith(term):
        return True
    if len(w_n) >= _REV_PREFIX_MIN and term.startswith(w_n):
        return True
    if (fuzzy > 0 and len(term) >= _FUZZY_MIN and len(w_n) >= _FUZZY_MIN
            and ratio(w_n, term) >= fuzzy):
        return True
    return False


def _sub_tokens(tok: str) -> list[tuple[str, int]]:
    """v6.3.2 (F-1): подслова токена по дефисам — [(подслово, offset)].

    «Нижне-Никиткиной» в СЫРОМ тексте — один \\S+-токен, но его
    нормформа «нижне никиткиной» содержит пробел и не равна терму
    целиком: в v6.3.1 слово было видно на странице, а квадрат не
    рисовался (17-L, «нижнее никиткино»). Сравниваем подслова.
    """
    out: list[tuple[str, int]] = []
    off = 0
    for part in re.split(r"[-_]", tok):
        if part:
            out.append((part, off))
        off += len(part) + 1
    return out


def _word_find(text_n: str, term: str, fuzzy: int = 0) -> int:
    """Позиция первого слова text_n, соответствующего терму (пословно).

    v6.3.2 (F-1): правило то же, что у подсветки (_word_hit) — позиция
    сниппета не должна расходиться с тем, что подсвечено. Возвращает
    индекс начала слова или -1.
    """
    if not text_n or not term:
        return -1
    for m in re.finditer(r"\S+", text_n):
        if _word_hit(m.group(0), term, fuzzy):
            return m.start()
    return -1


def _term_spans(text: str, term: str, fuzzy: int = 0) -> list[tuple[int, int]]:
    """Все вхождения терма в СЫРОМ тексте строки — точные (start, end).

    Сравнение нормализованное: «Андрѣй» находится по «андрей»,
    «Савельевъ» — по «савельев» (позиции по сырым буквам).
    v6.3.0 (K-SRCH-002): пословно — равенство или префикс.
    v6.3.2 (F-1): + обратный префикс, + fuzzy, + подслова по дефисам
    (спан по подслову: «Нижне-Никиткиной» по терму «никиткино»
    подсвечивает «Никиткиной»). Короткие термы (<2 нормализованных
    символов) не подсвечиваются — шум.
    """
    if not text or not term:
        return []
    t_n, _ = _plain_norm_indexed(term)
    if len(t_n) < 2:
        return []
    spans: list[tuple[int, int]] = []
    for m in re.finditer(r"\S+", text):
        tok = m.group(0)
        tok_start = m.start()
        for part, poff in _sub_tokens(tok):
            p_n, idx = _plain_norm_indexed(part)
            if not p_n or not _word_hit(p_n, t_n, fuzzy):
                continue
            a = tok_start + poff + idx[0]
            b = tok_start + poff + idx[len(p_n) - 1] + 1
            # расширение на буквенные границы слова: пунктуация при слове
            # («Иванова,») в спан не входит, соседние буквы — входят
            while a > 0 and text[a - 1].isalpha():
                a -= 1
            while b < len(text) and text[b].isalpha():
                b += 1
            spans.append((a, b))
    return spans


def _dehyph_pairs(lines: list[dict]) -> list[tuple[int, int, str, str]]:
    """v6.3.2 (F-1): кросс-строчные переносы «Констан-/тина».

    Строка A (по порядку line_n) кончается на «фрагмент-», следующая
    строка B начинается словом → виртуальное слово = A-фрагмент +
    B-фрагмент («констан» + «тина» = «константина»). Возвращает
    [(line_n_A, line_n_B, фрагмент_A, фрагмент_B)] — подсветка рисует
    квадраты на ОБЕИХ частях слова (120-R, полный прогон 2026-11-17).
    """
    out: list[tuple[int, int, str, str]] = []
    ordered = sorted(lines, key=lambda l: int(l.get("line_n") or 0))
    for a, b in zip(ordered, ordered[1:]):
        ta = (a.get("text") or "").rstrip()
        m = re.search(r"(\S+)-\s*$", ta)
        if not m:
            continue
        tb = (b.get("text") or "").lstrip()
        mb = re.match(r"\S+", tb)
        if not mb:
            continue
        frag_a, frag_b = m.group(1), mb.group(0)
        na, _ = _plain_norm_indexed(frag_a)
        nb, _ = _plain_norm_indexed(frag_b)
        if not na or not nb:
            continue
        out.append((a["line_n"], b["line_n"], na, nb))
    return out


def _q_match_tokens(e: dict, tokens: list[str],
                    fuzzy: int) -> dict[str, dict] | None:
    """v6.3.2 (F-2): карта находок токенов единого поля q по странице.

    Для каждого токена — где он нашёлся: persons (ф/и/о любых людей,
    match() с нечёткостью), places (любая категория), years (токен из
    3–4 цифр), транскрипция (пословно, _word_find). Возвращает карту
    {токен: {persons, places, years, tr}} или None, если НЕ нашёлся
    ни один токен. Полнота совпадения (все токены) решает вызывающий:
    полные — в начало выдачи, частичные — после них с match_note.
    Прежняя ANY-семантика (совпадение любого токена включает страницу)
    давала ложные страницы по частотным словам (прогон 2026-11-17:
    «нижнее никиткино» → «Нижне-Петра Иларионова», 12-L).
    """
    found: dict[str, dict] = {}
    tr_norm: str | None = None
    for tok in tokens:
        f: dict = {"persons": [], "places": [], "years": [], "tr": False}
        for p in e["persons"]:
            if any(match(p.get(k) or "", tok, fuzzy)
                   for k in ("fn", "ni", "no")):
                f["persons"].append({"f": p["f"], "i": p["i"], "o": p["o"]})
        for pl in e["places"]:
            if match(pl.get("value_n") or "", tok, fuzzy):
                f["places"].append(pl["value"])
        if len(tok) in (3, 4) and tok.isdigit() and int(tok) in e["years"]:
            f["years"].append(int(tok))
        if tr_norm is None:
            tr_norm = norm(e.get("transcription") or "")
        if _word_find(tr_norm, tok, fuzzy) >= 0:
            f["tr"] = True
        found[tok] = f
    if not any(any(f[k] for k in ("persons", "places", "years")) or f["tr"]
               for f in found.values()):
        return None
    return found


def _line_hit(text_n: str, term: str, fuzzy: int = 0) -> bool:
    """Терм найден в строке ПОСЛОВНО (v6.3.0, K-SRCH-002).

    v6.3.2 (F-1): правило — _word_hit, зеркальное match(): точное
    слово, прямой префикс >= 4, ОБРАТНЫЙ префикс >= 5, fuzzy при
    обоих >= 4. «утяшкино» теперь находит строку с «Утяшкина»
    (ratio 87, 27-R) — прежде такая страница была без квадратов.
    """
    if not text_n or not term:
        return False
    return any(_word_hit(w, term, fuzzy) for w in text_n.split())


def _collect_hits(e: dict, terms: list[str], fuzzy: int,
                  fts_lines: set[int]) -> list[dict]:
    """P3 (v6.1) + v6.2.1 + v6.3.2 (F-1): вхождения термов с координатами.

    Один hit = ОДНО вхождение: {line_n, t, term, s, e}; s/e — [начало,
    конец) по сырому тексту строки (None — терм в тексте не виден,
    совпадение через запись/FTS; UI рисует рамку строки). Источники:
    (а) строки HTR (text_n) — _word_hit-правило; (б) кросс-строчные
    переносы «Констан-/тина»; (в) FTS-номера; (г) source_lines людей
    persons2, чьи ф/и/о совпали с запросом.
    """
    lines_by_n = {ln["line_n"]: ln for ln in (e.get("lines") or [])}
    out: list[dict] = []
    seen: set[tuple] = set()

    def _add_occ(line_n: int, ti: int, text: str | None) -> None:
        term = terms[ti] if ti < len(terms) else ""
        spans = _term_spans(text or "", term, fuzzy)
        if spans:
            for s, ee in spans:
                key = (line_n, ti, s, ee)
                if key in seen:
                    continue
                seen.add(key)
                out.append({"line_n": line_n, "t": ti, "term": term,
                            "s": s, "e": ee})
        else:
            key = (line_n, ti, None)
            if key in seen:
                return
            seen.add(key)
            out.append({"line_n": line_n, "t": ti, "term": term,
                        "s": None, "e": None})

    for ti, term in enumerate(terms):
        for ln in e.get("lines") or []:
            if _line_hit(ln.get("text_n") or "", term, fuzzy):
                _add_occ(ln["line_n"], ti, ln.get("text"))
    # v6.3.2 (F-1): переносы через строку — «Констан-/тина»
    for la, lb, fa, fb in _dehyph_pairs(e.get("lines") or []):
        virt = fa + fb
        for ti, term in enumerate(terms):
            if not term or not _word_hit(virt, term, fuzzy):
                continue
            for line_n in (la, lb):
                ln = lines_by_n.get(int(line_n))
                if ln is not None:
                    _add_occ(int(line_n), ti, ln.get("text"))
    for line_n in fts_lines:
        ln = lines_by_n.get(int(line_n))
        _add_occ(int(line_n), 0, (ln or {}).get("text"))
    # persons2: ф/и/о запроса против нормализованных полей людей
    for p in e.get("p2") or []:
        for ti, term in enumerate(terms):
            if any(term and match(p.get(k) or "", term, fuzzy)
                   for k in ("fn", "ni", "no")):
                for line_n in p.get("src") or []:
                    ln = lines_by_n.get(int(line_n))
                    _add_occ(int(line_n), ti, (ln or {}).get("text"))
    out.sort(key=lambda h: (h["line_n"], h["t"],
                            h["s"] if h["s"] is not None else -1))
    return out[:_HITS_CAP]


def _match_note(query: SearchQuery, qm: dict[str, dict] | None,
                missing: list[str], hits: list[dict]) -> str:
    """v6.3.2 (F-3): пояснение к строке выдачи — ЗАЧЕМ страница в ней.

    • частичное совпадение — перечисляем ненайденные слова запроса;
    • полное, но слов-квадратов нет (только рамки строк или пусто) —
      откуда взялась страница (имя/место из записи VLM, транскрипция).
    Пустая строка = пояснение не нужно.
    """
    parts: list[str] = []
    if missing:
        parts.append("частичное совпадение: не найдено "
                     + ", ".join(f"«{t}»" for t in missing))
    has_word_box = any(h.get("s") is not None for h in hits)
    if not has_word_box and query.q:
        src: list[str] = []
        for t, f in (qm or {}).items():
            for p in f["persons"][:2]:
                nm = " ".join(x for x in (p["f"], p["i"], p["o"]) if x)
                if nm:
                    src.append(f"имя «{nm[:40]}»")
            for pl in f["places"][:2]:
                src.append(f"место «{pl[:40]}»")
            if f["tr"]:
                src.append("транскрипция")
        if src:
            parts.append("слово в строках не видно — найдено по "
                         + "; ".join(src[:3]))
    return "; ".join(parts)


def do_search(index: SearchIndexPort, fts_repo: FtsRepo,
              query: SearchQuery) -> dict:
    _t0 = time.time()
    if query.is_empty:
        _log_search(query, {"rows": [], "total": 0}, _t0)
        return {"rows": [], "total": 0,
                "hint": "заполни хотя бы одно поле поиска"}

    # ── полнотекстовый поиск по строкам HTR -> страницы-кандидаты
    # FIX-PERF-1 (аудит 2026-11-07): раньше FTS жёстко обрезался дефолтным
    # limit=200 строк СУММАРНО — страницы, чьи совпадения лежали дальше,
    # молча выпадали из выдачи (false negatives на частых словах).
    # v6.1 (P3): собираем и НОМЕРА строк (для подсветки), не только сниппеты
    text_hits: dict[tuple[int, str], list[str]] = {}
    fts_line_ns: dict[tuple[int, str], set[int]] = {}
    if query.text_terms:
        for m in fts_repo.search(" ".join(query.text_terms),
                                  book_ids=query.book_ids,
                                  limit=max(200, int(query.max_results) * 3)):
            # v6.3.0 (K-SRCH-003): фильтр находок FTS/LIKE пословным
            # правилом — LIKE-фолбэк (и короткие префиксы) тянут
            # подстрочные совпадения, которые _line_hit больше не
            # считает хитом; страница без честных слов не кандидат.
            # v6.3.2 (F-1): правило расширено зеркалом match()
            # (обратный префикс/fuzzy) — симметрия с подсветкой.
            if not any(_line_hit(norm(str(m.get("text") or "")), t,
                                 query.fuzzy)
                       for t in query.text_terms):
                continue
            key = (int(m["book_id"]), str(m["page_id"]))
            fts_line_ns.setdefault(key, set()).add(int(m["line_n"]))
            if len(text_hits.get(key, [])) < 3:
                text_hits.setdefault(key, []).append(
                    f'{m["line_n"]}: {m["text"]}')

    rows: list[dict] = []
    partial_rows: list[dict] = []
    for e in index.entries():
        if query.book_ids and e["book_id"] not in query.book_ids:
            continue
        if query.text_terms and (e["book_id"], e["page_id"]) not in text_hits:
            continue

        # Problem 2 (п.6): единое поле q — токены где угодно.
        # v6.3.2 (F-2): полное совпадение = ВСЕ токены найдены; частичное
        # остаётся в выдаче, но ранжируется ниже с match_note.
        qm: dict[str, dict] | None = None
        q_missing: list[str] = []
        if query.q:
            qm = _q_match_tokens(e, query.q, query.fuzzy)
            if qm is None:
                continue
            q_missing = [t for t, f in qm.items()
                         if not (f["persons"] or f["places"]
                                 or f["years"] or f["tr"])]

        # люди: все заполненные части должны найтись у одного человека
        matched_persons: list[dict] = []
        if query.f or query.i or query.o:
            for p in e["persons"]:
                ok = True
                if query.f and not any(
                        match(p["fn"] or "", v, query.fuzzy) for v in query.f):
                    ok = False
                if ok and query.i and not any(
                        match(p["ni"] or "", v, query.fuzzy) for v in query.i):
                    ok = False
                if ok and query.o and not any(
                        match(p["no"] or "", v, query.fuzzy) for v in query.o):
                    ok = False
                if ok:
                    matched_persons.append(
                        {"f": p["f"], "i": p["i"], "o": p["o"]})
            if not matched_persons:
                continue

        # места
        matched_places: list[str] | None = []
        for kind, values in (("settlement", query.place),
                             ("uezd", query.uezd),
                             ("gubernia", query.gubernia)):
            if not values:
                continue
            hits = [pl["value"] for pl in e["places"]
                    if pl["kind"] == kind
                    and any(match(pl["value_n"] or "", v, query.fuzzy)
                            for v in values)]
            if not hits:
                matched_places = None
                break
            matched_places.extend(hits)
        if matched_places is None:
            continue

        # годы
        matched_years: list[int] = []
        if query.years:
            matched_years = [y for y in query.years if y in e["years"]]
            if not matched_years:
                continue

        # Problem 2 (п.6): дополнить выдачу найденным по q (если поле не
        # задано явно — иначе его находки и так в выдаче)
        snippets = text_hits.get((e["book_id"], e["page_id"]), [])
        if qm is not None:
            qm_persons = [p for t in query.q for p in qm[t]["persons"]]
            qm_places = [pl for t in query.q for pl in qm[t]["places"]]
            qm_years = sorted({y for t in query.q for y in qm[t]["years"]})
            if not (query.f or query.i or query.o) and qm_persons:
                matched_persons = qm_persons
            if not (query.place or query.uezd or query.gubernia) \
                    and qm_places:
                matched_places = (matched_places or []) + qm_places
            if qm_years:
                matched_years = sorted(set(matched_years) | set(qm_years))
            # сниппет: первое токен-вхождение в транскрипции
            tr_norm = norm(e.get("transcription") or "")
            for t in query.q:
                pos = _word_find(tr_norm, t, query.fuzzy)
                if pos >= 0:
                    a, b = (max(0, pos - 40),
                            min(len(tr_norm), pos + len(t) + 60))
                    snippets = ([(("…" if a else "") + tr_norm[a:b]
                                  + ("…" if b < len(tr_norm) else ""))]
                                + snippets)
                    break

        # v6.1 (P3): подсветка найденного — термы и номера строк
        terms = ([*query.text_terms, *query.q, *query.f, *query.i,
                  *query.o, *query.place, *query.uezd, *query.gubernia])
        hits = _collect_hits(
            e, terms, query.fuzzy,
            fts_line_ns.get((e["book_id"], e["page_id"]), set()))
        # v6.3.2 (F-3): пояснение, если слово не видно / совпадение частичное
        note = _match_note(query, qm, q_missing, hits)

        row = {
            "book_id": e["book_id"],
            "book": e["book"], "book_year": e["book_year"],
            "folder": e["folder"], "doc_type": e["doc_type"],
            "page_id": e["page_id"], "image_n": e["image_n"],
            "file": e["file"],
            "persons": matched_persons[:12],
            "places": sorted(set(matched_places or []))[:12],
            "years": matched_years,
            "snippets": snippets,
            "transcription": e["transcription"][:4000],
            "terms": terms[:6],
            "hits": hits,
            "match_note": note,
            "partial": bool(q_missing),
        }
        if q_missing:
            partial_rows.append(row)
        else:
            rows.append(row)
        if len(rows) >= query.max_results:
            break

    # v6.3.2 (F-2): частичные совпадения — ПОСЛЕ полных, в пределах лимита
    for r in partial_rows:
        if len(rows) >= query.max_results:
            break
        rows.append(r)

    hint = ""
    if not rows:
        hint = ("ничего не найдено — ослабь нечёткость или сократи поля"
                + ("; год ищется только по годам, найденным на самих"
                   " страницах" if query.years else ""))
    elif partial_rows:
        n_partial = sum(1 for r in rows if r.get("partial"))
        hint = (f"страниц: {len(rows)} — {len(rows) - n_partial} полных "
                f"совпадений, {n_partial} частичных (в конце списка, "
                "помечены)")
    result = {"rows": rows, "total": len(rows), "hint": hint}
    _log_search(query, result, _t0)
    return result


def _log_search(query: SearchQuery, result: dict, t0: float) -> None:
    """v6.3.1 (K-TEL-008): один event на запрос — что искали, что нашли,
    сколько это заняло. Поля запроса — как прислал UI (короткие строки).
    v6.3.2 (F-3): + частичные совпадения — калибровка AND-ранжирования.
    """
    rows = result.get("rows") or []
    _TEL.log("search",
             q=" ".join(query.q),
             f=",".join(query.f), i=",".join(query.i),
             o=",".join(query.o), place=",".join(query.place),
             uezd=",".join(query.uezd),
             gubernia=",".join(query.gubernia),
             years=list(query.years),
             text=" ".join(query.text_terms),
             fuzzy=int(query.fuzzy),
             book_ids=(list(query.book_ids)
                       if query.book_ids is not None else None),
             rows=len(rows),
             hits=sum(len(r.get("hits") or []) for r in rows),
             partial=sum(1 for r in rows if r.get("partial")),
             elapsed_ms=round((time.time() - t0) * 1000, 1))
