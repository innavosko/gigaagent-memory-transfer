"""Independent sender packets and an expected-input ledger for the main sender.

Checksums prove transport integrity, not truth, authorship or user consent. The
host supplies real source excerpts and a second semantic pass. A template never
counts as a completed review. These packets are inputs to the main sender, not a
recipient-ready export and not shared state between SaaS accounts.
"""
from __future__ import annotations

import copy
import hashlib
import io
import stat
import zipfile
from pathlib import Path

from .model import ID, canonical, digest, empty_memory, now, record_digest, require, text_field, validate_memory
from .package import MAX_FILE, MAX_FILES, MAX_TOTAL, decode_json, json_bytes, safe_name
from .profile_audit import audit_profile, quality_template


def _id(value, label):
    require(isinstance(value, str) and ID.fullmatch(value), f"Invalid {label}")


def _ids(values, label):
    require(isinstance(values, list) and values, f"{label}: nonempty list required")
    for value in values:
        text_field(value, label)
    require(len(set(values)) == len(values), f"{label}: duplicate identity")


def _assets(assets=None, selected_assets=None):
    """Only explicit relative paths; never sweep a source directory implicitly."""
    if assets is None:
        require(selected_assets in (None, []), "Selected originals need their directory")
        return {}
    root = Path(assets)
    require(root.is_dir() and not root.is_symlink(), "Originals must be a real directory")
    require(isinstance(selected_assets, list), "Explicit selected_assets list required")
    payload = {}
    for relative in selected_assets:
        safe_name(relative)
        require(relative.casefold() not in {x.casefold() for x in payload}, "Repeated original path")
        path = root / relative
        for parent in [path, *path.parents]:
            require(not parent.is_symlink(), "Symlinks are not allowed in source originals")
            if parent == root:
                break
        require(path.is_file() and path.resolve().is_relative_to(root.resolve()), "Original missing or outside directory")
        require(path.stat().st_size <= MAX_FILE, "Original too large")
        with path.open("rb") as handle:
            payload[relative] = handle.read(MAX_FILE + 1)
        require(len(payload[relative]) <= MAX_FILE, "Original grew beyond the allowed limit")
        require(sum(map(len, payload.values())) <= MAX_TOTAL, "Originals too large")
    require(len(payload) <= MAX_FILES - 3, "Too many originals")
    return payload


def _inventory(payload):
    return {name: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in sorted(payload.items())}


def contribution_review_template(memory, source_ids, *, assets=None, selected_assets=None, assessment=None):
    """Create an unapproved local review bound to these inputs and originals."""
    validate_memory(memory)
    _ids(source_ids, "source_ids")
    payload = _assets(assets, selected_assets)
    return {"format": "portable-contribution-review", "schema_version": 1,
            "memory_sha256": digest(memory), "source_ids": sorted(source_ids),
            "assets": _inventory(payload), "assessment": copy.deepcopy(assessment),
            "quality": quality_template(memory, assessment) if assessment is not None else None,
            "sources": [{"id": sid, "status": "unchecked", "evidence_ref": ""} for sid in sorted(source_ids)],
            "asset_checks": [{"path": path, "status": "unchecked", "evidence_ref": ""} for path in sorted(payload)],
            "scope_check": {"status": "unchecked", "evidence_ref": ""},
            "limitations": [], "completed_at": None}


