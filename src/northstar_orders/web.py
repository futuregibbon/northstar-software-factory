"""Serve the built dashboard and authenticated API from one HTTPS listener."""

from contextlib import asynccontextmanager
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from northstar_orders.main import create_app


def create_web_app() -> FastAPI:
    directory = Path(os.environ.get("NORTHSTAR_WEB_DIST", ""))
    if not directory.is_absolute() or not (directory / "index.html").is_file():
        raise RuntimeError("NORTHSTAR_WEB_DIST must point to an absolute React build directory")

    api = create_app()

    @asynccontextmanager
    async def lifespan(_web: FastAPI):
        # ASGI only starts the outer app. Run the mounted API's startup checks here.
        async with api.router.lifespan_context(api):
            yield

    web = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    web.mount("/api", api)
    web.mount("/", StaticFiles(directory=directory, html=True))
    return web
