# -*- coding: utf-8 -*-
"""P0-5 (v6.1): тесты слепых зон — почему 62 PASS v5.3.2 не поймали A1/A2/A3.

  (a) ПРОВОДКА ячейки запуска: ноутбук обязан поднимать reader_kansa
      через runner.reader_module, ставить GATEWAY_PROFILES/HF_HOME в
      env сервисов и проверять reader по expect_ok (A1 + A1-env + A2-суб);
  (b) SMOKE-IMPORT каждого %%writefile-модуля как части пакета +
      статическая проверка ВСЕХ относительных импортов (ловит класс A2:
      `from .deploy.envfix` внутри _load_models_inner — импорт модуля
      проходил чисто, падала только загрузка моделей);
  (c) profile-e2e — в tests/v61/test_v61_backend.py.

Ноутбук берётся из env FSBOOKS_V6_NB, иначе новейший
kaggle/kaggle_htr_v6*.ipynb внутри пакета поставки (v6.2.9+: имя
версионировано), иначе собранный download/kaggle_htr_v6.ipynb
(раскладка песочницы). Нет файла → skip (чужая машина).
"""
from __future__ import annotations

import ast
import importlib
import json
import os
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _nb_path() -> Path:
    """Ноутбук: env FSBOOKS_V6_NB → внутри пакета поставки → раскладка
    песочницы (research/repo/fsbooks-backend → download/). Нет нигде →
    skip (чужая машина без пакета)."""
    if os.environ.get("FSBOOKS_V6_NB"):
        return Path(os.environ["FSBOOKS_V6_NB"])
    def _ver(p: Path):
        m = re.search(r"v(\d+)\.(\d+)\.(\d+)", p.name)
        return tuple(map(int, m.groups())) if m else (0, 0, 0)

    kaggle_cands = sorted(
        (REPO_ROOT / "kaggle").glob("kaggle_htr_v6*.ipynb"),
        key=_ver, reverse=True)
    cands = kaggle_cands + [
        REPO_ROOT / ".." / ".." / ".." / "download" / "kaggle_htr_v6.ipynb",
    ]
    for c in cands:
        if c.exists():
            return c
    return cands[-1]


NB = _nb_path()

pytestmark = pytest.mark.skipif(not NB.exists(),
                                reason=f"нет ноутбука: {NB}")


@pytest.fixture(scope="module")
def nb() -> dict:
    return json.loads(NB.read_text(encoding="utf-8"))


def test_notebook_structure(nb):
    """49 ячеек (v6.2.6: +acceptance; v6.3.0: +telemetry.py, +ячейки
    «Восстановление» и «9. Телеметрия»), уникальные id, версия в
    метаданных == VERSION пакета (v6.2.9: унификация версий), кэш-ключ v9."""
    from fsbooks_kaggle import VERSION
    assert len(nb["cells"]) == 49
    ids = [c.get("id") for c in nb["cells"]]
    assert len(ids) == len(set(ids))
    assert nb["metadata"].get("kaggle_htr_version") == VERSION
    init = "".join(next(c for c in nb["cells"]
                        if c.get("id") == "b39d8f10")["source"])
    assert f'VERSION = "{VERSION}"' in init
    gw = "".join(next(c for c in nb["cells"]
                      if c.get("id") == "0140c0ae")["source"])
    assert 'CACHE_KEY_VERSION = "v9"' in gw


# ───────────────────── (a) проводка ячейки запуска ─────────────────────


# ───────────────────── K-DISK (v6.1.2): раскладка диска ─────────────────

def test_notebook_kdisk_layout(nb):
    """v6.1.2 K-DISK: тяжёлое — ВНЕ квоты /kaggle/working.
    (a) ячейка models_local.py есть среди %%writefile;
    (b) живые ячейки не ссылаются на /kaggle/working/pylibs;
    (c) ячейка установки: RUNTIME=/kaggle/tmp + wheels-датасет offline;
    (d) cloudflared — из датасета fsbooks-assets, копия в RUNTIME."""
    wfs = ["".join(c["source"]) for c in nb["cells"]
           if c["cell_type"] == "code"
           and "".join(c["source"]).startswith("%%writefile")]
    assert any(w.startswith(
        "%%writefile /kaggle/working/pkg/fsbooks_kaggle/deploy/"
        "models_local.py") for w in wfs), "нет ячейки models_local.py"
    live = "\n".join(
        "".join(c["source"]) for c in nb["cells"]
        if c["cell_type"] == "code"
        and not "".join(c["source"]).startswith("%%writefile"))
    # v6.2.1 (K-RUN-1): guard-СООБЩЕНИЕ может упоминать легаси-путь
    # («легаси /kaggle/working/pylibs тоже пуст») — это текст SystemExit,
    # не запись; строки с «легаси» из проверки исключаем
    live_no_msgs = "\n".join(
        ln for ln in live.splitlines() if "легаси" not in ln)
    assert "/kaggle/working/pylibs" not in live_no_msgs, \
        "живая ячейка пишет тяжёлое в квоту working"
    install = "\n".join(
        s for s in ["".join(c["source"]) for c in nb["cells"]]
        if "RUNTIME = Path('/kaggle/tmp')" in s)
    assert install, "нет ячейки установки v6.1.2"
    assert "FSBOOKS_RUNTIME" in install
    assert "--no-index" in install and "fsbooks-wheels.json" in install
    launch = _launch_src(nb)
    assert "local_cloudflared" in launch, \
        "cloudflared не берётся из датасета"
    assert "cf = _RT / 'cloudflared'" in launch, \
        "cloudflared кладётся не в RUNTIME"