def validate_contribution_review(memory, source_ids, payload, review):
    validate_memory(memory)
    _ids(source_ids, "source_ids")
    require(isinstance(review, dict) and review.get("format") == "portable-contribution-review"
            and type(review.get("schema_version")) is int and review["schema_version"] == 1,
            "Invalid local contribution review")
    require(review.get("memory_sha256") == digest(memory), "Local review is stale for memory")
    require(review.get("source_ids") == sorted(source_ids), "Local review covers different sources")
    require(review.get("assets") == _inventory(payload), "Local review is stale for originals")
    text_field(review.get("completed_at"), "Local review completion")
    require(isinstance(review.get("limitations"), list) and all(isinstance(x, str) and x.strip() for x in review["limitations"]),
            "Review limitations must be a list of explicit notes")
    scope = review.get("scope_check")
    require(isinstance(scope, dict) and scope.get("status") == "checked", "Check the agreed selection and exclusions")
    text_field(scope.get("evidence_ref"), "Selection review evidence")
    sources = review.get("sources")
    require(isinstance(sources, list), "Local source checks required")
    seen, read = set(), set()
    for item in sources:
        require(isinstance(item, dict) and item.get("id") in source_ids and item["id"] not in seen,
                "Unknown or repeated local source check")
        seen.add(item["id"])
        require(item.get("status") in {"read", "unavailable", "excluded"}, "Local source not checked")
        text_field(item.get("evidence_ref"), "Local source evidence")
        if item["status"] == "read":
            read.add(item["id"])
    require(seen == set(source_ids), "Local source coverage incomplete")
    referenced = {s["id"] for record in memory["records"] for s in record["sources"]}
    require(referenced <= read, "A record references an unread or unlisted local source")
    require(not any(r["review"]["decision"] == "exclude" for r in memory["records"]), "Excluded record in contribution")
    checks = review.get("asset_checks")
    require(isinstance(checks, list), "Original checks required")
    seen = set()
    for item in checks:
        require(isinstance(item, dict) and item.get("path") in payload and item["path"] not in seen,
                "Unknown or repeated original check")
        seen.add(item["path"])
        require(item.get("status") == "checked", "An unread original cannot be sent as reviewed")
        text_field(item.get("evidence_ref"), "Original review evidence")
    require(seen == set(payload), "Original review incomplete")
    audit = audit_profile(memory, review.get("assessment"), review.get("quality"))
    quality = review.get("quality")
    require(isinstance(quality, dict) and isinstance(quality.get("reviewer"), dict)
            and quality["reviewer"].get("label") != "Укажите фактического проверяющего",
            "Name the actual local semantic reviewer; the template is not a review")
    for item in audit["records"]:
        require(item["quality_status"] in {"supported", "uncertain", "contradicted", "human_confirmed"},
                "Missing or stale semantic review of local record")
        if item["quality_status"] in {"uncertain", "contradicted"}:
            require(item["decision"] == "pending" and review["limitations"],
                    "Unsupported local claims must remain pending with an explicit limitation")
        else:
            require(item["quality_ready"], "Local fact lacks source support")
    from .skill_context import validate_skill_context
    validate_skill_context(memory, {"assets/" + name: raw for name, raw in payload.items()})
    canonical(review)
    return {"records": len(audit["records"]), "limitations": copy.deepcopy(review["limitations"]),
            "semantic_review": "host_attestation_not_program_inference"}


def export_contribution(memory, output, *, participant_id, contribution_id, version, source_ids,
                        review, assets=None, selected_assets=None):
    _id(participant_id, "participant_id")
    _id(contribution_id, "contribution_id")
    require(type(version) is int and version >= 1, "Contribution version must be a positive integer")
    payload = _assets(assets, selected_assets)
    validate_contribution_review(memory, source_ids, payload, review)
    files = {"memory.json": json_bytes(memory), "local-review.json": json_bytes(review),
             **{"originals/" + name: data for name, data in payload.items()}}
    require(sum(map(len, files.values())) <= MAX_TOTAL and all(len(v) <= MAX_FILE for v in files.values()),
            "Contribution too large")
    manifest = {"format": "portable-source-contribution", "schema_version": 1,
                "participant_id": participant_id, "contribution_id": contribution_id,
                "version": version, "source_ids": sorted(source_ids), "created_at": now(),
                "files": _inventory(files), "recipient_ready": False,
                "note": "Input for the main sender; local review does not replace the common profile review."}
    manifest["content_sha256"] = digest({k: v for k, v in manifest.items() if k not in {"created_at", "content_sha256"}})
    output = Path(output)
    require(not output.exists(), "Contribution output already exists")
    output.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            created = True
            archive.writestr("contribution.json", json_bytes(manifest))
            for name, data in files.items():
                archive.writestr(name, data)
    except Exception:
        if created and output.exists():
            output.unlink()
        raise
    return manifest


