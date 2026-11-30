"""Start file for a Hugging Face Space (Gradio SDK, free).

The Space runs this file: it applies the database migrations, then serves the
FastAPI app on port 7860 (the Space's port). Gradio itself is not used.
"""

import os
import subprocess
import sys

import uvicorn

# Bring the database up to date (the same as `alembic upgrade head`).
subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)

from app.main import app  # noqa: E402  (after the migrations)


@app.get("/", include_in_schema=False)
def space_home() -> dict:
    """The Space's own page: shows that the API is running."""
    return {"app": "Exam Assistant API", "health": "/api/health"}


uvicorn.run(
    app,
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "7860")),
    proxy_headers=True,
    forwarded_allow_ips="*",
)