def _launch_src(nb) -> str:
    cell = next(c for c in nb["cells"] if c.get("id") == "25d94831")
    return "".join(cell["source"])


def test_launch_cell_uses_runner_dispatch(nb):
    """A1: диспетчеризация через runner.reader_module; старый тернарник
    (crnn→reader, ИНАЧЕ→reader_surya, ветки kansa НЕТ) — удалён."""
    src = _launch_src(nb)
    assert "from fsbooks_kaggle.deploy.runner import reader_module" in src
    assert "reader_mod = reader_module(cfg)" in src
    assert "fsbooks_kaggle.services.reader_surya'" not in \
        src.split("env_base = dict(os.environ)")[0]
    # семантика: построим cfg как ячейка и проверим диспетчеризацию
    sys.path.insert(0, str(REPO_ROOT))
    from fsbooks_kaggle.deploy.runner import reader_module
    for cfg in ({"reader": {"engine": "kansa"}}, {"reader": {}}, {}):
        assert reader_module(cfg) == "fsbooks_kaggle.services.reader_kansa"


def test_launch_cell_env_gateway_profiles_and_hf_home(nb):
    """A1-env: env_base содержит GATEWAY_PROFILES (иначе шлюз живёт с
    PROFILES={}) и HF_HOME + FSBOOKS_RUNTIME (v6.1.2 K-DISK: кэш
    transient в /kaggle/tmp, рантайм согласован с ядром явно)."""
    src = _launch_src(nb)
    assert "'GATEWAY_PROFILES': json.dumps(_PROFILES" in src
    assert "'HF_HOME': str(_RT / 'hf_cache')" in src
    assert "'FSBOOKS_RUNTIME': str(_RT)" in src  # v6.1.3+: str для Popen
    # семантика: то, что уйдёт в env шлюза, реально содержит исповедку
    sys.path.insert(0, str(REPO_ROOT))
    from fsbooks_kaggle.config import PROFILES
    s = json.dumps(PROFILES, ensure_ascii=False)
    assert "исповедка" in s and "age_prev" in s


def test_launch_cell_reader_expect_ok(nb):
    """A2-суб: reader в wait_all имеет expect_ok — упавший (ready=true,
    ok=false) ридер больше не рисует ложный ✓."""
    src = _launch_src(nb)
    reader_spec = src.split("specs = [")[1].split("]")[0]
    assert "'name': 'reader'" in reader_spec
    assert "'expect_ok': True" in reader_spec


# ───────────────────── (b) smoke-import всех модулей ─────────────────────

@pytest.fixture(scope="module")
def extracted(nb, tmp_path_factory):
    """Извлечь %%writefile-модули в дерево пакета и импортировать."""
    pkg_root = tmp_path_factory.mktemp("pkg")
    (pkg_root / "fsbooks_kaggle").mkdir()
    (pkg_root / "fsbooks_kaggle" / "__init__.py").write_text(
        "", encoding="utf-8")
    modules: list[tuple[str, Path]] = []
    for cell in nb["cells"]:
        if cell["cell_type"] != "code":
            continue
        src = "".join(cell["source"])
        if not src.startswith("%%writefile"):
            continue
        target = src.splitlines()[0][len("%%writefile"):].strip()
        rel = target.replace("/kaggle/working/pkg/", "")
        out = pkg_root / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        body = src.split("\n", 1)[1]
        if not body.endswith("\n"):
            body += "\n"
        out.write_text(body, encoding="utf-8")
        mod_name = rel[:-3].replace("/", ".")
        if mod_name.endswith(".__init__"):
            mod_name = mod_name[: -len(".__init__")]
        modules.append((mod_name, out))
    # реальный __init__ из ячейки (с VERSION) перезапишет заглушку
    return pkg_root, modules