def read_contribution(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_TOTAL + MAX_FILE,
            "Contribution is missing, unsafe or too large")
    with path.open("rb") as handle:
        raw = handle.read(MAX_TOTAL + MAX_FILE + 1)
    require(len(raw) <= MAX_TOTAL + MAX_FILE, "Contribution grew beyond the allowed limit")
    files = {}
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = archive.infolist()
            require(len(members) <= MAX_FILES, "Too many contribution files")
            require(sum(m.file_size for m in members) <= MAX_TOTAL + MAX_FILE, "Contribution expands too large")
            seen = set()
            for member in members:
                name = safe_name(member.orig_filename)
                require(name.casefold() not in seen, "Duplicate contribution member")
                seen.add(name.casefold())
                require(not member.is_dir() and not stat.S_ISLNK(member.external_attr >> 16)
                        and not member.flag_bits & 1 and member.file_size <= MAX_FILE, "Unsafe contribution member")
                with archive.open(member) as handle:
                    data = handle.read(MAX_FILE + 1)
                require(len(data) == member.file_size, "Contribution member size mismatch")
                files[name] = data
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        from .errors import ValidationError
        raise ValidationError(f"Cannot read source contribution: {exc}") from exc
    require({"contribution.json", "memory.json", "local-review.json"} <= set(files), "Incomplete source contribution")
    manifest = decode_json(files.pop("contribution.json"), "contribution.json")
    require(isinstance(manifest, dict) and manifest.get("format") == "portable-source-contribution"
            and type(manifest.get("schema_version")) is int and manifest["schema_version"] == 1,
            "Unknown source contribution format")
    for key in ("participant_id", "contribution_id"):
        _id(manifest.get(key), key)
    require(type(manifest.get("version")) is int and manifest["version"] >= 1, "Invalid contribution version")
    require(manifest.get("recipient_ready") is False, "Source contribution cannot be recipient-ready")
    require(manifest.get("files") == _inventory(files), "Source contribution inventory or checksums differ")
    require(manifest.get("content_sha256") == digest({k: v for k, v in manifest.items() if k not in {"created_at", "content_sha256"}}),
            "Source contribution content receipt differs")
    require(all(name in {"memory.json", "local-review.json"} or name.startswith("originals/") for name in files),
            "Unexpected source contribution file")
    memory = decode_json(files["memory.json"], "memory.json")
    review = decode_json(files["local-review.json"], "local-review.json")
    originals = {name[len("originals/"):]: data for name, data in files.items() if name.startswith("originals/")}
    validate_contribution_review(memory, manifest.get("source_ids"), originals, review)
    return {"manifest": manifest, "memory": memory, "review": review, "originals": originals,
            "sha256": hashlib.sha256(raw).hexdigest()}


def create_collection(coordinator, participants):
    """participants=[{actor, role: main|contributor, expected_parts: [id, ...]}]."""
    _id(coordinator, "coordinator")
    require(isinstance(participants, list) and participants, "Expected participants required")
    actors, parts = set(), []
    for participant in participants:
        require(isinstance(participant, dict), "Invalid expected participant")
        actor = participant.get("actor")
        _id(actor, "participant")
        require(actor not in actors, "Duplicate participant")
        actors.add(actor)
        require(participant.get("role") in {"main", "contributor"}, "Invalid participant role")
        require((participant["role"] == "main") == (actor == coordinator), "Only the coordinator has the main role")
        expected = participant.get("expected_parts")
        _ids(expected, "expected_parts")
        for part in expected:
            _id(part, "expected part")
            parts.append({"participant_id": actor, "contribution_id": part, "status": "expected", "note": ""})
    require(coordinator in actors, "Main sender absent from participant roster")
    return {"format": "portable-contribution-collection", "schema_version": 1,
            "coordinator": coordinator, "participants": copy.deepcopy(participants),
            "parts": parts, "received": [], "partial_decision": None, "revision": 0}


