"""Source-bound selection of four categories, original files and exclusions.

The template is a proposal, never consent. A host/model supplies actual review
and user-message references. These attestations are checked for coverage and
staleness, not manufactured here and not claimed to prove semantic truth.
"""
import copy

from .assets_review import asset_snapshot, exclusion_fingerprints, inventory, scan_bytes
from .model import canonical, digest, require, text_field, validate_memory

CATEGORIES = {"profile", "rules", "works", "skills"}
SUGGESTED = {"profile": "profile", "contact": "profile", "account": "profile",
             "integration": "profile", "preference": "profile", "rule": "rules",
             "project": "works", "idea": "works", "artifact": "works", "resource": "works",
             "workflow": "skills", "automation": "skills", "skill": "skills"}


def selection_record_digest(record):
    # Currency and human approval are verified by the later common-profile gate.
    return digest({key: value for key, value in record.items() if key not in {"review", "currency"}})


def _scope(scope):
    require(isinstance(scope, list) and scope and all(isinstance(x, str) for x in scope)
            and len(set(scope)) == len(scope) and set(scope) <= CATEGORIES,
            "Choose a nonempty subset of profile, rules, works, skills")
    return sorted(scope)


def _privacy(excluded_ids):
    return {"status": "pending", "reviewer": "", "evidence_ref": "",
            "checked_exclusions": list(excluded_ids), "external_read_evidence": {}}


def selection_template(memory, scope, *, assets=None):
    validate_memory(memory)
    scope = _scope(scope)
    payload = asset_snapshot(assets)
    excluded = sorted(r["id"] for r in memory["records"] if r["review"]["decision"] == "exclude")
    return {"format": "portable-selection-plan", "schema_version": 1,
            "scope": scope, "scope_evidence_ref": "", "presented_evidence_ref": "",
            "decision_evidence_ref": "", "memory_sha256": digest(memory),
            "records": [{"id": r["id"], "content_sha256": selection_record_digest(r),
                         "suggested_category": SUGGESTED[r["kind"]], "category": None,
                         "action": "omit" if r["id"] in excluded else "pending",
                         "classification_evidence_ref": "", "privacy": _privacy(excluded)}
                        for r in memory["records"]],
            "assets": [{"path": name, **info, "category": None, "action": "pending",
                        "source_ids": [], "record_ids": [], "selection_evidence_ref": "",
                        "privacy": _privacy(excluded)} for name, info in inventory(payload).items()],
            "excluded_ids": excluded}


def _check_privacy(review, excluded_ids, scan, label):
    require(isinstance(review, dict) and review.get("status") == "checked_no_overlap",
            f"{label}: actual content/exclusion review is required")
    text_field(review.get("reviewer"), f"{label}: reviewer")
    text_field(review.get("evidence_ref"), f"{label}: privacy review evidence")
    require(review.get("checked_exclusions") == excluded_ids,
            f"{label}: review did not cover all current exclusions")
    require(not scan["findings"], f"{label}: detected credential/payment or excluded content; omit it or provide a separately agreed cleaned copy")
    external = review.get("external_read_evidence", {})
    require(isinstance(external, dict), f"{label}: external read evidence must be an object")
    for item in scan["unchecked"]:
        text_field(external.get(item["path"]), f"{label}: unreadable content needs actual external read/review evidence for {item['path']}")


def _plan_header(memory, plan, payload):
    require(isinstance(plan, dict) and plan.get("format") == "portable-selection-plan"
            and plan.get("schema_version") == 1, "Invalid selection plan")
    scope = _scope(plan.get("scope"))
    for key in ("scope_evidence_ref", "presented_evidence_ref", "decision_evidence_ref"):
        text_field(plan.get(key), "Selection " + key)
    require(plan.get("memory_sha256") == digest(memory), "Selection is stale; input memory changed")
    rows = plan.get("records")
    require(isinstance(rows, list) and all(isinstance(x, dict) for x in rows), "Selection records required")
    require(len(rows) == len(memory["records"]) and {x.get("id") for x in rows} == {r["id"] for r in memory["records"]},
            "Selection must cover every input record exactly once")
    assets = plan.get("assets")
    require(isinstance(assets, list) and all(isinstance(x, dict) for x in assets), "Selection assets required")
    require(len(assets) == len(payload) and {x.get("path") for x in assets} == set(payload),
            "Selection must cover every original asset exactly once")
    return scope


