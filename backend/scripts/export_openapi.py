"""Write the OpenAPI document to backend/openapi.json (consumed by the frontend codegen).

CI regenerates it and fails if the committed file is stale.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from app.core.config import Settings
from app.main import create_app


def main() -> None:
    app = create_app(Settings(environment="development", log_level="WARNING"))
    out = Path(__file__).resolve().parents[1] / "openapi.json"
    out.write_text(json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    sys.stdout.write(f"wrote {out}\n")


if __name__ == "__main__":
    main()
