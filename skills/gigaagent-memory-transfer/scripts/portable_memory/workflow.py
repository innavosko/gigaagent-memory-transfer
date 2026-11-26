"""Executable gates between the conversation, source packets and final files.

Host evidence references are attestations, never authentication of a real user
or a claim that Python performed a semantic review or a remote upload.
"""
import copy
import hashlib
from pathlib import Path

from .common_profile import validate_export_review
from .contributions import collection_inputs, collection_view
from .curation import enforce_curation_selection
from .destinations import normalize_destination, validate_delivered_location
from .guidance import validate_journey_ready
from .model import digest, empty_memory, require, text_field
from .package import export_package, json_bytes, safe_name, write_new
from .selection import selection_record_digest, validate_selection
from .source_coverage import validate_source_coverage


def materialize_collection(collection, output):
    """Stage verified independent parts without overwriting any prior version."""
    inputs = collection_inputs(collection)
    out = Path(output)
    require(not out.exists() and not out.is_symlink(), "Choose a new collection workspace")
    memory = empty_memory()
    payload = {}
    projections = {}
    for item in inputs["inputs"]:
        memory["records"].extend(copy.deepcopy(item["memory"]["records"]))
        for key in memory["coverage"]:
            memory["coverage"][key].extend(item["memory"]["coverage"][key])
        for name, content in item["originals"].items():
            safe_name(name)
            require(name not in payload, "Colliding collection original")
            payload[name] = content
        projections[item["namespace"]] = copy.deepcopy(item["memory"]["metadata"].get("contribution_projection", {}))
    memory["metadata"] = {"collection_sha256": inputs["collection_sha256"], "contribution_projections": projections}
    memory["coverage"]["unavailable"].extend(
        f"Missing part: {p['participant_id']}/{p['contribution_id']}" for p in inputs["missing"])
    out.mkdir(parents=True)
    write_new(out / "memory.json", json_bytes(memory))
    for name, content in payload.items():
        write_new(out / "assets" / name, content)
    return {"memory": str(out / "memory.json"), "assets": str(out / "assets") if payload else None,
            "collection_sha256": inputs["collection_sha256"], "common_review_required": True,
            "next_action": "select_then_review_combined_profile"}


