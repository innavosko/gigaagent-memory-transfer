"""Bind selected journey sources to actually verified independent sender packets.

Host references attest semantic provenance; hashing a map cannot prove it. This
gate prevents silently declaring a missing or newly added source received.
"""
import copy

from .contributions import collection_view, read_contribution
from .migration import validate_migration
from .model import digest, require, text_field


def _sources(journey):
    validate_migration(journey)
    return sorted((s for s in journey["sources"] if s["selected"]), key=lambda s: s["id"])


def _packets(collection):
    collection_view(collection)
    packets = {}
    for received in collection["received"]:
        packet = read_contribution(received["path"])
        require(packet["sha256"] == received["sha256"], "Source coverage packet changed after receipt")
        manifest = packet["manifest"]
        key = (manifest["participant_id"], manifest["contribution_id"])
        require(key == (received["participant_id"], received["contribution_id"]), "Source coverage packet identity changed")
        packets[key] = packet
    return packets


def source_coverage_template(journey, collection):
    """Produce unchecked entries; neither ready jobs nor receipt infer identity."""
    sources = _sources(journey)
    cv = collection_view(collection)
    require(journey["coordinator"] == collection["coordinator"], "Coverage belongs to another main agent")
    packets = _packets(collection)
    return {"format": "journey-source-coverage", "schema_version": 1,
            "journey_id": journey["id"], "coordinator": journey["coordinator"],
            "sources_sha256": digest(sources), "collection_sha256": cv["collection_sha256"],
            "sources": [{"source_id": s["id"], "source_sha256": digest(s), "status": "pending",
                         "bindings": [], "evidence_ref": "", "user_decision": None} for s in sources],
            "available_packets": [{"participant_id": key[0], "contribution_id": key[1],
                                   "source_ids": packet["manifest"]["source_ids"], "sha256": packet["sha256"]}
                                  for key, packet in sorted(packets.items())]}


def validate_source_coverage(journey, collection, coverage):
    sources = _sources(journey)
    require(sources, "Declare the selected sources before combining their memory")
    cv = collection_view(collection)
    require(cv["ready_for_common_review"], "Expected sender parts are still missing")
    require(isinstance(coverage, dict) and coverage.get("format") == "journey-source-coverage" and
            type(coverage.get("schema_version")) is int and coverage["schema_version"] == 1, "Source coverage is required")
    require(coverage.get("journey_id") == journey["id"] and coverage.get("coordinator") == journey["coordinator"] == collection["coordinator"],
            "Source coverage belongs to another journey or main agent")
    require(coverage.get("sources_sha256") == digest(sources), "Selected source inventory changed; update source coverage")
    require(coverage.get("collection_sha256") == cv["collection_sha256"], "Received collection changed; update source coverage")
    packets = _packets(collection)
    available = {(key[0], key[1], sid) for key, packet in packets.items() for sid in packet["manifest"]["source_ids"]}
    by_id = {s["id"]: s for s in sources}
    rows = coverage.get("sources")
    require(isinstance(rows, list) and len(rows) == len(sources), "Every selected source needs one coverage entry")
    seen, bound, omitted = set(), set(), []
    for row in rows:
        require(isinstance(row, dict), "Invalid source coverage entry")
        sid = row.get("source_id")
        require(isinstance(sid, str) and sid in by_id and sid not in seen, "Unknown or duplicate covered source")
        seen.add(sid)
        source = by_id[sid]
        require(row.get("source_sha256") == digest(source), "Source details changed after coverage was recorded")
        text_field(row.get("evidence_ref"), "Actual source coverage evidence")
        status = row.get("status")
        require(status in {"received", "unavailable", "excluded"}, "Source coverage is still pending")
        bindings = row.get("bindings")
        require(isinstance(bindings, list), "Source bindings must be explicit")
        if status == "received":
            require(source["identity_status"] == "verified", "Resolve source identity before claiming its receipt")
            require(bindings, "A received source must point to an actual sender packet")
            require(row.get("user_decision") is None, "Received sources do not need an invented partial decision")
            for binding in bindings:
                require(isinstance(binding, dict), "Invalid source-to-packet binding")
                key = (binding.get("participant_id"), binding.get("contribution_id"))
                require(all(isinstance(k, str) for k in key) and key in packets, "Source points to an unreceived packet")
                text_field(binding.get("evidence_ref"), "Actual identity/provenance mapping evidence")
                ids = binding.get("source_ids")
                require(isinstance(ids, list) and ids and all(isinstance(x, str) for x in ids)
                        and len(set(ids)) == len(ids), "Invalid packet source identifiers")
                for packet_source in ids:
                    item = (*key, packet_source)
                    require(item in available, "Source binding names a source absent from its packet")
                    require(item not in bound, "One packet source cannot silently cover two distinct journey sources")
                    bound.add(item)
        else:
            require(not bindings, "An omitted source must not be counted as received")
            decision = row.get("user_decision")
            require(isinstance(decision, dict), "Record the user's explicit partial-source decision")
            text_field(decision.get("user_message"), "Actual user's partial-source message")
            text_field(decision.get("evidence_ref"), "Actual partial-source message reference")
            omitted.append({"source_id": sid, "label": source["label"], "status": status,
                            "evidence_ref": row["evidence_ref"], "user_decision": copy.deepcopy(decision)})
    require(seen == set(by_id), "Source coverage is incomplete")
    require(bound == available, "Received packet contains source IDs not mapped to the selected source inventory")
    return {"coverage_sha256": digest(coverage), "received_sources": len(sources) - len(omitted),
            "omitted_sources": omitted, "partial": bool(omitted),
            "limitation": "Identity/provenance mapping is supplied by the host's evidence; code verifies current inventory, packet identities and checksums."}
