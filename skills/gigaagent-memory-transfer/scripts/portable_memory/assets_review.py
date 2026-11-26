"""Bounded, conservative checks; semantic/opaque content needs an actual reviewer.

Reports contain locations and reasons, never the matched credential or excluded text.
No file is rewritten and a clean scan is not a guarantee that no secret exists.
"""
import hashlib
import io
import re
import stat
import zipfile
from pathlib import Path

from .model import require

TEXT_LIMIT = 5_000_000
ARCHIVE_LIMIT = 50_000_000
KNOWN_SECRET_NAMES = {".env", "credentials.json", "credentials", "id_rsa", "id_ed25519",
                      "cookies.txt", "cookies.json", "token.json", "tokens.json"}
SECRET_PATTERNS = (
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("credential_assignment", re.compile(r"(?i)(?:password|passwd|api[_ -]?key|access[_ -]?token|refresh[_ -]?token|session[_ -]?cookie|пароль)\s*[\"']?\s*[:=]\s*[\"']?[^\s\"',;}{]{4,}")),
    ("known_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,})\b")),
    ("payment_data", re.compile(r"(?i)(?:card(?:\s+number)?|номер\s+карты|cvv|cvc)\s*[\"']?\s*[:=]\s*[\"']?[\d -]{3,}")),
)


def _normal(text):
    return " ".join(text.casefold().split())


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def exclusion_fingerprints(records):
    """Exact-text fallback only; semantic equivalence is checked separately."""
    result = []
    for record in records:
        for text in _strings(record["value"]):
            normal = _normal(text)
            if len(normal) >= 6:
                item = {"record_id": record["id"], "length": len(normal),
                        "sha256": hashlib.sha256(normal.encode()).hexdigest()}
                if item not in result:
                    result.append(item)
    return result


def scan_bytes(name, raw, *, excluded=(), depth=0, _budget=None):
    """Inspect UTF text and bounded ZIP members; return explicit unchecked parts."""
    from .package import safe_name
    if _budget is None:
        _budget = {"expanded": 0, "members": 0, "exclusion_work": 0}
    findings, unchecked, inspected = [], [], []
    basename = Path(name).name.casefold()
    if basename in KNOWN_SECRET_NAMES or basename.startswith(".env."):
        findings.append({"path": name, "reason": "credential_filename"})
    if raw.startswith(b"PK\x03\x04") or name.casefold().endswith(".zip"):
        if depth >= 3:
            return {"findings": findings, "unchecked": [{"path": name, "reason": "archive_depth"}], "inspected": []}
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                members = archive.infolist()
                require(len(members) <= 1000 and sum(x.file_size for x in members) <= ARCHIVE_LIMIT,
                        "archive exceeds inspection limit")
                seen = set()
                for member in members:
                    if member.is_dir():
                        continue
                    safe_name(member.filename)
                    require(member.filename.casefold() not in seen, "duplicate archive member")
                    seen.add(member.filename.casefold())
                    require(not member.flag_bits & 1 and not stat.S_ISLNK(member.external_attr >> 16),
                            "encrypted or linked member")
                    require(member.file_size <= TEXT_LIMIT, "archive member exceeds inspection limit")
                    _budget["expanded"] += member.file_size
                    _budget["members"] += 1
                    require(_budget["expanded"] <= ARCHIVE_LIMIT and _budget["members"] <= 1000,
                            "total nested archive inspection budget exceeded")
                    with archive.open(member) as handle:
                        data = handle.read(TEXT_LIMIT + 1)
                    require(len(data) == member.file_size and len(data) <= TEXT_LIMIT, "invalid expanded size")
                    part = scan_bytes(name + "!/" + member.filename, data, excluded=excluded, depth=depth + 1, _budget=_budget)
                    findings += part["findings"]
                    unchecked += part["unchecked"]
                    inspected += part["inspected"]
        except (ValueError, RuntimeError, OSError, zipfile.BadZipFile, NotImplementedError) as exc:
            unchecked.append({"path": name, "reason": "archive_unreadable_or_over_limit"})
        return {"findings": findings, "unchecked": unchecked, "inspected": inspected}
    if len(raw) > TEXT_LIMIT:
        return {"findings": findings, "unchecked": [{"path": name, "reason": "text_size_limit"}], "inspected": []}
    try:
        text = raw.decode("utf-8-sig")
        if "\x00" in text or any(ord(c) < 9 for c in text):
            raise UnicodeError("binary content")
    except UnicodeError:
        return {"findings": findings, "unchecked": [{"path": name, "reason": "unsupported_binary_or_encoding"}], "inspected": []}
    inspected.append(name)
    for reason, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            findings.append({"path": name, "reason": reason})
    normalized = _normal(text)
    # Bound exact exclusion matching too; all semantic exclusions still need review.
    for item in excluded:
        length = item["length"]
        if length > len(normalized):
            continue
        _budget["exclusion_work"] += max(0, len(normalized) - length + 1) * min(length, 100)
        if _budget["exclusion_work"] > 20_000_000:
            unchecked.append({"path": name, "reason": "exclusion_scan_limit"})
            break
        if any(hashlib.sha256(normalized[i:i + length].encode()).hexdigest() == item["sha256"]
               for i in range(len(normalized) - length + 1)):
            findings.append({"path": name, "reason": "excluded_text", "record_id": item["record_id"]})
    return {"findings": findings, "unchecked": unchecked, "inspected": inspected}


def asset_snapshot(root):
    from .package import MAX_FILE, MAX_FILES, MAX_TOTAL, safe_name
    from .delivery import checked_path
    if root is None:
        return {}
    base = checked_path(root)
    require(base.is_dir() and not base.is_symlink(), "assets must be a real directory")
    payload, total, seen = {}, 0, set()
    for path in sorted(base.rglob("*")):
        checked_path(path, base)
        require(not path.is_symlink(), "Symbolic links are not allowed in assets")
        if path.is_dir():
            continue
        require(path.is_file() and path.stat().st_size <= MAX_FILE, "Invalid or oversized asset")
        name = safe_name("assets/" + path.relative_to(base).as_posix())
        require(name.casefold() not in seen, "Case-colliding asset paths")
        seen.add(name.casefold())
        raw = path.read_bytes()
        total += len(raw)
        require(len(raw) <= MAX_FILE and total <= MAX_TOTAL and len(payload) < MAX_FILES, "Asset snapshot exceeds limits")
        payload[name] = raw
    return payload


def inventory(payload):
    return {name: {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
            for name, raw in sorted(payload.items())}