def build_overview(memory, review, journey, selection, collection, *, source_coverage, assets=None, preview=None):
    view = validate_journey_ready(journey)
    require(view["role"] in {"main", "single_sender"}, "A contributor prepares a source part, not the final bundle")
    cv = collection_view(collection)
    require(cv["ready_for_common_review"], "Wait for the agreed parts or record the user's partial-scope decision")
    require(collection["coordinator"] == journey["coordinator"], "Collection belongs to a different main agent")
    expected = {(p["actor"], p["role"]) for p in view["participants"]}
    actual = {(p["actor"], p["role"]) for p in collection["participants"]}
    require(expected == actual, "Expected agents differ between the conversation and collection")
    coverage = validate_source_coverage(journey, collection, source_coverage)
    require(set(selection.get("scope", [])) == set(view["effective_scope"]), "Selection differs from the user's current categories")
    selected_assets = validate_selection(memory, selection, assets=assets)
    validate_export_review(memory, review)
    require(review["coordinator"] == journey["coordinator"], "Common review belongs to a different main agent")
    inputs = collection_inputs(collection)  # Re-read and revalidate actual bytes and local checks.
    source_records, source_files = {}, {}
    for item in inputs["inputs"]:
        source_records.update({r["id"]: r for r in item["memory"]["records"]})
        source_files.update({"assets/" + name: data for name, data in item["originals"].items()})
    actual_records = {r["id"]: r for r in memory["records"] if r["review"]["decision"] != "exclude"}
    for rid, record in actual_records.items():
        require(rid in source_records and selection_record_digest(record) == selection_record_digest(source_records[rid]),
                "Final content is not the locally reviewed input; update its source packet and review")
    inventory = {name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)} for name, data in source_files.items()}
    require(selection.get("input_inventory") == inventory, "Selection does not account for all received originals")
    if cv["missing"] or coverage["partial"]:
        require(review["allow_partial"], "Common review must disclose the agreed missing parts")
    origins = {rid: r.get("contribution_origin", {}).get("original_record_id") for rid, r in source_records.items()}
    file_origins = {name: name.split("/", 3)[-1] for name in source_files}
    chosen = enforce_curation_selection(journey, actual_records, selected_assets,
        available_record_ids=source_records, available_asset_paths=source_files,
        record_origins=origins, asset_origins=file_origins)
    if preview is not None:
        text_field(preview.get("markdown"), "Actual GigaAgent preview")
    basis = {"journey": view["journey_basis"], "choices": view["known_choices"], "participants": view["participants"],
             "curation": journey.get("curation", {}), "memory": digest(memory),
             "review": digest({k: v for k, v in review.items() if k != "created_at"}),
             "selection": selection["receipt_sha256"], "collection": cv["collection_sha256"],
             "source_coverage": coverage["coverage_sha256"],
             "partial_decision": collection.get("partial_decision"), "preview": digest(preview) if preview else None}
    lines = ["## Что войдёт", f"Записей: {len(actual_records)}. Исходных файлов: {len(selected_assets)}."]
    lines += [f"- {r['title']} ({r['scope']}): {r['value']}" for r in actual_records.values()]
    lines += ["## Что останется отдельно", "Полный ZIP сохраняет выбранный контекст до ограничений памяти ГигаАгента.",
              "## Что недоступно", *[f"- {item}" for item in cv["missing"]],
              *[f"- {item['label']}: {item['status']}. Согласованный состав: {item['user_decision']['user_message']}"
                for item in coverage["omitted_sources"]],
              *[f"- {item['id']}: {item['reason']}" for item in chosen["unavailable"]],
              "## Что требует уточнения", "Смотрите отмеченные вопросы и ограничения в обзоре адаптации ниже."]
    if preview:
        lines.append(preview["markdown"])
    else:
        lines.append("Этот обзор относится к полному пакету. Совместимый профиль для обычного ГигаАгента здесь не подтверждён.")
    return {"format": "portable-export-overview", "schema_version": 1, "basis": digest(basis),
            "markdown": "\n\n".join(lines), "shown": None, "decision": None,
            "source_coverage": coverage,
            "source_checks": "each_received_packet_validated", "native_memory_applied": False}


def overview_event(overview, event):
    require(overview.get("format") == "portable-export-overview", "Invalid overview")
    require(isinstance(event, dict) and event.get("basis") == overview["basis"], "Overview event is stale")
    text_field(event.get("evidence_ref"), "Actual message/tool evidence reference")
    result = copy.deepcopy(overview)
    if event.get("type") == "shown":
        require(event.get("markdown_sha256") == digest(overview["markdown"]), "Display evidence refers to different content")
        result["shown"] = {"evidence_ref": event["evidence_ref"], "markdown_sha256": event["markdown_sha256"]}
        result["decision"] = None
    elif event.get("type") == "continue":
        require(result.get("shown"), "Display the current overview first")
        text_field(event.get("user_message"), "Actual user's continuation or already applicable decision")
        result["decision"] = {"evidence_ref": event["evidence_ref"], "user_message": event["user_message"]}
    else:
        require(False, "Unknown overview event")
    return result


def validate_overview(overview, current):
    require(overview.get("basis") == current["basis"] and overview.get("markdown") == current["markdown"],
            "Overview is stale; refresh after changes without repeating unchanged questions")
    shown, decision = overview.get("shown"), overview.get("decision")
    require(isinstance(shown, dict) and shown.get("markdown_sha256") == digest(current["markdown"]), "Current overview was not shown")
    text_field(shown.get("evidence_ref"), "Actual display evidence")
    require(isinstance(decision, dict), "Record the user's actual continuation")
    for key in ("evidence_ref", "user_message"):
        text_field(decision.get(key), "Actual continuation " + key)


