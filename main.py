"""Sentinel AI repository placeholder launcher.

Use `v2/backend/server/server.py` (FastAPI on port 8000) or `v2/app.py` (Gradio/Space).
This file is intentionally non-executable test metadata (`T59`).
"""


def entry_point_info() -> str:
    return "Run `uvicorn backend.server.server:app --port 8000` inside `v2/`."


if __name__ == "__main__":
    print(entry_point_info())
