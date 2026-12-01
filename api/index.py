"""Vercel Python ASGI Serverless Entrypoint — tự động expose FastAPI app cho toàn bộ route /api/*."""

from api.main import app

__all__ = ["app"]
