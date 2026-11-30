#!/usr/bin/env python3
"""A local, standard-library experiment ledger. Python 3.11+ and Git required.

The runner records evidence; experimental commands are trusted code, not sandboxed.
Every launch consumes a durable claim before process creation. An interrupted claim
is deliberately never recycled, even when it may not have created a process.
"""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import io
import json
import math
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shlex
import signal
import stat
import subprocess
import sys
import time
from typing import Any
import uuid
from urllib.parse import urlsplit
import zipfile


RUN_ID = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{12}\Z")
TEMPLATE = {
    "schema_version": 1,
    "name": "small-experiment",
    "question": "Does the candidate improve on the baseline?",
    "command": ["{python}", "evaluate.py", "--output", "{result}"],
    "metric": {"name": "mse", "direction": "minimize", "min_improvement": 0.0},
    "data_paths": ["data.json"],
    "comparability": {"split": "fixed", "randomness": "none"},
    "budget": {"max_runs": 5, "timeout_seconds": 30},
}


class ResearchError(Exception):
    """An actionable input or evidence failure."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def reject_constant(value: str) -> None:
    raise ResearchError(f"Non-finite JSON value is not allowed: {value}")


def unique_json_object(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ResearchError(f"Duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def path_exists(path: Path) -> bool:
    """Only a missing path is absent; metadata access failures remain errors."""
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


def read_json(path: Path, *, raw: bytes | None = None) -> Any:
    try:
        text = path.read_text(encoding="utf-8") if raw is None else raw.decode("utf-8")
        return json.loads(text, parse_constant=reject_constant, object_pairs_hook=unique_json_object)
    except (OSError, ValueError) as exc:
        raise ResearchError(f"Cannot read JSON at {path}: {exc}") from exc


def safe_path(root: Path, *parts: str) -> Path:
    """Reject existing links/junctions and escape paths before runner file access."""
    candidate = root.joinpath(*parts)
    try:
        relative = candidate.relative_to(root)
    except ValueError as exc:
        raise ResearchError("Path escapes the research directory") from exc
    current = root
    for part in ("", *relative.parts):
        current = current / part if part else current
        if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
            raise ResearchError(f"Links or junctions are not allowed in research storage: {current}")
        # Path.resolve also detects junctions on Python 3.11 on Windows.
        if path_exists(current) and current.resolve() != current.absolute():
            raise ResearchError(f"Research storage resolves through a link: {current}")
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise ResearchError("Path escapes the research directory")
    return candidate


def atomic_json(path: Path, value: Any) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(canonical(value) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        deadline = time.monotonic() + 1
        while True:
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                # A concurrent reader's Windows handle can briefly deny replacement.
                if os.name != "nt" or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        if os.name != "nt":
            descriptor = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def project_lock(storage: Path, wait_seconds: float = 15):
    """OS-owned lock: releases on process death, no stale PID recovery needed."""
    lock_path = safe_path(storage, ".lock")
    with lock_path.open("a+b") as stream:
        if lock_path.stat().st_size == 0:
            stream.write(b"0")
            stream.flush()
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise ResearchError("Research storage is busy; retry after the current operation")
                time.sleep(0.05)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def without_git_environment() -> dict[str, str]:
    # Git's environment routing can override -C or discover the live ancestor repo.
    return {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}


def live_git_environment() -> dict[str, str]:
    # Native Windows sandbox accounts inherit ownership context, not repo routing.
    inherited = {(key.upper() if os.name == "nt" else key): value
                 for key, value in os.environ.items()}
    result = {key: value for key, value in os.environ.items()
              if not (key.upper() if os.name == "nt" else key).startswith("GIT_")}
    # Replaying only part of these channels can discard a later trust reset.
    unsupported = {"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
                   "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG"}
    if unsupported.intersection(inherited):
        raise ResearchError("Unsupported mixed Git configuration environment; preserve the caller configuration and report the blocker")
    raw_count = inherited.get("GIT_CONFIG_COUNT", "")
    if not raw_count:
        return result
    digits = raw_count.lstrip("0") or "0"
    if (not re.fullmatch(r"[0-9]+", raw_count)
            or len(digits) > len(str(len(inherited))) or int(digits) > len(inherited) // 2):
        raise ResearchError("Invalid GIT_CONFIG_COUNT in caller environment")
    values = []
    for index in range(int(digits)):
        key = inherited.get(f"GIT_CONFIG_KEY_{index}")
        value = inherited.get(f"GIT_CONFIG_VALUE_{index}")
        if not key or value is None:
            raise ResearchError(f"Missing Git configuration key or value at index {index}")
        lowered = key.lower()
        if lowered.startswith(("include.", "includeif.")):
            raise ResearchError("Unsupported Git configuration include in caller environment")
        if key.isascii() and lowered == "safe.directory":
            values.append(value)
    if values:
        result["GIT_CONFIG_COUNT"] = str(len(values))
        for index, value in enumerate(values):
            result[f"GIT_CONFIG_KEY_{index}"] = "safe.directory"
            result[f"GIT_CONFIG_VALUE_{index}"] = value
    return result


def git(project: Path, *args: str) -> bytes:
    try:
        result = subprocess.run(["git", "-C", str(project), *args], shell=False,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=60, check=False, env=live_git_environment())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ResearchError(f"Git unavailable or timed out: {exc}") from exc
    if result.returncode:
        raise ResearchError("Git command failed: " + result.stderr.decode("utf-8", "replace").strip())
    return result.stdout


def project_paths(argument: str, create: bool = False) -> tuple[Path, Path]:
    project = Path(argument).resolve()
    if not project.is_dir():
        raise ResearchError("--project must be an existing Git repository root")
    top = Path(git(project, "rev-parse", "--show-toplevel").decode().strip()).resolve()
    if project != top:
        raise ResearchError(f"--project must be the Git root: {top}")
    storage = project / ".research"
    safe_path(storage)
    if create:
        storage.mkdir(exist_ok=True)
    elif not storage.is_dir():
        raise ResearchError("Research storage missing; run init first")
    return project, storage


def ignored(project: Path) -> bool:
    result = subprocess.run(["git", "-C", str(project), "check-ignore", "-q", ".research/"],
                            shell=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=30, env=live_git_environment())
    if result.returncode not in (0, 1):
        raise ResearchError("Git check-ignore failed: " + result.stderr.decode("utf-8", "replace").strip())
    return result.returncode == 0


def exact_keys(value: Any, keys: set[str], context: str) -> None:
    if not isinstance(value, dict) or set(value) != keys:
        raise ResearchError(f"{context} must contain exactly: {', '.join(sorted(keys))}")


def finite_number(value: Any, context: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ResearchError(f"{context} must be a finite number")
    # JSON integers are exact and unbounded; float conversion can erase a win.
    if isinstance(value, float) and not math.isfinite(value):
        raise ResearchError(f"{context} must be a finite number")
    return value


def archive_name(name: str) -> str:
    """Use portable relative names and reject ambiguous extraction targets."""
    path = PurePosixPath(name)
    parts = name.rstrip("/").split("/")
    reserved = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                *(f"{prefix}{digit}" for prefix in ("COM", "LPT") for digit in "123456789¹²³")}
    if (not name or path.is_absolute() or any(part in {"", ".", ".."} for part in parts)
            or any(any(char in '\\:*?"<>|' or ord(char) < 32 for char in part)
                   or part.endswith((".", " ")) or part.split(".")[0].rstrip(" ").upper() in reserved
                   for part in parts)
            or parts[0].casefold() in {".git", ".research"}):
        raise ResearchError(f"Unsafe or nonportable snapshot path: {name!r}")
    return "/".join(parts)


def validate_protocol(protocol: Any) -> dict:
    optional = {"expected_data_sha256", "reference_result"}
    present = optional.intersection(protocol) if isinstance(protocol, dict) else set()
    exact_keys(protocol, set(TEMPLATE) | present, "protocol")
    if type(protocol["schema_version"]) is not int or protocol["schema_version"] != 1:
        raise ResearchError("schema_version must be 1")
    for key in ("name", "question"):
        if not isinstance(protocol[key], str) or not protocol[key].strip():
            raise ResearchError(f"{key} must be a nonempty string")
    command = protocol["command"]
    if not isinstance(command, list) or not command:
        raise ResearchError("command must be a nonempty argv list")
    for arg in command:
        if not isinstance(arg, str) or not arg or "\x00" in arg:
            raise ResearchError("command arguments must be nonempty strings without NUL")
        remainder = arg.replace("{python}", "").replace("{result}", "")
        if "{" in remainder or "}" in remainder:
            raise ResearchError("Only {python} and {result} command placeholders are supported")
    if not any("{result}" in arg for arg in command):
        raise ResearchError("command must include {result} for the evidence output path")
    metric = protocol["metric"]
    exact_keys(metric, {"name", "direction", "min_improvement"}, "metric")
    if not isinstance(metric["name"], str) or not metric["name"].strip():
        raise ResearchError("metric.name must be a nonempty string")
    if metric["direction"] not in ("minimize", "maximize"):
        raise ResearchError("metric.direction must be minimize or maximize")
    if finite_number(metric["min_improvement"], "metric.min_improvement") < 0:
        raise ResearchError("metric.min_improvement must be nonnegative (absolute units)")
    paths = protocol["data_paths"]
    if not isinstance(paths, list) or any(not isinstance(p, str) for p in paths):
        raise ResearchError("data_paths must list snapshot-relative data file names")
    for path in paths:
        if archive_name(path) != path or path.endswith("/"):
            raise ResearchError("data_paths must contain canonical relative file names")
    if len({path.casefold() for path in paths}) != len(paths):
        raise ResearchError("data_paths contains duplicates")
    if "expected_data_sha256" in protocol:
        pins = protocol["expected_data_sha256"]
        if not isinstance(pins, dict) or any(
                name not in paths or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)
                for name, sha in pins.items()):
            raise ResearchError("expected_data_sha256 must map declared data_paths to lowercase SHA-256 digests")
    if "reference_result" in protocol:
        reference = protocol["reference_result"]
        exact_keys(reference, {"source", "unit", "value", "absolute_tolerance"}, "reference_result")
        for key in ("source", "unit"):
            if not isinstance(reference[key], str) or not reference[key].strip():
                raise ResearchError(f"reference_result.{key} must be a nonempty string")
        finite_number(reference["value"], "reference_result.value")
        if finite_number(reference["absolute_tolerance"], "reference_result.absolute_tolerance") < 0:
            raise ResearchError("reference_result.absolute_tolerance must be nonnegative")
    comparison = protocol["comparability"]
    if (not isinstance(comparison, dict) or not comparison
            or any(not isinstance(key, str) or not key.strip() for key in comparison)):
        raise ResearchError("comparability must be a nonempty JSON object with nonempty keys")
    try:
        canonical(comparison)
    except ValueError as exc:
        raise ResearchError("comparability values must be finite JSON values") from exc
    budget = protocol["budget"]
    exact_keys(budget, {"max_runs", "timeout_seconds"}, "budget")
    if type(budget["max_runs"]) is not int or budget["max_runs"] < 1:
        raise ResearchError("budget.max_runs must be a positive integer")
    if finite_number(budget["timeout_seconds"], "budget.timeout_seconds") <= 0:
        raise ResearchError("budget.timeout_seconds must be positive")
    return protocol


def environment() -> dict:
    return {"python_version": sys.version, "python_executable": str(Path(sys.executable).resolve()),
            "platform": platform.platform(), "machine": platform.machine()}


def snapshot_files(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    files: dict[str, zipfile.ZipInfo] = {}
    seen: set[str] = set()
    for entry in archive.infolist():
        # ZipInfo may normalize backslashes or truncate NULs before validation.
        name = archive_name(entry.orig_filename)
        if name.casefold() in seen:
            raise ResearchError(f"Duplicate or case-colliding snapshot path: {name}")
        seen.add(name.casefold())
        mode = entry.external_attr >> 16
        kind = stat.S_IFMT(mode)
        if entry.flag_bits & 1 or kind not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise ResearchError(f"Unsupported snapshot file (links are rejected): {name}")
        if not entry.is_dir():
            files[name] = entry
    file_names = {name.casefold() for name in files}
    for name in files:
        for parent in PurePosixPath(name).parents:
            if str(parent).casefold() in file_names:
                raise ResearchError(f"Snapshot path overlaps a file: {name}")
    return files


def data_evidence(archive: zipfile.ZipFile, files: dict, protocol: dict) -> list[dict]:
    result = []
    pins = protocol.get("expected_data_sha256", {})
    for name in protocol["data_paths"]:
        if name not in files:
            raise ResearchError(f"Declared data file missing from committed snapshot: {name}")
        with archive.open(files[name]) as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
        if name in pins and pins[name] != sha:
            raise ResearchError(f"Declared data SHA-256 mismatch for {name}: expected {pins[name]}, observed {sha}")
        result.append({"path": name, "sha256": sha, "size_bytes": files[name].file_size})
    return result


def run_directory(storage: Path, run_id: str) -> Path:
    if not RUN_ID.fullmatch(run_id):
        raise ResearchError("Invalid run id")
    directory = safe_path(storage, "runs", run_id)
    if not directory.is_dir():
        raise ResearchError(f"Run not found: {run_id}")
    return directory


def read_manifest(storage: Path, run_id: str) -> tuple[Path, dict]:
    directory = run_directory(storage, run_id)
    manifest = read_json(safe_path(storage, "runs", run_id, "manifest.json"))
    if not isinstance(manifest, dict) or manifest.get("id") != run_id:
        raise ResearchError(f"Invalid run manifest: {run_id}")
    if type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
        raise ResearchError(f"Unsupported run manifest schema_version: {run_id}")
    status = manifest.get("status")
    if not isinstance(status, str) or status not in {
        "prepared", "launching", "running", "completed", "failed", "timed_out", "interrupted", "launch_failed"
    }:
        raise ResearchError(f"Invalid run manifest status: {run_id}")
    for field in ("source", "evidence"):
        if not isinstance(manifest.get(field), dict):
            raise ResearchError(f"Invalid run manifest {field}: expected an object: {run_id}")
    commit = manifest["source"].get("commit")
    if not isinstance(commit, str) or not commit or "\0" in commit:
        raise ResearchError(f"Invalid run manifest source.commit: expected a nonempty NUL-free string: {run_id}")
    return directory, manifest


def ledger(storage: Path) -> dict:
    runs = safe_path(storage, "runs")
    needs_claim = {}
    if path_exists(runs):
        for directory in runs.iterdir():
            if directory.is_dir() and RUN_ID.fullmatch(directory.name):
                _, manifest = read_manifest(storage, directory.name)
                needs_claim[directory.name] = manifest["status"] != "prepared" or any(
                    path_exists(safe_path(directory, name)) for name in ("run.log", "result.json")
                )
    # Observe execution files before reading claims: a concurrent launch claims first.
    path = safe_path(storage, "launches.json")
    value = read_json(path) if path_exists(path) else {"schema_version": 1, "claims": {}}
    exact_keys(value, {"schema_version", "claims"}, "launch ledger")
    if (type(value["schema_version"]) is not int or value["schema_version"] != 1
            or not isinstance(value["claims"], dict)):
        raise ResearchError("Invalid launch ledger")
    for run_id in value["claims"]:
        if run_id not in needs_claim:
            if not RUN_ID.fullmatch(run_id) or not safe_path(runs, run_id).is_dir():
                raise ResearchError(f"Corrupt launch ledger: claim has missing run evidence: {run_id}")
            read_manifest(storage, run_id)
    for run_id, execution_evidence in needs_claim.items():
        if execution_evidence and run_id not in value["claims"]:
            raise ResearchError(f"Corrupt launch ledger: run with execution evidence is missing its claim: {run_id}; do not relaunch")
    # A prepared manifest with a claim is a valid unresolved crash window.
    return value


def initialize(project: Path, storage: Path) -> dict:
    with project_lock(storage):
        review = load_review(storage)
        protocol_path = safe_path(storage, "protocol.json")
        created = not path_exists(protocol_path)
        if created:
            atomic_json(protocol_path, TEMPLATE)
    is_ignored = ignored(project)
    return {"protocol": str(protocol_path), "created": created, "research_ignored": is_ignored,
            "entry_status": entry_status(review),
            "guidance": "Before experimental edits or launches, use reconcile --note PATH to select and resolve inherited material, or reconcile --no-inherited-notes --rationale TEXT to record the caller's absence assertion. Registration alone does not resolve pending units. Then edit the protocol, ignore .research/, and commit experimental source and data before prepare."}


DISPOSITIONS = {"context", "completed", "unresolved", "unsupported", "independent", "verify"}


def review_path_parts(name: str) -> tuple[str, ...]:
    # Allow ordinary ignored notes, but never Git metadata or the generated review.
    if (not isinstance(name, str) or archive_name("content/" + name) != "content/" + name
            or name.endswith("/") or name.split("/")[0].casefold() == ".git"
            or name.casefold().startswith(".research/reconciliation/")):
        raise ResearchError("Reconciliation requires a canonical project-relative source path")
    return PurePosixPath(name).parts


def review_path(project: Path, name: str) -> Path:
    return safe_path(project, *review_path_parts(name))


def review_bytes(project: Path, name: str) -> bytes:
    path = review_path(project, name)
    if not path.is_file():
        raise ResearchError(f"Reconciliation source must be an existing regular file: {name}")
    return path.read_bytes()


def source_units(name: str, text: str) -> list[dict]:
    raw = text.encode("utf-8")
    units, start, end = [], 0, 0
    for line in raw.splitlines(keepends=True):
        end += len(line)
        if not line.strip() or end == len(raw):
            block = raw[start:end]
            sha = hashlib.sha256(block).hexdigest()
            units.append({"id": digest([name, start, end, sha]), "path": name,
                          "start_byte": start, "end_byte": end, "sha256": sha,
                          "text": block.decode("utf-8")})
            start = end
    return units


def source_selection(project: Path, name: str, span: list[int] | None,
                     revision: str | None = None) -> dict:
    origin = {"kind": "file"}
    if revision is None:
        raw = review_bytes(project, name)
    else:
        review_path(project, name)
        if not isinstance(revision, str) or not revision or "\0" in revision:
            raise ResearchError("A Git reference must be a nonempty NUL-free string")
        commit = git(project, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()
        entries = git(project, "--literal-pathspecs", "ls-tree", "--full-tree", "-z", commit, "--", name).split(b"\0")
        if len(entries) != 2 or not entries[0]:
            raise ResearchError(f"Committed reconciliation source missing or not a file: {name}")
        metadata, actual = entries[0].split(b"\t", 1)
        mode, kind, blob = metadata.decode().split()
        if actual.decode("utf-8") != name or kind != "blob" or mode not in {"100644", "100755"}:
            raise ResearchError(f"Unsupported committed reconciliation source: {name}")
        raw = git(project, "cat-file", "blob", blob)
        origin = {"kind": "git", "revision": revision, "commit": commit, "blob": blob}
    if span is not None and (not isinstance(span, list) or len(span) != 2
            or any(type(item) is not int for item in span) or not 0 <= span[0] < span[1] <= len(raw)):
        raise ResearchError("Source range must be START:END bytes, zero-based and end-exclusive, within the file")
    selected = raw if span is None else raw[span[0]:span[1]]
    return {"path": name, "range": span, "origin": origin,
            "file_sha256": hashlib.sha256(raw).hexdigest(), "file_size_bytes": len(raw),
            "sha256": hashlib.sha256(selected).hexdigest(),
            "content_base64": base64.b64encode(selected).decode("ascii")}


def observation_bytes(selection: Any) -> bytes:
    exact_keys(selection, {"path", "range", "origin", "file_sha256", "file_size_bytes",
                           "sha256", "content_base64"}, "reconciliation selection")
    if (not isinstance(selection["content_base64"], str)
            or not isinstance(selection["path"], str)
            or any(not isinstance(selection[key], str) or not re.fullmatch(r"[0-9a-f]{64}", selection[key])
                   for key in ("file_sha256", "sha256"))):
        raise ResearchError("Invalid reconciliation content representation")
    raw = base64.b64decode(selection["content_base64"], validate=True)
    if hashlib.sha256(raw).hexdigest() != selection["sha256"]:
        raise ResearchError("Reconciliation selected-content integrity check failed")
    if selection["range"] is None and selection["file_sha256"] != selection["sha256"]:
        raise ResearchError("Reconciliation whole-file identity check failed")
    span, size, origin = selection["range"], selection["file_size_bytes"], selection["origin"]
    if (type(size) is not int or size < 0 or (span is None and len(raw) != size)
            or (span is not None and (not isinstance(span, list) or len(span) != 2
                or any(type(item) is not int for item in span)
                or not 0 <= span[0] < span[1] <= size or len(raw) != span[1] - span[0]))):
        raise ResearchError("Invalid reconciliation source range or size")
    if not isinstance(origin, dict) or origin.get("kind") not in ("file", "git"):
        raise ResearchError("Invalid reconciliation source origin")
    exact_keys(origin, {"kind"} if origin["kind"] == "file" else
               {"kind", "revision", "commit", "blob"}, "reconciliation origin")
    if origin["kind"] == "git" and any(not isinstance(origin[key], str) or not origin[key]
            or "\0" in origin[key] for key in ("revision", "commit", "blob")):
        raise ResearchError("Invalid reconciliation Git identity")
    return raw


def review_state(envelope: Any) -> tuple[dict, list[dict], dict, dict]:
    exact_keys(envelope, {"sha256", "review"}, "reconciliation record")
    record = envelope["review"]
    version = record.get("schema_version") if isinstance(record, dict) else None
    keys = {"schema_version", "id", "sources", "events"}
    exact_keys(record, keys | ({"no_inherited_material"} if version == 2 else set()), "reconciliation review")
    declaration = record.get("no_inherited_material")
    if declaration is not None:
        exact_keys(declaration, {"rationale", "recorded_at"}, "no-inherited-material declaration")
        if any(not isinstance(declaration[key], str) or not declaration[key].strip()
               for key in ("rationale", "recorded_at")):
            raise ResearchError("No-inherited-material declaration requires a rationale and recorded time")
    if (type(version) is not int or version not in (1, 2)
            or not isinstance(record["id"], str) or not re.fullmatch(r"[0-9a-f]{32}", record["id"])
            or not isinstance(record["sources"], list) or (not record["sources"] and declaration is None)
            or not isinstance(record["events"], list) or digest(record) != envelope["sha256"]):
        raise ResearchError("Invalid reconciliation record or integrity checksum")
    sources, known = {}, {}
    for source in record["sources"]:
        exact_keys(source, {"path", "text", "sha256", "units"}, "reconciliation source")
        if (not isinstance(source["path"], str) or not isinstance(source["text"], str)
                or hashlib.sha256(source["text"].encode("utf-8")).hexdigest() != source["sha256"]
                or source_units(source["path"], source["text"]) != source["units"]):
            raise ResearchError("Reconciliation source coverage integrity check failed")
        sources[source["path"]] = source
        known.update((unit["id"], unit) for unit in source["units"])
    dispositions, comparisons = {}, {}
    for event in record["events"]:
        exact_keys(event, {"units", "disposition", "rationale", "recorded_at", "observation"}, "reconciliation event")
        if (not isinstance(event["units"], list) or not event["units"]
                or any(not isinstance(item, str) or item not in known for item in event["units"])
                or not isinstance(event["disposition"], str) or event["disposition"] not in DISPOSITIONS
                or not isinstance(event["rationale"], str) or not event["rationale"].strip()
                or not isinstance(event["recorded_at"], str) or not event["recorded_at"]):
            raise ResearchError("Invalid reconciliation disposition")
        observation = event["observation"]
        if (observation is None) != (event["disposition"] != "verify"):
            raise ResearchError("A verify disposition requires computed comparison evidence")
        if observation is not None:
            exact_keys(observation, {"reference", "current", "committed", "equal"}, "reconciliation observation")
            values = [observation_bytes(observation[name]) for name in ("reference", "current", "committed")]
            if type(observation["equal"]) is not bool or observation["equal"] != (values[0] == values[1] == values[2]):
                raise ResearchError("Reconciliation comparison result does not match retained source bytes")
            current, committed = observation["current"], observation["committed"]
            if (current["origin"]["kind"] != "file" or committed["origin"]["kind"] != "git"
                    or (current["path"], current["range"]) != (committed["path"], committed["range"])):
                raise ResearchError("Invalid reconciliation current/committed relation")
            selector = digest([[side["path"], side["range"], side["origin"].get("revision")]
                               for side in (observation["reference"], current)])
        for unit in event["units"]:
            dispositions[unit] = event
            if observation is not None:
                required = comparisons.setdefault(unit, {})
                required.pop(selector, None)
                required[selector] = observation
    active = {unit["id"]: unit for source in sources.values() for unit in source["units"]}
    for unit_id, unit in known.items():
        if (unit_id in comparisons or unit_id not in dispositions
                or dispositions[unit_id]["disposition"] in {"unresolved", "unsupported"}):
            active.setdefault(unit_id, unit)  # Refreshing note bytes cannot retire outstanding obligations.
    return sources, list(active.values()), dispositions, comparisons


def load_review(storage: Path, *, required: bool = False) -> dict | None:
    directory = safe_path(storage, "reconciliation")
    if not path_exists(directory):
        runs = safe_path(storage, "runs")
        if path_exists(runs):
            for run in runs.iterdir():
                if run.is_dir() and RUN_ID.fullmatch(run.name):
                    _, manifest = read_manifest(storage, run.name)
                    if "reconciliation" in manifest:
                        raise ResearchError("Registered reconciliation missing; retained run receipts prove prior registration. Restore original evidence before continuing")
        if required:
            raise ResearchError("Entry decision required: use reconcile --note PATH, or reconcile --no-inherited-notes --rationale TEXT for the caller's explicit absence assertion")
        return None  # Legacy inspection is read-only; new preparation/launch requires entry.
    envelope = read_json(safe_path(storage, "reconciliation", "review.json"))
    review_state(envelope)
    return envelope


def entry_status(envelope: dict | None) -> str:
    if envelope is None:
        return "required"
    return ("selected_notes_registered" if envelope["review"]["sources"]
            else "no_inherited_material_declared")


def check_review(project: Path | None, envelope: dict, *, current: bool) -> dict:
    sources, units, dispositions, comparisons = review_state(envelope)
    live_project = project if current else None

    def check_path(name: str) -> None:
        parts = review_path_parts(name)
        if project is not None:
            safe_path(project, *parts)

    for source in sources.values():
        check_path(source["path"])
        if live_project is not None and hashlib.sha256(
                review_bytes(live_project, source["path"])).hexdigest() != source["sha256"]:
            raise ResearchError(f"Stale inherited source: {source['path']}; refresh it with reconcile --note")
    checked = set()
    for unit in units:
        event = dispositions.get(unit["id"])
        if event is None or event["disposition"] in {"unresolved", "unsupported"}:
            raise ResearchError(f"Reconciliation unit pending or unresolved: {unit['id']}")
        for observation in comparisons.get(unit["id"], {}).values():
            identity = digest(observation)
            if identity in checked:
                continue
            checked.add(identity)
            if not observation["equal"]:
                raise ResearchError(f"Reconciliation prerequisite comparison failed: {unit['id']}")
            for name in ("reference", "current", "committed"):
                selected = observation[name]
                check_path(selected["path"])
                if live_project is not None:
                    revision = "HEAD" if name == "committed" else selected["origin"].get("revision")
                    fresh = source_selection(live_project, selected["path"], selected["range"], revision)
                    if fresh["sha256"] != selected["sha256"]:
                        raise ResearchError(f"Stale reconciliation {name}: {selected['path']}; record a fresh comparison")
    return comparisons


def check_review_snapshot(project: Path | None, envelope: dict, archive: zipfile.ZipFile, files: dict) -> None:
    comparisons = check_review(project, envelope, current=False)
    checked = set()
    for required in comparisons.values():
        for observation in required.values():
            selected = observation["committed"]
            identity = digest(selected)
            if identity in checked:
                continue
            checked.add(identity)
            name, span = selected["path"], selected["range"]
            if name not in files:
                raise ResearchError(f"Reconciliation protected source missing from prepared snapshot: {name}")
            raw = archive.read(files[name])
            if (span is not None and span[1] > len(raw)) or observation_bytes(selected) != (
                    raw if span is None else raw[span[0]:span[1]]):
                raise ResearchError(f"Reconciliation does not match prepared source: {name}")


def reconciliation_coverage(envelope: dict) -> list[dict]:
    sources, units, dispositions, comparisons = review_state(envelope)
    current = {unit["id"] for source in sources.values() for unit in source["units"]}
    coverage = []
    for unit in units:
        required = list(comparisons.get(unit["id"], {}).values())
        row = {**unit, "disposition": dispositions.get(unit["id"]), "carried_forward": unit["id"] not in current,
               "required_comparison": required[-1] if required else None}
        if len(required) > 1:
            row["required_comparisons"] = required
        coverage.append(row)
    return coverage


def resume_state(storage: Path, launches: dict) -> dict:
    claimed = launches["claims"]
    state = {"launches": launches, "runs": [], "active_protocol": None}
    try:
        protocol = validate_protocol(read_json(safe_path(storage, "protocol.json")))
        protocol_id = digest(protocol)
    except (ResearchError, OSError, ValueError, RecursionError) as exc:
        state["protocol_issue"] = str(exc)
    else:
        limit = protocol["budget"]["max_runs"]
        state["active_protocol"] = {**protocol, "protocol_sha256": protocol_id}
        state["budget"] = {"max_runs": limit, "used": len(claimed), "remaining": max(0, limit - len(claimed))}
    try:
        state["input_failures"] = record_entries(storage, kind="input_failure")
    except (ResearchError, OSError, ValueError, RecursionError) as exc:
        state["input_failures"] = None
        state["input_failure_issue"] = str(exc)
    runs = safe_path(storage, "runs")
    if path_exists(runs):
        for directory in sorted(runs.iterdir()):
            if directory.is_dir() and RUN_ID.fullmatch(directory.name):
                _, manifest = read_manifest(storage, directory.name)
                summary = {key: manifest.get(key) for key in (
                    "id", "label", "status", "source", "evidence", "hypothesis", "data", "protocol_sha256", "exit_code")}
                summary["unresolved"] = unresolved_launch(manifest, directory.name in claimed)
                state["runs"].append(summary)
    return state


def reconcile(project: Path, storage: Path, args: argparse.Namespace) -> dict:
    with project_lock(storage):
        launches = ledger(storage)
        envelope = load_review(storage)
        if args.note and args.unit:
            raise ResearchError("Refresh selected notes before recording their dispositions")
        selectors = any((args.reference, args.current, args.reference_revision,
                         args.reference_range, args.current_range))
        if args.no_inherited_notes:
            if (args.note or args.unit or args.disposition or selectors
                    or not args.rationale or not args.rationale.strip()):
                raise ResearchError("--no-inherited-notes requires --rationale and cannot select notes, units, dispositions or comparisons")
        elif not args.unit and (args.disposition or args.rationale or selectors):
            raise ResearchError("Disposition and comparison options require --unit")
        record = envelope["review"] if envelope else {
            "schema_version": 2, "id": uuid.uuid4().hex, "sources": [], "events": [],
            "no_inherited_material": None}
        changed = False
        if args.no_inherited_notes:
            if record["sources"]:
                raise ResearchError("Selected inherited sources cannot be cleared by a no-inherited-notes declaration")
            previous = record.get("no_inherited_material")
            if previous is not None and previous["rationale"] != args.rationale:
                raise ResearchError("No-inherited-material declaration already recorded; retain it and select any newly relevant notes")
            if previous is None:
                record["no_inherited_material"] = {"rationale": args.rationale, "recorded_at": utc_now()}
                changed = True
        for name in args.note or []:
            raw = review_bytes(project, name)
            text = raw.decode("utf-8")
            source = {"path": name, "text": text, "sha256": hashlib.sha256(raw).hexdigest(),
                      "units": source_units(name, text)}
            previous = next((item for item in reversed(record["sources"]) if item["path"] == name), None)
            if source != previous:
                record["sources"].append(source)
                changed = True
        if not record["sources"] and record.get("no_inherited_material") is None:
            if args.unit:
                raise ResearchError("Register inherited sources with reconcile --note before classifying units")
            return {"registered": False, "entry_status": "required", "runner": resume_state(storage, launches),
                    "guidance": "Before new preparation or launch, select inherited notes with reconcile --note PATH (repeatable), or record the caller's absence assertion with --no-inherited-notes --rationale TEXT. No entry is inferred by inspection."}
        envelope = {"review": record, "sha256": digest(record)}
        sources, units, _, _ = review_state(envelope)
        if args.unit:
            active = {unit["id"] for unit in units}
            if (not args.disposition or not args.rationale or not args.rationale.strip()
                    or any(unit not in active for unit in args.unit)):
                raise ResearchError("Use active --unit identifiers, --disposition and a nonempty --rationale")
            for source in sources.values():
                if hashlib.sha256(review_bytes(project, source["path"])).hexdigest() != source["sha256"]:
                    raise ResearchError("Inherited text changed; reconcile --note before classifying it")
            observation = None
            if args.disposition == "verify":
                if not args.reference or not args.current:
                    raise ResearchError("verify requires --reference and --current source paths")
                def span(value):
                    if value is None:
                        return None
                    if not re.fullmatch(r"[0-9]+:[0-9]+", value):
                        raise ResearchError("Source ranges use START:END byte offsets")
                    return [int(item) for item in value.split(":")]
                current_range = span(args.current_range)
                observation = {
                    "reference": source_selection(project, args.reference, span(args.reference_range), args.reference_revision),
                    "current": source_selection(project, args.current, current_range),
                    "committed": source_selection(project, args.current, current_range, "HEAD")}
                observation["equal"] = (observation["reference"]["content_base64"]
                                        == observation["current"]["content_base64"]
                                        == observation["committed"]["content_base64"])
            elif selectors:
                raise ResearchError("Comparison selectors require a verify disposition")
            record["events"].append({"units": list(dict.fromkeys(args.unit)), "disposition": args.disposition,
                                     "rationale": args.rationale, "recorded_at": utc_now(), "observation": observation})
            changed = True
        envelope = {"review": record, "sha256": digest(record)}
        coverage = reconciliation_coverage(envelope)
        if changed:
            safe_path(storage, "reconciliation").mkdir(exist_ok=True)
            atomic_json(safe_path(storage, "reconciliation", "review.json"), envelope)
        return {"registered": bool(record["sources"]), "entry_status": entry_status(envelope),
                "machine_verified": False, **envelope,
                "coverage": coverage,
                "runner": resume_state(storage, launches),
                "limits": "Entry and dispositions are caller judgments, not machine verification. Coverage is selected text, not proof of completeness or understanding; only retained comparisons compute content equality. Independent units remain unresolved outside this work. Direct shell actions and final-checkpoint completeness are not mediated."}


def prepare(project: Path, storage: Path, args: argparse.Namespace) -> dict:
    if not ignored(project):
        raise ResearchError(".research/ must be ignored by Git; add it to .gitignore and commit that change")
    with project_lock(storage):
        protocol = validate_protocol(read_json(safe_path(storage, "protocol.json")))
        if git(project, "status", "--porcelain=v1", "--untracked-files=normal"):
            raise ResearchError("Commit or otherwise preserve changes before prepare; the Git tree must be clean")
        commit = git(project, "rev-parse", "HEAD").decode().strip()
        protocol_id = digest(protocol)
        runtime = environment()
        preflight_id = check_preflight(project, storage, {"commit": commit, "protocol": protocol_id,
                                                          "environment": runtime})
        reconciliation = load_review(storage, required=True)
        check_review(project, reconciliation, current=True)
        for record in git(project, "ls-tree", "-r", "-z", commit).split(b"\0"):
            if record.startswith((b"120000 ", b"160000 ")):
                raise ResearchError("Snapshots containing symlinks or submodules are unsupported")
        runs = safe_path(storage, "runs")
        runs.mkdir(exist_ok=True)
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:12]
        temporary = safe_path(storage, "runs", ".prepare-" + uuid.uuid4().hex)
        temporary.mkdir()
        archive_path = temporary / "source.zip"
        try:
            git(project, "-c", "core.autocrlf=false", "-c", "core.eol=lf",
                "archive", "--format=zip", "--output=" + str(archive_path), commit)
            with zipfile.ZipFile(archive_path) as archive:
                files = snapshot_files(archive)
                try:
                    data = data_evidence(archive, files, protocol)
                except ResearchError as exc:
                    try:
                        receipt = record_append(storage, {"kind": "input_failure", "key": args.label,
                            "attempt": run_id, "time": utc_now(), "source_commit": commit,
                            "protocol_sha256": protocol_id, "error": str(exc)})
                    except (ResearchError, OSError, ValueError, RecursionError) as save_error:
                        raise ResearchError(f"{exc}. Could not record the input failure: {save_error}") from save_error
                    raise ResearchError(f"{exc} (input failure receipt {receipt['id']})") from exc
                check_review_snapshot(project, reconciliation, archive, files)
            if (git(project, "rev-parse", "HEAD").decode().strip() != commit
                    or git(project, "status", "--porcelain=v1", "--untracked-files=normal")):
                raise ResearchError("Git state changed during prepare; retry after preserving those changes")
            inputs = {"source": {"commit": commit, "archive_sha256": file_digest(archive_path)},
                      "protocol_sha256": protocol_id, "data": data, "environment": runtime}
            fingerprint = digest(inputs)
            if not args.replicate:
                for directory in sorted(runs.iterdir()):
                    if directory.is_dir() and RUN_ID.fullmatch(directory.name):
                        _, previous = read_manifest(storage, directory.name)
                        if (previous.get("fingerprint") == fingerprint
                                and previous.get("preflight_record") == preflight_id
                                and previous.get("reconciliation") == reconciliation):
                            verify_snapshot(storage, directory, previous)
                            return {"id": previous["id"], "status": previous["status"],
                                    "deduplicated": True, "manifest": str(directory / "manifest.json"),
                                    "guidance": "Use --replicate to allocate an intentional new run."}
            manifest = {"schema_version": 1, "id": run_id, "label": args.label,
                        "hypothesis": args.hypothesis, "replicate": args.replicate,
                        "created_at": utc_now(), "status": "prepared", "fingerprint": fingerprint,
                        **inputs, "protocol": protocol, "evidence": {"status": "pending"}}
            if reconciliation is not None:
                manifest["reconciliation"] = reconciliation
            if preflight_id is not None:
                manifest["preflight_record"] = preflight_id
            atomic_json(temporary / "manifest.json", manifest)
            destination = safe_path(storage, "runs", run_id)
            temporary.rename(destination)
            return {"id": run_id, "status": "prepared", "deduplicated": False,
                    "fingerprint": fingerprint, "manifest": str(destination / "manifest.json")}
        finally:
            # Only these two exclusively created files can exist in a preparation.
            if path_exists(temporary):
                (temporary / "source.zip").unlink(missing_ok=True)
                (temporary / "manifest.json").unlink(missing_ok=True)
                temporary.rmdir()


def verify_snapshot(storage: Path, directory: Path, manifest: dict) -> dict:
    protocol = validate_protocol(manifest.get("protocol"))
    if digest(protocol) != manifest.get("protocol_sha256"):
        raise ResearchError("Recorded protocol integrity check failed")
    archive_path = safe_path(storage, "runs", manifest["id"], "source.zip")
    if file_digest(archive_path) != manifest.get("source", {}).get("archive_sha256"):
        raise ResearchError("Source archive integrity check failed")
    with zipfile.ZipFile(archive_path) as archive:
        files = snapshot_files(archive)
        if archive.comment != manifest["source"]["commit"].encode("utf-8"):
            raise ResearchError("Source archive commit does not match the run manifest")
        data = data_evidence(archive, files, protocol)
        if manifest["status"] == "completed" and "reconciliation" in manifest:
            check_review_snapshot(None, manifest["reconciliation"], archive, files)
    if data != manifest.get("data"):
        raise ResearchError("Recorded data identity does not match the snapshot")
    inputs = {key: manifest.get(key) for key in ("source", "protocol_sha256", "data", "environment")}
    if digest(inputs) != manifest.get("fingerprint"):
        raise ResearchError("Run fingerprint integrity check failed")
    if manifest.get("preflight_record"):
        prior = preflight_receipt(storage.parent, storage, manifest["preflight_record"])
        if (not prior["ready"] or prior["binding"]["commit"] != manifest["source"]["commit"]
                or prior["binding"]["protocol"] != manifest["protocol_sha256"]
                or prior["binding"]["environment"] != manifest["environment"]):
            raise ResearchError("Prepared preflight does not cover this exact experiment snapshot")
    return protocol


def verify_claim_preflight(storage: Path, manifest: dict, claim: Any) -> dict | None:
    if not isinstance(claim, dict) or "preflight_record" not in claim:
        return None
    launch_check = claim["preflight_record"]
    if launch_check and launch_check == manifest.get("preflight_record"):
        return None
    current = preflight_receipt(storage.parent, storage, launch_check)
    prepared = preflight_receipt(storage.parent, storage, manifest.get("preflight_record"))
    if not current["ready"] or current.get("binding") != prepared["binding"]:
        raise ResearchError("A later project preflight failed or its inputs changed for this snapshot; "
                            "inspect the recorded check")
    return current


def extract_source(storage: Path, directory: Path) -> Path:
    source = safe_path(storage, "runs", directory.name, "source-" + uuid.uuid4().hex[:12])
    source.mkdir()
    # Invalid Git metadata stops ancestor discovery even when paths contain os.pathsep.
    # This is deliberately not a valid gitdir pointer to any external directory.
    (source / ".git").write_text("Evrik snapshot: Git metadata is unavailable.\n", encoding="utf-8")
    with zipfile.ZipFile(directory / "source.zip") as archive:
        files = snapshot_files(archive)
        for name, entry in files.items():
            target = source.joinpath(*PurePosixPath(name).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as origin, target.open("xb") as destination:
                while chunk := origin.read(1024 * 1024):
                    destination.write(chunk)
            if os.name != "nt":
                target.chmod(0o755 if (entry.external_attr >> 16) & 0o111 else 0o644)
    return source


def bounded_process_output(value: bytes | str | None, limit: int = 4096) -> dict:
    """Return bounded display text plus an exact digest of subprocess output."""
    if value is None:
        raw = b""
    elif isinstance(value, bytes):
        raw = value
    else:
        raw = value.encode("utf-8", errors="replace")
    displayed = raw[:limit]
    return {
        "text": displayed.decode("utf-8", errors="replace"),
        "displayed_bytes": len(displayed),
        "total_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "truncated": len(raw) > limit,
    }


def stop_owned_process(process: subprocess.Popen) -> dict:
    """Record observed cleanup actions; detached descendants cannot be certified."""
    detail = {"attempted": False, "method": "none", "scope": "owned direct child",
              "signal_succeeded": False, "direct_child_reaped": False, "descendant_state": "unknown"}
    if process.poll() is not None:
        detail.update(direct_child_reaped=True, reason="Owned direct child already exited")
        return detail
    detail["attempted"] = True
    try:
        if os.name == "nt":
            detail.update(method="taskkill /T /F", scope="OS-requested process tree")
            try:
                result = subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                        shell=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
            except subprocess.TimeoutExpired as exc:
                detail["taskkill"] = {
                    "status": "timed_out",
                    "timeout_seconds": 5,
                    "stdout": bounded_process_output(exc.output),
                    "stderr": bounded_process_output(exc.stderr),
                }
                raise
            except OSError as exc:
                detail["taskkill"] = {
                    "status": "launch_error",
                    "error_type": type(exc).__name__,
                    "error": bounded_process_output(str(exc), limit=2048),
                }
                raise
            detail["taskkill"] = {
                "status": "completed",
                "returncode": result.returncode,
                "stdout": bounded_process_output(result.stdout),
                "stderr": bounded_process_output(result.stderr),
            }
            detail["signal_succeeded"] = result.returncode == 0
            if result.returncode and process.poll() is None:
                process.kill()
                detail["direct_child_kill_fallback"] = True
        else:
            detail.update(method="SIGKILL", scope="owned POSIX process group")
            os.killpg(process.pid, signal.SIGKILL)
            detail["signal_succeeded"] = True
        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        detail["error"] = str(exc)
        if process.poll() is None:
            try:
                process.kill()
                detail["direct_child_kill_fallback"] = True
                process.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired) as fallback:
                detail["fallback_error"] = str(fallback)
    detail["direct_child_reaped"] = process.poll() is not None
    return detail


def result_evidence(path: Path, primary_metric: str, *, raw: bytes | None = None) -> dict:
    try:
        if raw is None:
            raw = path.read_bytes()
        result = json.loads(raw.decode("utf-8"), parse_constant=reject_constant,
                            object_pairs_hook=unique_json_object)
    except (OSError, ValueError, RecursionError) as exc:
        raise ResearchError(f"Cannot read JSON at {path}: {exc}") from exc
    if not isinstance(result, dict) or not isinstance(result.get("metrics"), dict):
        raise ResearchError("Result must contain a metrics object")
    metrics = result["metrics"]
    if primary_metric not in metrics:
        raise ResearchError(f"Result missing primary metric: {primary_metric}")
    for name, value in metrics.items():
        if not isinstance(name, str) or not name:
            raise ResearchError("Metric names must be nonempty strings")
        try:
            name.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ResearchError("Metric names must be valid UTF-8 strings") from exc
        finite_number(value, f"metrics.{name}")
    return {"status": "valid", "result_sha256": hashlib.sha256(raw).hexdigest(), "metrics": metrics}


def executable_at(executable: str, cwd: Path) -> str:
    # Windows resolves executable paths before applying the child's cwd.
    if os.name == "nt" and os.path.dirname(executable):
        return os.path.abspath(os.path.join(cwd, executable))
    return executable


def execute(project: Path, storage: Path, run_id: str) -> dict:
    process = None
    with project_lock(storage):
        directory, manifest = read_manifest(storage, run_id)
        launches = ledger(storage)
        if run_id in launches["claims"] or manifest.get("status") != "prepared":
            raise ResearchError("This run already has a launch claim or is not prepared; inspect it. Never relaunch this id.")
        protocol = verify_snapshot(storage, directory, manifest)
        prepared_check = manifest.get("preflight_record")
        claim = {}
        if prepared_check:
            target = {"commit": manifest["source"]["commit"], "protocol": manifest["protocol_sha256"],
                      "environment": manifest["environment"]}
            launch_check = latest_preflight(storage, target)
            if not launch_check:
                raise ResearchError("No project preflight is recorded for this prepared snapshot")
            claim["preflight_record"] = launch_check
            verify_claim_preflight(storage, manifest, claim)
        elif path_exists(safe_path(storage, "preflight.json")):
            raise ResearchError("This run predates project preflight; prepare an attributable snapshot")
        reconciliation = load_review(storage, required=True)
        captured_review = manifest.get("reconciliation")
        check_review(project, reconciliation, current=True)
        if captured_review is None:
            raise ResearchError("This run predates the entry decision; preserve it and prepare a new attributable run; use --replicate only for an intentional repeat")
        review_state(captured_review)
        if captured_review["review"]["id"] != reconciliation["review"]["id"]:
            raise ResearchError("Prepared reconciliation belongs to another registration")
        if reconciliation["review"]["sources"] and not captured_review["review"]["sources"]:
            raise ResearchError("This run predates selected-note registration; preserve it and prepare a new attributable run; use --replicate only for an intentional repeat")
        def protected_selectors(review):
            _, _, _, comparisons = review_state(review)
            return {selector for required in comparisons.values() for selector in required}
        if not protected_selectors(reconciliation) <= protected_selectors(captured_review):
            raise ResearchError("Reconciliation declares a new protected selector absent from this prepared receipt; preserve it and prepare a new attributable run; use --replicate only for an intentional repeat")
        with zipfile.ZipFile(directory / "source.zip") as archive:
            check_review_snapshot(project, captured_review, archive, snapshot_files(archive))
        active_protocol = validate_protocol(read_json(safe_path(storage, "protocol.json")))
        if active_protocol["budget"] != protocol["budget"]:
            raise ResearchError("Active execution budget differs from this prepared run; prepare a new run under the active budget before launching")
        if environment() != manifest["environment"]:
            raise ResearchError("Runtime environment changed since prepare; prepare a new run")
        if len(launches["claims"]) >= protocol["budget"]["max_runs"]:
            raise ResearchError("Project launch budget exhausted (uncertain claims also consume a slot)")
        result_path = safe_path(storage, "runs", run_id, "result.json")
        log_path = safe_path(storage, "runs", run_id, "run.log")
        if path_exists(result_path) or path_exists(log_path):
            raise ResearchError("Prepared run already contains execution files; inspect it and prepare an explicit replicate")
        source = extract_source(storage, directory)
        command = [part.replace("{python}", sys.executable).replace("{result}", str(result_path))
                   for part in protocol["command"]]
        command[0] = executable_at(command[0], source)
        launched_at = utc_now()
        claim["claimed_at"] = launched_at
        launches["claims"][run_id] = claim
        atomic_json(safe_path(storage, "launches.json"), launches)
        manifest.update(status="launching", claimed_at=launched_at, command=command,
                        source_directory=source.name, runtime_environment=environment())
        atomic_json(directory / "manifest.json", manifest)
    try:
        child_environment = without_git_environment()
        child_environment.update(RESEARCH_SOURCE_COMMIT=manifest["source"]["commit"],
                                 RESEARCH_SOURCE_ROOT=str(source))
        with log_path.open("xb") as log:
            process = subprocess.Popen(command, cwd=source, stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=subprocess.STDOUT, shell=False,
                                       env=child_environment,
                                       start_new_session=os.name != "nt",
                                       creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
            manifest.update(status="running", started_at=utc_now(),
                            process={"pid": process.pid, "advisory_only": True,
                                     "note": "Never use this persisted PID to kill or infer liveness."})
            atomic_json(directory / "manifest.json", manifest)
            try:
                code = process.wait(timeout=protocol["budget"]["timeout_seconds"])
                manifest.update(status="completed" if code == 0 else "failed", exit_code=code)
            except subprocess.TimeoutExpired:
                manifest.update(status="timed_out", cleanup=stop_owned_process(process), exit_code=process.poll())
            except KeyboardInterrupt:
                manifest.update(status="interrupted", cleanup=stop_owned_process(process), exit_code=process.poll())
            log.flush()
            os.fsync(log.fileno())
    except (KeyboardInterrupt, OSError, ValueError, OverflowError) as exc:
        if manifest["status"] in {"completed", "failed", "timed_out", "interrupted"}:
            # Log flush/fsync/close must not replace an observed process outcome.
            manifest["log_error"] = str(exc) or type(exc).__name__
        else:
            interrupted = process is not None or isinstance(exc, KeyboardInterrupt)
            manifest.update(status="interrupted" if interrupted else "launch_failed", error=str(exc))
            if process is not None:
                manifest["cleanup"] = stop_owned_process(process)
            manifest["exit_code"] = process.poll() if process else None
    manifest["ended_at"] = utc_now()
    if manifest["status"] == "completed":
        try:
            safe_path(storage, "runs", run_id, "result.json")
            manifest["evidence"] = result_evidence(result_path, protocol["metric"]["name"])
        except (ResearchError, OSError, KeyboardInterrupt) as exc:
            manifest["evidence"] = {"status": "invalid", "reason": str(exc) or type(exc).__name__}
    else:
        manifest["evidence"] = {"status": "invalid", "reason": "Execution did not complete successfully"}
    try:
        safe_path(storage, "runs", run_id, "run.log")
        if process is not None or path_exists(log_path):
            manifest["log_sha256"] = file_digest(log_path)
    except (ResearchError, OSError, KeyboardInterrupt) as exc:
        # Evidence access failures must not erase an already observed process exit.
        manifest.setdefault("log_error", str(exc) or type(exc).__name__)
    if "log_error" in manifest and manifest["evidence"]["status"] == "valid":
        manifest["evidence"] = {"status": "invalid", "reason": "Cannot verify execution log: " + manifest["log_error"]}
    atomic_json(safe_path(storage, "runs", run_id, "manifest.json"), manifest)
    return manifest


def unresolved_launch(manifest: dict, claimed: bool) -> bool:
    status = manifest.get("status")
    if status in {"launching", "running", "failed", "timed_out", "interrupted"} or (claimed and status == "prepared"):
        return True  # Signals and direct-child reaping do not prove all descendants ended.
    if status == "launch_failed" and ("cleanup" in manifest or manifest.get("process") is not None):
        return True
    return False


def inspect(storage: Path, run_id: str | None) -> dict:
    with project_lock(storage):
        return inspect_locked(storage, run_id)


def inspect_locked(storage: Path, run_id: str | None) -> dict:
    launches = ledger(storage)
    if run_id:
        _, manifest = read_manifest(storage, run_id)
        claimed = run_id in launches["claims"]
        unresolved = unresolved_launch(manifest, claimed)
        return {**manifest, "launch_claimed": claimed, "unresolved": unresolved,
                "guidance": "Recorded state only; unresolved launches need manual reconciliation and must not be retried. Persisted PIDs do not prove liveness."
                if unresolved else "Execution status and evidence validity are separate; use compare for the metric decision."}
    runs = safe_path(storage, "runs")
    summaries = []
    if path_exists(runs):
        for directory in sorted(runs.iterdir()):
            if directory.is_dir() and RUN_ID.fullmatch(directory.name):
                _, manifest = read_manifest(storage, directory.name)
                claimed = directory.name in launches["claims"]
                summaries.append({"id": directory.name, "label": manifest.get("label"),
                                  "status": manifest.get("status"), "evidence": manifest.get("evidence"),
                                  "launch_claimed": claimed,
                                  "unresolved": unresolved_launch(manifest, claimed)})
    return {"runs": summaries, "launch_claims_used": len(launches["claims"])}


def require_completed_run(manifest: dict, claim: Any) -> None:
    if (manifest["status"] != "completed"
            or type(manifest.get("exit_code")) is not int or manifest["exit_code"] != 0
            or manifest["evidence"].get("status") != "valid"):
        raise ResearchError(f"Run is incomplete or has invalid evidence: {manifest['id']}")
    claimed_at = manifest.get("claimed_at")
    if (not isinstance(claim, dict) or not isinstance(claimed_at, str) or not claimed_at
            or claim.get("claimed_at") != claimed_at):
        raise ResearchError(f"Completed run does not match its recorded launch claim: {manifest['id']}")


def verify_completed_evidence(directory: Path, manifest: dict, protocol: dict,
                              *, file_hashes: dict[str, str | None] | None = None) -> None:
    if manifest.get("runtime_environment") != manifest.get("environment"):
        raise ResearchError("Run runtime does not match its prepared environment")
    result = safe_path(directory, "result.json")
    metric = protocol["metric"]["name"]
    observed = result_evidence(result, metric)
    recorded = manifest["evidence"]
    # The primary metric's JSON number type determines the comparison rules.
    if observed != recorded or type(observed["metrics"][metric]) is not type(recorded["metrics"][metric]):
        raise ResearchError(f"Result evidence changed after completion: {manifest['id']}")
    # Python equality permits True == 1, including in secondary metrics.
    for name, value in recorded["metrics"].items():
        finite_number(value, f"recorded metrics.{name}")
    if file_hashes is None:
        log = safe_path(directory, "run.log")
        log_sha256 = file_digest(log) if log.is_file() else None
    else:
        log_sha256 = file_hashes["run.log"]
    if log_sha256 is None or log_sha256 != manifest.get("log_sha256"):
        raise ResearchError(f"Log evidence changed after completion: {manifest['id']}")


def verified_protocol(storage: Path, directory: Path, manifest: dict, claims: dict) -> dict:
    claim = claims.get(manifest["id"])
    require_completed_run(manifest, claim)
    protocol = verify_snapshot(storage, directory, manifest)
    verify_claim_preflight(storage, manifest, claim)
    verify_completed_evidence(directory, manifest, protocol)
    return protocol


def verify_result(storage: Path, run_id: str) -> dict:
    with project_lock(storage):
        directory, manifest = read_manifest(storage, run_id)
        protocol = verified_protocol(storage, directory, manifest, ledger(storage)["claims"])
        if "reference_result" not in protocol:
            raise ResearchError("No reference_result was declared in this run's frozen protocol")
        reference = protocol["reference_result"]
        metric = protocol["metric"]["name"]
        observed = manifest["evidence"]["metrics"][metric]
        # Use the decimal values printed in the frozen records, including at the endpoints.
        difference = abs(Fraction(str(observed)) - Fraction(str(reference["value"])))
        tolerance = Fraction(str(reference["absolute_tolerance"]))
        return {"id": run_id, "metric": metric, "observed": observed, "reference_result": reference,
                "outcome": "within_tolerance" if difference <= tolerance else "outside_tolerance",
                "protocol_sha256": manifest["protocol_sha256"], "source": manifest["source"], "data": manifest["data"],
                "result_sha256": manifest["evidence"]["result_sha256"],
                "scope": "Numeric agreement for the declared primary metric. Assess data use, method and independent replication separately."}


def compare(storage: Path, baseline_id: str, candidate_id: str) -> dict:
    if baseline_id == candidate_id:
        raise ResearchError("Baseline and candidate must be different runs")
    with project_lock(storage):
        launches = ledger(storage)
        pair = [read_manifest(storage, run_id) for run_id in (baseline_id, candidate_id)]
        for directory, manifest in pair:
            verified_protocol(storage, directory, manifest, launches["claims"])
        baseline, candidate = pair[0][1], pair[1][1]
        for key in ("protocol_sha256", "data", "environment"):
            if baseline[key] != candidate[key]:
                raise ResearchError(f"Runs are not comparable: {key} differs")
        metric = baseline["protocol"]["metric"]
        old = finite_number(baseline["evidence"]["metrics"][metric["name"]], "baseline metric")
        new = finite_number(candidate["evidence"]["metrics"][metric["name"]], "candidate metric")
        left, right = (old, new) if metric["direction"] == "minimize" else (new, old)
        threshold = metric["min_improvement"]
        try:
            if isinstance(old, int) != isinstance(new, int):
                integer = old if isinstance(old, int) else new
                if int(float(integer)) != integer:
                    raise ResearchError("Mixed integer/float metrics require an exactly float-representable integer")
            improvement = finite_number(left - right, "metric improvement")
        except OverflowError as exc:
            raise ResearchError("Metric improvement exceeds the supported mixed float/integer range") from exc
        exact_improvement = Fraction(left) - Fraction(right)
        win = exact_improvement > 0 and exact_improvement >= threshold
        return {"baseline": baseline_id, "candidate": candidate_id, "metric": metric["name"],
                "direction": metric["direction"], "baseline_value": old, "candidate_value": new,
                "absolute_improvement": improvement, "min_improvement": threshold,
                "outcome": "win" if win else "no_improvement",
                "scope": ("Primary-metric decision uses the exact stored numbers. "
                          "The reported floating-point improvement can be rounded. "
                          "Scientific validity requires the declared research protocol.")}


EVIDENCE_LIMIT = 262144
STREAM_TRANSPORTS = {"stream-v1", "stream-v2"}
READER_TEXT_LIMIT = 6144
READER_OUTPUT_LIMIT = 16384
READER_INDEX_FORMATS = ("page-cache-v1", "page-cache-v2")
READER_INDEX_BATCH = 32
READER_INDEX_LIMIT = READER_INDEX_BATCH * READER_OUTPUT_LIMIT + 1024
READER_OUTPUT_HINT = (
    "For each generated reader page, request max_output_tokens=16384 or more where supported and preserve "
    "the complete outer result. Frames are capped at 16384 UTF-8 bytes including the final newline; "
    "bytes are not tokens, and platform delivery is not verified."
)
SOURCE_RECORD_REFERENCE = re.compile(r"""(?:\A|[\s`"'(\[{])source:([0-9a-f]{64})(?=\Z|[\s`"')\]},;.!?])""")
HOOK_LIMIT = 1048576
EVIDENCE_PRIVATE_KEYS = {"encrypted_content", "reasoning", "reasoning_content", "private_context",
                         "transcript_path", "agent_transcript_path", "session_path", "authorization",
                         "access_token", "refresh_token"}
EVIDENCE_PRIVATE_PATH = re.compile(r"(?i)(?:(?<![a-z0-9])[a-z]:[\\/]|/(?:users|home)/|[\\/]\.codex[\\/](?:sessions|memories))")


def evidence_id(value: Any) -> str:
    try:
        valid = isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        valid = False
    if not valid:
        raise ResearchError("Evidence requires a canonical native session identity")
    return value


def evidence_paths(argument: str) -> tuple[Path, Path]:
    project = Path(argument).absolute()
    if not project.is_dir():
        raise ResearchError("Evidence --project must be an existing directory")
    # Inspect the selected spelling before resolve expands Windows short names.
    # Resolving first would also hide a selected link or ancestor junction.
    for component in (*reversed(project.parents), project):
        metadata = component.lstat()
        if stat.S_ISLNK(metadata.st_mode) or (os.name == "nt" and
                metadata.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ResearchError(f"Links or reparse points are not allowed in evidence project paths: {component}")
    project = project.resolve()
    safe_path(project)
    return project, safe_path(project, ".research")


def evidence_artifact(project: Path, name: str) -> Path:
    if not isinstance(name, str):
        raise ResearchError("Evidence artifact paths must be strings")
    path = review_path(project, name)
    if name.casefold().split("/")[0] == ".codex" or name.casefold().startswith(".research/evidence/"):
        raise ResearchError("Evidence artifacts cannot select configuration or generated evidence")
    return path


def evidence_envelope(path: Path) -> dict:
    envelope = read_json(path)
    exact_keys(envelope, {"value", "sha256", "recorded_at"}, "evidence receipt")
    if (not isinstance(envelope["value"], dict) or digest(envelope["value"]) != envelope["sha256"]
            or not isinstance(envelope["recorded_at"], str) or not envelope["recorded_at"]):
        raise ResearchError("Invalid evidence receipt")
    return envelope


def evidence_read(path: Path) -> dict:
    return evidence_envelope(path)["value"]


def evidence_output(value: dict) -> bytes:
    return canonical(value) + b"\n"


def evidence_reader_call_source(command: str | None) -> str | None:
    if command is None:
        return None
    arguments = json.dumps({"cmd": command, "max_output_tokens": 16384})
    return ('// @exec: {"max_output_tokens": 16384}\n'
            f'const {{ output, ...metadata }} = await tools.exec_command({arguments});\n'
            'text(metadata);\ntext(output);')


def evidence_command_argv(command: Any) -> list[str] | None:
    """Parse literal reader arguments, never expansions or compound shell code."""
    if not isinstance(command, str):
        return None
    if any(char in command for char in "\r\n\0"):
        return None
    powershell = command.startswith("& ")
    source = command[2:] if powershell else command
    pattern = r'''\s*('(?:[^']|'')*'|"[^"`$]*"|[^\s'"`$;&|<>(){}#@]+)'''
    parts, offset = [], 0
    while source[offset:].strip():
        token = re.match(pattern, source[offset:])
        if token is None:
            return None
        value = token[1]
        if powershell:
            value = value[1:-1].replace("''", "'") if value.startswith("'") else value[1:-1] if value.startswith('"') else value
        else:
            try:
                decoded = shlex.split(value)
                if len(decoded) != 1:
                    return None
                value = decoded[0]
            except ValueError:
                return None
        parts.append(value)
        offset += token.end()
    if not powershell:
        try:
            parts = shlex.split(source)
        except ValueError:
            return None
    if (len(parts) in (9, 13) and parts[1:4] == ["-X", "utf8", "-B"]
            and parts[5] == "evidence" and parts[6] in {"readback", "sources", "next"}
            and parts[7] == "--project"):
        if len(parts) == 13 and (parts[9] != "--receipt" or parts[11] != "--page"
                or not re.fullmatch(r"[0-9a-f]{64}", parts[10])
                or not re.fullmatch(r"0|[1-9][0-9]*", parts[12])):
            return None
        return parts
    return None


def evidence_command_project(command: Any) -> str | None:
    parts = evidence_command_argv(command)
    return parts[8] if parts else None


def evidence_reader_intent(activation: dict, tool_input: Any) -> bool:
    """Diagnostic hint only; management commands are not failed reader attempts."""
    if not isinstance(tool_input, dict):
        return False
    expected = evidence_command_argv(activation.get("readback_command"))
    for key in ("command", "cmd"):
        command = tool_input.get(key)
        if not isinstance(command, str):
            continue
        try:
            parts = shlex.split(command[2:] if command.startswith("& ") else command)
        except ValueError:
            continue
        if not parts:
            continue
        executable = parts[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
        if not (re.fullmatch(r"(?:python(?:w|[0-9.]*)|py|pypy[0-9]*)(?:\.exe)?", executable)
                or expected and os.path.normcase(parts[0]) == os.path.normcase(expected[0])):
            continue
        if any(parts[i] == "evidence" and parts[i + 1] in {"readback", "sources", "next"}
               and parts[i - 1].lower().endswith(".py")
               and not any(option.startswith(("-c", "-m")) for option in parts[1:i - 1])
               for i in range(1, len(parts) - 1)):
            return True
    return False


def evidence_reader_command(activation: dict, reader: str, receipt_id: str, index: int) -> str:
    return activation[reader + "_command"] + f" --receipt {receipt_id} --page {index}"


def evidence_reader_request(activation: dict, tool_input: Any) -> tuple | None:
    if not isinstance(tool_input, dict) or set(tool_input) != {"command"}:
        return None
    if activation.get("reader_transport") == "stream-v2":
        parts = evidence_command_argv(tool_input["command"])
        if parts is None:
            return None
        reader = parts[6]
        expected = evidence_command_argv(activation.get(reader + "_command"))
        if expected is None:
            return None
        for index in (0, 4, 8):
            # Accept only the same absolute file/project spelling under this OS.
            # No executable aliases, symlink resolution or shell evaluation.
            if (not Path(parts[index]).is_absolute() or ".." in Path(parts[index]).parts
                    or os.path.normcase(os.path.normpath(parts[index])) != os.path.normcase(expected[index])):
                return None
        if reader == "next":
            return ("readback", None, None) if len(parts) == 9 else None
        return (reader, parts[10], int(parts[12])) if len(parts) == 13 else (reader, None, 0)
    if activation.get("next_command") and tool_input["command"] == activation["next_command"]:
        return "readback", None, None
    for reader in ("readback", "sources"):
        command = activation.get(reader + "_command")
        if not command:
            continue
        if tool_input["command"] == command:
            return reader, None, 0
        if activation.get("reader_transport") not in {"pages-v1", *STREAM_TRANSPORTS} or not isinstance(tool_input["command"], str):
            continue
        suffix = re.fullmatch(re.escape(command) + r" --receipt ([0-9a-f]{64}) --page (0|[1-9][0-9]*)", tool_input["command"])
        if suffix:
            return reader, suffix[1], int(suffix[2])
    return None


def evidence_reader_bundle(directory: Path, activation: dict, reader: str, receipt_id: str) -> dict:
    if not isinstance(receipt_id, str) or not re.fullmatch(r"[0-9a-f]{64}", receipt_id):
        raise ResearchError("Invalid reader receipt")
    bundle = evidence_read(safe_path(directory, f"{reader}-{receipt_id}.json"))
    if (digest(bundle) != receipt_id or bundle.get("generation") != activation["id"]
            or bundle.get("session_id") != directory.name
            or (not bundle.get("parts") and len(canonical(bundle)) > EVIDENCE_LIMIT)):
        raise ResearchError("Reader receipt binding mismatch")
    return bundle


def evidence_reader_frame(activation: dict, reader: str, receipt_id: str, page: dict,
                          next_index: int | None) -> dict:
    frame = {"status": "emitted", "reader": reader, "receipt_id": receipt_id,
             "generation": activation["id"], "page": page,
             "next_command": evidence_reader_command(activation, reader, receipt_id, next_index)
                             if next_index is not None else None}
    # Old generations must reproduce their original frame bytes and page sizes.
    if activation.get("reader_call_template") == "functions-exec-v1":
        frame["next_functions_exec_source"] = evidence_reader_call_source(frame["next_command"])
    if activation.get("reader_transport") == "stream-v2":
        frame["current_evidence"] = "not_checked; immutable snapshot page only"
    return frame


def evidence_reader_pages(activation: dict, reader: str, receipt_id: str, bundle: dict,
                          directory: Path | None = None):
    if reader == "readback" and activation.get("reader_transport") in STREAM_TRANSPORTS:
        return EvidenceFrames(directory, activation, receipt_id, bundle)
    raw, fragments, offset, start = canonical(bundle), [], 0, 0
    if len(raw) > EVIDENCE_LIMIT:
        raise ResearchError("Evidence bundle exceeds the supported return limit")
    text = raw.decode("utf-8")
    # N bounds every numeric field and the longest continuation index. Reserve
    # its full command once; this is a size bound, never an emitted page.
    reserved = evidence_reader_frame(activation, reader, receipt_id,
                                    {"index": len(raw), "count": len(raw), "offset": len(raw),
                                     "total_bytes": len(raw), "text": ""}, len(raw))
    capacity = READER_OUTPUT_LIMIT - len(evidence_output(reserved))
    empty_size = len(canonical(""))
    while offset < len(raw):
        end = min(offset + READER_TEXT_LIMIT, len(raw))
        while end < len(raw) and raw[end] & 0xC0 == 0x80:
            end -= 1
        floor = raw[offset:end].decode("utf-8")
        if len(canonical(floor)) - empty_size > capacity:
            raise ResearchError("Reader slice floor exceeds the complete native output limit; coverage incomplete")
        low, high = len(floor), min(len(text) - start, capacity)
        while low < high:
            middle = (low + high + 1) // 2
            if len(canonical(text[start:start + middle])) - empty_size <= capacity:
                low = middle
            else:
                high = middle - 1
        fragment = text[start:start + low]
        fragments.append((offset, fragment))
        offset += len(fragment.encode("utf-8"))
        start += low
    pages = []
    for index, (offset, text) in enumerate(fragments):
        frame = evidence_reader_frame(activation, reader, receipt_id,
                                      {"index": index, "count": len(fragments), "offset": offset,
                                       "total_bytes": len(raw), "text": text},
                                      index + 1 if index + 1 < len(fragments) else None)
        if len(evidence_output(frame)) > READER_OUTPUT_LIMIT:
            raise ResearchError("Reader frame exceeds the complete native output limit; coverage incomplete")
        pages.append(frame)
    return pages


def evidence_page_matches(directory: Path, activation: dict, reader: str, receipt_id: str,
                          bundle: dict, *, frames: list[dict] | None = None) -> tuple[list, list]:
    if frames is None:
        frames = evidence_reader_pages(activation, reader, receipt_id, bundle, directory)
    matches = []
    for index in range(len(frames)):
        path = safe_path(directory, f"page-matched-{reader}-{receipt_id}-{index}.json")
        if not path_exists(path):
            continue
        frame = frames[index]
        match = evidence_read(path)
        fields = {"call", "phase", "status", "request_sha256", "response_sha256", "receipt_id", "generation", "page"}
        if activation.get("reader_transport") == "stream-v2":
            fields.add("request")
        exact_keys(match, fields, "native reader page match")
        if (not isinstance(match["call"], str) or not re.fullmatch(r"[0-9a-f]{64}", match["call"])
                or type(match["page"]) is not int):
            raise ResearchError("Invalid matched native call")
        pre = evidence_read(safe_path(directory, f"reader-{activation['id']}-{match['call']}-pre.json"))
        post = evidence_read(safe_path(directory, f"reader-{activation['id']}-{match['call']}-post.json"))
        commands = [evidence_reader_command(activation, reader, receipt_id, index)]
        if reader == "readback" and activation.get("next_command"):
            commands.append(activation["next_command"])
        if index == 0:
            commands.append(activation[reader + "_command"])
        expected_pre = {"call": match["call"], "phase": "PreToolUse", "status": "attempted",
                        "request_sha256": match["request_sha256"]}
        request_valid = match["request_sha256"] in {digest({"command": command}) for command in commands}
        if activation.get("reader_transport") == "stream-v2":
            request = pre.get("request")
            expected_pre["request"] = request
            request_valid = (digest(request) == match["request_sha256"]
                             and evidence_reader_request(activation, request) in {
                                 (reader, receipt_id, index), (reader, None, None),
                                 (reader, None, 0) if index == 0 else (None, None, None)})
        expected = {**expected_pre, "phase": "PostToolUse", "status": "reader_page_matched",
                    "response_sha256": digest(evidence_output(frame).decode("utf-8")),
                    "receipt_id": receipt_id, "generation": activation["id"], "page": index}
        if (pre != expected_pre or match != post or match != expected
                or not request_valid):
            raise ResearchError("Invalid native reader page binding")
        matches.append({"index": index, "call": match["call"]})
    return frames, matches


def evidence_reader_aggregate(activation: dict, reader: str, receipt_id: str, matches: list) -> dict:
    return {"transport": activation.get("reader_transport", "pages-v1") if reader == "readback" else "pages-v1", "reader": reader, "receipt_id": receipt_id,
            "generation": activation["id"], "status": "source_response_matched" if reader == "sources" else "native_response_matched",
            "pages": matches}


def evidence_reader_progress(directory: Path, activation: dict, reader: str, receipt_id: str, bundle: dict,
                             verified: tuple | None = None, aggregate_matched: bool = False) -> dict:
    frames, matches = verified or (evidence_stream_matches(directory, activation, receipt_id, bundle)
                       if reader == "readback" and bundle.get("parts") else
                       evidence_page_matches(directory, activation, reader, receipt_id, bundle))
    present = {match["index"] for match in matches}
    # A complete set without its aggregate can be repaired by an explicit local reread.
    next_index = next((index for index in range(len(frames)) if index not in present), 0)
    command = None
    if not aggregate_matched and activation.get("state") != "closed":
        command = evidence_reader_command(activation, reader, receipt_id, next_index)
    return {"matched_pages": len(matches), "total_pages": len(frames),
            "reused_pages": sum("reused_from" in match for match in matches), "next_command": command,
            "remaining_pages": len(frames) - len(matches),
            "next_functions_exec_source": evidence_reader_call_source(command)}


def evidence_write(path: Path, value: dict, *, immutable: bool = False) -> None:
    if immutable and path_exists(path):
        if evidence_read(path) != value:
            raise ResearchError("Conflicting evidence receipt; original preserved")
        return
    atomic_json(path, {"value": value, "sha256": digest(value), "recorded_at": utc_now()})


def evidence_session(project: Path, directory: Path, session_id: str) -> dict | None:
    path = safe_path(directory, "session.json")
    if not path_exists(path):
        return None
    state = evidence_read(path)
    exact_keys(state, {"schema_version", "project", "session_id", "owner_thread_id", "activations"}, "evidence session")
    if (type(state["schema_version"]) is not int or state["schema_version"] != 1
            or state["project"] != str(project) or state["session_id"] != session_id
            or state["owner_thread_id"] != session_id or not isinstance(state["activations"], list)
            or not state["activations"]):
        raise ResearchError("Invalid evidence session binding")
    for item in state["activations"]:
        fields = {"id", "artifacts", "public_web", "experiment", "handler_sha256", "readback_command",
                  "state", "opened_at", "closed_at", "reason", "latest_readback"}
        # Retain original generations without inventing source acknowledgements.
        if isinstance(item, dict) and "record" in item:
            fields |= {"record", "sources_command"}
        if isinstance(item, dict) and "reader_transport" in item:
            fields |= {"reader_transport", "latest_sources"}
        if isinstance(item, dict) and "reader_call_template" in item:
            fields.add("reader_call_template")
        if isinstance(item, dict) and "reader_index" in item:
            fields.add("reader_index")
            if item["reader_index"] not in READER_INDEX_FORMATS or item.get("reader_transport") != "stream-v2":
                raise ResearchError("Invalid reader index format")
        if isinstance(item, dict) and item.get("reader_transport") in STREAM_TRANSPORTS:
            fields |= {"scope_version", "next_command", "hook_root"}
        exact_keys(item, fields, "evidence activation")
        if "reader_call_template" in item and (item["reader_call_template"] != "functions-exec-v1"
                or item.get("reader_transport") not in {"pages-v1", *STREAM_TRANSPORTS}):
            raise ResearchError("Invalid reader call template binding")
        if "reader_transport" in item and (item["reader_transport"] not in {"pages-v1", *STREAM_TRANSPORTS}
                or (item["latest_sources"] is not None and not re.fullmatch(r"[0-9a-f]{64}", str(item["latest_sources"])))):
            raise ResearchError("Invalid reader transport binding")
        if item.get("reader_transport") in STREAM_TRANSPORTS and (type(item["scope_version"]) is not int
                or item["scope_version"] < 1 or not isinstance(item["next_command"], str)):
            raise ResearchError("Invalid scope version")
        if item.get("reader_transport") in STREAM_TRANSPORTS:
            scope = evidence_read(safe_path(directory, f"scope-{item['id']}-{item['scope_version']}.json"))
            if scope["version"] != item["scope_version"] or scope["artifacts"] != item["artifacts"]:
                raise ResearchError("Active scope differs from its immutable version")
            if item["public_web"]:
                evidence_paths(item["hook_root"])
            elif item["hook_root"] is not None:
                raise ResearchError("Public-web routing requires public-web scope")
        if (not isinstance(item["id"], str) or not re.fullmatch(r"[0-9a-f]{32}", item["id"])
                or item["state"] not in {"active", "closed"} or type(item["public_web"]) is not bool
                or type(item["experiment"]) is not bool or not isinstance(item["artifacts"], list)
                or not item["artifacts"] or not isinstance(item["readback_command"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", str(item["handler_sha256"]))
                or (item["latest_readback"] is not None and not re.fullmatch(r"[0-9a-f]{64}", str(item["latest_readback"])))):
            raise ResearchError("Invalid evidence activation")
        if (not isinstance(item["opened_at"], str) or not item["opened_at"]
                or (item["state"] == "active" and (item["closed_at"] is not None or item["reason"] is not None))
                or (item["state"] == "closed" and (not isinstance(item["closed_at"], str) or not item["closed_at"]
                                                    or not isinstance(item["reason"], str) or not item["reason"].strip()))):
            raise ResearchError("Invalid evidence activation lifecycle")
        for name in item["artifacts"]:
            evidence_artifact(project, name)
        if len(set(item["artifacts"])) != len(item["artifacts"]):
            raise ResearchError("Duplicate evidence artifacts")
        if "record" in item:
            if item["public_web"]:
                if (item["record"] not in item["artifacts"] or not isinstance(item["sources_command"], str)
                        or not item["sources_command"]):
                    raise ResearchError("Invalid evidence source boundary")
            elif item["record"] is not None or item["sources_command"] is not None:
                raise ResearchError("Source boundary requires public web activation")
    if any(item["state"] != "closed" for item in state["activations"][:-1]):
        raise ResearchError("Prior evidence activation is not closed")
    return state


def evidence_file_stamp(path: Path) -> list[int]:
    info = path.stat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def evidence_cache_activation(directory: Path, state: dict) -> None:
    activation = state["activations"][-1]
    if activation.get("reader_index") in READER_INDEX_FORMATS:
        evidence_write(safe_path(directory, "reader-state.json"), {
            "project": state["project"], "session_id": state["session_id"],
            "session_stamp": evidence_file_stamp(safe_path(directory, "session.json")),
            "scope_stamp": evidence_file_stamp(safe_path(directory, f"scope-{activation['id']}-{activation['scope_version']}.json")),
            "activation": {key: value for key, value in activation.items() if key != "artifacts"}})


def evidence_save_session(directory: Path, state: dict) -> None:
    evidence_write(safe_path(directory, "session.json"), state)
    evidence_cache_activation(directory, state)


def evidence_reader_activation(project: Path, directory: Path, session_id: str, *, refresh: bool = False) -> dict | None:
    """Reader routing cache only. Full session and scope remain check/close authority."""
    path = safe_path(directory, "reader-state.json")
    if path_exists(path):
        cache = evidence_read(path)
        exact_keys(cache, {"project", "session_id", "session_stamp", "scope_stamp", "activation"}, "reader state cache")
        activation = cache["activation"]
        if (cache["project"] != str(project) or cache["session_id"] != session_id
                or not isinstance(activation, dict) or activation.get("reader_index") not in READER_INDEX_FORMATS
                or not re.fullmatch(r"[0-9a-f]{32}", str(activation.get("id")))
                or type(activation.get("scope_version")) is not int):
            raise ResearchError("Invalid reader cache binding")
        # Metadata invalidates this cache; it never establishes evidence identity.
        if (cache["session_stamp"] == evidence_file_stamp(safe_path(directory, "session.json"))
                and cache["scope_stamp"] == evidence_file_stamp(safe_path(directory,
                    f"scope-{activation['id']}-{activation['scope_version']}.json"))):
            return activation
    state = evidence_session(project, directory, session_id)
    if state is not None and refresh:
        evidence_cache_activation(directory, state)
    return state["activations"][-1] if state else None


def evidence_dependencies(project: Path, storage: Path, experiment: bool, *, input_failures: list[dict] | None = None) -> dict:
    if not experiment:
        return {"experiment_attached": False, "ready": True}
    project_paths(str(project))  # Existing Git contract; no discovery for literature.
    protocol = validate_protocol(read_json(safe_path(storage, "protocol.json")))
    review = load_review(storage, required=True)
    result = {"experiment_attached": True, "ready": True, "active_protocol": protocol, "reconciliation": review,
              "coverage": reconciliation_coverage(review), "launches": ledger(storage), "runs": []}
    if input_failures is None:
        input_failures = record_entries(storage, kind="input_failure")
    if input_failures:
        result["input_failures"] = input_failures
    try:
        check_review(project, review, current=True)
    except ResearchError as exc:
        result.update(ready=False, reconciliation_issue=str(exc))
    runs = safe_path(storage, "runs")
    claims = result["launches"]["claims"]
    for directory in sorted(runs.iterdir()) if path_exists(runs) else []:
        if not directory.is_dir() or not RUN_ID.fullmatch(directory.name):
            continue
        _, manifest = read_manifest(storage, directory.name)
        claimed = directory.name in claims
        claim = claims.get(directory.name)
        unresolved = unresolved_launch(manifest, claimed)
        files = {name: file_digest(safe_path(directory, name)) if safe_path(directory, name).is_file() else None
                 for name in ("manifest.json", "source.zip", "result.json", "run.log")}
        run = {"manifest": manifest, "files": files, "unresolved": unresolved}
        try:
            protocol = verify_snapshot(storage, directory, manifest)
            if manifest.get("preflight_record"):
                run["preflight"] = preflight_receipt(project, storage, manifest["preflight_record"])
            release = verify_claim_preflight(storage, manifest, claim)
            if release:
                run["launch_preflight"] = release
            if manifest["status"] == "completed":
                require_completed_run(manifest, claim)
                verify_completed_evidence(directory, manifest, protocol, file_hashes=files)
        except (ResearchError, OSError, ValueError, zipfile.BadZipFile) as exc:
            run["evidence_issue"] = str(exc)
            result["ready"] = False
        result["runs"].append(run)
        if unresolved:
            result["ready"] = False
    return result


def evidence_captures(project: Path, directory: Path, activation: dict) -> tuple[dict, list]:
    catalog, calls, complete, recoveries = [], {}, True, []
    for path in sorted(path for path in directory.iterdir() if path.match(f"web-{activation['id']}-*.json")):
        envelope = evidence_envelope(safe_path(directory, path.name))
        record = envelope["value"]
        call, phase = record.get("call"), record.get("phase")
        suffix = {"PreToolUse": "pre", "PostToolUse": "post"}.get(phase) if isinstance(phase, str) else None
        if (phase == "conflict" and record.get("status") == "incomplete"
                and isinstance(record.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", record["sha256"])):
            suffix = "conflict-" + record["sha256"]
        if (not isinstance(call, str) or not re.fullmatch(r"[0-9a-f]{64}", call)
                or suffix is None or path.name != f"web-{activation['id']}-{call}-{suffix}.json"):
            raise ResearchError("Public web capture receipt identity mismatch")
        reference = {"path": str(path.relative_to(project)), "sha256": file_digest(path)}
        catalog.append(reference)
        calls.setdefault(call, {})[phase] = (record, envelope["recorded_at"],
                                           {**reference, "path": path.relative_to(project).as_posix()})
        complete = complete and record["status"] in {"attempted", "captured_text"}
        if record.get("recovery"):
            recoveries.append({"receipt": reference, **record["recovery"]})
    captures = []
    for phases in calls.values():
        complete = complete and {key: value[0]["status"] for key, value in phases.items()} == {
            "PreToolUse": "attempted", "PostToolUse": "captured_text"}
        if "PreToolUse" not in phases or "PostToolUse" not in phases:
            continue
        pre, post = phases["PreToolUse"], phases["PostToolUse"]
        if pre[0]["status"] == "attempted" and post[0]["status"] == "captured_text":
            if not (pre[0]["request_sha256"] == post[0]["request_sha256"]
                    == digest(pre[0]["request"]) == digest(post[0]["request"])):
                raise ResearchError("Public web capture request binding mismatch")
            references = [pre[2], post[2]]
            captures.append({"id": digest(references), "request": pre[0]["request"], "captured_at": post[1],
                             "receipts": references, "returned_text": post[0]["returned_text"]})
    status = {"complete": complete, "receipts": catalog}
    if recoveries:
        status["recoverable_failures"] = recoveries
    return status, captures


def evidence_native_match(directory: Path, activation: dict, receipt_id: str, reader: str, matched: dict) -> bool:
    if reader == "readback" and activation.get("reader_transport") in STREAM_TRANSPORTS:
        bundle = evidence_reader_bundle(directory, activation, reader, receipt_id)
        frames, matches = evidence_stream_matches(directory, activation, receipt_id, bundle)
        frames.verify_units()
        return len(matches) == len(frames) and matched == evidence_reader_aggregate(activation, reader, receipt_id, matches)
    if activation.get("reader_transport") in {"pages-v1", *STREAM_TRANSPORTS}:
        exact_keys(matched, {"transport", "reader", "receipt_id", "generation", "status", "pages"}, "native reader aggregate")
        if not isinstance(matched["pages"], list):
            raise ResearchError("Invalid native reader page coverage")
        for item in matched["pages"]:
            exact_keys(item, {"index", "call"}, "native reader page reference")
            if type(item["index"]) is not int or not isinstance(item["call"], str):
                raise ResearchError("Invalid native reader page reference")
        bundle = evidence_reader_bundle(directory, activation, reader, receipt_id)
        frames, matches = evidence_page_matches(directory, activation, reader, receipt_id, bundle)
        return (len(matches) == len(frames)
                and b"".join(frame["page"]["text"].encode("utf-8") for frame in frames) == canonical(bundle)
                and matched == evidence_reader_aggregate(activation, reader, receipt_id, matches))
    exact_keys(matched, {"call", "phase", "status", "request_sha256", "response_sha256", "receipt_id", "generation"}, "native reader match")
    if not re.fullmatch(r"[0-9a-f]{64}", str(matched["call"])):
        raise ResearchError("Invalid matched native call")
    post = evidence_read(safe_path(directory, f"reader-{activation['id']}-{matched['call']}-post.json"))
    pre = evidence_read(safe_path(directory, f"reader-{activation['id']}-{matched['call']}-pre.json"))
    expected_pre = {"call": matched["call"], "phase": "PreToolUse", "status": "attempted",
                    "request_sha256": digest({"command": activation[reader + "_command"]})}
    return (matched == post and pre == expected_pre and matched["request_sha256"] == pre["request_sha256"]
            and matched["receipt_id"] == receipt_id and matched["generation"] == activation["id"]
            and matched["status"] == ("source_response_matched" if reader == "sources" else "native_response_matched")
            and matched["phase"] == "PostToolUse")


def evidence_sources(project: Path, directory: Path, activation: dict) -> tuple[dict, list]:
    result = {"ready": True, "pending_reads": [], "missing_record_refs": [], "next_command": None,
              "next_functions_exec_source": None}
    if not activation["public_web"]:
        return result, []
    if "record" not in activation:
        return {**result, "ready": False, "issue": "Legacy public-web activation has no source-reader boundary; preserve it and close incomplete before a new explicit activation."}, []
    _, captures = evidence_captures(project, directory, activation)
    pending = []
    for capture in captures:
        match_path = safe_path(directory, f"source-matched-{capture['id']}.json")
        matched = False
        if path_exists(match_path):
            match = evidence_read(match_path)
            receipt_id = match.get("receipt_id")
            if not isinstance(receipt_id, str) or not re.fullmatch(r"[0-9a-f]{64}", receipt_id):
                raise ResearchError("Invalid source reader receipt")
            bundle = evidence_read(safe_path(directory, f"sources-{receipt_id}.json"))
            matched = (digest(bundle) == receipt_id and bundle.get("capture") == capture
                       and bundle.get("generation") == activation["id"]
                       and bundle.get("session_id") == directory.name
                       and evidence_native_match(directory, activation, receipt_id, "sources", match))
        if not matched:
            pending.append(capture)
    text, record_references, literal_references = "", set(), set()
    if captures:
        path = evidence_artifact(project, activation["record"])
        if path_exists(path):
            if not path.is_file() or not stat.S_ISREG(path.stat().st_mode):
                raise ResearchError("Evidence record must be a regular UTF-8 file")
            if activation.get("reader_transport") in STREAM_TRANSPORTS:
                required_paths = {ref["path"] for capture in captures for ref in capture["receipts"]}
                with path.open(encoding="utf-8", newline="") as stream:
                    for line in stream:
                        record_references.update(SOURCE_RECORD_REFERENCE.findall(line))
                        literal_references.update(name for name in required_paths if name in line)
            else:
                with path.open("rb") as stream:
                    raw = stream.read(EVIDENCE_LIMIT + 1)
                if len(raw) > EVIDENCE_LIMIT:
                    raise ResearchError("Evidence record exceeds the supported whole-text limit")
                text = raw.decode("utf-8")
    result["pending_reads"] = [capture["id"] for capture in pending]
    if pending:
        result["next_command"] = activation["sources_command"]
        receipt_id = activation.get("latest_sources")
        if receipt_id:
            bundle = evidence_reader_bundle(directory, activation, "sources", receipt_id)
            if bundle.get("capture") == pending[0]:
                result["reader_progress"] = evidence_reader_progress(directory, activation, "sources", receipt_id, bundle)
                result["next_command"] = result["reader_progress"]["next_command"]
        result["next_functions_exec_source"] = evidence_reader_call_source(result["next_command"])
    record_references.update(SOURCE_RECORD_REFERENCE.findall(text))
    result["missing_record_refs"] = [ref["path"] for capture in captures for ref in capture["receipts"]
                                      if capture["id"] not in record_references and ref["path"] not in text
                                      and ref["path"] not in literal_references]
    result["ready"] = not (pending or result["missing_record_refs"])
    if not result["ready"]:
        result["issue"] = ("Saved sources require their exact native reader response and references in the current record. "
                           "Complete every pending reader page using next_command, retain each capture's "
                           "record_reference or its complete literal receipt paths in "
                           + activation["record"] + ", then check again.")
    return result, pending


def evidence_snapshot(project: Path, storage: Path, directory: Path, activation: dict) -> dict:
    if activation.get("reader_transport") in STREAM_TRANSPORTS:
        return evidence_inventory(project, storage, directory, activation)[0]
    artifacts, total = [], 0
    for name in activation["artifacts"]:
        path = evidence_artifact(project, name)
        if not path.is_file() or not stat.S_ISREG(path.stat().st_mode):
            raise ResearchError(f"Required evidence artifact missing or not a regular file: {name}")
        with path.open("rb") as stream:
            raw = stream.read(EVIDENCE_LIMIT + 1)
        total += len(raw)
        if total > EVIDENCE_LIMIT:
            raise ResearchError("Evidence readback exceeds the supported whole-text limit; coverage incomplete")
        artifacts.append({"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                          "text": raw.decode("utf-8")})
    web, _ = evidence_captures(project, directory, activation)
    return {"artifacts": artifacts, "dependencies": evidence_dependencies(project, storage, activation["experiment"]),
            "web": web}


def evidence_companion_units(value: dict) -> dict[str, bytes]:
    """Lossless factoring of repeated large values; every reference retains its field path."""
    counts, values, identities = {}, {}, {}

    def collect(item):
        raw = canonical(item)
        if len(raw) < 1024:
            return
        identity = hashlib.sha256(raw).hexdigest()
        identities[id(item)] = identity
        counts[identity] = counts.get(identity, 0) + 1
        values[identity] = item
        for child in item.values() if isinstance(item, dict) else item if isinstance(item, list) else ():
            collect(child)

    collect(value)
    shared = {identity for identity, count in counts.items() if count > 1}
    pending, encoded = {"dependencies": value}, {}
    while pending:
        name, original = pending.popitem()
        refs = []

        def replace(item, path):
            identity = identities.get(id(item))
            if path and identity in shared:
                target = "dependency:" + identity
                refs.append({"path": path, "unit": target})
                if target not in encoded:
                    pending[target] = values[identity]
                return None
            if isinstance(item, dict):
                return {key: replace(child, [*path, key]) for key, child in item.items()}
            if isinstance(item, list):
                return [replace(child, [*path, index]) for index, child in enumerate(item)]
            return item

        tree = replace(original, [])
        encoded[name] = canonical({"value": tree, "references": refs})
    return {name: encoded[name] for name in sorted(encoded)}


def evidence_companion_restore(units: dict[str, bytes]) -> dict:
    """Validate all edges and reconstruct exactly the original dependency value."""
    restored, visiting = {}, set()

    def restore(name):
        if name in restored:
            return restored[name]
        if name in visiting or name not in units:
            raise ResearchError("Cyclic or missing companion reference")
        visiting.add(name)
        node = json.loads(units[name], parse_constant=reject_constant, object_pairs_hook=unique_json_object)
        exact_keys(node, {"value", "references"}, "companion unit")
        if not isinstance(node["references"], list):
            raise ResearchError("Invalid companion references")
        paths = []
        for ref in node["references"]:
            exact_keys(ref, {"path", "unit"}, "companion reference")
            path = ref["path"]
            if (not isinstance(path, list) or not path or any(type(key) not in (str, int) for key in path)
                    or not isinstance(ref["unit"], str) or not re.fullmatch(r"dependency:[0-9a-f]{64}", ref["unit"])
                    or any(path[:len(old)] == old or old[:len(path)] == path for old in paths)):
                raise ResearchError("Invalid or overlapping companion reference path")
            paths.append(path)
            parent = node["value"]
            for key in path:
                if not ((isinstance(parent, dict) and type(key) is str and key in parent)
                        or (isinstance(parent, list) and type(key) is int and 0 <= key < len(parent))):
                    raise ResearchError("Companion reference path does not exist")
                child = parent[key]
                parent = child
            parent = node["value"]
            for key in path[:-1]:
                parent = parent[key]
            if parent[path[-1]] is not None:
                raise ResearchError("Companion reference overwrites a value")
            parent[path[-1]] = restore(ref["unit"])
        result = node["value"]
        if name != "dependencies" and digest(result) != name[11:]:
            raise ResearchError("Companion reference content changed")
        visiting.remove(name)
        restored[name] = result
        return result

    value = restore("dependencies")
    if set(restored) != set(units) or not isinstance(value, dict):
        raise ResearchError("Companion units are not fully referenced")
    return value


def evidence_inventory(project: Path, storage: Path, directory: Path, activation: dict) -> tuple[dict, Any]:
    """Hash file bytes without loading the corpus; companion state has its own unit."""
    artifacts = []
    for name in activation["artifacts"]:
        path = evidence_artifact(project, name)
        if not path.is_file() or not stat.S_ISREG(path.stat().st_mode):
            raise ResearchError(f"Required evidence artifact missing or not regular: {name}")
        artifacts.append({"path": name, "bytes": path.stat().st_size, "sha256": file_digest(path)})
    dependencies = evidence_dependencies(project, storage, activation["experiment"])
    raw = canonical(dependencies)
    companion = {"experiment_attached": activation["experiment"], "ready": dependencies["ready"],
                 "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    if activation.get("reader_transport") == "stream-v2":
        units = evidence_companion_units(dependencies)
        companion.update(format="references-v1", decoded_bytes=len(raw), bytes=sum(map(len, units.values())),
                         units=[{"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                                for name, data in units.items()])
        raw = units
    web, _ = evidence_captures(project, directory, activation)
    return {"artifacts": artifacts, "dependencies": companion, "web": web}, raw


def evidence_blob(directory: Path, raw: bytes) -> str:
    blob_id = hashlib.sha256(raw).hexdigest()
    folder = safe_path(directory, "blobs")
    folder.mkdir(exist_ok=True)
    path = safe_path(folder, blob_id)
    try:
        with path.open("xb") as output:
            output.write(raw)
    except FileExistsError:
        if file_digest(path) != blob_id:
            raise ResearchError("Saved evidence blob changed; original identity retained")
    return blob_id


def evidence_part_frame(directory: Path, activation: dict, receipt_id: str, page: dict, last_unreused: int) -> dict:
    part = page["part"]
    raw = safe_path(directory, "blobs", part["sha256"]).read_bytes()
    if len(raw) != part["bytes"] or hashlib.sha256(raw).hexdigest() != part["sha256"]:
        raise ResearchError("Reader part bytes changed")
    frame = evidence_reader_frame(activation, "readback", receipt_id, {**page, "text": raw.decode("utf-8")}, None)
    frame["next_command"] = activation["next_command"] if page["index"] < last_unreused else None
    frame["next_functions_exec_source"] = evidence_reader_call_source(frame["next_command"])
    if len(evidence_output(frame)) > READER_OUTPUT_LIMIT:
        raise ResearchError("Reader frame exceeds the complete native output limit")
    return frame


class EvidenceFrames:
    """A bounded, lazy reader over an immutable content-addressed manifest."""

    def __init__(self, directory: Path, activation: dict, receipt_id: str, bundle: dict):
        self.directory, self.activation, self.receipt_id, self.bundle = directory, activation, receipt_id, bundle
        self.parts = bundle["parts"]
        reuse_path = safe_path(directory, f"reuse-{receipt_id}.json")
        self.reused = {int(index) for index in evidence_read(reuse_path)["pages"]} if path_exists(reuse_path) else set()
        self.frames = {}
        if not isinstance(self.parts, list) or not self.parts:
            raise ResearchError("Reader manifest has no parts")
        self.offsets, offset = [], 0
        units = {unit["name"]: unit for unit in bundle["units"]}
        if len(units) != len(bundle["units"]):
            raise ResearchError("Duplicate reader unit")
        observed = {}
        for part in self.parts:
            exact_keys(part, {"unit", "offset", "bytes", "sha256"}, "reader part")
            unit = units.get(part["unit"])
            if (unit is None or type(part["offset"]) is not int or type(part["bytes"]) is not int
                    or not 0 <= part["bytes"] <= READER_TEXT_LIMIT
                    or not re.fullmatch(r"[0-9a-f]{64}", str(part["sha256"]))
                    or part["offset"] != observed.get(part["unit"], 0)):
                raise ResearchError("Invalid reader part coverage")
            observed[part["unit"]] = part["offset"] + part["bytes"]
            self.offsets.append(offset)
            offset += part["bytes"]
        if observed != {name: unit["bytes"] for name, unit in units.items()}:
            raise ResearchError("Incomplete reader manifest coverage")
        self.total_bytes = offset
        self.last_unreused = max((i for i in range(len(self.parts)) if i not in self.reused), default=-1)

    def __len__(self):
        return len(self.parts)

    def __getitem__(self, index):
        if not 0 <= index < len(self.parts):
            raise IndexError(index)
        if index in self.frames:
            return self.frames[index]
        frame = evidence_part_frame(self.directory, self.activation, self.receipt_id,
            {"index": index, "count": len(self.parts), "offset": self.offsets[index],
             "total_bytes": self.total_bytes, "part": self.parts[index]}, self.last_unreused)
        self.frames[index] = frame
        return frame

    def verify_units(self):
        hashes = {unit["name"]: hashlib.sha256() for unit in self.bundle["units"]}
        companion = {}
        for frame in self:
            name = frame["page"]["part"]["unit"]
            raw = frame["page"]["text"].encode("utf-8")
            hashes[name].update(raw)
            if self.activation.get("reader_transport") == "stream-v2" and (name == "dependencies" or name.startswith("dependency:")):
                companion.setdefault(name, bytearray()).extend(raw)
        if any(hashes[unit["name"]].hexdigest() != unit["sha256"] for unit in self.bundle["units"]):
            raise ResearchError("Reader unit hash does not cover its complete saved bytes")
        if companion:
            restored = canonical(evidence_companion_restore(companion))
            expected = self.bundle["snapshot"]["dependencies"]
            if len(restored) != expected["decoded_bytes"] or hashlib.sha256(restored).hexdigest() != expected["sha256"]:
                raise ResearchError("Companion does not reconstruct the complete dependency snapshot")


def evidence_stream_bundle(project: Path, storage: Path, directory: Path, activation: dict) -> dict:
    snapshot, dependencies = evidence_inventory(project, storage, directory, activation)
    companion_units = (dependencies if isinstance(dependencies, dict) else {"dependencies": dependencies})
    manifest = canonical({"scope_version": activation["scope_version"], "snapshot": snapshot})
    units = [{"name": "manifest", "bytes": len(manifest), "sha256": hashlib.sha256(manifest).hexdigest()},
             *({"name": "artifact:" + item["path"], "bytes": item["bytes"], "sha256": item["sha256"]}
               for item in snapshot["artifacts"]),
              *({"name": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                for name, raw in companion_units.items())]
    bundle = {"session_id": directory.name, "generation": activation["id"],
              "scope_version": activation["scope_version"], "snapshot": snapshot, "units": units, "parts": []}
    for unit in units:
        if unit["name"] == "manifest":
            stream = io.BytesIO(manifest)
        elif unit["name"] in companion_units:
            stream = io.BytesIO(companion_units[unit["name"]])
        else:
            stream = evidence_artifact(project, unit["name"][9:]).open("rb")
        with stream:
            offset, observed = 0, hashlib.sha256()
            while offset < unit["bytes"] or (unit["bytes"] == 0 and offset == 0):
                raw = stream.read(READER_TEXT_LIMIT)
                if not raw and unit["bytes"]:
                    raise ResearchError("Artifact changed during capture")
                end = len(raw)
                # Decode the largest complete UTF-8 prefix, including its leading byte.
                while True:
                    try:
                        text = raw[:end].decode("utf-8")
                        break
                    except UnicodeDecodeError as exc:
                        if exc.reason != "unexpected end of data":
                            raise ResearchError(f"Evidence unit is not UTF-8: {unit['name']}") from exc
                        end = exc.start
                if raw and not end:
                    raise ResearchError("Evidence contains invalid UTF-8")
                # Reserve worst-case numeric widths and complete continuation metadata.
                while True:
                    part = {"unit": unit["name"], "offset": offset, "bytes": end, "sha256": "f" * 64}
                    reserved = evidence_reader_frame(activation, "readback", "f" * 64,
                        {"index": 10**18, "count": 10**18, "offset": 10**18, "total_bytes": 10**18,
                         "text": text, "part": part}, 10**18)
                    if len(evidence_output(reserved)) <= READER_OUTPUT_LIMIT:
                        break
                    if len(text) < 2:
                        raise ResearchError("Reader metadata alone exceeds the output limit")
                    text = text[:len(text) // 2]
                    end = len(text.encode("utf-8"))
                stream.seek(offset + end)
                chunk = raw[:end]
                observed.update(chunk)
                bundle["parts"].append({**part, "sha256": evidence_blob(directory, chunk)})
                offset += end
                if not unit["bytes"]:
                    break
            if stream.read(1) or observed.hexdigest() != unit["sha256"]:
                raise ResearchError("Artifact changed during capture; saved parts remain recoverable")
    return bundle


def evidence_stream_reuse(directory: Path, activation: dict, receipt_id: str, bundle: dict) -> None:
    """Reuse only independently validated native page proofs, never hash-only claims."""
    units = {unit["name"]: unit["sha256"] for unit in bundle["units"]}
    needed = {digest(part): index for index, part in enumerate(bundle["parts"]) if part["unit"] != "manifest"}
    reused = {}
    for path in sorted(path for path in directory.iterdir() if path.match("readback-*.json")):
        old_id = path.stem[9:]
        if old_id == receipt_id:
            continue
        old = evidence_read(safe_path(directory, path.name))
        if old.get("generation") != activation["id"] or not old.get("parts"):
            continue
        old_units = {unit["name"]: unit["sha256"] for unit in old["units"]}
        _, matches = evidence_page_matches(directory, activation, "readback", old_id, old)
        for match in matches:
            key = digest(old["parts"][match["index"]])
            if key in needed and old_units.get(old["parts"][match["index"]]["unit"]) == units.get(old["parts"][match["index"]]["unit"]):
                reused[str(needed[key])] = {"receipt_id": old_id, "index": match["index"], "call": match["call"]}
    evidence_write(safe_path(directory, f"reuse-{receipt_id}.json"), {"pages": reused}, immutable=True)


def evidence_stream_matches(directory: Path, activation: dict, receipt_id: str, bundle: dict):
    frames, matches = evidence_page_matches(directory, activation, "readback", receipt_id, bundle)
    present = {item["index"] for item in matches}
    path = safe_path(directory, f"reuse-{receipt_id}.json")
    reused = evidence_read(path)["pages"] if path_exists(path) else {}
    units = {unit["name"]: unit["sha256"] for unit in bundle["units"]}
    prior = {}
    for index, source in reused.items():
        if not isinstance(index, str) or not re.fullmatch(r"0|[1-9][0-9]*", index):
            raise ResearchError("Invalid reused page index")
        index = int(index)
        if index in present:
            continue
        if source["receipt_id"] not in prior:
            old = evidence_reader_bundle(directory, activation, "readback", source["receipt_id"])
            _, old_matches = evidence_page_matches(directory, activation, "readback", source["receipt_id"], old)
            prior[source["receipt_id"]] = (old, {(match["index"], match["call"]) for match in old_matches},
                                          {unit["name"]: unit["sha256"] for unit in old["units"]})
        old, old_matches, old_units = prior[source["receipt_id"]]
        if (not 0 <= index < len(frames) or bundle["parts"][index]["unit"] == "manifest"
                or type(source["index"]) is not int or (source["index"], source["call"]) not in old_matches
                or old["parts"][source["index"]] != bundle["parts"][index]
                or old_units.get(bundle["parts"][index]["unit"]) != units.get(bundle["parts"][index]["unit"])):
            raise ResearchError("Reused page lacks identical content and native proof")
        matches.append({"index": index, "call": source["call"], "reused_from": source["receipt_id"]})
    return frames, sorted(matches, key=lambda item: item["index"])


def evidence_pending_pages(directory: Path, receipt_id: str, bundle: dict) -> list[int]:
    """Untrusted scheduling hints only; completion and close validate every proof."""
    prefix = f"page-matched-readback-{receipt_id}-"
    present = {int(path.stem[len(prefix):]) for path in directory.iterdir()
               if path.match(prefix + "*.json") and re.fullmatch(r"0|[1-9][0-9]*", path.stem[len(prefix):])}
    reuse = safe_path(directory, f"reuse-{receipt_id}.json")
    if path_exists(reuse):
        present.update(int(index) for index in evidence_read(reuse)["pages"])
    return [index for index in range(len(bundle["parts"])) if index not in present]


def evidence_index_create(directory: Path, activation: dict, receipt_id: str, frames: EvidenceFrames) -> None:
    """Derived page cache, never an authority for aggregate native coverage."""
    folder = safe_path(directory, f"index-{receipt_id}")
    folder.mkdir(exist_ok=True)
    batched = activation.get("reader_index") == "page-cache-v2"
    pages = []
    following = None
    for index in reversed(range(len(frames))):
        descriptor = {
            "page": {"index": index, "count": len(frames), "offset": frames.offsets[index],
                     "total_bytes": frames.total_bytes, "part": frames.parts[index]},
            "following": following}
        if batched:
            pages.append(descriptor)
            if index % READER_INDEX_BATCH == 0:
                value = {"pages": list(reversed(pages))}
                if len(canonical(value)) > READER_INDEX_LIMIT - 1024:
                    raise ResearchError("Reader descriptor batch exceeds its bounded size")
                evidence_write(safe_path(folder, f"batch-{index // READER_INDEX_BATCH}.json"), value, immutable=True)
                pages.clear()
        else:
            evidence_write(safe_path(folder, f"{index}.json"), descriptor, immutable=True)
        if index not in frames.reused:
            following = index
    header = {
        "receipt_id": receipt_id, "generation": activation["id"], "scope_version": activation["scope_version"],
        "count": len(frames), "total_bytes": frames.total_bytes, "last_unreused": frames.last_unreused}
    if batched:
        header["batch_size"] = READER_INDEX_BATCH
    # Publish the header only after every immutable descriptor file is durable.
    evidence_write(safe_path(folder, "header.json"), header, immutable=True)


def evidence_index_header(directory: Path, activation: dict, receipt_id: str) -> dict:
    if not isinstance(receipt_id, str) or not re.fullmatch(r"[0-9a-f]{64}", receipt_id):
        raise ResearchError("Invalid indexed reader receipt")
    header = evidence_read(safe_path(directory, f"index-{receipt_id}", "header.json"))
    fields = {"receipt_id", "generation", "scope_version", "count", "total_bytes", "last_unreused"}
    if activation.get("reader_index") == "page-cache-v2":
        fields.add("batch_size")
    exact_keys(header, fields, "reader index")
    if "batch_size" in header and (type(header["batch_size"]) is not int or header["batch_size"] != READER_INDEX_BATCH):
        raise ResearchError("Invalid reader descriptor batch size")
    if (header["receipt_id"] != receipt_id or header["generation"] != activation["id"]
            or header["scope_version"] != activation["scope_version"]
            or any(type(header[key]) is not int for key in ("count", "total_bytes", "last_unreused"))
            or header["count"] < 1 or header["total_bytes"] < 0
            or not 0 <= header["last_unreused"] < header["count"]):
        raise ResearchError("Reader index binding mismatch")
    return header


def evidence_index_page(directory: Path, header: dict, index: int, *, cache: dict | None = None) -> dict:
    if type(index) is not int or not 0 <= index < header["count"]:
        raise ResearchError("Reader page is outside the saved index")
    if "batch_size" in header:
        start = index // READER_INDEX_BATCH * READER_INDEX_BATCH
        path = safe_path(directory, f"index-{header['receipt_id']}", f"batch-{index // READER_INDEX_BATCH}.json")
        key = (path, canonical(header)) if cache is not None else None
        if cache is not None and key in cache:
            return cache[key][index - start]
        try:
            if path.stat().st_size > READER_INDEX_LIMIT:
                raise ResearchError("Reader descriptor batch exceeds its bounded size")
        except OSError as exc:
            raise ResearchError(f"Cannot read reader descriptor batch: {exc}") from exc
        batch = evidence_read(path)
        exact_keys(batch, {"pages"}, "reader descriptor batch")
        pages = batch["pages"]
        if not isinstance(pages, list) or len(pages) != min(READER_INDEX_BATCH, header["count"] - start):
            raise ResearchError("Invalid reader descriptor batch coverage")
    else:
        start = index
        pages = [evidence_read(safe_path(directory, f"index-{header['receipt_id']}", f"{index}.json"))]
    for expected, descriptor in enumerate(pages, start):
        exact_keys(descriptor, {"page", "following"}, "reader page descriptor")
        page, following = descriptor["page"], descriptor["following"]
        exact_keys(page, {"index", "count", "offset", "total_bytes", "part"}, "indexed page")
        part = page["part"]
        exact_keys(part, {"unit", "offset", "bytes", "sha256"}, "indexed part")
        if (page["index"] != expected or page["count"] != header["count"] or page["total_bytes"] != header["total_bytes"]
                or any(type(page[key]) is not int for key in ("index", "count", "offset", "total_bytes"))
                or not 0 <= page["offset"] <= header["total_bytes"]
                or type(part["offset"]) is not int or part["offset"] < 0
                or type(part["bytes"]) is not int or not 0 <= part["bytes"] <= READER_TEXT_LIMIT
                or not isinstance(part["unit"], str) or not re.fullmatch(r"[0-9a-f]{64}", str(part["sha256"]))
                or (following is not None and (type(following) is not int or not expected < following < header["count"]))):
            raise ResearchError("Invalid indexed page descriptor")
    if cache is not None and "batch_size" in header:
        cache.clear()
        cache[key] = pages
    return pages[index - start]


def evidence_index_frame(directory: Path, activation: dict, receipt_id: str, index: int,
                         *, header: dict | None = None, cache: dict | None = None) -> tuple[dict, dict]:
    if header is None:
        header = evidence_index_header(directory, activation, receipt_id)
    page = evidence_index_page(directory, header, index, cache=cache)["page"]
    return header, evidence_part_frame(directory, activation, receipt_id, page, header["last_unreused"])


def evidence_index_pending(directory: Path, header: dict, *, cache: dict | None = None) -> int | None:
    path = safe_path(directory, f"index-{header['receipt_id']}", "cursor.json")
    if not path_exists(path):
        return None
    cursor = evidence_read(path)
    exact_keys(cursor, {"next"}, "reader cursor")
    index = original = cursor["next"]
    if index is not None and (type(index) is not int or not 0 <= index < header["count"]):
        raise ResearchError("Invalid reader cursor")
    # Markers advance scheduling only. Check/close independently validate proof.
    while index is not None and path_exists(safe_path(directory, f"page-matched-readback-{header['receipt_id']}-{index}.json")):
        index = evidence_index_page(directory, header, index, cache=cache)["following"]
    if index != original:
        evidence_write(path, {"next": index})
    return index


def evidence_reader_current(project: Path, storage: Path, directory: Path, activation: dict,
                            reader: str, receipt_id: str, bundle: dict) -> None:
    if reader == "readback":
        if (activation["latest_readback"] != receipt_id
                or bundle.get("scope_version") != activation.get("scope_version")
                or (activation.get("reader_transport") != "stream-v2"
                    and digest(bundle.get("snapshot")) != digest(evidence_snapshot(project, storage, directory, activation)))):
            raise ResearchError("Reader snapshot changed; preserve it and explicitly read back current evidence")
    elif bundle.get("capture") is not None:
        _, captures = evidence_captures(project, directory, activation)
        if bundle["capture"] not in captures:
            raise ResearchError("Source capture differs from saved receipts")


def evidence_status(project: Path, storage: Path, directory: Path, activation: dict,
                    *, validated: dict | None = None) -> dict:
    result = {"status": "missing_readback", "fresh": False, "native_response_matched": False,
              "ready_to_close": False, "semantic_review_verified": False,
              "semantic_review_note": "False is expected: semantic judgment is outside machine proof and is not a normal-close prerequisite.",
              "latest_readback": activation["latest_readback"], "readback_command": activation["readback_command"],
              "next_readback_command": activation["readback_command"],
              "sources_command": activation.get("sources_command"), "reader_output_hint": READER_OUTPUT_HINT,
              "readback_functions_exec_source": evidence_reader_call_source(activation["readback_command"]),
              "sources_functions_exec_source": evidence_reader_call_source(activation.get("sources_command")),
              "handler_sha256": activation["handler_sha256"], "reader_transport": activation.get("reader_transport", "legacy"),
              "scientific_acceptance": "not_automatically_assessed"}
    try:
        if activation.get("hook_root") and activation["state"] == "active":
            _, routed_storage = evidence_paths(activation["hook_root"])
            route = evidence_read(safe_path(routed_storage, "evidence", directory.name, "web-route.json"))
            if route != {"project": str(project), "session_id": directory.name, "generation": activation["id"]}:
                raise ResearchError("Public-web route no longer binds this activation")
        result["sources"], _ = evidence_sources(project, directory, activation)
        snapshot = evidence_snapshot(project, storage, directory, activation)
        result["web"] = snapshot["web"]
        result["dependencies_ready"] = snapshot["dependencies"]["ready"]
        result["scope_version"] = activation.get("scope_version", 1)
        result["size"] = {"artifact_bytes": sum(item["bytes"] for item in snapshot["artifacts"]),
                          "companion_bytes": snapshot["dependencies"].get("bytes", len(canonical(snapshot["dependencies"]))),
                          "frame_byte_limit": READER_OUTPUT_LIMIT,
                          "aggregate_byte_limit": None if activation.get("reader_transport") in STREAM_TRANSPORTS else EVIDENCE_LIMIT}
        if "decoded_bytes" in snapshot["dependencies"]:
            result["size"]["companion_decoded_bytes"] = snapshot["dependencies"]["decoded_bytes"]
        receipt_id = activation["latest_readback"]
        if receipt_id:
            bundle = evidence_read(safe_path(directory, f"readback-{receipt_id}.json"))
            if digest(bundle) != receipt_id or bundle.get("generation") != activation["id"]:
                raise ResearchError("Readback receipt identity mismatch")
            result["fresh"] = (digest(bundle["snapshot"]) == digest(snapshot)
                               and bundle.get("scope_version") == activation.get("scope_version")
                               and activation["handler_sha256"] == file_digest(Path(__file__)))
            match = safe_path(directory, f"matched-{receipt_id}.json")
            verified = evidence_stream_matches(directory, activation, receipt_id, bundle) if bundle.get("parts") else None
            if path_exists(match) or activation.get("reader_transport") == "stream-v2":
                if verified:
                    frames, matches = verified
                    aggregate = evidence_reader_aggregate(activation, "readback", receipt_id, matches)
                    if len(matches) == len(frames):
                        frames.verify_units()
                        result["native_response_matched"] = not path_exists(match) or evidence_read(match) == aggregate
                        if result["native_response_matched"] and validated is not None:
                            validated["readback"] = aggregate
                else:
                    result["native_response_matched"] = evidence_native_match(directory, activation, receipt_id, "readback", evidence_read(match))
            if result["fresh"] and activation.get("reader_transport") in {"pages-v1", *STREAM_TRANSPORTS}:
                result["reader_progress"] = evidence_reader_progress(directory, activation, "readback", receipt_id, bundle,
                    verified=verified, aggregate_matched=result["native_response_matched"])
                result["next_readback_command"] = (None if result["native_response_matched"]
                                                   else result["reader_progress"]["next_command"])
            result["status"] = "current" if result["fresh"] else "stale"
        result["ready_to_close"] = (result["fresh"] and result["native_response_matched"]
                                    and snapshot["web"]["complete"] and snapshot["dependencies"]["ready"]
                                    and result["sources"]["ready"])
        if result["fresh"] and not result["ready_to_close"]:
            result["status"] = "incomplete"
    except (ResearchError, OSError, ValueError, KeyError, TypeError) as exc:
        result.update(status="incomplete", issue=str(exc))
    result["unmet"] = [name for name, needed in (
        ("current_artifact_readback", not result["fresh"]),
        ("latest_native_reader_match", not result["native_response_matched"]),
        ("complete_public_capture", result.get("web", {}).get("complete") is False),
        ("experiment_dependencies", result.get("dependencies_ready") is False),
        ("saved_source_read_and_record_refs", result.get("sources", {}).get("ready") is False),
        ("evidence_state_unavailable", "issue" in result)) if needed]
    if not result["native_response_matched"] and "issue" not in result:
        result["reader_recovery"] = ("No native response match is recorded for the latest readback. "
                                     "Run next_readback_command alone in a separate native call with complete output, "
                                     "inspect every page, then check or close separately.")
    result["next_readback_functions_exec_source"] = evidence_reader_call_source(result["next_readback_command"])
    if activation.get("next_command"):
        result["resume_command"] = None if result["native_response_matched"] and result["fresh"] else activation["next_command"]
        result["resume_functions_exec_source"] = evidence_reader_call_source(result["resume_command"])
    if result["ready_to_close"]:
        for key in ("readback_command", "readback_functions_exec_source", "sources_command", "sources_functions_exec_source"):
            result[key] = None
    result["diagnostics"] = evidence_diagnostics(directory, activation)
    return result


def evidence_action(args: argparse.Namespace) -> dict:
    project, storage = evidence_paths(args.project)
    session_id = evidence_id(os.environ.get("CODEX_SESSION_ID"))
    if evidence_id(os.environ.get("CODEX_THREAD_ID")) != session_id:
        raise ResearchError("Evidence activation supports only the native root owner, not children")
    directory = safe_path(storage, "evidence", session_id)
    if args.operation == "activate":
        for name in args.artifact:
            evidence_artifact(project, name)
        if args.public_web and (args.record is None or args.record not in args.artifact):
            raise ResearchError("Public web activation requires --record equal to one declared --artifact")
        if args.record is not None and not args.public_web:
            raise ResearchError("--record requires --public-web")
        if args.experiment and not storage.is_dir():
            raise ResearchError("Experiment evidence requires an initialized research project")
        storage.mkdir(exist_ok=True)
    elif not path_exists(safe_path(directory, "session.json")):
        return {"status": "not_activated", "ready_to_close": False, "semantic_review_verified": False}
    with project_lock(storage):
        if args.operation == "next" or (args.operation == "readback" and args.receipt is not None):
            cached = evidence_reader_activation(project, directory, session_id, refresh=True)
            if cached and cached["state"] == "active" and cached.get("reader_index") and cached["latest_readback"]:
                if cached["handler_sha256"] != file_digest(Path(__file__)):
                    raise ResearchError("Evidence handler changed; preserve and close the old activation")
                receipt_id = args.receipt if args.operation == "readback" else cached["latest_readback"]
                header = evidence_index_header(directory, cached, receipt_id)
                evidence_reader_current(project, storage, directory, cached, "readback", receipt_id, header)
                # Reuse one validated group only inside this locked next call.
                batch_cache = {} if args.operation == "next" else None
                index = args.page if args.operation == "readback" else evidence_index_pending(directory, header, cache=batch_cache)
                if index is not None:
                    _, frame = evidence_index_frame(directory, cached, receipt_id, index, header=header, cache=batch_cache)
                    return frame
        # State-changing/boundary paths always load the complete authority.
        state = evidence_session(project, directory, session_id)
        activation = state["activations"][-1] if state else None
        if args.operation == "activate":
            if args.experiment:
                evidence_dependencies(project, storage, True)
            directory.mkdir(parents=True, exist_ok=True)
            boundary = {"artifacts": sorted(set(args.artifact)), "public_web": args.public_web,
                        "experiment": args.experiment, "handler_sha256": file_digest(Path(__file__)), "record": args.record}
            if args.transport in STREAM_TRANSPORTS:
                boundary["hook_root"] = (str(evidence_paths(getattr(args, "hook_root", None) or str(Path.cwd()))[0])
                                         if args.public_web else None)
            if activation and activation["state"] == "active":
                if any(activation.get(key) != value for key, value in boundary.items()):
                    raise ResearchError("Active evidence scope differs; close it honestly before a new activation")
            else:
                commands = {"sources_command": None}
                for reader in ("readback", "sources", "next") if args.public_web else ("readback", "next"):
                    argv = [sys.executable, "-X", "utf8", "-B", str(Path(__file__).resolve()),
                            "evidence", reader, "--project", str(project)]
                    commands[reader + "_command"] = ("& " + " ".join("'" + part.replace("'", "''") + "'" for part in argv)
                                                     if os.name == "nt" else shlex.join(argv))
                activation = {**boundary, **commands, "id": uuid.uuid4().hex, "state": "active",
                              "opened_at": utc_now(), "closed_at": None, "reason": None, "latest_readback": None,
                              "reader_transport": args.transport, "latest_sources": None,
                              "reader_call_template": "functions-exec-v1"}
                if args.transport == "stream-v2":
                    activation["reader_index"] = "page-cache-v2"
                evidence_web_route(project, directory, activation)
                if args.transport in STREAM_TRANSPORTS:
                    activation["scope_version"] = 1
                    evidence_write(safe_path(directory, f"scope-{activation['id']}-1.json"),
                                   {"version": 1, "artifacts": boundary["artifacts"]}, immutable=True)
                else:
                    activation.pop("next_command")
                state = state or {"schema_version": 1, "project": str(project), "session_id": session_id,
                                  "owner_thread_id": session_id, "activations": []}
                state["activations"].append(activation)
                evidence_save_session(directory, state)
            evidence_web_route(project, directory, activation)
            return {"status": "active", "session_id": session_id, "generation": activation["id"],
                    "handler_sha256": activation["handler_sha256"],
                    "public_web_hook_root": activation.get("hook_root"),
                    "reader_transport": activation["reader_transport"], "resume_command": activation.get("next_command"),
                    "resume_functions_exec_source": evidence_reader_call_source(activation.get("next_command")),
                    "readback_command": activation["readback_command"], "artifacts": activation["artifacts"],
                    "sources_command": activation.get("sources_command"), "record": activation.get("record"),
                    "evidence_directory": str(directory.relative_to(project)), "semantic_review_verified": False,
                    "reader_output_hint": READER_OUTPUT_HINT,
                    "readback_functions_exec_source": evidence_reader_call_source(activation["readback_command"]),
                    "sources_functions_exec_source": evidence_reader_call_source(activation.get("sources_command"))}
        if args.operation == "close" and bool(args.incomplete) != bool(args.reason and args.reason.strip()):
            raise ResearchError("Incomplete close requires --incomplete and a nonempty --reason together")
        if activation["state"] == "closed":
            result = {"status": "closed", "reason": activation["reason"], "semantic_review_verified": False}
            if args.operation in {"check", "close"}:
                current = evidence_status(project, storage, directory, activation)
                result["current_evidence"] = {key: current[key] for key in (
                    "status", "fresh", "native_response_matched", "ready_to_close", "unmet", "issue",
                    "dependencies_ready") if key in current}
                if not current["ready_to_close"]:
                    result["recovery"] = ("The historical close is unchanged. Further native review requires "
                                          "an explicit new activation; closed readers and hooks remain inactive.")
                    if args.operation == "close" and not args.incomplete:
                        error = ResearchError("Closed session does not meet current evidence requirements")
                        error.evidence_status = result
                        raise error
            return result
        if args.operation == "revise":
            if activation.get("reader_transport") not in STREAM_TRANSPORTS:
                raise ResearchError("Scope revisions require a new stream-v1 activation; preserve the old generation")
            if not args.reason or not args.reason.strip():
                raise ResearchError("A scope revision requires a nonempty reason")
            artifacts = sorted(set(args.artifact))
            for name in artifacts:
                evidence_artifact(project, name)
            if activation.get("record") and activation["record"] not in artifacts:
                raise ResearchError("Revised scope must retain the public source record")
            if artifacts != activation["artifacts"]:
                version = activation["scope_version"] + 1
                # An interrupted session publication may leave an immutable scope behind.
                while path_exists(safe_path(directory, f"scope-{activation['id']}-{version}.json")):
                    version += 1
                evidence_write(safe_path(directory, f"scope-{activation['id']}-{version}.json"),
                    {"version": version, "artifacts": artifacts, "previous": activation["artifacts"],
                     "reason": args.reason}, immutable=True)
                activation.update(artifacts=artifacts, scope_version=version, latest_readback=None)
                evidence_save_session(directory, state)
            return {"status": "scope_revised", "scope_version": activation["scope_version"],
                    "artifacts": artifacts, "resume_command": activation["next_command"]}
        resume = args.operation == "next"
        if resume:
            if activation.get("reader_transport") not in STREAM_TRANSPORTS:
                raise ResearchError("Use the recorded continuation for this older generation")
            args.operation, args.receipt, args.page = "readback", None, None
        if args.operation in {"readback", "sources"}:
            if activation["handler_sha256"] != file_digest(Path(__file__)):
                raise ResearchError("Evidence handler changed; preserve and close the old activation")
            if activation.get("reader_transport") not in {"pages-v1", *STREAM_TRANSPORTS}:
                raise ResearchError("Preserve and close the old reader activation before using the current transport")
            if (args.receipt is None) != (args.page is None):
                raise ResearchError("Reader continuation requires both --receipt and --page")
            if args.receipt is not None:
                bundle = evidence_reader_bundle(directory, activation, args.operation, args.receipt)
                evidence_reader_current(project, storage, directory, activation, args.operation, args.receipt, bundle)
                frames = evidence_reader_pages(activation, args.operation, args.receipt, bundle, directory)
                if not 0 <= args.page < len(frames):
                    raise ResearchError("Reader page is outside the saved bundle")
                return frames[args.page]
            if args.operation == "readback" and activation.get("reader_transport") in STREAM_TRANSPORTS:
                bundle = None
                if resume and activation["latest_readback"]:
                    saved = evidence_reader_bundle(directory, activation, "readback", activation["latest_readback"])
                    if (saved.get("scope_version") == activation["scope_version"] and (
                            (activation.get("reader_transport") == "stream-v2"
                             and evidence_pending_pages(directory, activation["latest_readback"], saved))
                            or digest(saved["snapshot"]) == digest(evidence_snapshot(project, storage, directory, activation)))):
                        bundle = saved
                if bundle is None:
                    bundle = evidence_stream_bundle(project, storage, directory, activation)
                receipt_id = digest(bundle)
                path = safe_path(directory, f"readback-{receipt_id}.json")
                if not path_exists(path):
                    evidence_write(path, bundle, immutable=True)
                    evidence_stream_reuse(directory, activation, receipt_id, bundle)
                frames = evidence_reader_pages(activation, "readback", receipt_id, bundle, directory)
                if activation.get("reader_index"):
                    evidence_index_create(directory, activation, receipt_id, frames)
                activation["latest_readback"] = receipt_id
                evidence_save_session(directory, state)
                if activation.get("reader_transport") == "stream-v2":
                    pending = evidence_pending_pages(directory, receipt_id, bundle)
                    index = pending[0] if resume and pending else 0
                    if activation.get("reader_index"):
                        evidence_write(safe_path(directory, f"index-{receipt_id}", "cursor.json"),
                                       {"next": pending[0] if pending else None})
                else:
                    _, matches = evidence_stream_matches(directory, activation, receipt_id, bundle)
                    present = {match["index"] for match in matches}
                    index = next((i for i in range(len(frames)) if i not in present), 0) if resume else 0
                return frames[index]
            if args.operation == "sources":
                sources, pending = evidence_sources(project, directory, activation)
                if not activation.get("sources_command"):
                    raise ResearchError(sources.get("issue", "Sources reader requires explicit public-web activation"))
                bundle = {"session_id": session_id, "generation": activation["id"],
                          "capture": pending[0] if pending else None,
                          "record_reference": "source:" + pending[0]["id"] if pending else None,
                          "remaining_unread_captures": max(0, len(pending) - 1),
                          "missing_record_refs": sources["missing_record_refs"],
                          "record": activation["record"],
                          "record_refs_hint": "These saved receipt paths were absent from record when this bundle was created. "
                                              "Retain each capture's record_reference or all its literal receipt paths with your "
                                              "source notes, then check; this is not a source access or capture failure."}
            else:
                bundle = {"session_id": session_id, "generation": activation["id"], "emitted_at": utc_now(),
                          "snapshot": evidence_snapshot(project, storage, directory, activation)}
            if len(canonical(bundle)) > EVIDENCE_LIMIT:
                raise ResearchError("Evidence bundle exceeds the supported return limit; coverage incomplete")
            receipt_id = digest(bundle)
            frames = evidence_reader_pages(activation, args.operation, receipt_id, bundle, directory)
            evidence_write(safe_path(directory, f"{args.operation}-{receipt_id}.json"), bundle, immutable=True)
            activation["latest_readback" if args.operation == "readback" else "latest_sources"] = receipt_id
            evidence_save_session(directory, state)
            return frames[0]
        validated = {}
        status = evidence_status(project, storage, directory, activation, validated=validated)
        if args.operation == "close":
            if not args.incomplete and not status["ready_to_close"]:
                error = ResearchError("Evidence is not ready to close: " + status.get("sources", {}).get("issue", status["status"]))
                error.evidence_status = status
                raise error
            if not args.incomplete and activation.get("reader_transport") == "stream-v2":
                evidence_write(safe_path(directory, f"matched-{activation['latest_readback']}.json"),
                               validated["readback"], immutable=True)
            activation.update(state="closed", closed_at=utc_now(),
                              reason=args.reason if args.incomplete else "Current evidence and native response matched; semantics not verified")
            evidence_save_session(directory, state)
            for commands in (status, status.get("reader_progress", {}), status.get("sources", {}),
                             status.get("sources", {}).get("reader_progress", {})):
                for key in commands:
                    if key.endswith(("_command", "_functions_exec_source")):
                        commands[key] = None
            return {**status, "status": "closed", "incomplete": args.incomplete, "reason": activation["reason"]}
        return status


def evidence_unsafe(value: Any, depth: int = 0) -> bool:
    if depth > 16:
        return True
    if isinstance(value, dict):
        return any(str(key).lower() in EVIDENCE_PRIVATE_KEYS or evidence_unsafe(item, depth + 1)
                   for key, item in value.items())
    if isinstance(value, list):
        return any(evidence_unsafe(item, depth + 1) for item in value)
    if isinstance(value, str):
        if EVIDENCE_PRIVATE_PATH.search(value):
            return True
        if value.lstrip().startswith(("{", "[")):
            try:
                return evidence_unsafe(json.loads(value), depth + 1)
            except (ValueError, RecursionError):
                pass
        return bool(re.search(r'''(?i)["'](?:encrypted_content|private_context|reasoning_content)["']\s*:''', value))
    return False


def evidence_text(value: Any, *, enriched: bool = False) -> dict | None:
    if isinstance(value, str):
        result = {"representation": "string", "text": value}
    else:
        blocks = value.get("content") if isinstance(value, dict) else value
        allowed = {"type", "text", "annotations", "_meta"} if enriched else {"type", "text"}
        if (not isinstance(blocks, list) or not blocks or not all(
                isinstance(block, dict) and {"type", "text"} <= set(block) <= allowed
                and block["type"] in ("text", "input_text") and isinstance(block["text"], str) for block in blocks)):
            return None
        result = {"representation": "text_blocks", "content": blocks}
        if enriched and isinstance(value, dict):
            # Retain error/structured-result metadata as returned, not just its text.
            result["wrapper"] = {key: item for key, item in value.items() if key != "content"}
    return result if len(canonical(result)) <= EVIDENCE_LIMIT and not evidence_unsafe(value) else None


def evidence_public_request(value: Any) -> bool:
    if not isinstance(value, dict) or evidence_unsafe(value) or len(canonical(value)) > EVIDENCE_LIMIT:
        return False
    operations = set(value) & {"search_query", "open", "find"}
    if not operations or set(value) - operations - {"response_length"}:
        return False
    if "response_length" in value and value["response_length"] not in ("short", "medium", "long"):
        return False
    for operation in operations:
        required, allowed = {"search_query": ({"q"}, {"q", "domains", "recency"}),
                             "open": ({"ref_id"}, {"ref_id", "lineno"}),
                             "find": ({"ref_id", "pattern"}, {"ref_id", "pattern"})}[operation]
        items = value[operation]
        if not isinstance(items, list) or not items or (operation == "search_query" and len(items) > 4):
            return False
        for item in items:
            if not isinstance(item, dict) or not required <= set(item) <= allowed:
                return False
            for key, field in item.items():
                if key in {"q", "ref_id", "pattern"} and (not isinstance(field, str) or not field.strip() or "\0" in field):
                    return False
                if key == "ref_id" and not re.fullmatch(r"turn[0-9]+[A-Za-z][A-Za-z0-9_-]*[0-9]", field):
                    if re.search(r"[\s\x00-\x1f\x7f]", field):
                        return False
                    try:
                        parsed = urlsplit(field)
                    except ValueError:
                        return False
                    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                            or parsed.username is not None or parsed.password is not None):
                        return False
                if key in {"recency", "lineno"} and (type(field) is not int or field < 0):
                    return False
                if key == "domains" and (not isinstance(field, list) or not field
                                          or any(not isinstance(domain, str) or not re.fullmatch(r"[A-Za-z0-9.-]+", domain) for domain in field)):
                    return False
    return True


def evidence_diagnostics(directory: Path, activation: dict) -> dict:
    try:
        path = safe_path(directory, f"diagnostics-{activation['id']}.json")
        if not path_exists(path):
            return {"status": "not_observed", "note": "No routed hook event recorded; this does not prove hooks are absent."}
        state = read_json(path)
        first = safe_path(directory, f"diagnostics-{activation['id']}-first.json")
        if path_exists(first):
            state["first_failure"] = read_json(first)
        return state
    except (ResearchError, OSError, ValueError, TypeError):
        return {"status": "unavailable", "note": "Diagnostic data could not be read; native proof is assessed separately."}


def evidence_web_route(project: Path, directory: Path, activation: dict) -> None:
    """One explicit public-web destination per native owner and hook workspace."""
    if not activation.get("hook_root"):
        return
    root, storage = evidence_paths(activation["hook_root"])
    target = safe_path(storage, "evidence", directory.name)
    target.mkdir(parents=True, exist_ok=True)
    with project_lock(target):
        path = safe_path(target, "web-route.json")
        if path_exists(path):
            old = evidence_read(path)
            if old["project"] != str(project):
                previous, previous_storage = evidence_paths(old["project"])
                state = evidence_session(previous, safe_path(previous_storage, "evidence", directory.name), directory.name)
                if state is None or state["activations"][-1]["state"] == "active":
                    raise ResearchError("Another active or unresolved project owns this workspace's public-web capture; close it before changing the route")
        evidence_write(path, {"project": str(project), "session_id": directory.name, "generation": activation["id"]})


def evidence_diagnostic(directory: Path, activation: dict, event: dict, stage: str, failed: bool = False):
    """Best-effort operational telemetry, separate from native proof; no raw payload."""
    try:
        path = safe_path(directory, f"diagnostics-{activation['id']}.json")
        state = read_json(path) if path_exists(path) else {"status": "observed", "events": 0, "stages": {}, "first_failure": None}
        response = event.get("tool_response")
        item = {"at": utc_now(), "phase": event.get("hook_event_name"), "stage": stage,
                "failed": failed, "response_type": type(response).__name__,
                 "response_bytes": (len(response.encode("utf-8")) if isinstance(response, str)
                                    else len(canonical(response)) if response is not None else None)}
        state["events"] += 1
        state["stages"][stage] = state["stages"].get(stage, 0) + 1
        state["last"] = item
        first = safe_path(directory, f"diagnostics-{activation['id']}-first.json")
        if failed:
            try:
                with first.open("xb") as output:
                    output.write(evidence_output(item))
            except FileExistsError:
                pass
        if path_exists(first):
            state["first_failure"] = read_json(first)
        atomic_json(path, state)
    except (OSError, ValueError, ResearchError, KeyError, TypeError):
        pass  # Diagnostics cannot turn a failed capture into success or break unrelated tools.


def evidence_hook() -> dict:
    active = False
    web_lookup = False
    directory, activation, event = None, None, None
    failure_stage = "active_capture"
    try:
        raw = sys.stdin.buffer.read(HOOK_LIMIT + 1)
        if len(raw) > HOOK_LIMIT:
            return {}
        event = json.loads(raw, parse_constant=reject_constant, object_pairs_hook=unique_json_object)
        if not isinstance(event, dict):
            return {}
        phase, name = event.get("hook_event_name"), event.get("tool_name")
        if phase not in {"PreToolUse", "PostToolUse"}:
            return {}
        project, storage = evidence_paths(str(Path.cwd()))
        hook_root = project
        session_id = evidence_id(event.get("session_id"))
        web_lookup = (name == "webrun" and not any(key in event for key in ("agent_id", "agent_type"))
                      and isinstance(event.get("cwd"), str) and evidence_paths(event["cwd"])[0] == hook_root)
        if web_lookup:
            failure_stage = "public_web_binding"
        tool_input = event.get("tool_input")
        parsed = evidence_command_argv(tool_input.get("command")) if isinstance(tool_input, dict) and name == "Bash" else None
        target = parsed[8] if parsed else None
        cache_reader = bool(parsed and parsed[6] in {"readback", "next"})
        route = None
        if name == "webrun":
            route_path = safe_path(storage, "evidence", session_id, "web-route.json")
            if path_exists(route_path):
                route = evidence_read(route_path)
                if route["session_id"] != session_id:
                    raise ResearchError("Web route owner mismatch")
                target = route["project"]
        if target:
            project, storage = evidence_paths(target)
        directory = safe_path(storage, "evidence", session_id)
        if cache_reader:
            activation = evidence_reader_activation(project, directory, session_id)
        else:
            state = evidence_session(project, directory, session_id)
            activation = state["activations"][-1] if state else None
        if activation is None:
            if route:
                raise ResearchError("Web route has no resolvable evidence session")
            return {}
        if activation["state"] != "active":
            return {}
        if route and (route["generation"] != activation["id"] or activation.get("hook_root") != str(hook_root)):
            raise ResearchError("Web route differs from the active evidence binding")
        if any(key in event for key in ("agent_id", "agent_type")):
            evidence_diagnostic(directory, activation, event, "child_event_ignored")
            return {}
        if not isinstance(event.get("cwd"), str) or evidence_paths(event["cwd"])[0] != hook_root:
            evidence_diagnostic(directory, activation, event, "hook_cwd_mismatch", True)
            return {}
        if name not in {"Bash", "webrun"}:
            if evidence_reader_intent(activation, tool_input):
                evidence_diagnostic(directory, activation, event, "unsupported_reader_tool", True)
            return {}
        reader_request = evidence_reader_request(activation, tool_input) if name == "Bash" else None
        reader = reader_request[0] if reader_request else None
        active = reader or (name == "webrun" and activation["public_web"])
        if not active:
            if evidence_reader_intent(activation, tool_input):
                evidence_diagnostic(directory, activation, event, "request_unrecognized", True)
            return {}
        evidence_diagnostic(directory, activation, event, "request_recognized")
        if activation.get("hook_root") and activation["hook_root"] != str(hook_root):
            failure_stage = "public_web_hook_root_mismatch"
            raise ResearchError("Public web hook root differs from the bound native workspace")
        failure_stage = "attempt_binding"
        with project_lock(storage, wait_seconds=1):
            if cache_reader:
                activation = evidence_reader_activation(project, directory, session_id)
            else:
                state = evidence_session(project, directory, session_id)
                activation = state["activations"][-1]
            if activation["state"] != "active":
                return {}
            tool_input = event.get("tool_input")
            reader_request = evidence_reader_request(activation, tool_input) if name == "Bash" else None
            reader = reader_request[0] if reader_request else None
            if not reader and not (name == "webrun" and activation["public_web"]):
                return {}
            request_ok = bool(reader) or evidence_public_request(tool_input)
            if not reader and not request_ok and phase == "PreToolUse":
                evidence_diagnostic(directory, activation, event, "public_request_unsupported", True)
                return {"decision": "block", "reason": "Unsupported public web request refused before retrieval; "
                        "no capture attempt was recorded. Correct the request within the supported public scope before submitting it."}
            if not reader and request_ok and phase == "PreToolUse":
                sources, _ = evidence_sources(project, directory, activation)
                if not sources["ready"]:
                    evidence_diagnostic(directory, activation, event, "source_prerequisite_deferred")
                    return {"decision": "block", "reason": "Web request deferred before retrieval; no capture attempt was recorded. "
                            + sources["issue"] + " After this local repair, the original web operation may proceed."}
            if activation["handler_sha256"] != file_digest(Path(__file__)):
                failure_stage = "handler_identity"
                raise ResearchError("Handler identity changed")
            frames = None
            indexed = reader == "readback" and activation.get("reader_index") in READER_INDEX_FORMATS
            if reader and reader_request[1] is not None:
                failure_stage = "reader_saved_bundle"
                if indexed:
                    requested_bundle, expected = evidence_index_frame(directory, activation, reader_request[1], reader_request[2])
                    frames = {reader_request[2]: expected}
                else:
                    requested_bundle = evidence_reader_bundle(directory, activation, reader, reader_request[1])
                failure_stage = "reader_current_evidence"
                evidence_reader_current(project, storage, directory, activation, reader, reader_request[1], requested_bundle)
                failure_stage = "reader_response_match"
                if not indexed:
                    frames = evidence_reader_pages(activation, reader, reader_request[1], requested_bundle, directory)
                    if reader_request[2] >= len(frames):
                        raise ResearchError("Reader page is outside the saved bundle")
                failure_stage = "attempt_binding"
            tool_id = event.get("tool_use_id")
            if not isinstance(tool_id, str) or not tool_id or len(tool_id) > 256:
                raise ResearchError("Missing native call identity")
            call = digest({"generation": activation["id"], "tool_use_id": tool_id})
            prefix = f"{'reader' if reader else 'web'}-{activation['id']}-{call}"
            path = safe_path(directory, f"{prefix}-{'pre' if phase == 'PreToolUse' else 'post'}.json")
            record = {"call": call, "phase": phase, "status": "attempted" if request_ok else "incomplete",
                      "request_sha256": digest(tool_input)}
            if reader and activation.get("reader_transport") == "stream-v2":
                record["request"] = tool_input
            if not reader and request_ok:
                record["request"] = tool_input
            if phase == "PostToolUse":
                pre_path = safe_path(directory, prefix + "-pre.json")
                pre = evidence_read(pre_path) if path_exists(pre_path) else None
                matched_pre = (pre is not None and pre["status"] == "attempted"
                               and pre["request_sha256"] == record["request_sha256"])
                response = event.get("tool_response")
                record["response_sha256"] = digest(response)
                if reader:
                    if not matched_pre:
                        failure_stage = "reader_missing_attempt" if pre is None else "reader_request_digest"
                        raise ResearchError("Reader request does not match its attempt")
                    failure_stage = "reader_response_type"
                    if not isinstance(response, str):
                        raise ResearchError("Unsupported reader response")
                    failure_stage = "reader_response_json"
                    returned = json.loads(response, parse_constant=reject_constant, object_pairs_hook=unique_json_object)
                    failure_stage = "reader_response_schema"
                    frame_fields = {"status", "reader", "receipt_id", "generation", "page", "next_command"}
                    if activation.get("reader_call_template") == "functions-exec-v1":
                        frame_fields.add("next_functions_exec_source")
                    if activation.get("reader_transport") == "stream-v2":
                        frame_fields.add("current_evidence")
                    exact_keys(returned, frame_fields, "reader return")
                    page_fields = {"index", "count", "offset", "total_bytes", "text"}
                    if reader == "readback" and activation.get("reader_transport") in STREAM_TRANSPORTS:
                        page_fields.add("part")
                    exact_keys(returned["page"], page_fields, "reader page")
                    receipt_id = returned["receipt_id"]
                    if not isinstance(receipt_id, str) or not re.fullmatch(r"[0-9a-f]{64}", receipt_id):
                        raise ResearchError("Invalid reader receipt")
                    failure_stage = "reader_saved_bundle"
                    index = returned["page"]["index"]
                    if indexed:
                        bundle, expected = evidence_index_frame(directory, activation, receipt_id, index)
                    else:
                        bundle = evidence_reader_bundle(directory, activation, reader, receipt_id)
                        failure_stage = "reader_response_match"
                        # Reuse only this invocation's frames after the independent bundle read.
                        if frames is None or reader_request[1] != receipt_id or requested_bundle != bundle:
                            frames = evidence_reader_pages(activation, reader, receipt_id, bundle, directory)
                        if type(index) is not int or not 0 <= index < len(frames):
                            failure_stage = "reader_page_index"
                            raise ResearchError("Reader page index is invalid")
                        expected = frames[index]
                    if reader_request[1] is not None and reader_request[1] != receipt_id:
                        failure_stage = "reader_receipt_identity"
                        raise ResearchError("Reader receipt differs from its request")
                    if reader_request[2] is not None and reader_request[2] != index:
                        failure_stage = "reader_requested_page"
                        raise ResearchError("Reader page differs from its request")
                    if returned != expected:
                        failure_stage = "reader_frame_fields"
                        raise ResearchError("Reader frame fields differ from saved evidence")
                    if response != evidence_output(expected).decode("utf-8"):
                        failure_stage = "reader_wire_bytes"
                        raise ResearchError("Reader response differs from saved evidence")
                    failure_stage = "reader_current_evidence"
                    evidence_reader_current(project, storage, directory, activation, reader, receipt_id, bundle)
                    record.update(status="reader_page_matched", receipt_id=receipt_id,
                                  generation=activation["id"], page=index)
                else:
                    modern = activation.get("reader_transport") == "stream-v2"
                    text = evidence_text(response, enriched=modern) if request_ok and matched_pre else None
                    record["status"] = "captured_text" if text is not None else "incomplete"
                    if text is not None:
                        record["returned_text"] = text
                    elif modern and request_ok and matched_pre and response is not None and not evidence_unsafe(response):
                        raw_response = canonical(response)
                        if len(raw_response) <= EVIDENCE_LIMIT:
                            identity = evidence_blob(directory, raw_response)
                            record["recovery"] = {"path": (directory / "blobs" / identity).relative_to(project).as_posix(),
                                "sha256": identity, "bytes": len(raw_response), "representation": "ordinary_response_json",
                                "native_capture": False, "reason": "Unsupported text representation; original operation remains incomplete"}
            failure_stage = "receipt_persistence"
            if path_exists(path) and evidence_read(path) != record:
                evidence_write(safe_path(directory, f"web-{activation['id']}-{call}-conflict-{digest(record)}.json"),
                               {"call": call, "phase": "conflict", "status": "incomplete", "sha256": digest(record)}, immutable=True)
                raise ResearchError("Conflicting native response")
            evidence_write(path, record, immutable=True)
            if reader and phase == "PostToolUse":
                page_path = safe_path(directory, f"page-matched-{reader}-{receipt_id}-{index}.json")
                if not path_exists(page_path):
                    evidence_write(page_path, record, immutable=True)
                # next advances its cursor from durable markers; Post keeps native proof only.
                # stream-v2 records only this page here. Full proof/freshness checks
                # belong to check/close, outside the short native hook timeout.
                complete = reader != "readback" or activation.get("reader_transport") != "stream-v2"
                if complete:
                    frames, matches = (evidence_stream_matches(directory, activation, receipt_id, bundle)
                                   if reader == "readback" and bundle.get("parts") else
                                   evidence_page_matches(directory, activation, reader, receipt_id, bundle, frames=frames))
                if complete and len(matches) == len(frames):
                    match_path = (safe_path(directory, f"matched-{receipt_id}.json") if reader == "readback" else
                                  safe_path(directory, f"source-matched-{bundle['capture']['id']}.json")
                                  if bundle["capture"] is not None else None)
                    if match_path is not None and not path_exists(match_path):
                        evidence_write(match_path, evidence_reader_aggregate(activation, reader, receipt_id, matches), immutable=True)
            if record["status"] == "incomplete":
                failure_stage = "capture_validation"
                if record.get("recovery"):
                    evidence_diagnostic(directory, activation, event, failure_stage, True)
                    return {"decision": "block", "reason": "Research capture incomplete; do not retry retrieval. "
                            "The bounded ordinary response is preserved for file readback at " + record["recovery"]["path"]
                            + ". This recovery copy grants no native source credit."}
                raise ResearchError("Unsupported or filtered capture")
        evidence_diagnostic(directory, activation, event, "response_matched" if phase == "PostToolUse" else "attempt_saved")
        return {}
    except (ResearchError, OSError, ValueError, KeyError, TypeError, RecursionError):
        if active and directory is not None and activation is not None and isinstance(event, dict):
            evidence_diagnostic(directory, activation, event, failure_stage, True)
        # No raw input, private paths, response text or exception detail is logged.
        if web_lookup and failure_stage == "public_web_binding" and phase == "PreToolUse":
            return {"decision": "block", "reason": "Web request deferred before retrieval; no capture attempt was recorded. "
                    "Restore the public web binding before submitting the intended operation."}
        return {"decision": "block", "reason": f"Research evidence capture incomplete [stage={failure_stage}]; preserve the original operation and do not retry retrieval. Native delivery handling remains a platform boundary."} if active or web_lookup else {}


def record_assets(project: Path, storage: Path, names: list[str]) -> list[dict]:
    """Exclusive byte copies; a copy is never represented as a link or attestation."""
    folder = safe_path(storage, "records", "objects")
    folder.mkdir(parents=True, exist_ok=True)
    assets = []
    for name in names:
        source = evidence_artifact(project, name)
        if not source.is_file() or not stat.S_ISREG(source.stat().st_mode):
            raise ResearchError(f"Record input must be a regular file: {name}")
        identity, size = file_digest(source), source.stat().st_size
        destination = safe_path(folder, identity)
        if not path_exists(destination):
            # Failed staging copies remain diagnostic artifacts, never final objects.
            temporary = destination.with_name(f".{identity}.{uuid.uuid4().hex}.tmp")
            with temporary.open("xb") as output, source.open("rb") as input_file:
                while block := input_file.read(65536):
                    output.write(block)
                output.flush()
                os.fsync(output.fileno())
            if file_digest(temporary) != identity or temporary.stat().st_size != size or file_digest(source) != identity:
                raise ResearchError("Record input changed during capture; staging bytes preserved for diagnosis")
            try:
                os.link(temporary, destination)
            except FileExistsError:
                pass
            temporary.unlink()
        if file_digest(destination) != identity or destination.stat().st_size != size or file_digest(source) != identity:
            raise ResearchError("Record input changed during capture; original bytes preserved for diagnosis")
        if os.name != "nt":
            descriptor = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        assets.append({"path": name, "sha256": identity, "bytes": size,
                       "saved": destination.relative_to(project).as_posix(), "storage": "byte_copy"})
    return assets


def record_ids(storage: Path) -> list[str]:
    ledger_path = safe_path(storage, "records", "ledger.json")
    ids = read_json(ledger_path) if path_exists(ledger_path) else []
    if not isinstance(ids, list):
        raise ResearchError("Invalid record ledger")
    if any(not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{64}", identity) for identity in ids):
        raise ResearchError("Invalid record ledger identity")
    if len(set(ids)) != len(ids):
        raise ResearchError("Duplicate record ledger identity")
    folder = safe_path(storage, "records", "entries")
    saved = {path.name[:-5] for path in folder.iterdir() if path.name.endswith(".json")} if path_exists(folder) else set()
    if set(ids) != saved:
        raise ResearchError("Incomplete record ledger differs from saved entries; preserve evidence and reconcile manually")
    return ids


def record_entries(storage: Path, *, kind: str | None = None) -> list[dict]:
    entries = []
    for identity in record_ids(storage):
        value = evidence_read(safe_path(storage, "records", "entries", identity + ".json"))
        if digest(value) != identity:
            raise ResearchError("Record identity mismatch")
        if kind is not None and value.get("kind") != kind:
            continue
        for asset in value.get("assets", []):
            path = safe_path(storage, "records", "objects", asset["sha256"])
            if file_digest(path) != asset["sha256"] or path.stat().st_size != asset["bytes"]:
                raise ResearchError("Saved record bytes changed")
        entries.append({"id": identity, **value})
    return entries


def record_append(storage: Path, value: dict) -> dict:
    ids = record_ids(storage)
    folder = safe_path(storage, "records", "entries")
    folder.mkdir(parents=True, exist_ok=True)
    identity = digest(value)
    evidence_write(safe_path(folder, identity + ".json"), value, immutable=True)
    path = safe_path(storage, "records", "ledger.json")
    duplicate = identity in ids
    if not duplicate:
        atomic_json(path, [*ids, identity])
    return {"id": identity, "deduplicated": duplicate, "record": str((folder / (identity + ".json")).relative_to(storage.parent)),
            "assets": value.get("assets", []), "native_capture": False}


def source_metadata(value: dict) -> dict:
    exact_keys(value, {"provider", "call_id", "requested_url", "resolved_url", "title", "version", "access", "expected"}, "source metadata")
    if not isinstance(value["provider"], str) or value["provider"] not in {"web", "worker", "manual"}:
        raise ResearchError("Source provider must be web, worker, or manual")
    for key in ("call_id", "title", "version", "access"):
        if value[key] is not None and (not isinstance(value[key], str) or not value[key].strip()):
            raise ResearchError(f"Invalid source {key}")
    for key in ("requested_url", "resolved_url"):
        if value[key] is not None:
            if not isinstance(value[key], str) or re.search(r"[\s\x00-\x1f\x7f]", value[key]):
                raise ResearchError("Source URL identity must be a string without whitespace or controls, or null")
            try:
                parsed = urlsplit(value[key])
                parsed.port  # urlsplit validates port syntax and range lazily.
            except ValueError as exc:
                raise ResearchError("Invalid source URL identity") from exc
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None):
                raise ResearchError("Source URLs must be public HTTP(S) identities without credentials")
    expected = value["expected"]
    if not isinstance(expected, dict) or set(expected) - {"resolved_url", "title", "version"}:
        raise ResearchError("Expected identity may contain resolved_url, title, and version")
    if any(not isinstance(item, str) or not item.strip() for item in expected.values()):
        raise ResearchError("Expected source identities must be nonempty strings")
    checks = {key: "unreviewed" if value[key] is None or key not in expected else
              "consistent" if expected[key] == value[key] else "mismatch"
              for key in ("resolved_url", "title", "version")}
    return {**value, "identity_checks": checks, "identity_verified": False, "semantic_support": "unreviewed",
            "redirect_observed": (None if value["requested_url"] is None or value["resolved_url"] is None
                                  else value["requested_url"] != value["resolved_url"]),
            "provenance": "caller-supplied metadata and imported ordinary tool output"}


def review_roster_error(reviewers: list[str]) -> str | None:
    if (not isinstance(reviewers, list) or not reviewers
            or any(not isinstance(actor, str) or not actor.strip() for actor in reviewers)):
        return "Reviewers must have nonempty identities"
    if len({actor.strip() for actor in reviewers}) != len(reviewers):
        return "A frozen review packet needs unique reviewer identities after trimming surrounding whitespace"
    return None


def record_action(args: argparse.Namespace) -> dict:
    project, storage = evidence_paths(args.project)
    storage.mkdir(exist_ok=True)
    if not args.key or not args.key.strip():
        raise ResearchError("A record needs a nonempty key")
    if args.operation in {"freeze", "review"}:
        reviewers = args.reviewer if args.operation == "freeze" else [args.reviewer]
        issue = review_roster_error(reviewers)
        if issue:
            raise ResearchError(issue)
    with project_lock(storage):
        entries = record_entries(storage)
        by_id = {item["id"]: item for item in entries}
        value = {"kind": args.operation, "key": args.key}
        if args.operation == "freeze":
            value.update(assets=record_assets(project, storage, sorted(set(args.artifact))), reviewers=args.reviewer)
        elif args.operation in {"save", "source", "review"}:
            value["assets"] = record_assets(project, storage, [args.input])
            if args.operation == "source":
                metadata = read_json(evidence_artifact(project, args.metadata))
                if evidence_unsafe(metadata):
                    raise ResearchError("Source metadata contains private or unsupported fields")
                value["source"] = source_metadata(metadata)
            elif args.operation == "review":
                packet = by_id.get(args.packet)
                if not packet or packet["kind"] != "freeze" or args.reviewer not in packet["reviewers"]:
                    raise ResearchError("Review must identify a required reviewer and an existing frozen packet")
                if (args.status == "completed") != (args.decision is not None):
                    raise ResearchError("A completed review requires an explicit decision; failed invitations are not votes")
                value.update(packet=args.packet, reviewer=args.reviewer, status=args.status, decision=args.decision,
                             model=args.model, attribution="caller_reported; inspect the saved native receipt")
        elif args.operation == "withdraw":
            if args.target not in by_id or not args.reason.strip():
                raise ResearchError("Withdrawal needs an existing record and a nonempty reason")
            value.update(target=args.target, reason=args.reason)
        return record_append(storage, value)


def preflight(project: Path, storage: Path, run_checks: bool = False) -> dict:
    interrupted = False
    result = {"git_compatible": False, "ready": False, "checks": [], "environment": environment(),
              "readiness_scope": "runner_prerequisites_only", "scientific_acceptance": "not_automatically_assessed",
              "non_git_support": {"evidence": True, "immutable_records": True, "experiment_runner": False}}
    try:
        project_paths(str(project))
        result["git_compatible"] = True
        binding = {"commit": git(project, "rev-parse", "HEAD").decode().strip(),
                   "environment": result["environment"]}
        result["binding"] = binding
        configuration = safe_path(storage, "preflight.json")
        configured = path_exists(configuration)
        result["configuration_present"] = configured
        if not configured:
            result["project_checks"] = "not_configured"
        protocol = validate_protocol(read_json(safe_path(storage, "protocol.json")))
        binding["protocol"] = digest(protocol)
        remaining = protocol["budget"]["max_runs"] - len(ledger(storage)["claims"])
        result["remaining_runs"] = remaining
        result["clean_tree"] = not bool(git(project, "status", "--porcelain=v1", "--untracked-files=normal"))
        result["storage_ignored"] = ignored(project)
        if not configured:
            del result["binding"]
            result["ready"] = result["clean_tree"] and result["storage_ignored"] and remaining > 0
            return result
        config_bytes = configuration.read_bytes()
        config = read_json(configuration, raw=config_bytes)
        exact_keys(config, {"checks", "required_runs", "result_fixture"}, "preflight configuration")
        if type(config["required_runs"]) is not int or config["required_runs"] < 0 or not isinstance(config["checks"], list):
            raise ResearchError("Preflight requires a nonnegative derived run budget and an explicit checks list")
        result["budget_valid"] = config["required_runs"] <= remaining
        fixture = evidence_artifact(project, config["result_fixture"]) if config["result_fixture"] is not None else None
        fixture_bytes = fixture.read_bytes() if fixture is not None else None
        binding.update(config=hashlib.sha256(config_bytes).hexdigest(),
                       fixture=hashlib.sha256(fixture_bytes).hexdigest() if fixture_bytes is not None else None)
        canonical(config)  # Reject non-finite parsed numbers before embedding them in a failure receipt.
        if fixture is not None:
            result["fixture"] = result_evidence(fixture, protocol["metric"]["name"], raw=fixture_bytes)
        names = set()
        if config["checks"]:
            result["readiness_scope"] = "runner_prerequisites_and_declared_project_checks"
        for check in config["checks"]:
            exact_keys(check, {"name", "command", "timeout_seconds"}, "preflight check")
            if (not isinstance(check["name"], str) or not check["name"].strip() or check["name"] in names
                    or not isinstance(check["command"], list) or not check["command"]
                    or any(not isinstance(arg, str) or not arg or "\0" in arg for arg in check["command"])
                    or finite_number(check["timeout_seconds"], "check timeout") <= 0):
                raise ResearchError("Invalid or duplicate preflight check")
            names.add(check["name"])
        result["configuration"] = config
        for check in config["checks"]:
            if not run_checks:
                result["checks"].append({"name": check["name"], "status": "not_run"})
                continue
            started = time.monotonic()
            command = [arg.replace("{python}", sys.executable) for arg in check["command"]]
            try:
                command[0] = executable_at(command[0], project)
                completed = subprocess.run(command, cwd=project, shell=False, capture_output=True,
                                           timeout=check["timeout_seconds"])
                output, code = completed.stdout + completed.stderr, completed.returncode
                status = "passed" if code == 0 else "failed"
            except subprocess.TimeoutExpired as exc:
                output, code, status = (exc.stdout or b"") + (exc.stderr or b""), None, "timeout"
            except (OSError, KeyboardInterrupt) as exc:
                status = "interrupted" if isinstance(exc, KeyboardInterrupt) else "error"
                result["checks"].append({"name": check["name"], "status": status, "exit_code": None,
                                         "elapsed_seconds": time.monotonic() - started})
                if isinstance(exc, OSError):
                    result["project_checks"] = "failed"
                raise
            checked = {"name": check["name"], "status": status, "exit_code": code,
                       "elapsed_seconds": time.monotonic() - started}
            result["checks"].append(checked)
            folder = safe_path(storage, "preflight-logs")
            folder.mkdir(exist_ok=True)
            path = safe_path(folder, uuid.uuid4().hex + ".log")
            with path.open("xb") as stream:
                stream.write(output)
            checked.update(log=path.relative_to(project).as_posix(), log_sha256=file_digest(path))
        result["ready"] = (result["clean_tree"] and result["storage_ignored"] and result["budget_valid"]
                           and result.get("fixture", {"status": "valid"})["status"] == "valid"
                           and all(check["status"] == "passed" for check in result["checks"]))
        result["project_checks"] = ("not_configured" if not result["checks"] else "not_run" if not run_checks
                                    else "passed" if all(check["status"] == "passed" for check in result["checks"]) else "failed")
        if run_checks:
            # Bind to the candidate before AND after trusted checks, which may mutate files.
            if (binding["commit"] != git(project, "rev-parse", "HEAD").decode().strip()
                    or binding["protocol"] != digest(validate_protocol(read_json(safe_path(storage, "protocol.json"))))
                    or binding["config"] != file_digest(configuration)
                    or binding["fixture"] != (file_digest(fixture) if fixture else None)
                    or git(project, "status", "--porcelain=v1", "--untracked-files=normal")):
                result.update(ready=False, issue="Project changed during preflight")
    except KeyboardInterrupt:
        interrupted = True
        result.update(ready=False, project_checks="interrupted", issue="Preflight interrupted; execution may be incomplete")
    except (ResearchError, OSError, ValueError, OverflowError, RecursionError) as exc:
        result.update(ready=False, issue=str(exc))
    if run_checks:
        receipt = record_append(storage, {"kind": "preflight", "key": "preflight",
                                          "invocation_id": uuid.uuid4().hex, "result": result})
        atomic_json(safe_path(storage, "preflight-latest.json"), {"record_id": receipt["id"]})
    if interrupted:
        raise KeyboardInterrupt
    return result


def preflight_receipt(project: Path, storage: Path, identity: str) -> dict:
    if not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{64}", identity):
        raise ResearchError("Invalid preflight record identity")
    record = evidence_read(safe_path(storage, "records", "entries", identity + ".json"))
    if digest(record) != identity or record.get("kind") != "preflight":
        raise ResearchError("Preflight record identity mismatch")
    prior = record["result"]
    for check in prior["checks"]:
        if "log" in check and file_digest(evidence_artifact(project, check["log"])) != check["log_sha256"]:
            raise ResearchError("Preflight log changed")
    return prior


def latest_preflight(storage: Path, target: dict | None = None) -> str | None:
    for identity in reversed(record_ids(storage)):
        entry = evidence_read(safe_path(storage, "records", "entries", identity + ".json"))
        if digest(entry) != identity:
            raise ResearchError("Record identity mismatch")
        if entry.get("kind") == "preflight":
            result = entry["result"]
            if target is not None and result.get("configuration_present") is False:
                continue
            binding = result.get("binding", {})
            # Older failed checks may have no candidate identity. A later matching pass resolves them.
            if target is None or all(key not in binding or binding[key] == value for key, value in target.items()):
                return identity
    return None


def check_preflight(project: Path, storage: Path, target: dict | None = None) -> str | None:
    if not path_exists(safe_path(storage, "preflight.json")):
        return
    current = preflight(project, storage)
    latest = read_json(safe_path(storage, "preflight-latest.json"))
    prior = preflight_receipt(project, storage, latest["record_id"])
    latest_id = latest_preflight(storage)
    binding = current.get("binding", {})
    if (latest["record_id"] != latest_id or not prior["ready"] or binding != prior.get("binding")
            or not current.get("budget_valid") or not current.get("clean_tree") or not current.get("storage_ignored")
            or any(binding.get(key) != value for key, value in (target or {}).items())):
        raise ResearchError("Project preflight is missing, failed or stale; inspect preflight before prepare")
    return latest["record_id"]


def workflow_status(args: argparse.Namespace) -> dict:
    project, storage = evidence_paths(args.project)
    storage.mkdir(exist_ok=True)
    with project_lock(storage):
        return workflow_status_locked(args, project, storage)


def workflow_status_locked(args: argparse.Namespace, project: Path, storage: Path) -> dict:
    entries = record_entries(storage)
    withdrawn = {item["target"] for item in entries if item["kind"] == "withdraw"}
    packets = []
    for packet in (item for item in entries if item["kind"] == "freeze"):
        stale = [asset["path"] for asset in packet["assets"] if not evidence_artifact(project, asset["path"]).is_file()
                 or file_digest(evidence_artifact(project, asset["path"])) != asset["sha256"]]
        latest = {}
        for item in entries:
            if item["kind"] == "review" and item["packet"] == packet["id"]:
                actor = item["reviewer"]
                # A delayed invitation update cannot revise a delivered judgment.
                if item["status"] == "completed" or latest.get(actor, {}).get("status") != "completed":
                    latest[actor] = item
        votes = {actor: {"record_id": item["id"], "status": "withdrawn" if item["id"] in withdrawn else item["status"],
                         "decision": None if item["id"] in withdrawn else item["decision"], "model": item["model"]}
                 for actor, item in latest.items()}
        reviewers = packet["reviewers"]
        roster_issue = review_roster_error(reviewers)
        required = reviewers if isinstance(reviewers, list) else []
        missing = [actor for actor in required if not isinstance(actor, str) or not actor.strip()
                   or votes.get(actor, {}).get("status") != "completed"]
        received = not (roster_issue or missing)
        usable = received and not (stale or packet["id"] in withdrawn)
        decisions = [vote["decision"] for vote in votes.values()]
        packets.append({"packet": packet["id"], "stale_artifacts": stale, "missing_reviews": missing,
                        "reviews": votes, "all_reviews_received": received, "usable_for_current_scope": usable,
                        "decision": "accepted" if usable and all(value == "accept" for value in decisions) else
                                    "rejected" if usable and "reject" in decisions else "unresolved"})
        if roster_issue:
            packets[-1]["roster_issue"] = roster_issue
    integrity = {"saved_records": "verified", "experiment_artifacts": "not_attached"}
    if path_exists(safe_path(storage, "protocol.json")):
        try:
            input_failures = [item for item in entries if item["kind"] == "input_failure"]
            dependencies = evidence_dependencies(project, storage, True, input_failures=input_failures)
            integrity["active_protocol_sha256"] = digest(dependencies["active_protocol"])
            if input_failures:
                integrity["input_failure_ids"] = [item["id"] for item in input_failures]
            integrity["experiment_artifacts"] = "verified" if dependencies["ready"] else "incomplete"
            integrity["issues"] = [run["evidence_issue"] for run in dependencies["runs"] if "evidence_issue" in run]
            if "reconciliation_issue" in dependencies:
                integrity["issues"].insert(0, dependencies["reconciliation_issue"])
        except (ResearchError, OSError, ValueError, KeyError) as exc:
            integrity.update(experiment_artifacts="unavailable", issue=str(exc))
    result = {"execution": inspect_locked(storage, None), "artifact_integrity": integrity,
              "scientific_assessability": "not_automatically_assessed", "reviewer_decisions": packets,
              "native_verification": {"status": "not_activated"},
              "administration": {"record_count": len(entries), "preflight_seconds": sum(
                  check.get("elapsed_seconds", 0) for item in entries if item["kind"] == "preflight"
                  for check in item["result"]["checks"]), "model_tokens": None, "cost": None,
                  "measurement_scope": "Recorded local preflight time only; model, reader and unrecorded administration time are not measured."}}
    session_id = os.environ.get("CODEX_SESSION_ID")
    if session_id:
        session_id = evidence_id(session_id)
        directory = safe_path(storage, "evidence", session_id)
        state = evidence_session(project, directory, session_id)
        if state:
            activation = state["activations"][-1]
            status = evidence_status(project, storage, directory, activation)
            result["native_verification"] = {key: status[key] for key in
                ("status", "fresh", "native_response_matched", "ready_to_close", "unmet", "scope_version", "size", "reader_progress", "diagnostics") if key in status}
            result["native_verification"].update(lifecycle=activation["state"], generation=activation["id"],
                                                 closed_at=activation["closed_at"], closure_reason=activation["reason"])
    identity = digest(result)
    folder = safe_path(storage, "status")
    folder.mkdir(exist_ok=True)
    evidence_write(safe_path(folder, identity + ".json"), result, immutable=True)
    if args.since:
        if not re.fullmatch(r"[0-9a-f]{64}", args.since):
            raise ResearchError("--since must identify a saved status snapshot")
        previous = evidence_read(safe_path(folder, args.since + ".json"))
        if digest(previous) != args.since:
            raise ResearchError("Status snapshot identity mismatch")
        return {"snapshot": identity, "changes": {key: value for key, value in result.items() if previous.get(key) != value}}
    return {"snapshot": identity, **result}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("init", "prepare", "run", "inspect", "compare", "verify-result", "reconcile"):
        command = sub.add_parser(name)
        command.add_argument("--project", required=True, help="Git repository root")
        if name == "prepare":
            command.add_argument("--label", required=True)
            command.add_argument("--hypothesis", default="")
            command.add_argument("--replicate", action="store_true")
        if name in {"run", "inspect", "verify-result"}:
            command.add_argument("--id", required=name != "inspect")
        if name == "compare":
            command.add_argument("--baseline", required=True)
            command.add_argument("--candidate", required=True)
        if name == "reconcile":
            command.add_argument("--note", action="append", help="Select or refresh an inherited UTF-8 note inside the project")
            command.add_argument("--no-inherited-notes", action="store_true", help="Record the caller's assertion that no inherited material applies; requires --rationale")
            command.add_argument("--unit", action="append", help="Source-derived unit ID to classify; repeat for adjacent units")
            command.add_argument("--disposition", choices=sorted(DISPOSITIONS))
            command.add_argument("--rationale")
            command.add_argument("--reference", help="Authoritative reference path inside the project")
            command.add_argument("--reference-revision", help="Read the reference from this Git commit/ref, instead of the live file")
            command.add_argument("--current", help="Protected current file to compare with the reference and its HEAD blob")
            command.add_argument("--reference-range", help="Optional zero-based, end-exclusive START:END byte range")
            command.add_argument("--current-range", help="Optional zero-based, end-exclusive START:END byte range")
    checks = sub.add_parser("preflight", help="Check compatibility early; execute trusted project checks only with --run-checks")
    checks.add_argument("--project", required=True)
    checks.add_argument("--run-checks", action="store_true")
    status = sub.add_parser("status", help="Separate execution, integrity, review, scientific and native states")
    status.add_argument("--project", required=True)
    status.add_argument("--since", help="Return only differences from this saved status snapshot")
    records = sub.add_parser("record", help="Immutable byte versions and explicit review/source events; no agent dispatch")
    operations = records.add_subparsers(dest="operation", required=True)
    for name in ("save", "source", "freeze", "review", "withdraw"):
        operation = operations.add_parser(name)
        operation.add_argument("--project", required=True)
        operation.add_argument("--key", required=True, help="Human-readable record group")
        if name in {"save", "source", "review"}:
            operation.add_argument("--input", required=True, help="Project-relative ordinary output or document to preserve")
        if name == "source":
            operation.add_argument("--metadata", required=True, help="Project-relative source identity JSON")
        if name == "freeze":
            operation.add_argument("--artifact", action="append", required=True)
            operation.add_argument("--reviewer", action="append", required=True)
        if name == "review":
            operation.add_argument("--packet", required=True)
            operation.add_argument("--reviewer", required=True)
            operation.add_argument("--status", choices=("invited", "running", "failed", "completed"), required=True)
            operation.add_argument("--decision", choices=("accept", "reject", "abstain", "unresolved"))
            operation.add_argument("--model", help="Actual model from saved ordinary evidence, never inferred from role")
        if name == "withdraw":
            operation.add_argument("--target", required=True)
            operation.add_argument("--reason", required=True)
    evidence = sub.add_parser("evidence", help="Explicit native-session evidence without requiring Git")
    actions = evidence.add_subparsers(dest="operation", required=True)
    for name in ("activate", "revise", "next", "readback", "sources", "check", "close", "hook"):
        action = actions.add_parser(name)
        if name != "hook":
            action.add_argument("--project", required=True, help="Explicit authorized filesystem root")
        if name == "activate":
            action.add_argument("--hook-root", help="Native hook workspace; defaults to the activation command's working directory")
            action.add_argument("--transport", choices=("stream-v2", "stream-v1", "pages-v1"), default="stream-v2",
                                help="Use pages-v1 only for legacy transport compatibility")
            action.add_argument("--artifact", action="append", required=True)
            action.add_argument("--public-web", action="store_true")
            action.add_argument("--record", help="Working UTF-8 record selected from --artifact; required with --public-web")
            action.add_argument("--experiment", action="store_true")
        if name == "revise":
            action.add_argument("--artifact", action="append", required=True, help="Complete new scope, including retained artifacts")
            action.add_argument("--reason", required=True)
        if name in {"readback", "sources"}:
            action.add_argument("--receipt", help="Exact saved reader receipt returned by the previous page")
            action.add_argument("--page", type=int, help="Index in the immutable saved reader bundle")
        if name == "close":
            action.add_argument("--incomplete", action="store_true")
            action.add_argument("--reason")
    args = parser.parse_args()
    try:
        if sys.version_info < (3, 11):
            raise ResearchError("Python 3.11 or newer is required")
        if args.action in {"record", "preflight", "status"}:
            if args.action == "record":
                result = record_action(args)
            elif args.action == "status":
                result = workflow_status(args)
            else:
                project, storage = evidence_paths(args.project)
                storage.mkdir(exist_ok=True)
                with project_lock(storage):
                    result = preflight(project, storage, args.run_checks)
            sys.stdout.buffer.write(evidence_output(result))
            return 0
        if args.action == "evidence":
            try:
                result = evidence_hook() if args.operation == "hook" else evidence_action(args)
            except (TypeError, AttributeError, RecursionError) as exc:
                raise ResearchError("Invalid evidence state or input") from exc
            if result:
                sys.stdout.buffer.write(evidence_output(result))
            return 0
        project, storage = project_paths(args.project, create=args.action == "init")
        if args.action == "init":
            result = initialize(project, storage)
        elif args.action == "prepare":
            if not args.label.strip():
                raise ResearchError("--label must not be blank")
            result = prepare(project, storage, args)
        elif args.action == "run":
            result = execute(project, storage, args.id)
        elif args.action == "inspect":
            result = inspect(storage, args.id)
        elif args.action == "verify-result":
            result = verify_result(storage, args.id)
        elif args.action == "reconcile":
            result = reconcile(project, storage, args)
        else:
            result = compare(storage, args.baseline, args.candidate)
        # JSON escapes preserve arbitrary note text even on legacy-codepage pipes.
        print(json.dumps(result, indent=2, allow_nan=False))
        if args.action == "run" and (result["status"] != "completed" or result["evidence"]["status"] != "valid"):
            return 1
        return 0
    except (ResearchError, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, zipfile.BadZipFile) as exc:
        error = {"error": str(exc)}
        if isinstance(exc, ResearchError) and hasattr(exc, "evidence_status"):
            error["evidence"] = exc.evidence_status
        print(json.dumps(error), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print(json.dumps({"error": "Interrupted; inspect recorded state before any further action"}), file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
