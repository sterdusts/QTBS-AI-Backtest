"""Persistent filesystem references and write destinations for the workbench."""
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from uuid import uuid4

from module.modules.run_history import _replace_with_retry
from server.record_import import ReportFile, STUDY, describe_file, describe_study, project_reports, report_summary, single_file_reports


def _path(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("请选择本机文件或目录。")
    return Path(value.strip()).expanduser().resolve()


def _visible(path):
    return not path.name.startswith(".") and not path.is_symlink()


def browse_paths(value=None, *, files=False, any_file=False):
    """Browse the local service filesystem, with the drive list as a root shortcut."""
    path = _path(value) if value else Path.cwd()
    if not path.is_dir():
        raise ValueError("所选目录不存在。")
    drives = []
    if os.name == "nt":
        import ctypes

        mask = ctypes.windll.kernel32.GetLogicalDrives()
        drives = [f"{chr(65 + i)}:\\" for i in range(26) if mask & (1 << i)]
    entries = []
    for child in path.iterdir():
        if not _visible(child):
            continue
        try:
            folder = child.is_dir()
            if folder or (files and (any_file or child.suffix.lower() == ".json") and child.is_file()):
                entries.append({"name": child.name, "path": str(child), "kind": "folder" if folder else "file"})
        except OSError:
            continue
    return {
        "path": str(path), "parent": str(path.parent) if path.parent != path else None,
        "drives": drives, "entries": sorted(entries, key=lambda e: (e["kind"] != "folder", e["name"].casefold())),
    }


class StrategyLibrary:
    def __init__(self, index_file):
        self.index_file = Path(index_file).resolve()
        self.default_destination = self.index_file.parent / "strategies"
        self._lock = threading.RLock()

    def _read(self):
        try:
            with self.index_file.open(encoding="utf-8") as stream:
                return json.load(stream)
        except FileNotFoundError:
            return {"sources": [], "strategies": []}

    def _write(self, state):
        self.index_file.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", dir=self.index_file.parent, prefix=".strategy-library-", suffix=".tmp",
            encoding="utf-8", delete=False,
        ) as stream:
            path = Path(stream.name)
            json.dump(state, stream, ensure_ascii=False, indent=2)
        try:
            _replace_with_retry(path, self.index_file)
        finally:
            path.unlink(missing_ok=True)

    def sources(self):
        with self._lock:
            return [self._describe(source) for source in self._read()["sources"]]

    @staticmethod
    def _describe(source):
        path = Path(source["path"])
        present = path.is_dir() if source["kind"] == "folder" else path.is_file()
        return {**source, "missing": not present}

    @staticmethod
    def _validate_source(kind, value):
        path = _path(value)
        if kind == "folder" and path.is_dir():
            return path
        if kind == "file" and path.suffix.lower() == ".json" and path.is_file():
            single_file_reports(path)
            return path
        raise ValueError("请选择存在的目录或符合格式的回测 JSON。")

    @staticmethod
    def _find(state, source_id):
        for source in state["sources"]:
            if source["id"] == source_id:
                return source
        raise KeyError(source_id)

    def add_source(self, kind, value, *, publication=None, publication_checks=()):
        path = self._validate_source(kind, value)
        with self._lock:
            state = self._read()
            for source in state["sources"]:
                if Path(source["path"]) == path:
                    if publication is not None and source.get("publication") != publication:
                        if source.get("publication") is not None:
                            raise ValueError("原发布记录已锁定，请用新的报告文件名发布新版本。")
                        source["publication"] = publication
                        source["publication_checks"] = publication_checks
                        self._write(state)
                    return self._describe(source)
            source = {"id": uuid4().hex, "kind": kind, "path": str(path), "title": path.name or str(path)}
            if publication is not None:
                source["publication"] = publication
                source["publication_checks"] = publication_checks
            state["sources"].append(source)
            self._write(state)
            return self._describe(source)

    def relink(self, source_id, value):
        with self._lock:
            state = self._read()
            source = self._find(state, source_id)
            path = self._validate_source(source["kind"], value)
            if any(other is not source and Path(other["path"]) == path for other in state["sources"]):
                raise ValueError("这个来源已在策略库中。")
            source.update(path=str(path), title=path.name or str(path))
            self._write(state)
            return self._describe(source)

    def remove(self, source_id):
        with self._lock:
            state = self._read()
            state["sources"].remove(self._find(state, source_id))
            self._write(state)

    def source(self, source_id):
        with self._lock:
            return self._describe(self._find(self._read(), source_id))

    def _reports(self, source):
        path = Path(source["path"])
        if source["missing"]:
            return {}
        if source["kind"] == "file":
            publication = source.get("publication")
            if publication and "reports" in publication:
                return {
                    identifier: ReportFile(path, saved["title"], saved["kind"], saved["phase"],
                                           publication=saved["fingerprints"], publication_checks=tuple(saved["checks"]),
                                           format_hint=saved["format_hint"])
                    for identifier, saved in publication["reports"].items()
                }
            return {
                identifier: replace(entry, publication=publication,
                                    publication_checks=tuple(source.get("publication_checks", ())))
                for identifier, entry in single_file_reports(path).items()
            }
        standard = project_reports(path)
        if standard is not None:
            return standard
        alphas = path / "alphas"
        if alphas.is_dir() and (path / "registry.json").is_file():
            return {
                entry.key(path): entry
                for child in sorted(alphas.iterdir())
                if child.is_dir() and _visible(child) and STUDY.match(child.name)
                for entry in describe_study(child)
                if entry.path.resolve().is_relative_to(path)
            }
        reports = {}
        for base, dirs, files in os.walk(path):
            dirs[:] = sorted(name for name in dirs if _visible(Path(base) / name))
            for name in sorted(files):
                file = Path(base) / name
                if file.suffix.lower() != ".json" or not _visible(file) or not file.resolve().is_relative_to(path):
                    continue
                try:
                    entry = describe_file(file)
                except (OSError, ValueError):
                    continue
                reports[entry.key(path)] = entry
        return reports

    def list_reports(self, source_id):
        source = self.source(source_id)
        return {"source": source, "reports": [
            {"id": key, "title": entry.title, "kind": entry.kind, "path": str(entry.path)}
            for key, entry in self._reports(source).items()
        ]}

    def report_summaries(self):
        reports, seen = [], set()
        for source in self.sources():
            try:
                entries = self._reports(source)
            except (OSError, ValueError):
                continue
            for report_id, entry in entries.items():
                identity = entry.path.resolve(), entry.phase
                if entry.kind == "evidence" or identity in seen:
                    continue
                try:
                    summary = report_summary(entry, f"ext:{source['id']}:{report_id}")
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
                seen.add(identity)
                reports.append({**summary, "external": True, "source_id": source["id"],
                                "report_id": report_id, "source_title": source["title"]})
        return reports

    def report(self, source_id, report_id):
        source = self.source(source_id)
        return self._reports(source)[report_id]

    def strategies(self):
        with self._lock:
            return self._read()["strategies"]

    def create_strategy(self, title, parent=None):
        if not isinstance(title, str) or not title.strip():
            raise ValueError("请输入策略名称。")
        title = title.strip()[:120]
        parent_path = _path(parent) if parent else self.default_destination
        if parent and not parent_path.is_dir():
            raise ValueError("保存目录不存在。")
        safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title).strip(" .")[:64] or "strategy"
        thread_id = "t" + uuid4().hex
        folder = parent_path / f"{safe_name}-{thread_id[1:9]}"
        with self._lock:
            state = self._read()
            folder.mkdir(parents=True)
            strategy = {"id": thread_id, "title": title, "folder": str(folder), "parent": str(parent_path)}
            state["strategies"].append(strategy)
            try:
                self._write(state)
            except OSError:
                try:
                    folder.rmdir()
                except OSError:
                    pass
                raise
            return strategy

    def folders(self):
        return tuple(item["folder"] for item in self.strategies())

    def destination(self, thread_id):
        for item in self.strategies():
            if item["id"] == thread_id:
                if not Path(item["folder"]).is_dir():
                    raise ValueError("策略保存目录已移动或不可用。")
                return item["folder"]
        return None
