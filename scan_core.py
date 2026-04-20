from __future__ import annotations

import heapq
import json
import os
import platform
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

ProgressCallback = Callable[[dict], None]


def human_bytes(value: int) -> str:
    if value < 1024:
        return f"{value} B"
    units = ["KB", "MB", "GB", "TB", "PB"]
    size = float(value)
    for unit in units:
        size /= 1024.0
        if size < 1024 or unit == units[-1]:
            return f"{size:.2f} {unit}"
    return f"{value} B"


def normalize_path(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def environment_map() -> Dict[str, str]:
    env = dict(os.environ)
    home = env.get("HOME") or env.get("USERPROFILE") or str(Path.home())
    env.setdefault("HOME", home)
    env.setdefault("USERPROFILE", env.get("USERPROFILE", home))
    env.setdefault("LOCALAPPDATA", env.get("LOCALAPPDATA", str(Path(home) / "AppData" / "Local")))
    env.setdefault("APPDATA", env.get("APPDATA", str(Path(home) / "AppData" / "Roaming")))
    env.setdefault("PROGRAMDATA", env.get("PROGRAMDATA", r"C:\ProgramData"))
    env.setdefault("PROGRAMFILES", env.get("PROGRAMFILES", r"C:\Program Files"))
    env.setdefault("PROGRAMFILES(X86)", env.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    return env


def expand_path(raw: str, env: Dict[str, str]) -> str:
    value = raw
    try:
        value = value.format_map(env)
    except KeyError:
        pass
    value = os.path.expandvars(value)
    value = os.path.expanduser(value)
    return os.path.normpath(value)


def existing_paths(paths: Iterable[str]) -> List[str]:
    result: List[str] = []
    seen: set[str] = set()
    for item in paths:
        normalized = normalize_path(item)
        if normalized in seen:
            continue
        if os.path.exists(item):
            seen.add(normalized)
            result.append(item)
    return result


def default_scan_paths() -> List[str]:
    env = environment_map()
    system = platform.system().lower()
    candidates: List[str]

    if system == "windows":
        candidates = [
            r"{USERPROFILE}\Downloads",
            r"{USERPROFILE}\Documents",
            r"{USERPROFILE}\Desktop",
            r"{USERPROFILE}\Pictures",
            r"{USERPROFILE}\Videos",
            r"{LOCALAPPDATA}",
            r"{APPDATA}",
            r"{PROGRAMDATA}",
            r"{PROGRAMFILES}",
            r"{PROGRAMFILES(X86)}",
        ]
    else:
        candidates = [
            "{HOME}/Downloads",
            "{HOME}/Documents",
            "{HOME}/Desktop",
            "{HOME}/Pictures",
            "{HOME}/Videos",
            "/var/log",
            "/var/lib",
            "/opt",
            "/usr/local",
        ]

    return existing_paths([expand_path(item, env) for item in candidates])


DEFAULT_EXCLUDE_NAMES = {
    "$RECYCLE.BIN",
    "System Volume Information",
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".pytest_cache",
    ".mypy_cache",
}

DEFAULT_EXCLUDE_CONTAINS = [
    "\\Temp\\",
    "/tmp/",
    "\\Cache\\",
    "/cache/",
]


APP_PROFILES = {
    "Docker": [
        r"{PROGRAMDATA}\Docker",
        r"{LOCALAPPDATA}\Docker",
        r"{APPDATA}\Docker",
        "{HOME}/.docker",
        "/var/lib/docker",
        r"{LOCALAPPDATA}\Packages\DockerDesktop*",
    ],
    "VS Code": [
        r"{LOCALAPPDATA}\Programs\Microsoft VS Code",
        r"{APPDATA}\Code",
        r"{USERPROFILE}\.vscode",
        "{HOME}/.vscode",
    ],
    "Google Chrome": [
        r"{LOCALAPPDATA}\Google\Chrome",
        r"{APPDATA}\Google\Chrome",
        "{HOME}/.config/google-chrome",
        "{HOME}/.cache/google-chrome",
    ],
    "Node / npm": [
        r"{APPDATA}\npm-cache",
        r"{LOCALAPPDATA}\npm-cache",
        "{HOME}/.npm",
    ],
    "Python": [
        r"{LOCALAPPDATA}\Programs\Python",
        r"{APPDATA}\Python",
        "{HOME}/.cache/pip",
        "{HOME}/.local/lib",
    ],
}


def expanded_app_profiles() -> List[Tuple[str, str]]:
    env = environment_map()
    results: List[Tuple[str, str]] = []
    seen: set[Tuple[str, str]] = set()

    for app_name, raw_roots in APP_PROFILES.items():
        for raw in raw_roots:
            expanded = expand_path(raw, env)
            if "*" in expanded:
                parent = str(Path(expanded).parent)
                pattern = Path(expanded).name
                if os.path.isdir(parent):
                    for child in Path(parent).glob(pattern):
                        key = (app_name, normalize_path(str(child)))
                        if key not in seen and child.exists():
                            seen.add(key)
                            results.append((app_name, str(child)))
                continue
            if os.path.exists(expanded):
                key = (app_name, normalize_path(expanded))
                if key not in seen:
                    seen.add(key)
                    results.append((app_name, expanded))
    return results


class TopNHeap:
    def __init__(self, limit: int) -> None:
        self.limit = max(1, int(limit))
        self._heap: List[Tuple[int, int, dict]] = []
        self._seq = 0

    def add(self, size: int, payload: dict) -> None:
        self._seq += 1
        item = (int(size), self._seq, payload)
        if len(self._heap) < self.limit:
            heapq.heappush(self._heap, item)
            return
        if size > self._heap[0][0]:
            heapq.heapreplace(self._heap, item)

    def sorted_desc(self) -> List[dict]:
        return [payload for _, _, payload in sorted(self._heap, key=lambda x: (x[0], x[1]), reverse=True)]


@dataclass
class ScanAccumulator:
    top_n: int = 25
    total_size_bytes: int = 0
    total_files: int = 0
    total_directories: int = 0
    skipped_paths: List[dict] = field(default_factory=list)
    ext_sizes: Dict[str, int] = field(default_factory=dict)
    bucket_sizes: Dict[str, int] = field(default_factory=dict)
    app_sizes: Dict[str, int] = field(default_factory=dict)
    largest_files: TopNHeap = field(init=False)
    largest_directories: TopNHeap = field(init=False)

    def __post_init__(self) -> None:
        self.largest_files = TopNHeap(self.top_n)
        self.largest_directories = TopNHeap(self.top_n)


class ScanCancelled(Exception):
    pass


class StorageScanner:
    def __init__(
        self,
        include_paths: Sequence[str],
        exclude_names: Optional[Iterable[str]] = None,
        exclude_contains: Optional[Iterable[str]] = None,
        top_n: int = 25,
        follow_symlinks: bool = False,
        progress_callback: Optional[ProgressCallback] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self.include_paths = existing_paths(include_paths)
        self.exclude_names = {name for name in (DEFAULT_EXCLUDE_NAMES if exclude_names is None else exclude_names) if name}
        self.exclude_contains = [normalize_path(item) for item in (DEFAULT_EXCLUDE_CONTAINS if exclude_contains is None else exclude_contains) if item]
        self.top_n = max(5, int(top_n))
        self.follow_symlinks = follow_symlinks
        self.progress_callback = progress_callback
        self.cancel_event = cancel_event or threading.Event()
        self.app_roots = expanded_app_profiles()
        self.acc = ScanAccumulator(top_n=self.top_n)
        self._last_progress_push = 0.0
        self._started_monotonic = time.monotonic()
        self._roots_total = len(self.include_paths)
        self._current_root_index = 0
        self._current_root = ""
        self._current_path = ""

    def _check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise ScanCancelled("Escaneo cancelado por el usuario")

    def _push_progress(self, force: bool = False) -> None:
        if not self.progress_callback:
            return
        now = time.monotonic()
        if not force and (now - self._last_progress_push) < 0.2:
            return
        self._last_progress_push = now
        self.progress_callback(
            {
                "current_root_index": self._current_root_index,
                "roots_total": self._roots_total,
                "current_root": self._current_root,
                "current_path": self._current_path,
                "scanned_files": self.acc.total_files,
                "scanned_directories": self.acc.total_directories,
                "scanned_bytes": self.acc.total_size_bytes,
                "skipped_count": len(self.acc.skipped_paths),
                "elapsed_seconds": round(time.monotonic() - self._started_monotonic, 1),
            }
        )

    def _should_skip(self, path_str: str, base_name: str) -> bool:
        if base_name in self.exclude_names:
            return True
        normalized = normalize_path(path_str)
        return any(token in normalized for token in self.exclude_contains)

    def _record_skip(self, path_str: str, reason: str) -> None:
        if len(self.acc.skipped_paths) < 500:
            self.acc.skipped_paths.append({"path": path_str, "reason": reason})

    def _bucket_for_path(self, file_path: str) -> str:
        file_obj = Path(file_path)
        file_norm = normalize_path(file_path)
        best_root: Optional[str] = None
        best_root_norm = ""
        for root in self.include_paths:
            root_norm = normalize_path(root)
            if file_norm == root_norm or file_norm.startswith(root_norm + os.sep):
                if len(root_norm) > len(best_root_norm):
                    best_root = root
                    best_root_norm = root_norm
        if not best_root:
            return str(file_obj.parent)
        root_path = Path(best_root)
        try:
            rel_parts = file_obj.relative_to(root_path).parts
        except ValueError:
            return str(root_path)
        if len(rel_parts) <= 1:
            return str(root_path)
        return str(root_path / rel_parts[0])

    def _app_name_for_path(self, file_path: str) -> Optional[str]:
        file_norm = normalize_path(file_path)
        best: Optional[str] = None
        best_len = -1
        for app_name, root in self.app_roots:
            root_norm = normalize_path(root)
            if file_norm == root_norm or file_norm.startswith(root_norm + os.sep):
                if len(root_norm) > best_len:
                    best = app_name
                    best_len = len(root_norm)
        return best

    def _record_file(self, file_path: str, stat_result: os.stat_result) -> int:
        size = int(stat_result.st_size)
        self.acc.total_size_bytes += size
        self.acc.total_files += 1

        ext = Path(file_path).suffix.lower() or "[sin extensión]"
        self.acc.ext_sizes[ext] = self.acc.ext_sizes.get(ext, 0) + size

        bucket = self._bucket_for_path(file_path)
        self.acc.bucket_sizes[bucket] = self.acc.bucket_sizes.get(bucket, 0) + size

        app_name = self._app_name_for_path(file_path)
        if app_name:
            self.acc.app_sizes[app_name] = self.acc.app_sizes.get(app_name, 0) + size

        self.acc.largest_files.add(
            size,
            {
                "path": file_path,
                "size_bytes": size,
                "size_human": human_bytes(size),
                "extension": ext,
            },
        )
        return size

    def _scan_dir(self, path: Path) -> int:
        self._check_cancelled()
        path_str = str(path)
        base_name = path.name or path_str
        self._current_path = path_str
        self.acc.total_directories += 1
        self._push_progress()

        if self._should_skip(path_str, base_name):
            self._record_skip(path_str, "excluded_by_config")
            return 0

        try:
            if path.is_symlink() and not self.follow_symlinks:
                self._record_skip(path_str, "symlink")
                return 0
        except OSError:
            self._record_skip(path_str, "symlink_check_failed")
            return 0

        try:
            entries = list(os.scandir(path_str))
        except PermissionError:
            self._record_skip(path_str, "permission_denied")
            return 0
        except FileNotFoundError:
            self._record_skip(path_str, "not_found")
            return 0
        except OSError as exc:
            self._record_skip(path_str, f"os_error:{exc.__class__.__name__}")
            return 0

        total = 0
        for entry in entries:
            self._check_cancelled()
            entry_path = entry.path
            if self._should_skip(entry_path, entry.name):
                self._record_skip(entry_path, "excluded_by_config")
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=self.follow_symlinks)
            except OSError:
                self._record_skip(entry_path, "is_dir_failed")
                continue
            if is_dir:
                total += self._scan_dir(Path(entry_path))
                continue
            try:
                stat_result = entry.stat(follow_symlinks=self.follow_symlinks)
            except PermissionError:
                self._record_skip(entry_path, "permission_denied")
                continue
            except FileNotFoundError:
                self._record_skip(entry_path, "file_disappeared")
                continue
            except OSError as exc:
                self._record_skip(entry_path, f"os_error:{exc.__class__.__name__}")
                continue
            total += self._record_file(entry_path, stat_result)
            self._current_path = entry_path
            self._push_progress()

        self.acc.largest_directories.add(
            total,
            {
                "path": path_str,
                "size_bytes": total,
                "size_human": human_bytes(total),
            },
        )
        return total

    def build_report(self) -> dict:
        started_at = datetime.now().isoformat(timespec="seconds")
        missing_roots: List[str] = []
        scanned_roots: List[str] = []

        for index, root_str in enumerate(self.include_paths, start=1):
            self._check_cancelled()
            if not os.path.exists(root_str):
                missing_roots.append(root_str)
                continue
            self._current_root_index = index
            self._current_root = root_str
            scanned_roots.append(root_str)
            self._scan_dir(Path(root_str))
            self._push_progress(force=True)

        ended_at = datetime.now().isoformat(timespec="seconds")
        duration_seconds = round(time.monotonic() - self._started_monotonic, 2)

        report = {
            "scan_date": started_at,
            "ended_at": ended_at,
            "duration_seconds": duration_seconds,
            "paths_requested": list(self.include_paths),
            "paths_scanned": scanned_roots,
            "paths_missing": missing_roots,
            "roots_scanned_count": len(scanned_roots),
            "total_size_bytes": self.acc.total_size_bytes,
            "total_size_human": human_bytes(self.acc.total_size_bytes),
            "total_files": self.acc.total_files,
            "total_directories": self.acc.total_directories,
            "largest_files": self.acc.largest_files.sorted_desc(),
            "largest_directories": self.acc.largest_directories.sorted_desc(),
            "by_extension": [
                {"extension": ext, "size_bytes": size, "size_human": human_bytes(size)}
                for ext, size in sorted(self.acc.ext_sizes.items(), key=lambda item: item[1], reverse=True)[: self.top_n]
            ],
            "by_bucket": [
                {"path": bucket, "size_bytes": size, "size_human": human_bytes(size)}
                for bucket, size in sorted(self.acc.bucket_sizes.items(), key=lambda item: item[1], reverse=True)[: self.top_n]
            ],
            "by_app_profile": [
                {"name": name, "size_bytes": size, "size_human": human_bytes(size)}
                for name, size in sorted(self.acc.app_sizes.items(), key=lambda item: item[1], reverse=True)
            ],
            "skipped_count": len(self.acc.skipped_paths),
            "skipped_paths": self.acc.skipped_paths,
        }
        self._push_progress(force=True)
        return report


class SnapshotRenderer:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def write_json(self, report: dict) -> Path:
        destination = self.output_dir / "latest_report.json"
        with destination.open("w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
        return destination

    def write_html(self, report: dict) -> Path:
        destination = self.output_dir / "latest_report.html"
        payload = json.dumps(report, ensure_ascii=False)
        html = f"""<!doctype html>
<html lang=\"es\">
<head>
  <meta charset=\"utf-8\" />
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
  <title>Storage Audit Snapshot</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 24px; background: #0b1220; color: #e5eefb; }}
    .card {{ background: #152338; padding: 16px; border-radius: 12px; margin-bottom: 16px; }}
    table {{ width: 100%; border-collapse: collapse; }}
    th, td {{ padding: 8px; border-bottom: 1px solid rgba(255,255,255,.08); text-align: left; }}
    .muted {{ color: #9bb2cf; }}
  </style>
</head>
<body>
  <h1>Storage Audit Snapshot</h1>
  <div class=\"card\">
    <p><strong>Escaneo iniciado:</strong> {report['scan_date']}</p>
    <p><strong>Duración:</strong> {report['duration_seconds']} s</p>
    <p><strong>Total escaneado:</strong> {report['total_size_human']}</p>
    <p><strong>Archivos:</strong> {report['total_files']}</p>
    <p><strong>Carpetas:</strong> {report['total_directories']}</p>
  </div>
  <div class=\"card\">
    <h2>Datos crudos embebidos</h2>
    <pre id=\"payload\" class=\"muted\"></pre>
  </div>
  <script>
    const report = {payload};
    document.getElementById('payload').textContent = JSON.stringify(report, null, 2);
  </script>
</body>
</html>"""
        destination.write_text(html, encoding="utf-8")
        return destination
