"""Project-scoped text editor, anchored annotations and private artifact snapshots.

This module accepts an explicit authorized project root resolver. It never runs
commands, follows symlinks, reads hidden paths, or writes unselected files.
"""
from __future__ import annotations
import contextlib
import difflib
import hashlib
import json
import os
import pathlib
import re
import secrets
import stat
import threading
import time

class ArtifactError(ValueError):
    pass

MAX_BYTES = 512 * 1024
MAX_FILES = 700
MAX_ANNOTATIONS = 300
MAX_ARTIFACTS = 100
TEXT_SUFFIXES = {
    ".md", ".markdown", ".txt", ".rst", ".py", ".js", ".mjs", ".cjs",
    ".ts", ".tsx", ".jsx", ".swift", ".html", ".htm", ".css", ".scss",
    ".json", ".yaml", ".yml", ".toml", ".sql", ".sh", ".bash", ".zsh",
    ".go", ".rs", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".rb",
    ".php", ".vue", ".svelte", ".xml", ".csv", ".graphql", ".dockerfile",
}
TEXT_NAMES = {"readme", "license", "makefile", "dockerfile", "changelog", "contributing"}
DENIED = {"node_modules", "vendor", "__pycache__", "dist", "build", "target",
          "credentials", "secrets", "private", "keystore", "keychains", "tokens",
          "auth", "private_keys", "oauth", "passwords", "id_rsa", "id_ed25519"}
SECRET_NAME = re.compile(r"(^|[-_.])(secret|secrets|credential|credentials|password|passwords|token|tokens|private[-_]?key|api[-_]?key|auth)([-_.]|$)", re.I)
SECRET_TEXT = re.compile(
    r"-----BEGIN (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY-----|"
    r"\b(?:github_pat_[A-Za-z0-9_]{25,}|gh[pousr]_[A-Za-z0-9]{25,}|"
    r"AIza[A-Za-z0-9_-]{30,}|cf[au]t_[A-Za-z0-9]{20,}|"
    r"sk-[A-Za-z0-9_-]{28,}|AKIA[A-Z0-9]{16})\b"
)
_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_RECORD = re.compile(r"^[a-f0-9]{32}$")
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
DIRFLAGS = os.O_RDONLY | os.O_DIRECTORY | NOFOLLOW

