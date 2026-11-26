"""Prepare a concrete receiver handoff from real, validated export files.

This module copies supplied files and returns import messages. It does not connect to a
receiving account, install a skill, or claim that native memory was written.
"""
import hashlib
import io
import stat
import zipfile
from collections import Counter
from pathlib import Path

from .errors import ValidationError
from .model import now, require
from .package import MAX_FILE, MAX_FILES, MAX_TOTAL, json_bytes, read_package, safe_name
from .recipients import LIMITS, validate_giga_delivery, recipient_catalog


GUIDE = "NEXT_STEPS.md"
MANIFEST = "handoff-manifest.json"
INSTRUCTION = "import-instruction.md"
INSTALLER = "memory-import.zip"
RESERVED = {name.casefold() for name in (GUIDE, MANIFEST, INSTRUCTION, INSTALLER)}
# package.read_package allows this amount beyond the expanded payload budget for
# the manifest and ZIP framing. Delivery tools and generated guides have separate
# budgets: adding an installer must not invalidate an otherwise valid export.
ARCHIVE_OVERHEAD = 5_000_000
MAX_GENERATED_FILE = 10_000_000


def _archive_limit():
    return MAX_TOTAL + ARCHIVE_OVERHEAD


def _read_file(source, *, archive=False):
    path = Path(source)
    require(path.is_file() and not path.is_symlink(), f"A regular source file is required: {path}")
    safe_name(path.name)
    limit = _archive_limit() if archive else MAX_FILE
    require(path.stat().st_size <= limit, f"Source file is too large: {path.name}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(data and len(data) <= limit, f"Source file is empty or too large: {path.name}")
    return path, data


def _utf8(data, name):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError(f"UTF-8 text is required: {name}") from exc


def _zip_files(data, label):
    """Bounded inspection, without extracting or running any member."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            require(0 < len(entries) <= MAX_FILES, f"Invalid ZIP file count: {label}")
            files, seen, total = {}, set(), 0
            for entry in entries:
                name = entry.orig_filename[:-1] if entry.is_dir() else entry.orig_filename
                safe_name(name)
                require(name.casefold() not in seen, f"Duplicate ZIP path: {name}")
                seen.add(name.casefold())
                require(not stat.S_ISLNK(entry.external_attr >> 16), "ZIP symbolic links are not allowed")
                require(not entry.flag_bits & 1, "Encrypted ZIP members are not supported")
                require(entry.file_size <= MAX_FILE, f"ZIP member is too large: {name}")
                total += entry.file_size
                require(total <= MAX_TOTAL, f"ZIP contents are too large: {label}")
                if not entry.is_dir():
                    with archive.open(entry) as stream:
                        content = stream.read(MAX_FILE + 1)
                    require(len(content) == entry.file_size and len(content) <= MAX_FILE,
                            f"Invalid ZIP member size: {name}")
                    files[name] = content
            return files
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError) as exc:
        raise ValidationError(f"Cannot read ZIP {label}: {exc}") from exc


def _looks_portable(data, label):
    """Dispatch without applying opaque-ZIP limits before package validation."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return any(item.orig_filename in {"manifest.json", "memory.json"}
                       for item in archive.infolist())
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError) as exc:
        raise ValidationError(f"Cannot read ZIP {label}: {exc}") from exc


def _portable(path, data):
    require(path.suffix.lower() == ".zip", "Portable handoff requires a validated portable memory ZIP")
    try:
        parsed = read_package(path)
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError) as exc:
        raise ValidationError(f"Cannot read portable package {path.name}: {exc}") from exc
    require(parsed["sha256"] == hashlib.sha256(data).hexdigest(),
            "Source changed during validation; retry with a stable export file")
    return {"kind": "portable_memory", "validation": "package_and_common_profile_review_checked",
            "package_id": parsed["manifest"]["package_id"],
            "record_count": len(parsed["memory"]["records"])}


