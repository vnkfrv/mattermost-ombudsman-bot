"""Запуск тестов параллельно: класс (большой — частями) идёт отдельным процессом со своей базой.

  python tests/parallel.py [модуль или модуль.Класс …]      JOBS=6 — число процессов
"""

import os
import re
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


PART = 6  # тестов в одном процессе


def classes(suite) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            for name, ids in classes(item).items():
                out.setdefault(name, []).extend(ids)
        elif isinstance(item, unittest.loader._FailedTest):  # модуль или имя не загрузились
            out.setdefault(item._testMethodName, []).append(item._testMethodName)
        else:
            out.setdefault(f"{type(item).__module__}.{type(item).__qualname__}", []).append(item.id())
    return out


def run(ids: list[str]) -> tuple[list[str], int, str]:
    p = subprocess.run([sys.executable, "-B", "-m", "unittest", *ids], cwd=ROOT, capture_output=True, text=True)
    return ids, p.returncode, p.stderr


def main() -> int:
    loader = unittest.defaultTestLoader
    names = [f"tests.{a}" if not a.startswith("tests.") else a for a in sys.argv[1:]]
    suite = loader.loadTestsFromNames(names) if names else loader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))
    parts = [ids[i:i + PART] for ids in classes(suite).values() for i in range(0, len(ids), PART)]
    expected, started, failed, total = sum(map(len, parts)), time.monotonic(), 0, 0
    with ThreadPoolExecutor(int(os.getenv("JOBS", "6"))) as pool:
        for ids, code, err in pool.map(run, sorted(parts, key=len, reverse=True)):
            count = int((re.search(r"Ran (\d+) test", err) or [0, 0])[1])
            total += count
            print(f"{'ok  ' if code == 0 else 'FAIL'} {ids[0].rsplit('.', 1)[0]} ({count})")
            if code:
                failed += 1
                print(err)
    print(f"Тестов: {total}, частей: {len(parts)}, с ошибками: {failed}, {time.monotonic() - started:.0f} с")
    if total != expected:
        print(f"Не все тесты выполнены: ожидалось {expected}")
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
