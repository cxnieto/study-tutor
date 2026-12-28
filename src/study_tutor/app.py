"""The local server. It only listens on this computer and only answers to its own page."""

from __future__ import annotations

import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote, unquote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from .cards import by_model
from .extract import Unreadable
from .llm import LLM, LLMError
from .store import Stale, Store

PAGE = Path(__file__).with_name("page.html")
MAX_FILE = 300_000_000
SHOWN = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
LOCAL = {"127.0.0.1", "localhost", "[::1]", "testserver"}


class Name(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class Exam(BaseModel):
    day: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class Grade(BaseModel):
    answer: str = Field(pattern="^(no|almost|yes)$")
    seen: str | None = None


class Edit(BaseModel):
    question: str | None = Field(None, max_length=500)
    answer: str | None = Field(None, max_length=3000)
    hidden: bool | None = None


class Writer:
    """Asks the model for cards in the background, one document at a time."""

    def __init__(self, store: Store, ask: Callable[[list[dict]], str]):
        self.store, self.ask = store, ask
        self.state: dict = {"running": False}
        self._lock = threading.Lock()

    def start(self, document: int) -> None:
        pages = self.store.pages(document)
        with self._lock:
            if self.state["running"]:
                raise HTTPException(409, "el modelo ya está con otro archivo")
            self.state = {"running": True, "document": document, "page": 0, "pages": len(pages)}
        threading.Thread(target=self._work, args=(document, pages), daemon=True).start()

    def _work(self, document: int, pages) -> None:
        end: dict = {"running": False, "document": document}
        try:
            one = lambda prompt: self.ask([{"role": "user", "content": prompt}])  # noqa: E731
            cards, counts = by_model(pages, one, on_page=lambda n: self.state.update(page=n))
            end |= {"added": self.store.add_cards(document, cards), "counts": counts}
        except LLMError as e:
            end["problem"] = str(e)
        except Exception as e:
            end["problem"] = f"{type(e).__name__}: {e}"
        self.state = end


def create_app(store: Store, ask: Callable[[list[dict]], str] | None = None) -> FastAPI:
    app = FastAPI(title="study-tutor", docs_url=None, redoc_url=None, openapi_url=None)
    writer = Writer(store, ask or LLM())

    @app.middleware("http")
    async def only_here(request: Request, call_next):
        """Another page open in the browser can't use this server, not even through a name that points to it."""
        host = request.headers.get("host", "").rsplit(":", 1)[0]
        origin = request.headers.get("origin")
        if host not in LOCAL or (origin and origin.split("//")[-1] != request.headers.get("host")):
            return JSONResponse({"detail": "solo desde esta computadora"}, 403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        return response

    @app.exception_handler(KeyError)
    async def missing(_: Request, e: KeyError):
        return JSONResponse({"detail": "no existe"}, 404)

    @app.exception_handler(Stale)
    async def stale(_: Request, e: Stale):
        return JSONResponse({"detail": "esa tarjeta ya estaba respondida"}, 409)

    @app.exception_handler(ValueError)
    async def wrong(_: Request, e: ValueError):
        return JSONResponse({"detail": str(e)}, 400)

    @app.get("/")
    def home() -> HTMLResponse:
        return HTMLResponse(PAGE.read_text("utf-8"))

    @app.get("/font.woff2")
    def font() -> FileResponse:
        return FileResponse(PAGE.with_name("font.woff2"), media_type="font/woff2")

    @app.get("/api/subjects")
    def subjects() -> list[dict]:
        return store.subjects()

    @app.post("/api/subjects")
    def new_subject(body: Name) -> dict:
        return {"id": store.subject(body.name)}

    @app.put("/api/subjects/{subject}/exam")
    def exam(subject: int, body: Exam) -> dict:
        store.set_exam(subject, body.day)
        return {}

    @app.delete("/api/subjects/{subject}")
    def delete(subject: int) -> dict:
        store.delete_subject(subject)
        return {}

    @app.put("/api/subjects/{subject}/files/{name}")
    async def upload(subject: int, name: str, request: Request) -> dict:
        name = Path(unquote(name).replace("\\", "/")).name
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"file{Path(name).suffix.lower()}"
            size = 0
            with path.open("wb") as f:
                async for part in request.stream():
                    size += len(part)
                    if size > MAX_FILE:
                        raise HTTPException(413, "el archivo es demasiado grande")
                    f.write(part)
            try:
                return await _in_thread(store.add, subject, path, name)
            except Unreadable as e:
                raise HTTPException(422, str(e).replace(path.name, name)) from e

    @app.get("/api/session")
    def session(subject: int | None = None) -> list[dict]:
        return store.session(subject)

    @app.post("/api/cards/{card}/review")
    def review(card: int, body: Grade) -> dict:
        return store.review(card, body.answer, body.seen)

    @app.post("/api/undo")
    def undo() -> dict:
        return {"card": store.undo()}

    @app.patch("/api/cards/{card}")
    def edit(card: int, body: Edit) -> dict:
        store.edit(card, body.question, body.answer, body.hidden)
        return {}

    @app.get("/api/search")
    def search(q: str, subject: int | None = None) -> list[dict]:
        return store.search(q, subject)

    @app.get("/api/subjects/{subject}/guide")
    def guide(subject: int) -> dict:
        return store.guide(subject)

    @app.get("/api/subjects/{subject}/anki")
    def anki(subject: int) -> Response:
        name, text = store.anki(subject)
        where = f"attachment; filename*=UTF-8''{quote(name, safe='')}.txt"
        return Response(text, media_type="text/plain; charset=utf-8", headers={"content-disposition": where})

    @app.get("/api/progress")
    def progress() -> dict:
        return store.progress()

    @app.post("/api/documents/{document}/write")
    def write(document: int) -> dict:
        writer.start(document)
        return writer.state

    @app.get("/api/writer")
    def state() -> dict:
        return writer.state

    @app.get("/api/documents/{document}/pages/{page}")
    def page(document: int, page: int) -> dict:
        found = next((p for p in store.pages(document) if p.number == page), None)
        return {"text": found.text if found else ""}

    @app.delete("/api/documents/{document}")
    def remove(document: int) -> dict:
        store.delete_document(document)
        return {}

    @app.get("/api/documents/{document}/file")
    def file(document: int):
        path = store.file(document)
        kind = SHOWN.get(path.suffix.lower())
        if not kind:
            raise HTTPException(404, "aquí solo se abren PDF e imágenes")
        return FileResponse(path, media_type=kind, content_disposition_type="inline", filename=path.name)

    return app


async def _in_thread(work, *args):
    from starlette.concurrency import run_in_threadpool

    return await run_in_threadpool(work, *args)
