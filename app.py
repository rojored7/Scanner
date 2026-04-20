from __future__ import annotations

import os
import re
import threading
import uuid
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.requests import Request

from scan_core import (
    DEFAULT_EXCLUDE_CONTAINS,
    DEFAULT_EXCLUDE_NAMES,
    ScanCancelled,
    SnapshotRenderer,
    StorageScanner,
    default_scan_paths,
    environment_map,
)

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"

app = FastAPI(title="Storage Audit Live", version="2.3.0")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
renderer = SnapshotRenderer(OUTPUT_DIR)


def full_scan_paths() -> List[str]:
    env = environment_map()
    if os.name == "nt":
        system_drive = env.get("SystemDrive") or os.environ.get("SystemDrive") or "C:"
        if re.fullmatch(r"[A-Za-z]:", system_drive):
            return [system_drive + "\\"]
        return [system_drive]
    return ["/"]


def normalize_requested_paths(raw_paths: List[str]) -> List[str]:
    normalized: List[str] = []
    seen: set[str] = set()

    for raw in raw_paths:
        item = raw.strip().strip('"').strip("'")
        if not item:
            continue

        if os.name == "nt":
            item = item.replace("/", "\\")
            if re.fullmatch(r"[A-Za-z]:", item):
                item += "\\"
        elif item != "/":
            item = item.rstrip("/")

        key = os.path.normcase(os.path.normpath(item))
        if key in seen:
            continue
        seen.add(key)
        normalized.append(item)

    return normalized


class ScanRequest(BaseModel):
    paths: List[str] = Field(default_factory=list)
    exclude_names: List[str] = Field(default_factory=lambda: sorted(DEFAULT_EXCLUDE_NAMES))
    exclude_contains: List[str] = Field(default_factory=lambda: list(DEFAULT_EXCLUDE_CONTAINS))
    top_n: int = 25
    follow_symlinks: bool = False


class ScanManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._cancel_event = threading.Event()
        self._status: Dict[str, Any] = self._base_status()

    def _base_status(self) -> Dict[str, Any]:
        return {
            "scan_id": None,
            "status": "idle",
            "message": "Aún no hay un escaneo en ejecución.",
            "started_at": None,
            "ended_at": None,
            "elapsed_seconds": 0.0,
            "current_root_index": 0,
            "roots_total": 0,
            "current_root": "",
            "current_path": "",
            "scanned_files": 0,
            "scanned_directories": 0,
            "scanned_bytes": 0,
            "skipped_count": 0,
            "paths_requested": [],
            "report_ready": False,
            "report_summary": None,
            "error": None,
            "output_json": str(OUTPUT_DIR / "latest_report.json"),
            "output_html": str(OUTPUT_DIR / "latest_report.html"),
        }

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            data = dict(self._status)
        started_at = data.get("started_at")
        if started_at and data["status"] == "running":
            started = datetime.fromisoformat(started_at)
            data["elapsed_seconds"] = round((datetime.now() - started).total_seconds(), 1)
        return data

    def report(self) -> Optional[dict]:
        with self._lock:
            return self._status.get("report")

    def start(self, payload: ScanRequest) -> Dict[str, Any]:
        paths = normalize_requested_paths(payload.paths)
        if not paths:
            paths = default_scan_paths()
        if not paths:
            raise HTTPException(status_code=400, detail="No se encontraron rutas válidas para escanear.")

        with self._lock:
            if self._status["status"] == "running":
                raise HTTPException(status_code=409, detail="Ya hay un escaneo en ejecución.")
            self._cancel_event = threading.Event()
            scan_id = str(uuid.uuid4())
            self._status = self._base_status()
            self._status.update(
                {
                    "scan_id": scan_id,
                    "status": "running",
                    "message": "Escaneo en ejecución.",
                    "started_at": datetime.now().isoformat(timespec="seconds"),
                    "paths_requested": paths,
                    "roots_total": len(paths),
                    "report": None,
                }
            )

            self._thread = threading.Thread(
                target=self._run_scan,
                args=(scan_id, payload, paths),
                daemon=True,
            )
            self._thread.start()
            return dict(self._status)

    def cancel(self) -> Dict[str, Any]:
        with self._lock:
            if self._status["status"] != "running":
                return dict(self._status)
            self._cancel_event.set()
            self._status["message"] = "Cancelando escaneo..."
            return dict(self._status)

    def _update_progress(self, scan_id: str, progress: dict) -> None:
        with self._lock:
            if self._status.get("scan_id") != scan_id:
                return
            self._status.update(progress)
            self._status["message"] = "Escaneo en ejecución."

    def _run_scan(self, scan_id: str, payload: ScanRequest, paths: List[str]) -> None:
        try:
            scanner = StorageScanner(
                include_paths=paths,
                exclude_names=payload.exclude_names,
                exclude_contains=payload.exclude_contains,
                top_n=payload.top_n,
                follow_symlinks=payload.follow_symlinks,
                progress_callback=lambda data: self._update_progress(scan_id, data),
                cancel_event=self._cancel_event,
            )
            report = scanner.build_report()
            renderer.write_json(report)
            renderer.write_html(report)
            summary = {
                "total_size_human": report["total_size_human"],
                "total_files": report["total_files"],
                "total_directories": report["total_directories"],
                "duration_seconds": report["duration_seconds"],
                "roots_scanned_count": report["roots_scanned_count"],
            }
            with self._lock:
                if self._status.get("scan_id") != scan_id:
                    return
                self._status.update(
                    {
                        "status": "completed",
                        "message": "Escaneo finalizado.",
                        "ended_at": datetime.now().isoformat(timespec="seconds"),
                        "report_ready": True,
                        "report_summary": summary,
                        "report": report,
                        "current_path": "",
                    }
                )
        except ScanCancelled:
            with self._lock:
                if self._status.get("scan_id") != scan_id:
                    return
                self._status.update(
                    {
                        "status": "cancelled",
                        "message": "Escaneo cancelado por el usuario.",
                        "ended_at": datetime.now().isoformat(timespec="seconds"),
                        "current_path": "",
                    }
                )
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                if self._status.get("scan_id") != scan_id:
                    return
                self._status.update(
                    {
                        "status": "error",
                        "message": "El escaneo falló.",
                        "error": f"{exc.__class__.__name__}: {exc}",
                        "ended_at": datetime.now().isoformat(timespec="seconds"),
                        "current_path": "",
                    }
                )


manager = ScanManager()


@app.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "default_paths": default_scan_paths(),
            "full_scan_paths": full_scan_paths(),
            "default_exclude_names": sorted(DEFAULT_EXCLUDE_NAMES),
            "default_exclude_contains": list(DEFAULT_EXCLUDE_CONTAINS),
            "environment": environment_map(),
        },
    )


@app.get("/api/defaults")
def defaults() -> JSONResponse:
    return JSONResponse(
        {
            "paths": default_scan_paths(),
            "full_scan_paths": full_scan_paths(),
            "exclude_names": sorted(DEFAULT_EXCLUDE_NAMES),
            "exclude_contains": list(DEFAULT_EXCLUDE_CONTAINS),
            "exclude_contains_full": [],
        }
    )


@app.post("/api/scan/start")
def start_scan(payload: ScanRequest) -> JSONResponse:
    status = manager.start(payload)
    return JSONResponse(status)


@app.post("/api/scan/cancel")
def cancel_scan() -> JSONResponse:
    status = manager.cancel()
    return JSONResponse(status)


@app.get("/api/scan/status")
def scan_status() -> JSONResponse:
    return JSONResponse(manager.snapshot())


@app.get("/api/scan/report")
def scan_report() -> JSONResponse:
    report = manager.report()
    if not report:
        raise HTTPException(status_code=404, detail="Aún no hay un reporte disponible.")
    return JSONResponse(report)


if __name__ == "__main__":
    url = "http://127.0.0.1:8765"
    try:
        webbrowser.open(url)
    except Exception:
        pass
    uvicorn.run(app, host="127.0.0.1", port=8765, log_level="warning")