def _validate_collection(state):
    require(isinstance(state, dict) and state.get("format") == "portable-contribution-collection"
            and type(state.get("schema_version")) is int and state["schema_version"] == 1,
            "Invalid contribution collection")
    expected = create_collection(state.get("coordinator"), state.get("participants"))
    expected_keys = {(p["participant_id"], p["contribution_id"]) for p in expected["parts"]}
    require(isinstance(state.get("parts"), list) and isinstance(state.get("received"), list), "Collection lists missing")
    actual, received = set(), set()
    for part in state["parts"]:
        key = (part.get("participant_id"), part.get("contribution_id"))
        require(key in expected_keys and key not in actual and part.get("status") in {"expected", "received", "unavailable", "deferred"},
                "Unknown or duplicate collection part")
        actual.add(key)
    require(actual == expected_keys, "Expected collection membership changed")
    for item in state["received"]:
        key = (item.get("participant_id"), item.get("contribution_id"))
        require(key in actual and key not in received, "Unknown or duplicate received part")
        received.add(key)
        require(type(item.get("version")) is int and item["version"] > 0, "Invalid received part version")
        for field in ("path", "sha256", "content_sha256"):
            text_field(item.get(field), "Received part " + field)
    require(received == {(p["participant_id"], p["contribution_id"]) for p in state["parts"] if p["status"] == "received"},
            "Received statuses and actual packets differ")
    require(type(state.get("revision")) is int and state["revision"] >= 0, "Invalid collection revision")
    canonical(state)


def collection_digest(state):
    _validate_collection(state)
    return digest({k: v for k, v in state.items() if k not in {"partial_decision", "revision"}})


def validate_collection_receipt(state, receipt):
    require(isinstance(receipt, dict) and receipt.get("collection_sha256") == collection_digest(state),
            "Overview receipt is stale for the expected or received contributions")
    require(collection_view(state)["ready_for_common_review"], "Expected contributions are still missing")


def _edit(state, actor):
    _validate_collection(state)
    require(actor == state["coordinator"], "Only the main sender can update the collection")
    return copy.deepcopy(state)


def receive_contribution(state, path, *, actor):
    updated = _edit(state, actor)
    packet = read_contribution(path)
    info = packet["manifest"]
    key = (info["participant_id"], info["contribution_id"])
    part = next((p for p in updated["parts"] if (p["participant_id"], p["contribution_id"]) == key), None)
    require(part is not None, "Unexpected participant/part: agree the expected roster before receiving it")
    old = next((p for p in updated["received"] if (p["participant_id"], p["contribution_id"]) == key), None)
    if old:
        require(info["version"] >= old["version"], "Older contribution version cannot replace a newer one")
        if info["version"] == old["version"]:
            require(info["content_sha256"] == old["content_sha256"], "Same contribution version has different content")
            return updated
    updated["received"] = [p for p in updated["received"] if (p["participant_id"], p["contribution_id"]) != key]
    updated["received"].append({"participant_id": key[0], "contribution_id": key[1], "version": info["version"],
                                "path": str(Path(path).resolve()), "sha256": packet["sha256"],
                                "content_sha256": info["content_sha256"]})
    part.update(status="received", note="Transport and local review verified; common review remains required.")
    updated["partial_decision"] = None
    updated["revision"] += 1
    _validate_collection(updated)
    return updated


def set_participant_status(state, participant_id, contribution_id, status, *, note, actor):
    updated = _edit(state, actor)
    require(status in {"expected", "unavailable", "deferred"}, "Status cannot manufacture receipt of files")
    text_field(note, "Missing-source status evidence")
    part = next((p for p in updated["parts"] if p["participant_id"] == participant_id and p["contribution_id"] == contribution_id), None)
    require(part is not None and part["status"] != "received", "Unknown or already received part")
    part.update(status=status, note=note)
    updated["partial_decision"] = None
    updated["revision"] += 1
    return updated


def add_expected_participant(state, participant, *, actor):
    """A newly agreed sender invalidates any earlier partial/overview receipt."""
    updated = _edit(state, actor)
    roster = updated["participants"] + [copy.deepcopy(participant)]
    fresh = create_collection(state["coordinator"], roster)
    known = {(p["participant_id"], p["contribution_id"]) for p in updated["parts"]}
    updated["participants"] = roster
    updated["parts"].extend(p for p in fresh["parts"] if (p["participant_id"], p["contribution_id"]) not in known)
    updated["partial_decision"] = None
    updated["revision"] += 1
    _validate_collection(updated)
    return updated


def approve_partial_collection(state, *, user_message, evidence_ref, collection_sha256, actor):
    updated = _edit(state, actor)
    require(collection_sha256 == collection_digest(state), "Partial choice refers to an outdated collection")
    text_field(user_message, "Actual user partial-scope message")
    text_field(evidence_ref, "Actual user message reference")
    require(any(p["status"] != "received" for p in state["parts"]), "No missing parts to defer")
    updated["partial_decision"] = {"collection_sha256": collection_sha256, "user_message": user_message,
                                   "evidence_ref": evidence_ref, "actor": "user"}
    updated["revision"] += 1
    return updated


