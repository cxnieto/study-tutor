from __future__ import annotations

import argparse
import os
import sys
import threading
import webbrowser
from pathlib import Path

from .extract import KINDS, Unreadable
from .store import Store

MATERIAL = {"material de clase", "class material", "temario"}


def data_folder() -> Path:
    if chosen := os.environ.get("STUDY_TUTOR_DATA"):
        return Path(chosen)
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_DATA_HOME")
    return Path(base or Path.home() / ".local" / "share") / "study-tutor"


def courses(folder: Path) -> dict[str, list[Path]]:
    """If the folder has courses with a folder for the class material, each one is a subject. If not, it is one."""
    material = [f for f in folder.rglob("*") if f.is_dir() and f.name.lower() in MATERIAL]
    found = {f.parent.name if f != folder else f.name: f for f in material} or {folder.name: folder}
    return {
        name: sorted(p for p in f.rglob("*") if p.suffix.lower() in KINDS and not p.name.startswith(("~$", ".")))
        for name, f in found.items()
    }


def bring(store: Store, folder: Path, subject: str | None) -> int:
    found = courses(folder)
    if subject:
        found = {subject: sorted({p for files in found.values() for p in files})}
    for name, files in found.items():
        if not files:
            continue
        print(name)
        number = store.subject(name)
        for path in files:
            try:
                r = store.add(number, path)
                print(f"  {path.name}: " + ("ya estaba" if r["repeated"] else f"{r['cards']} tarjetas"))
            except (Unreadable, OSError) as e:
                print(f"  no se leyó: {e}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="study-tutor", description="Estudia con los archivos de tus clases.")
    parser.add_argument("folder", nargs="?", type=Path, help="agrega los archivos de esta carpeta y termina")
    parser.add_argument("--subject", help="pone todos en una sola materia")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--no-browser", action="store_true")
    ns = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    store = Store(data_folder())
    try:
        if ns.folder:
            if not ns.folder.is_dir():
                print(f"{ns.folder} no es una carpeta", file=sys.stderr)
                return 2
            return bring(store, ns.folder.resolve(), ns.subject)
        import uvicorn

        from .app import create_app

        print(f"Abierto en http://127.0.0.1:{ns.port} · tus datos están en {data_folder()} · Ctrl+C para cerrar")
        if not ns.no_browser:
            threading.Timer(1, webbrowser.open, [f"http://127.0.0.1:{ns.port}"]).start()
        uvicorn.run(create_app(store), host="127.0.0.1", port=ns.port, log_level="warning")
        return 0
    finally:
        store.close()
