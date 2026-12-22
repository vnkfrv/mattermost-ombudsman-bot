"""
Загрузка каталога (книга по шаблону 14) в БД. На этапе 2 то же делает меню «Классификатор».

  python tools/load_catalog.py <книга.xlsx>            — предпросмотр изменений и загрузка
  python tools/load_catalog.py <книга.xlsx> --check    — только предпросмотр, без загрузки
Ошибки импорта печатаются по строкам; при ошибках ничего не меняется.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ombudsman import catalog, db  # noqa: E402


async def main(path: str, check: bool = False) -> int:
    data = Path(path).read_bytes()
    try:
        cat = catalog.parse(data)
    except catalog.CatalogError as e:
        print("Каталог не загружен:")
        for err in e.errors:
            print(" •", err)
        return 1
    await db.connect()
    try:
        async with db.pool().acquire() as conn:
            latest = await catalog.latest_version(conn)
            found = catalog.changes(latest and latest[1], cat.snapshot())
            print(f"Затронуто типов и регламентов: {len(found)}")
            for line in found if latest else []:
                print(" •", line)
            if check:
                return 0
            version = await catalog.apply(conn, cat, Path(path).name)
    finally:
        await db.close()
    print(f"Загружено: типов {len(cat.types)}, вопросов {len(cat.questions)}, регламентов {len(cat.regulations)}. "
          f"Версия каталога {version}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1], check="--check" in sys.argv[2:])))