def collection_view(state):
    _validate_collection(state)
    missing = [copy.deepcopy(p) for p in state["parts"] if p["status"] != "received"]
    partial = state.get("partial_decision")
    partial_current = bool(isinstance(partial, dict) and partial.get("actor") == "user"
                           and partial.get("collection_sha256") == collection_digest(state)
                           and isinstance(partial.get("user_message"), str) and partial["user_message"].strip()
                           and isinstance(partial.get("evidence_ref"), str) and partial["evidence_ref"].strip())
    return {"received_count": len(state["received"]), "expected_count": len(state["parts"]), "missing": missing,
            "partial_approved": partial_current, "ready_for_common_review": bool(state["received"]) and (not missing or partial_current),
            "collection_sha256": collection_digest(state), "native_import_done": False,
            "next_action": "review_together" if state["received"] and (not missing or partial_current) else "wait_for_expected_parts"}


def namespace_memory(memory, participant_id, contribution_id, *, version=1, originals_paths=None,
                     _include_context_proofs=True, _known_record_ids=None):
    """Projection for joint review; exact source memory is kept separately.

    Structural renaming never manufactures a renewed user confirmation. Bound
    skill references must be rebuilt explicitly against the reviewed aggregate.
    """
    validate_memory(memory)
    require(type(version) is int and version > 0, "Invalid source version for path relocation")
    prefix = "part-" + digest([participant_id, contribution_id])[:16]
    original_paths = list(originals_paths or [])
    for path in original_paths:
        safe_name(path)
    require(len(set(original_paths)) == len(original_paths), "Repeated original relocation path")
    file_paths = {"assets/" + path: f"assets/{prefix}/v{version}/" + path for path in original_paths}
    ids = {r["id"]: prefix + "-" + digest(r["id"])[:24] for r in memory["records"]}
    if _known_record_ids is not None:
        require(isinstance(_known_record_ids, list) and len(set(_known_record_ids)) == len(_known_record_ids),
                "Invalid original record namespace inventory")
        for original_id in _known_record_ids:
            _id(original_id, "original namespace record")
            ids[original_id] = prefix + "-" + digest(original_id)[:24]
    source_ids = {s["id"]: prefix + "-source-" + digest(s["id"])[:20] for r in memory["records"] for s in r["sources"]}
    result = copy.deepcopy(memory)
    originals = {r["id"]: r for r in memory["records"]}
    original_reviews = {}
    rebinding = []
    for record in result["records"]:
        old_id = record["id"]
        original_reviews[ids[old_id]] = copy.deepcopy(record["review"])
        record["id"] = ids[old_id]
        record["review"] = {"decision": "pending"}
        for source in record["sources"]:
            source["id"] = source_ids[source["id"]]
        for link in record.get("links", []):
            # External targets are also scoped so they cannot accidentally point
            # at an unrelated sender's record with the same short local ID.
            link["target"] = ids.get(link["target"], prefix + "-external-" + digest(link["target"])[:20])
        if record["scope"].startswith("project:"):
            project = record["scope"][len("project:"):]
            record["scope"] = "project:" + prefix + "-" + digest(project)[:20]
            if record.get("source_project_id") is not None:
                record["source_project_id"] = record["scope"][len("project:"):]
        record["contribution_origin"] = {"participant_id": participant_id, "contribution_id": contribution_id,
                                          "original_record_id": old_id,
                                          "original_record_sha256": record_digest(originals[old_id])}
        # Only schema-defined file references move. Arbitrary prose, URLs,
        # original file contents and relative SKILL.md dependencies stay exact.
        value = record["value"]
        if isinstance(value, dict):
            bindings, unresolved = [], []
            for field in ("assets_path", "entry_path", "source_entry_path", "file_path"):
                path = value.get(field)
                if not isinstance(path, str) or not path.startswith("assets/"):
                    continue
                safe_name(path)
                folder = field == "assets_path" and path not in file_paths
                found = path in file_paths or (folder and any(name.startswith(path + "/") for name in file_paths))
                if not found:
                    unresolved.append({"field": field, "original_path": path, "reason": "No selected original at this path"})
                    continue
                target = f"assets/{prefix}/v{version}/" + path[len("assets/"):]
                value[field] = target
                bindings.append({"field": field, "original_path": path, "path": target,
                                 "kind": "directory" if folder else "file"})
            if bindings or unresolved:
                record["asset_relocation"] = {"bindings": bindings, "unresolved": unresolved,
                                              "original_file_bytes_changed": False}
        if record["kind"] == "skill" and isinstance(record["value"], dict) and record["value"].get("project_context"):
            record["context_rebinding_required"] = True
            rebinding.append(record["id"])
            if _include_context_proofs:
                original_skill = originals[old_id]
                binding = original_skill["value"]["project_context"]
                require(isinstance(binding, dict) and isinstance(binding.get("instructions"), list),
                        "Invalid original project-context binding")
                needed = {old_id}
                prior_transport = original_skill.get("project_context_transport")
                if prior_transport is not None:
                    require(isinstance(prior_transport, dict) and isinstance(prior_transport.get("original_records"), list),
                            "Invalid earlier project-context transport")
                    prior_prefix = "part-" + digest([prior_transport.get("participant_id"), prior_transport.get("contribution_id")])[:16]
                    needed.update(prior_prefix + "-" + digest(r["id"])[:24] for r in prior_transport["original_records"])
                else:
                    for item in binding["instructions"]:
                        require(isinstance(item, dict) and isinstance(item.get("instruction_id"), str)
                                and isinstance(item.get("project_id"), str), "Invalid original project-context dependency")
                        needed.update((item["instruction_id"], item["project_id"]))
                require(needed <= set(originals), "Original bound skill is missing its instruction or project")
                base = original_skill["value"].get("assets_path")
                safe_name(base)
                scoped_files = {old: new for old, new in file_paths.items() if old.startswith(base + "/")}
                # Keep the original binding and file bytes unchanged. At export,
                # skill_context validates it in inverse-mapped source space,
                # then compares all current dependencies to this exact transform.
                record["project_context_transport"] = {
                    "format": "portable-skill-context-transport", "schema_version": 1,
                    "participant_id": participant_id, "contribution_id": contribution_id, "version": version,
                    "original_skill_id": old_id,
                    "original_records": [copy.deepcopy(originals[rid]) for rid in sorted(needed)],
                    "known_record_ids": sorted(ids), "asset_paths": scoped_files}
                record.pop("context_rebinding_required")
                rebinding.remove(record["id"])
    result["metadata"] = {"common_review_required": True,
                          "contribution_projection": {"namespace": prefix, "record_ids": ids, "source_ids": source_ids,
                                                      "original_reviews": original_reviews, "asset_paths": file_paths,
                                                      "context_rebinding_required": rebinding}}
    validate_memory(result)
    return result