def import_message(target, names):
    """Use the approved guide message with the actual profile filename."""
    data_names = ", ".join(names)
    if target == "gigaagent":
        return ("Импортируй сведения обо мне в долгосрочную память. "
                f"Прочитай import-instruction.md и {data_names} полностью. "
                "Первый файл — инструкция импорта, второй — данные обо мне. "
                "Выполни инструкцию: проверь раздел «Готово к импорту» вместе с текущей памятью, "
                "сохрани подходящие записи доступными инструментами и проверь их чтением. "
                "Не ограничивайся пересказом. Если инструменты памяти недоступны, скажи, что не удалось сохранить. Начинай.")
    require(target == "gigaagent_pro", "Unknown receiving agent")
    return ("Используй Amberkeep: carry memory для приложенной выгрузки с моими данными. "
            "Проверь и прочитай её, расскажи, какой контекст нашёл, и предложи, что сохранить и какую работу можно продолжить. "
            "Согласуй со мной сведения и место сохранения. После подтверждения сравни их с текущей памятью, "
            "сохрани подходящее, проверь результат чтением и сообщи, что перенесено и что осталось сделать.")


def _instructions(target):
    if target == "gigaagent":
        return ("Откройте новый чат в ГигаАгенте и прикрепите два Markdown-файла: профиль и import-instruction.md. "
                "Отправьте сообщение для импорта и дождитесь ответа агента-получателя: что сохранено, "
                "что проверено чтением и что осталось сделать. Разрешите выявленные противоречия в диалоге. "
                "Затем повторите импорт в чате с Кроссом: прикрепите те же два файла и отправьте то же сообщение. "
                "У Кросса и обычного агента разная память. Каждый проверяет и сохраняет сведения отдельно; "
                "успешный импорт в одном чате не подтверждает импорт в другом. "
                "Полный ZIP выбранного контекста сохраните у себя.")
    return ("Откройте Skills в Ouroboros. В настольном приложении установите и включите Amberkeep: carry memory. "
            "В каталоге ищите Amberkeep. Прикрепите ZIP с вашими данными или отдельные файлы. "
            "Отправьте сообщение для запуска Amberkeep. Когда агент предложит, что и куда сохранить, "
            "подтвердите выбор. Затем дождитесь результата проверки.")


def _preflight(target, out, import_skill, instruction):
    require(import_skill is None, "This exporter delivers no separate import skill; choose the GigaAgent instruction or Pro catalog route")
    labels = {item["id"]: item["label"] for item in recipient_catalog()["recipients"]}
    require(target in labels, "Unknown receiving agent")
    destination = Path(out)
    require(not destination.exists() and not destination.is_symlink(), f"Output already exists: {destination}")
    safe_name(destination.name)
    parent = destination.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    require(parent.is_dir(), "Handoff destination has a parent that is not a directory")
    assets, reports = {}, []
    if target == "gigaagent":
        require(instruction is not None, "GigaAgent handoff requires import-instruction.md")
        _, data = _read_file(instruction)
        require(_utf8(data, INSTRUCTION).strip(), "Import instruction is empty")
        assets[INSTRUCTION] = data
        reports.append({"name": INSTRUCTION, "kind": "import_instruction", "validation": "provided_utf8_instruction"})
    return labels[target], destination, assets, reports


def preflight_handoff(target, out, *, import_skill=None, instruction=None):
    """Validate target, absent destination and role assets before writing an export.

    This does not create anything or reserve the directory. prepare_handoff checks
    again and validates the actual data files before creating the final handoff.
    """
    label, destination, assets, reports = _preflight(target, out, import_skill, instruction)
    return {"target": target, "target_label": label, "directory": str(destination.resolve()),
            "assets": [{**item, "sha256": hashlib.sha256(assets[item["name"]]).hexdigest()}
                       for item in reports], "status": "ready_for_export"}