def test_all_modules_importable(nb, extracted):
    """Каждый %%writefile-модуль ноутбука импортируется как часть пакета
    (без torch — тяжёлые зависимости в этих модулях ленивые).
    v6.1.2: 24 модуля (+models_local); v6.2.1: 25 (+runtime_env);
    v6.2.6: 26 (+deploy/acceptance.py); v6.3.0: 27 (+services/telemetry.py
    — K-TEL тихая телеметрия)."""
    pkg_root, modules = extracted
    assert len(modules) == 27
    sys.path.insert(0, str(pkg_root))
    try:
        for name, _path in modules:
            mod = importlib.import_module(name)
            assert mod is not None, name
    finally:
        sys.path.remove(str(pkg_root))


def test_relative_imports_resolve(nb, extracted):
    """Класс A2: ВСЕ относительные импорты (включая ВНУТРИ функций —
    `from .deploy.envfix` в _load_models_inner падал только при загрузке
    моделей) обязаны резолвиться в существующие модули пакета."""
    pkg_root, modules = extracted
    bad = []
    for mod_name, path in modules:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        # пакет модуля: fsbooks_kaggle.services.reader_kansa →
        # [fsbooks_kaggle, fsbooks_kaggle.services]
        parts = mod_name.split(".")
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level:
                base = parts[:-node.level] if node.level <= len(parts) else []
                if node.level > len(parts) - 1:
                    bad.append((rel, f"level={node.level} выше пакета",
                                node.module))
                    continue
                target = ".".join(base + ([node.module]
                                          if node.module else []))
                target_file = pkg_root / Path(
                    *target.split(".")).with_suffix(".py")
                target_pkg_init = pkg_root / Path(
                    *target.split(".")) / "__init__.py"
                if not (target_file.exists() or target_pkg_init.exists()):
                    bad.append((mod_name,
                                f"from {'.' * node.level}{node.module}",
                                "модуля нет в пакете"))
    assert not bad, f"битые относительные импорты: {bad}"


def test_reader_kansa_health_fail_loud(extracted):
    """A2-суб: /health упавшего ридера — ok=False (раньше ok совпадал
    с ready, и обёртка ставила ready=True при исключении)."""
    pkg_root, _modules = extracted
    sys.path.insert(0, str(pkg_root))
    try:
        rk = importlib.import_module("fsbooks_kaggle.services.reader_kansa")
        rk.STATE.ready = False
        rk.STATE.error = "ModuleNotFoundError: тест"
        h = rk.health()
        assert h["ok"] is False and h["ready"] is False
        rk.STATE.ready = True
        h = rk.health()
        assert h["ok"] is False         # error непуст → ok False
        rk.STATE.error = ""
        h = rk.health()
        assert h["ok"] is True and h["ready"] is True
    finally:
        sys.path.remove(str(pkg_root))


# ──────────── v6.1.2 (фикс 2026-11-14): порядок ячеек ────────────────────

def test_cells_guard_out_of_order(nb):
    """Отчёт пользователя: «ModuleNotFoundError: No module named
    'fsbooks_kaggle'» в ячейке конфига — ячейка выполнена раньше
    %%writefile-блока раздела 2 (выборочный запуск / Run All оборвался
    на установке). Живые ячейки, которым нужны pkg или pylibs, обязаны
    честно объяснить (SystemExit с инструкцией Run All), а не падать
    криптично."""
    guarded = 0
    for c in nb["cells"]:
        if c["cell_type"] != "code":
            continue
        s = "".join(c["source"])
        if s.startswith("%%writefile"):
            continue
        is_cfg = "from fsbooks_kaggle.config import load_cfg" in s
        is_launch = "spawn('reader'" in s
        is_smoke = s.startswith("# ── 4. Smoke")
        if not (is_cfg or is_launch or is_smoke):
            continue
        # guard пакета: файл-маркер + честное сообщение
        assert "pkg/fsbooks_kaggle/__init__.py" in s, \
            f"нет pkg-guard в {'конфиге' if is_cfg else 'запуске/smoke'}"
        assert "raise SystemExit" in s and "Run All" in s, \
            "guard без инструкции Run All"
        guarded += 1
        # конфигу pylibs не нужен (config.py — stdlib); запуску и smoke —
        # нужен: там второй guard на _sites (рестарт сессии чистит
        # /kaggle/tmp)
        if is_launch or is_smoke:
            # v6.2.1 (K-RUN-1): guard рантайпа — резолвер (самолечение
            # при рестарте), а не ручная проверка _sites
            assert "resolve_runtime" in s, \
                "нет runtime-резолвера (K-RUN-1)"
            assert "if _RT is None:" in s, "нет guard на пустой резолвер"
    assert guarded == 3, f"guard'ы найдены в {guarded} ячейках из 3"
