"""DownloadJob — докачка книги. FS-BUG-014 FIXED (POLICY-CHANGE-5).

Ключевое отличие от app/downloader.py:
  • m = storage.load() один раз в run();
  • _fetch_one(m, ...) обновляет m["images"] (тот же dict) и сохраняет;
  • финальный подсчёт ok_all/broken идёт по СВЕЖЕМУ m["images"];
  • message = "скачано полностью: 3/3" (было "0/3").

Остальное поведение 1:1 с characterization tests/integration/test_download_job.py.
"""
from __future__ import annotations

import hashlib
import io
import logging
import re
import threading
import time
from pathlib import Path

from PIL import Image

from fsbooks.ports.fs import (
    CookieExpired,
    FSClientProtocol,
    FSError,
    SeriesBan,
    TokenExpired,
)
from fsbooks.ports.storage import ManifestStorage

log = logging.getLogger("fsbooks.download")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


_RANGE_RE = re.compile(r"^(\d+)\s*-\s*(\d+)$")


def parse_image_range(s: str) -> tuple[int, int] | None:
    """Problem 2 (п.4): диапазон номеров образов для скачивания.

    "" / "все" / "всё" -> None (книга целиком)
    "20-100" -> (20, 100); "5" -> (5, 5)
    ValueError — на мусоре (caller покажет 400).
    """
    t = str(s or "").strip().lower()
    if not t or t in ("все", "всё", "all", "*"):
        return None
    m = _RANGE_RE.match(t)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        if lo < 1 or hi < lo:
            raise ValueError(f"диапазон {lo}–{hi} не умеет: начало ≥ 1, "
                             "конец не меньше начала")
        return (lo, hi)
    if t.isdigit():
        n = int(t)
        if n < 1:
            raise ValueError("номер образа начинается с 1")
        return (n, n)
    raise ValueError(f"«{s.strip()}» не похоже на диапазон (пиши 20-100 или 5)")


