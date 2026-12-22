"""Vercel entrypoint. Vercel's FastAPI preset looks for a top-level `app` in index.py at the
project root and sends every request to it, with the original path.
Locally, keep using `uvicorn api.main:app`."""

from api.main import app  # noqa: F401
