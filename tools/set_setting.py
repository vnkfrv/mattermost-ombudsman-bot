"""
Изменение настройки в БД до появления админ-канала (этап 2).

  python tools/set_setting.py routing_mode '"hub_and_departments"'
  python tools/set_setting.py draft_warning_hours '[24, 44]'
Значение — JSON.
"""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ombudsman import db, settings  # noqa: E402


async def main(key: str, raw: str) -> int:
    value = json.loads(raw)
    await db.connect()
    try:
        await settings.set_value(key, value)
    finally:
        await db.close()
    print(f"{key} = {json.dumps(value, ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1], sys.argv[2])))