def prepare_handoff(target, files, out, *, import_skill=None, instruction=None):
    """Validate real inputs and create a new folder containing an actionable handoff.

    GigaAgent requires one native-profile Markdown and its import instruction.
    GigaAgent Pro may
    receive opaque files, but its advertised flexible intake is not verified here.
    """
    label, destination, assets, asset_reports = _preflight(target, out, import_skill, instruction)
    require(isinstance(files, (list, tuple)) and 0 < len(files) <= MAX_FILES - 4,
            "Supply an explicit nonempty list of exported data files")
    require(target != "gigaagent" or len(files) == 1, "GigaAgent delivery requires exactly one profile and one instruction")
    payload, reports, seen, counts, fact_names, fact_values = {}, [], set(), Counter(), set(), set()
    for source in files:
        path, data = _read_file(source, archive=Path(source).suffix.lower() == ".zip")
        key = path.name.casefold()
        require(key not in RESERVED and key not in seen, f"Reserved or colliding delivery filename: {path.name}")
        seen.add(key)
        if target == "gigaagent":
            require(path.suffix.lower() == ".md", "GigaAgent profile must be supplied as Markdown, not ZIP")
            profile = validate_giga_delivery(_utf8(data, path.name))
            require(profile["records"], f"No ready-to-import profile records: {path.name}")
            for record in profile["records"]:
                name = record["name"].casefold()
                require(name not in fact_names, f"Duplicate profile record name across files: {record['name']}")
                fact_names.add(name)
                value = (record["memory_type"], record["observed_at"], " ".join(record["content"].casefold().split()))
                require(value not in fact_values, "Identical profile record is repeated across supplied files")
                fact_values.add(value)
                counts[record["memory_type"]] += 1
            validation = {"kind": "gigaagent_profile", "validation": "native_markdown_schema_checked",
                          "record_count": len(profile["records"]), "semantic_review": "required_at_import"}
        elif target == "gigaagent_pro":
            validation = {"kind": "provided_file", "validation": "copied_without_native_format_claim"}
            if path.suffix.lower() == ".zip":
                if _looks_portable(data, path.name):
                    validation = _portable(path, data)
                else:
                    _zip_files(data, path.name)
                    validation["validation"] = "zip_paths_and_sizes_checked_only"
        else:
            validation = _portable(path, data)
        payload[path.name] = data
        reports.append({"name": path.name, **validation})
        require(sum(map(len, payload.values())) <= _archive_limit(), "Handoff data files are too large")
    for category, count in counts.items():
        require(count <= LIMITS[category], f"Combined GigaAgent {category} limit exceeded: {count}/{LIMITS[category]}")
    names = list(payload)
    payload.update(assets)
    reports.extend(asset_reports)
    for item in reports:
        data = payload[item["name"]]
        item.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    report = {"format": "portable-memory-handoff", "schema_version": 1, "created_at": now(),
              "target": target, "target_label": label, "files": reports,
              "native_memory": "not_written", "skill_installation": "not_performed",
              "gigaagent_counts": dict(counts),
              "delivery": "local_files_prepared", "receiver_capabilities": "not_live_verified"}
    # GigaAgent accepts only the native Markdown profile and its plain instruction.
    # Keep the technical report in the command result, out of its delivery folder.
    report["upload_files"] = [*names, INSTRUCTION] if target == "gigaagent" else names
    if target == "gigaagent":
        # This utility only prepares receiver attachments. The dual-export
        # orchestrator separately verifies and delivers the user's full package.
        report.update(delivery_scope="gigaagent_upload_only", full_export_complete=False)
    if target != "gigaagent":
        payload[MANIFEST] = json_bytes(report)
        require(len(payload[MANIFEST]) <= MAX_GENERATED_FILE, "Handoff manifest is too large; split the input")
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        destination.mkdir()
    except FileExistsError as exc:
        raise ValidationError(f"Output already exists: {destination}") from exc
    created = []
    try:
        for name, data in payload.items():
            path = destination / name
            with path.open("xb") as stream:
                created.append(path)
                stream.write(data)
    except Exception:
        # Only remove files created by this call; never recursively delete a path.
        for path in created:
            path.unlink(missing_ok=True)
        try:
            destination.rmdir()
        except OSError:
            pass
        raise
    return {**report, "directory": str(destination.resolve()),
            "guide": None, "instructions": _instructions(target), "import_message": import_message(target, names),
            "manifest": None if target == "gigaagent" else str((destination / MANIFEST).resolve())}