def apply_selection(memory, plan, *, assets=None):
    """Filter first, then perform the normal common-profile review on the result.

    Returns a receipt for export_package(selection=...). Never modifies originals.
    Review metadata is rebuilt downstream; arbitrary source metadata is not copied
    around the category filter. Source locators survive in the selected records.
    """
    validate_memory(memory)
    payload = asset_snapshot(assets)
    scope = _plan_header(memory, plan, payload)
    excluded_records = [r for r in memory["records"] if r["review"]["decision"] == "exclude"]
    excluded_ids = sorted(r["id"] for r in excluded_records)
    require(plan.get("excluded_ids") == excluded_ids, "Selection exclusions changed")
    excluded_text = exclusion_fingerprints(excluded_records)
    by_id = {r["id"]: r for r in memory["records"]}
    selected, record_receipts, asset_receipts, scans = [], [], [], {}
    scan_budget = {"expanded": 0, "members": 0, "exclusion_work": 0}
    for row in plan["records"]:
        record = by_id[row["id"]]
        require(row.get("content_sha256") == selection_record_digest(record), "Selection record changed")
        require(row.get("action") in {"include", "omit"}, "Decide whether to include each record")
        if row["action"] == "omit":
            continue
        require(record["id"] not in excluded_ids, "Excluded record cannot be included")
        require(row.get("category") in scope, "Included record category is outside selected scope")
        text_field(row.get("classification_evidence_ref"), "Source-backed category classification evidence")
        scan = scan_bytes("record:" + record["id"], canonical(record), excluded=excluded_text, _budget=scan_budget)
        _check_privacy(row.get("privacy"), excluded_ids, scan, record["id"])
        scans["record:" + record["id"]] = scan
        selected.append(copy.deepcopy(record))
        record_receipts.append({"id": record["id"], "content_sha256": selection_record_digest(record),
                                "category": row["category"], "classification_evidence_ref": row["classification_evidence_ref"],
                                "privacy": copy.deepcopy(row["privacy"])})
    selected_ids = {r["id"] for r in selected}
    source_ids = {s["id"] for r in memory["records"] for s in r["sources"]}
    for row in plan["assets"]:
        name = row["path"]
        require({k: row.get(k) for k in ("sha256", "bytes")} == inventory({name: payload[name]})[name], "Selection asset changed")
        require(row.get("action") in {"include", "omit"}, "Decide whether to include each asset")
        if row["action"] == "omit":
            continue
        require(row.get("category") in scope, "Included asset category is outside selected scope")
        refs = row.get("record_ids")
        sources = row.get("source_ids")
        require(isinstance(refs, list) and all(isinstance(x, str) for x in refs)
                and set(refs) <= selected_ids, "Asset references unknown or omitted records")
        require(isinstance(sources, list) and sources and all(isinstance(x, str) for x in sources)
                and set(sources) <= source_ids, "Asset needs actual input-source provenance")
        text_field(row.get("selection_evidence_ref"), "Asset selection evidence")
        scan = scan_bytes(name, payload[name], excluded=excluded_text, _budget=scan_budget)
        _check_privacy(row.get("privacy"), excluded_ids, scan, name)
        scans[name] = scan
        asset_receipts.append(copy.deepcopy(row))
    require(selected or asset_receipts, "The agreed selection contains no records or assets")
    selected.sort(key=lambda r: r["id"])
    filtered = {"format": memory["format"], "schema_version": memory["schema_version"],
                "metadata": {"selection_scope": scope},
                "coverage": {"read": sorted({s["locator"] for r in selected for s in r["sources"]}),
                             "unavailable": ["Some source material was unavailable; see the local selection report."] if memory["coverage"]["unavailable"] else [],
                             "excluded": [f"{len(memory['records']) - len(selected)} records omitted by selection."]},
                "records": selected}
    receipt = {"format": "portable-selection-review", "schema_version": 1, "scope": scope,
               "scope_evidence_ref": plan["scope_evidence_ref"], "presented_evidence_ref": plan["presented_evidence_ref"],
               "decision_evidence_ref": plan["decision_evidence_ref"],
               "records": record_receipts, "assets": asset_receipts,
               "input_inventory": inventory(payload), "excluded_ids": excluded_ids,
               "excluded_text_fingerprints": excluded_text, "scan": scans,
               "limitations": ["Pattern checks cannot establish absence of every secret or semantic duplicate.",
                               "Semantic exclusion decisions are supplied by the named reviewer; code checks coverage and unchanged content.",
                               "Source metadata and unselected coverage text are retained locally, not copied into the filtered export."]}
    receipt["receipt_sha256"] = digest(receipt)
    validate_memory(filtered)
    validate_selection(filtered, receipt, assets=assets)
    return {"memory": filtered, "selection": receipt,
            "summary": {"included_record_ids": sorted(selected_ids), "omitted_record_ids": sorted(set(by_id) - selected_ids),
                        "included_asset_paths": sorted(x["path"] for x in asset_receipts),
                        "omitted_asset_paths": sorted(set(payload) - {x["path"] for x in asset_receipts}),
                        "original_coverage": copy.deepcopy(memory["coverage"]), "originals_unchanged": True}}