def collection_inputs(state):
    """Read current packets again; return originals and separately named projections."""
    view = collection_view(state)
    require(view["ready_for_common_review"], "Wait for expected parts or record the user's explicit partial scope")
    inputs = []
    for received in state["received"]:
        packet = read_contribution(received["path"])
        require(packet["sha256"] == received["sha256"], "Received packet changed or disappeared after verification")
        info = packet["manifest"]
        projected = namespace_memory(packet["memory"], info["participant_id"], info["contribution_id"],
                                     version=info["version"], originals_paths=list(packet["originals"]))
        namespace = projected["metadata"]["contribution_projection"]["namespace"]
        inputs.append({"namespace": namespace, "source": {"id": namespace, "label": info["participant_id"] + " / " + info["contribution_id"],
                                  "status": "provided", "note": "Locally reviewed part; original confirmation is provenance, common review required."},
                       "memory": projected, "original_memory": packet["memory"], "local_review": packet["review"],
                       "asset_path_map": copy.deepcopy(projected["metadata"]["contribution_projection"]["asset_paths"]),
                       "originals": {namespace + "/v" + str(info["version"]) + "/" + path: data for path, data in packet["originals"].items()},
                       "version": info["version"], "packet_sha256": packet["sha256"]})
    return {"collection_sha256": view["collection_sha256"], "inputs": inputs, "missing": view["missing"],
            "partial_decision": copy.deepcopy(state.get("partial_decision")), "common_review_required": True}