class DownloadJob(threading.Thread):
    """Докачка книги в фоне. status — dict для веб-интерфейса."""

    def __init__(self, book_dir: Path, client: FSClientProtocol, cfg: dict,
                 stop: threading.Event, storage: ManifestStorage,
                 image_range: tuple[int, int] | None = None):
        super().__init__(daemon=True)
        self.book_dir = Path(book_dir)
        self.client = client
        self.cfg = cfg
        self.stop = stop
        self.storage = storage
        # Problem 2 (п.4): качать только номера в диапазоне (None = всё)
        self.image_range = image_range
        self.status: dict = {
            "state": "running", "n": 0, "count": 0, "done": 0,
            "broken": 0, "message": "", "log": [],
        }
        self._lock = threading.Lock()

    def _set(self, **kw) -> None:
        with self._lock:
            self.status.update(kw)

    def _say(self, msg: str) -> None:
        log.info("[%s] %s", self.book_dir.name, msg)
        with self._lock:
            self.status["log"] = (self.status["log"] + [msg])[-30:]

    def run(self) -> None:  # noqa: C901
        fcfg = self.cfg.get("fs", {})
        dcfg = self.cfg.get("downloader", {})
        pause_page = float(fcfg.get("pause_page", 1.5))
        pause_every = int(fcfg.get("pause_every", 10))
        pause_group = float(fcfg.get("pause_group", 8.0))
        ban_pause_min = float(fcfg.get("ban_pause_min", 12))
        retries = int(dcfg.get("retries", 3))
        min_bytes = int(dcfg.get("min_image_bytes", 20000))
        verify_sha = bool(dcfg.get("verify_sha_on_resume", True))

        try:
            m = self.storage.load(self.book_dir)
        except Exception as e:
            self._set(state="error", message=f"manifest.json не читается: {e}")
            return

        try:
            # 0. новый формат (ноябрь 2026): wc пуст, но в манифесте есть ark —
            #    резолвим контекст через бета-API (duck-typing: старые фейки
            #    клиента без resolve_ark просто не попадут в эту ветку).
            #    KOHA/olib-книги (fs_mode=film) и grid-группы (fs_mode=group)
            #    уже разрешены — границы знает list_book_images.
            if (not m.get("wc") and m.get("ark")
                    and m.get("fs_mode") not in ("film", "group")):
                resolver = getattr(self.client, "resolve_ark", None)
                if not callable(resolver):
                    raise FSError("книга из новой ссылки FS (без wc), а клиент "
                                  "не умеет её разрешать — обнови бекенд")
                self._say("разбираю новую ссылку FamilySearch (ark)…")
                # v6.3.3 (FIX-C): groupId из исходной ссылки — тоже в
                # резолвер (книга = группа просмотрщика, а не раздел арка)
                r = resolver(m["ark"], str(m.get("cc", "")),
                             cat=str(m.get("fs_cat", "") or ""),
                             group_id=str(m.get("fs_group_id", "") or ""))
                if not r.get("ok"):
                    raise FSError(str(r.get("error", "ark не разрешался"))[:300])
                m["wc"] = r.get("wc") or ""
                m["cc"] = str(r.get("cc") or m.get("cc") or "")
                if r.get("book_title"):
                    m["fs_book_title"] = r["book_title"]
                if r.get("mode") == "film":
                    m["fs_mode"] = "film"
                    m["fs_film_dgs"] = r.get("film_dgs", "")
                self.storage.save(self.book_dir, m)
                self._say("книга найдена: "
                          + (r.get("book_title") or r.get("wc")
                             or ("фильм " + str(r.get("film_dgs", "")))))

            # 1. ПОЛНЫЙ список образов книги — все арк-партии вейпоинта,
            #    а не только первая из ~60 (баг «60/60 при 123», 2026-11-11).
            #    Модель: фильм (DAS /children) + границы книги по вейпоинту;
            #    скачивание — по apid, без бета-токена.
            if not m.get("images_list"):
                enumerator = getattr(self.client, "list_book_images", None)
                if not callable(enumerator):
                    raise FSError("клиент не умеет собирать полный список "
                                  "образов книги — обнови бекенд")
                self._say("собираю полный список образов книги "
                          "(все партии вейпоинта)…")
                info = enumerator(
                    m.get("wc", ""), m.get("cc", ""),
                    ark=m.get("ark", "") or "",
                    arks=m.get("arks") or None,
                    stop=lambda: self.stop.is_set(),
                    group_id=str(m.get("fs_group_id", "") or ""),
                    cat=str(m.get("fs_cat", "") or ""))
                entries = info.get("entries") or []
                if not entries:
                    raise FSError("FamilySearch не отдал ни одного образа "
                                  "для этой книги")
                m["images_list"] = entries
                m["image_count"] = len(entries)
                m["fs_mode"] = info.get("mode", "waypoint")
                m["fs_film"] = info.get("film") or {}
                if info.get("book_title"):
                    m["fs_book_title"] = info["book_title"]
                # арки партий оставляем как справочку (совместимость со
                # старым UI/чеками); скачивание теперь идёт по apid
                if not m.get("arks"):
                    m["arks"] = [""] * len(entries)
                self.storage.save(self.book_dir, m)
                film = info.get("film") or {}
                self._say(f"книга: {len(entries)} образов "
                          f"(фильм {film.get('dgs', '?')} "
                          f"[{film.get('lo', '?')}..{film.get('hi', '?')}])")
            count = len(m["images_list"])
            self._set(count=count)

            images = m.setdefault("images", {})
            images_dir = self.book_dir / "images"
            images_dir.mkdir(exist_ok=True)

            # 2. проверка уже скачанного (+ диапазон, Problem 2 п.4)
            todo: list[int] = []
            for n in range(1, count + 1):
                if self.image_range and not (self.image_range[0] <= n
                                             <= self.image_range[1]):
                    continue
                rec = images.get(str(n))
                fname = images_dir / f"{n:04d}.jpg"
                ok = False
                if rec and rec.get("status") == "ok" and fname.exists():
                    if verify_sha:
                        ok = (fname.stat().st_size >= min_bytes
                              and sha256_file(fname) == rec.get("sha256"))
                    else:
                        ok = fname.stat().st_size >= min_bytes
                if not ok:
                    todo.append(n)
            self._set(n=count - len(todo))
            if not todo:
                if self.image_range:
                    self._set(state="done",
                              message=f"диапазон {self.image_range[0]}–"
                                      f"{self.image_range[1]}: всё уже скачано")
                else:
                    self._set(state="done", message="всё уже скачано")
                self._say("докачивать нечего — все образы на месте")
                return
            rng_note = (f" (диапазон {self.image_range[0]}–{self.image_range[1]})"
                        if self.image_range else "")
            self._say(f"к докачке: {len(todo)} образов "
                      f"({todo[0]}…{todo[-1]} из {count}){rng_note}")

            # 3. скачивание (по apid — работает и для образов вне арк-партий)
            fetch = getattr(self.client, "download_image_by_apid", None)
            if not callable(fetch):
                raise FSError("клиент не умеет качать по apid — обнови бекенд")
            done = 0
            for i, n in enumerate(todo, 1):
                if self.stop.is_set():
                    self._set(state="stopped",
                              message="остановлено пользователем")
                    return
                apid = m["images_list"][n - 1].get("apid", "")
                fname = images_dir / f"{n:04d}.jpg"
                err = self._fetch_one(m, apid, n, fname, min_bytes,
                                      retries, ban_pause_min)
                if err is None:
                    done += 1
                    self._set(n=count - len(todo) + i, done=done)
                elif err == "stopped":
                    self._set(state="stopped",
                              message="остановлено пользователем")
                    return
                elif err == "broken":
                    self._set(broken=self.status.get("broken", 0) + 1)
                elif err == "ban":
                    self._set(state="error",
                              message="бан серии (errorCode 15): подожди "
                                      "10–15 минут и нажми «Докачать» снова")
                    return
                elif err in ("cookie", "token"):
                    self._set(state=f"needs_{err}",
                              message="учётные данные протухли — обнови "
                                      "куку/токен во вкладке «Книги» и нажми "
                                      "«Докачать»")
                    return
                # FIX-9 (аудит 2026-11-07): пауза реагирует на «Стоп»
                # (stop.wait вместо time.sleep) и не спит после последнего
                # образа (до 8 с бессмысленной задержки завершения).
                if i < len(todo):
                    pause = pause_group if i % pause_every == 0 else pause_page
                    if self.stop.wait(timeout=pause):
                        self._set(state="stopped",
                                  message="остановлено пользователем")
                        return

            # 4. итог — по СВЕЖЕМУ images (FS-BUG-014 FIX)
            if self.image_range:
                lo, hi = self.image_range
                ok_rng = sum(1 for k, r in images.items()
                             if r.get("status") == "ok" and lo <= int(k) <= hi)
                broken_rng = sum(1 for k, r in images.items()
                                 if r.get("status") == "broken"
                                 and lo <= int(k) <= hi)
                if broken_rng:
                    self._set(state="done",
                              message=f"диапазон {lo}–{hi}: скачано {ok_rng}/"
                                      f"{hi - lo + 1}, битых: {broken_rng} — "
                                      "«Докачать» переберёт их ещё раз")
                else:
                    self._set(state="done",
                              message=f"диапазон {lo}–{hi}: скачано полностью "
                                      f"{ok_rng}/{hi - lo + 1} образов")
                self._say("завершено")
                return
            broken = sum(1 for r in images.values()
                         if r.get("status") == "broken")
            ok_all = sum(1 for r in images.values()
                         if r.get("status") == "ok")
            if broken:
                self._set(state="done",
                          message=f"скачано {ok_all}/{count}, битых: {broken}"
                                  " — «Докачать» переберёт их ещё раз")
            else:
                self._set(state="done",
                          message=f"скачано полностью: {ok_all}/{count}")
            self._say("завершено")
        except CookieExpired as e:
            self._set(state="needs_cookie", message=str(e))
        except TokenExpired as e:
            self._set(state="needs_token", message=str(e))
        except Exception as e:
            log.exception("download failed")
            self._set(state="error", message=str(e)[:300])

    def _fetch_one(self, m: dict, apid: str, n: int, fname: Path,
                   min_bytes: int, retries: int,
                   ban_pause_min: float) -> None | str:
        """Скачать один образ по DAS-apid. Обновляет m["images"] (тот же
        dict, что в run())."""
        fetch = self.client.download_image_by_apid
        images = m.setdefault("images", {})
        last_err: Exception | None = None
        for attempt in range(1, retries + 1):
            if self.stop.is_set():
                return "stopped"
            try:
                data = fetch(apid)
                if len(data) < min_bytes:
                    raise ValueError(
                        f"мелкий файл ({len(data)} байт) — битый")
                img = Image.open(io.BytesIO(data))
                img.load()
                fname.write_bytes(data)
                images[str(n)] = {
                    "file": f"images/{fname.name}",
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "size": len(data), "status": "ok",
                }
                self.storage.save(self.book_dir, m)
                self._say(f"образ {n}: ok ({len(data) // 1024} КБ)")
                return None
            except CookieExpired:
                return "cookie"
            except TokenExpired:
                return "token"
            except SeriesBan as e:
                self._say(f"образ {n}: бан серии — пауза "
                          f"{ban_pause_min:.0f} мин … {e}")
                # P1-003: stop должен работать во время паузы
                if self.stop.wait(timeout=ban_pause_min * 60):
                    return "stopped"
                try:
                    data = fetch(apid)
                    if len(data) < min_bytes:
                        raise ValueError(
                            f"мелкий файл после паузы ({len(data)} байт) — битый")
                    img = Image.open(io.BytesIO(data))
                    img.load()
                    fname.write_bytes(data)
                    images[str(n)] = {
                        "file": f"images/{fname.name}",
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "size": len(data), "status": "ok",
                    }
                    self.storage.save(self.book_dir, m)
                    self._say(f"образ {n}: ok после паузы")
                    return None
                except SeriesBan:
                    return "ban"
                except CookieExpired:
                    return "cookie"
                except TokenExpired:
                    return "token"
                except Exception as e2:
                    last_err = e2
            except Exception as e:
                last_err = e
                if attempt < retries:
                    time.sleep(3 * attempt)
        images[str(n)] = {
            "file": f"images/{fname.name}", "sha256": "",
            "size": 0, "status": "broken",
            "error": str(last_err)[:200],
        }
        self.storage.save(self.book_dir, m)
        self._say(f"образ {n}: БИТЫЙ после {retries} попыток — {last_err}")
        return "broken"