def export_workflow(memory, review, journey, selection, collection, overview, *, output, instruction,
                    source_coverage, assets=None, projection=None, preview=None):
    current = build_overview(memory, review, journey, selection, collection,
                             source_coverage=source_coverage, assets=assets, preview=preview)
    validate_overview(overview, current)
    view = validate_journey_ready(journey)
    destination = Path(output)
    require(not destination.exists() and not destination.is_symlink(), "Choose a new export directory")
    full = destination / "client-memory-export-full.zip"
    pro_only = view["preparation_mode"] == "gigaagent_pro"
    eligible = False
    if not pro_only:
        from .recipients import build_giga_export, parse_giga_export, validate_giga_preview
        require(projection is not None and preview is not None, "Prepare and show the actual GigaAgent adaptation first")
        validate_giga_preview(preview, memory, review, projection)
        eligible = bool(parse_giga_export(build_giga_export(memory, review, projection)["markdown"])["records"])
    if eligible:
        from .dual_export import export_giga_bundle
        result = export_giga_bundle(memory, review, projection, preview,
            output=destination / "client-memory-export.md", report=destination / "internal-report.json",
            full_output=full, handoff_output=destination / "gigaagent", instruction=instruction,
            assets=assets, no_assets=assets is None, asset_scope_note="Current explicit category and original-file selection.",
            selection=selection, prepare_obsidian=view["prepare_obsidian"])
        result["shared_set_complete"] = True
    else:
        from .completion import import_message, _instructions
        export_package(memory, full, assets=assets, review=review, selection=selection, prepare_obsidian=view["prepare_obsidian"])
        result = {"user_delivery_files": [str(full)], "shared_set_complete": False,
                  "pro_message": import_message("gigaagent_pro", [full.name]), "pro_instructions": _instructions("gigaagent_pro"),
                  "reason": "Explicit Pro-only choice" if pro_only else "No selected facts qualify for ordinary GigaAgent memory; no empty profile created",
                  "gigaagent_upload_files": [], "native_memory_applied": False}
    result.update(overview_basis=current["basis"], delivery="local_files_prepared", attachments_verified=False)
    result["delivery_template"] = {"format": "portable-user-delivery", "overview_basis": current["basis"],
        "destination": normalize_destination(view["known_choices"]["destination"]),
        "files": [{"path": name, "sha256": hashlib.sha256(Path(name).read_bytes()).hexdigest(),
                   "method": None, "locator": None, "evidence_ref": None, "accessible": False}
                  for name in result["user_delivery_files"]]}
    return result


def verify_user_delivery(result, receipt):
    expected = result["delivery_template"]
    require(receipt.get("format") == expected["format"] and receipt.get("overview_basis") == expected["overview_basis"], "Delivery refers to another export")
    destination = normalize_destination(expected.get("destination"))
    require(receipt.get("destination") == destination, "Delivery destination differs from the reviewed choice")
    rows = receipt.get("files", [])
    require(len(rows) == len(expected["files"]) and {r.get("path") for r in rows} == {r["path"] for r in expected["files"]}, "Each promised file needs a delivery result")
    indexed = {row["path"]: row for row in expected["files"]}
    for row in rows:
        path = Path(row["path"])
        require(row.get("sha256") == indexed[row["path"]]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest(), "Delivered file changed")
        require(row.get("method") in {"chat_attachment", "local_file", "cloud_verified"} and row.get("accessible") is True, "File delivery has not been verified")
        text_field(row.get("locator"), "Actual accessible file locator")
        text_field(row.get("evidence_ref"), "Actual delivery tool/read evidence")
        validate_delivered_location(destination, row)
    return {"delivery": "host_reported_accessible", "files": len(rows), "native_memory_applied": False,
            "limitation": "External access is attested by the host tool evidence, not independently verified by this offline program."}