def validate_projected_references(memory, payload):
    """Fail closed if selected originals no longer satisfy relocated references.

    payload keys use package paths such as assets/<namespace>/v1/skills/x/SKILL.md.
    The caller must pass the actually selected files, not the input inventory.
    """
    validate_memory(memory)
    require(isinstance(payload, dict), "Selected original payload required")
    paths = set(payload)
    for record in memory["records"]:
        if record["review"]["decision"] == "exclude":
            continue
        require(not record.get("context_rebinding_required"),
                f"{record['id']}: rebuild and review the skill's project-context bindings before exporting")
        relocation = record.get("asset_relocation")
        if relocation is None:
            continue
        require(isinstance(relocation, dict) and not relocation.get("unresolved"),
                f"{record['id']}: selected file references remain unresolved")
        value = record["value"]
        require(isinstance(value, dict) and isinstance(relocation.get("bindings"), list), "Invalid file relocation map")
        for binding in relocation["bindings"]:
            path, field = binding.get("path"), binding.get("field")
            safe_name(path)
            require(field in {"assets_path", "entry_path", "source_entry_path", "file_path"}
                    and value.get(field) == path, "Relocated file reference changed after review")
            if binding.get("kind") == "directory":
                require(any(name.startswith(path + "/") for name in paths),
                        f"{record['id']}: required original directory is absent from selected files: {path}")
            else:
                require(binding.get("kind") == "file" and path in paths,
                        f"{record['id']}: required original file is absent from selected files: {path}")
        if record["kind"] == "skill" and isinstance(value.get("assets_path"), str):
            base = value["assets_path"]
            require(base + "/SKILL.md" in paths,
                    f"{record['id']}: a skill reference needs its selected SKILL.md original")
    return {"status": "selected_references_resolve", "arbitrary_prose_rewritten": False}


def approved_projection_baseline(collection, selected_memory):
    """Relocate existing confirmations through the exact namespace transform.

    No content, scope, source, currency or timestamp can change. The original
    packet is re-read and checked; selected records must equal its mechanically
    namespaced projection apart from the pending review field. Only previously
    active/historical records enter the baseline. The common-profile semantic
    and currentness checks remain mandatory after this baseline is supplied.

    This preserves source-reported user evidence; it does not authenticate a
    person or create a new approval event. A changed record needs fresh review.
    """
    validate_memory(selected_memory)
    inputs = collection_inputs(collection)
    expected, originals = {}, {}
    for item in inputs["inputs"]:
        raw = {r["id"]: r for r in item["original_memory"]["records"]}
        for projected in item["memory"]["records"]:
            rid = projected["id"]
            require(rid not in expected, "Projection identity collision")
            expected[rid] = projected
            originals[rid] = raw[projected["contribution_origin"]["original_record_id"]]
    baseline = empty_memory()
    proofs = []
    for chosen in selected_memory["records"]:
        rid = chosen["id"]
        require(rid in expected and record_digest(chosen) == record_digest(expected[rid]),
                "Selected record differs from the exact source projection; cannot reuse its confirmation")
        if chosen["review"]["decision"] == "exclude":
            continue
        original = originals[rid]
        original_review = original["review"]
        if original_review["decision"] not in {"active", "historical"}:
            continue
        # validate_memory above and read_contribution validate the original
        # content_sha256 and current/historical relationship before this point.
        relocated = copy.deepcopy(chosen)
        relocated["review"] = copy.deepcopy(original_review)
        relocated["review"].update(content_sha256=record_digest(relocated),
            original_content_sha256=record_digest(original),
            original_record_id=original["id"],
            basis="Existing source confirmation relocated by a verified namespace-only transform; common review still required")
        baseline["records"].append(relocated)
        proofs.append({"id": rid, "content_sha256": record_digest(relocated),
                       "original_record_id": original["id"], "original_content_sha256": record_digest(original),
                       "original_review": copy.deepcopy(original_review)})
    baseline["coverage"]["read"] = sorted({s["locator"] for r in baseline["records"] for s in r["sources"]})
    baseline["metadata"] = {"common_review_required": True,
                            "source_confirmation_reuse": {"collection_sha256": inputs["collection_sha256"],
                                                          "proofs": proofs, "new_user_approval": False}}
    validate_memory(baseline)
    return baseline