def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def _text(data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise ArtifactError("File exceeds text editor size limit.")
    if b"\0" in data:
        raise ArtifactError("Binary files are not supported.")
    try:
        out = data.decode("utf-8")
    except UnicodeError as e:
        raise ArtifactError("File is not UTF-8 text.") from e
    if SECRET_TEXT.search(out):
        raise ArtifactError("Potential credentials detected; this file cannot be opened here.")
    return out

def _body_text(value) -> bytes:
    if not isinstance(value, str):
        raise ArtifactError("Expected text content.")
    try:
        data = value.encode("utf-8")
    except UnicodeError as e:
        raise ArtifactError("Invalid UTF-8 content.") from e
    _text(data)
    return data

def _allowed_part(part: str) -> bool:
    return bool(part and len(part) <= 255 and part not in (".", "..")
                and not part.startswith(".") and part.casefold() not in DENIED
                and not SECRET_NAME.search(part)
                and not any(ord(c) < 32 or c in ("\\", ":") for c in part))

def _parts(value: str) -> list[str]:
    if not isinstance(value, str) or len(value) > 2048 or value.startswith("/"):
        raise ArtifactError("Select a relative project file.")
    parts = value.split("/")
    if not all(_allowed_part(p) for p in parts):
        raise ArtifactError("Hidden, sensitive or invalid paths are not supported.")
    name = parts[-1]
    if pathlib.Path(name).suffix.casefold() not in TEXT_SUFFIXES and name.casefold() not in TEXT_NAMES:
        raise ArtifactError("This file type is not supported by the text editor.")
    return parts

def _safe_project_id(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ArtifactError("Select an authorized project.")
    return value

@contextlib.contextmanager
def _dir_fd(root: pathlib.Path, parts=()):
    fd = os.open(root, DIRFLAGS)
    try:
        for part in parts:
            child = os.open(part, DIRFLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    except OSError as e:
        raise ArtifactError("File is missing or the path is not a regular project path.") from e
    finally:
        os.close(fd)

def _read_at(fd: int, name: str):
    try:
        f = os.open(name, os.O_RDONLY | NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=fd)
    except OSError as e:
        raise ArtifactError("File is missing or is not a regular file.") from e
    try:
        info = os.fstat(f)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES or info.st_nlink != 1:
            raise ArtifactError("Only regular single-link text files up to 512 KiB are supported.")
        with os.fdopen(f, "rb", closefd=False) as stream:
            data = stream.read(MAX_BYTES + 1)
        _text(data)
        return data, info
    finally:
        os.close(f)

def _atomic_at(fd: int, name: str, data: bytes, mode=0o600, expected=None):
    temp = "max-write-" + secrets.token_hex(16) + ".tmp"
    f = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NOFOLLOW, mode, dir_fd=fd)
    try:
        with os.fdopen(f, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
        if expected is not None:
            current, info = _read_at(fd, name)
            if _hash(current) != expected[0] or (info.st_dev, info.st_ino) != expected[1]:
                raise ArtifactError("File changed on disk. Reopen it before saving.")
        os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        try:
            os.unlink(temp, dir_fd=fd)
        except FileNotFoundError:
            pass

class MaxArtifacts:
    def __init__(self, root_lookup, data_dir):
        self.root_lookup = root_lookup
        self.data = pathlib.Path(data_dir).absolute()
        self.data.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.data.is_symlink() or not self.data.is_dir():
            raise ArtifactError("Private artifact store is unavailable.")
        self.data = self.data.resolve(strict=True)
        self._lock = threading.RLock()

    def _root(self, project_id):
        project_id = _safe_project_id(project_id)
        try:
            raw = self.root_lookup(project_id)
            if not raw: raise ArtifactError("Project is not authorized.")
            if isinstance(raw, dict): raw = raw.get("path")
            path = pathlib.Path(raw)
            if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_dir():
                raise ArtifactError("Project root is not a canonical directory.")
            if any(p.casefold() in ("mts", "mts-workspace", "mts-portal") or p.casefold().startswith("mts-") for p in path.parts):
                raise ArtifactError("This project is excluded from Max editor actions.")
            if path == pathlib.Path.home().resolve() or path == pathlib.Path("/"):
                raise ArtifactError("Choose a specific authorized project, not a home or system directory.")
            return path
        except ArtifactError:
            raise
        except Exception as e:
            raise ArtifactError("Project is not authorized or unavailable.") from e

    def _scope(self, project_id):
        root = self._root(project_id)
        # Bind records to both immutable registry ID and current canonical root.
        key = _hash((project_id + "\0" + str(root)).encode())
        path = self.data / key
        path.mkdir(mode=0o700, exist_ok=True)
        if path.is_symlink() or not path.is_dir():
            raise ArtifactError("Private artifact store is unavailable.")
        return path

    def files(self, project_id):
        root = self._root(project_id)
        result = []
        budget = 0
        truncated = False
        for cur, dirs, files in os.walk(root, topdown=True, followlinks=False):
            here = pathlib.Path(cur)
            dirs[:] = [d for d in sorted(dirs) if _allowed_part(d) and not (here / d).is_symlink()]
            depth = len(here.relative_to(root).parts)
            if depth >= 6: dirs[:] = []
            for name in sorted(files):
                budget += 1
                if budget > 8000 or len(result) >= MAX_FILES:
                    truncated = True
                    return {"files": result, "truncated": truncated}
                rel = str((here / name).relative_to(root))
                try:
                    _parts(rel)
                    info = (here / name).lstat()
                    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= MAX_BYTES:
                        result.append({"path": rel, "size": info.st_size})
                except (ArtifactError, OSError):
                    continue
        return {"files": result, "truncated": truncated}

    def _read(self, project_id, path):
        root = self._root(project_id)
        parts = _parts(path)
        with _dir_fd(root, parts[:-1]) as fd:
            return _read_at(fd, parts[-1])[0]

    def file(self, project_id, path):
        data = self._read(project_id, path)
        rev = _hash(data)
        return {"path": path, "text": _text(data), "revision": rev,
                "annotations": self.annotations(project_id, path, rev)}

    def diff(self, project_id, path, revision, content):
        base = self._read(project_id, path)
        if _hash(base) != revision:
            raise ArtifactError("File changed on disk. Reopen it before previewing.")
        after = _body_text(content)
        lines = difflib.unified_diff(_text(base).splitlines(keepends=True),
             _text(after).splitlines(keepends=True), fromfile=path+" (saved)", tofile=path+" (draft)", n=3)
        out = "".join(lines)
        return {"path": path, "diff": out[:200000], "truncated": len(out) > 200000, "changed": base != after}

    def save(self, project_id, path, revision, content):
        if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision):
            raise ArtifactError("Open the file before saving.")
        data = _body_text(content)
        root = self._root(project_id)
        parts = _parts(path)
        with self._lock, _dir_fd(root, parts[:-1]) as fd:
            before, info = _read_at(fd, parts[-1])
            if _hash(before) != revision:
                raise ArtifactError("File changed on disk. Reopen it before saving.")
            if before != data:
                try:
                    _atomic_at(fd, parts[-1], data, stat.S_IMODE(info.st_mode) & 0o777,
                               (_hash(before), (info.st_dev, info.st_ino)))
                except OSError as e:
                    raise ArtifactError("Unable to save project file.") from e
        return self.file(project_id, path)

    def _ann_read(self, scope):
        p = scope / "annotations.json"
        if not p.exists():
            return []
        if p.is_symlink(): raise ArtifactError("Invalid annotation store.")
        with p.open("r", encoding="utf-8") as f:
            return json.load(f)

    def annotations(self, project_id, path, revision=None):
        _parts(path)
        scope = self._scope(project_id)
        with self._lock:
            vals = self._ann_read(scope)
        return [{**a, "stale": a.get("revision") != revision} for a in vals if a.get("path") == path]

    def annotate(self, project_id, path, revision, start, end, quote, note):
        data = self._read(project_id, path)
        text = _text(data)
        if _hash(data) != revision:
            raise ArtifactError("Reopen the current saved file before annotating.")
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text):
            raise ArtifactError("Select text to annotate.")
        if end - start > 4000 or quote != text[start:end]:
            raise ArtifactError("Selected text no longer matches the saved file.")
        if not isinstance(note, str) or not note.strip() or len(note) > 4000:
            raise ArtifactError("Enter a note up to 4000 characters.")
        _body_text(note)
        scope = self._scope(project_id)
        record = {"id": secrets.token_hex(16), "path": path, "revision": revision,
                  "start": start, "end": end, "quote": quote, "note": note.strip(),
                  "created": time.time()}
        with self._lock:
            rows = self._ann_read(scope)
            if len(rows) >= MAX_ANNOTATIONS:
                raise ArtifactError("Annotation limit reached; remove an old annotation.")
            rows.append(record)
            with _dir_fd(scope) as fd:
                _atomic_at(fd, "annotations.json", json.dumps(rows, ensure_ascii=False).encode())
        return {**record, "stale": False}

    def remove_annotation(self, project_id, annotation_id):
        if not isinstance(annotation_id, str) or not _RECORD.fullmatch(annotation_id):
            raise ArtifactError("Invalid annotation.")
        scope = self._scope(project_id)
        with self._lock:
            rows = self._ann_read(scope)
            result = [r for r in rows if r.get("id") != annotation_id]
            with _dir_fd(scope) as fd:
                _atomic_at(fd, "annotations.json", json.dumps(result, ensure_ascii=False).encode())
        return {"removed": len(rows) != len(result)}

    def _artifact_record(self, scope, artifact_id):
        if not isinstance(artifact_id, str) or not _RECORD.fullmatch(artifact_id):
            raise ArtifactError("Invalid artifact.")
        p = scope / (artifact_id + ".artifact.json")
        if not p.is_file() or p.is_symlink():
            raise ArtifactError("Artifact not found in this project.")
        with p.open("r", encoding="utf-8") as f:
            return json.load(f)

    def artifacts(self, project_id):
        scope = self._scope(project_id)
        result = []
        with self._lock:
            for p in scope.glob("*.artifact.json"):
                if p.is_symlink(): continue
                try:
                    d = self._artifact_record(scope, p.name.split(".")[0])
                    result.append({k:d[k] for k in ("id", "name", "size", "created", "source_path")})
                except (ArtifactError, KeyError, OSError, ValueError): continue
        result.sort(key=lambda d: d["created"], reverse=True)
        return {"artifacts": result}

    def create(self, project_id, name, content=None, source_path=None):
        if not isinstance(name, str) or len(name) > 100 or "/" in name:
            raise ArtifactError("Choose a safe artifact file name.")
        _parts(name)
        if source_path is not None:
            _parts(source_path)
        if content is None:
            if not source_path: raise ArtifactError("Select a file or enter text for the artifact.")
            data = self._read(project_id, source_path)
        else:
            if source_path: self._read(project_id, source_path)
            data = _body_text(content)
        scope = self._scope(project_id)
        record = {"id": secrets.token_hex(16), "name": name, "source_path": source_path,
                  "size": len(data), "created": time.time(), "text": _text(data)}
        with self._lock:
            if len(list(scope.glob("*.artifact.json"))) >= MAX_ARTIFACTS:
                raise ArtifactError("Artifact limit reached; remove an old artifact.")
            with _dir_fd(scope) as fd:
                _atomic_at(fd, record["id"] + ".artifact.json", json.dumps(record, ensure_ascii=False).encode())
        return {k:v for k,v in record.items() if k != "text"}

    def artifact(self, project_id, artifact_id):
        scope = self._scope(project_id)
        record = self._artifact_record(scope, artifact_id)
        _parts(record["name"])
        _body_text(record["text"])
        return record

    def remove(self, project_id, artifact_id):
        scope = self._scope(project_id)
        with self._lock:
            self._artifact_record(scope, artifact_id)
            with _dir_fd(scope) as fd:
                os.unlink(artifact_id + ".artifact.json", dir_fd=fd)
        return {"removed": True}

    def get(self, route, params):
        """Accept parse_qs output or flat scalar params; returns sanitized object."""
        def p(key):
            v = params.get(key)
            return v[0] if isinstance(v, list) and v else v
        pid = p("project_id")
        if route == "/api/artifacts/editor/files": return self.files(pid)
        if route == "/api/artifacts/editor/file": return self.file(pid, p("path"))
        if route == "/api/artifacts/list": return self.artifacts(pid)
        if route in ("/api/artifacts/file", "/api/artifacts/download"): return self.artifact(pid, p("id"))
        raise ArtifactError("Unknown artifact endpoint.")

    def post(self, route, body):
        pid = body.get("project_id")
        if route == "/api/artifacts/editor/save": return self.save(pid, body.get("path"), body.get("revision"), body.get("text"))
        if route == "/api/artifacts/editor/diff": return self.diff(pid, body.get("path"), body.get("revision"), body.get("text"))
        if route == "/api/artifacts/editor/annotate": return self.annotate(pid, body.get("path"), body.get("revision"), body.get("start"), body.get("end"), body.get("quote"), body.get("note"))
        if route == "/api/artifacts/editor/remove-annotation": return self.remove_annotation(pid, body.get("id"))
        if route == "/api/artifacts/create": return self.create(pid, body.get("name"), body.get("text"), body.get("source_path"))
        if route == "/api/artifacts/remove": return self.remove(pid, body.get("id"))
        raise ArtifactError("Unknown artifact endpoint.")