def validate_selection(memory, receipt, *, assets=None):
    """Validate the receipt against final records and actual original file bytes."""
    validate_memory(memory)
    require(isinstance(receipt, dict) and receipt.get("format") == "portable-selection-review"
            and receipt.get("schema_version") == 1, "Selection review is required")
    require(receipt.get("receipt_sha256") == digest({k: v for k, v in receipt.items() if k != "receipt_sha256"}),
            "Selection receipt changed")
    scope = _scope(receipt.get("scope"))
    for key in ("scope_evidence_ref", "presented_evidence_ref", "decision_evidence_ref"):
        text_field(receipt.get(key), "Selection " + key)
    records = {r["id"]: r for r in memory["records"] if r["review"]["decision"] != "exclude"}
    rows = receipt.get("records", [])
    scan_budget = {"expanded": 0, "members": 0, "exclusion_work": 0}
    require(len(rows) == len(records) and {x["id"] for x in rows} == set(records), "Selected records changed; review selection again")
    for row in rows:
        require(row.get("category") in scope and row.get("content_sha256") == selection_record_digest(records[row["id"]]),
                "Selected record content changed; review selection again")
        scan = scan_bytes("record:" + row["id"], canonical(records[row["id"]]), excluded=receipt["excluded_text_fingerprints"], _budget=scan_budget)
        _check_privacy(row.get("privacy"), receipt["excluded_ids"], scan, row["id"])
    payload = asset_snapshot(assets)
    require(inventory(payload) == receipt.get("input_inventory"), "Original asset inventory changed; review selection again")
    selected = {}
    for row in receipt.get("assets", []):
        name = row["path"]
        require(name not in selected and name in payload and row.get("category") in scope, "Invalid selected asset")
        require({k: row.get(k) for k in ("sha256", "bytes")} == inventory({name: payload[name]})[name], "Selected asset changed")
        scan = scan_bytes(name, payload[name], excluded=receipt["excluded_text_fingerprints"], _budget=scan_budget)
        _check_privacy(row.get("privacy"), receipt["excluded_ids"], scan, name)
        selected[name] = payload[name]
    return selected
