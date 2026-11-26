"""CLI wiring for the enforced sender journey; no network or model calls."""
from pathlib import Path

from .model import digest, require
from .package import json_bytes, load_json, write_new

COMMANDS = {"selection-template", "selection-apply", "contribution-template", "contribution-export",
            "collection-create", "collection-receive", "collection-view", "collection-input",
            "collection-status", "collection-partial", "collection-add", "workflow-common-create",
            "workflow-overview", "workflow-event", "workflow-export", "workflow-delivery-check", "workflow-source-template"}


def register(sub):
    for name in ("selection-template", "selection-apply"):
        p = sub.add_parser(name)
        p.add_argument("memory"); p.add_argument("--assets"); p.add_argument("--out", required=True)
        if name == "selection-template":
            p.add_argument("--scope", required=True, nargs="+", choices=["profile", "rules", "works", "skills"])
        else:
            p.add_argument("--plan", required=True); p.add_argument("--receipt", required=True)
    for name in ("contribution-template", "contribution-export"):
        p = sub.add_parser(name)
        p.add_argument("memory"); p.add_argument("--selection", required=True); p.add_argument("--assets")
        p.add_argument("--sources", nargs="+", required=True); p.add_argument("--out", required=True)
        if name == "contribution-template":
            p.add_argument("--assessment")
        else:
            p.add_argument("--review", required=True); p.add_argument("--journey-store", required=True)
            p.add_argument("--participant", required=True); p.add_argument("--part", required=True)
            p.add_argument("--version", required=True, type=int)
    p = sub.add_parser("collection-create")
    p.add_argument("--config", required=True); p.add_argument("--out", required=True)
    for name in ("collection-receive", "collection-view", "collection-input", "collection-status", "collection-partial", "collection-add"):
        p = sub.add_parser(name); p.add_argument("state")
        if name != "collection-view":
            p.add_argument("--out", required=True)
        if name not in {"collection-view", "collection-input"}:
            p.add_argument("--actor", required=True)
        if name == "collection-receive":
            p.add_argument("--packet", required=True)
        if name == "collection-status":
            p.add_argument("--participant", required=True); p.add_argument("--part", required=True)
            p.add_argument("--status", required=True); p.add_argument("--note", required=True)
        if name in {"collection-partial", "collection-add"}:
            p.add_argument("--decision" if name == "collection-partial" else "--participant", required=True)
    p = sub.add_parser("workflow-common-create")
    p.add_argument("--memory", required=True); p.add_argument("--collection", required=True); p.add_argument("--store", required=True)
    p.add_argument("--source-coverage"); p.add_argument("--journey-store")
    p = sub.add_parser("workflow-source-template")
    p.add_argument("--journey-store", required=True); p.add_argument("--collection", required=True); p.add_argument("--out", required=True)
    for name in ("workflow-overview", "workflow-export"):
        p = sub.add_parser(name)
        for arg in ("memory", "common-store", "journey-store", "selection", "collection", "source-coverage", "out"):
            p.add_argument("--" + arg, required=True)
        p.add_argument("--assets"); p.add_argument("--preview")
        if name == "workflow-export":
            p.add_argument("--overview", required=True); p.add_argument("--projection"); p.add_argument("--result", required=True)
    p = sub.add_parser("workflow-event")
    p.add_argument("overview"); p.add_argument("--event", required=True); p.add_argument("--out", required=True)
    p = sub.add_parser("workflow-delivery-check")
    p.add_argument("result"); p.add_argument("--receipt", required=True)


def run(args):
    from .selection import apply_selection, selection_template, validate_selection
    from .contributions import (contribution_review_template, export_contribution, create_collection,
        receive_contribution, collection_view, set_participant_status, approve_partial_collection, add_expected_participant)
    from .workflow import materialize_collection, build_overview, overview_event, export_workflow, verify_user_delivery
    command = args.command
    if command in {"selection-template", "selection-apply"}:
        memory = load_json(args.memory)
        if command == "selection-template":
            result = selection_template(memory, args.scope, assets=args.assets)
        else:
            require(not Path(args.out).exists() and not Path(args.receipt).exists(), "Choose new selection output paths")
            require(Path(args.out).resolve() != Path(args.receipt).resolve(), "Selection outputs must be separate")
            result = apply_selection(memory, load_json(args.plan), assets=args.assets)
            write_new(args.receipt, json_bytes(result["selection"]))
            write_new(args.out, json_bytes(result["memory"]))
            return {"memory": args.out, "selection": args.receipt, "summary": result["summary"]}
    elif command in {"contribution-template", "contribution-export"}:
        memory, selection = load_json(args.memory), load_json(args.selection)
        payload = validate_selection(memory, selection, assets=args.assets)
        relative_assets = [name.removeprefix("assets/") for name in sorted(payload)]
        if command == "contribution-template":
            result = contribution_review_template(memory, args.sources, assets=args.assets, selected_assets=relative_assets,
                assessment=load_json(args.assessment) if args.assessment else None)
            result["selection"] = {"scope": selection["scope"], "receipt_sha256": selection["receipt_sha256"],
                                   "scope_evidence_ref": selection["scope_evidence_ref"]}
        else:
            from .migration import MigrationStore
            from .guidance import validate_journey_ready
            journey = MigrationStore(args.journey_store).load()
            view = validate_journey_ready(journey, args.participant)
            require(set(view["effective_scope"]) == set(selection["scope"]), "Part selection differs from current agreed categories")
            require(view["role"] != "worker", "A worker is not an independent sender")
            from .curation import enforce_curation_selection
            enforce_curation_selection(journey, [r["id"] for r in memory["records"]
                if r["review"]["decision"] != "exclude"], payload, actor=args.participant)
            return export_contribution(memory, args.out, participant_id=args.participant, contribution_id=args.part,
                version=args.version, source_ids=args.sources, review=load_json(args.review),
                assets=args.assets, selected_assets=relative_assets)
    elif command == "collection-create":
        result = create_collection(**load_json(args.config))
    elif command.startswith("collection-"):
        state = load_json(args.state)
        if command == "collection-view":
            return collection_view(state)
        if command == "collection-input":
            return materialize_collection(state, args.out)
        if command == "collection-receive":
            result = receive_contribution(state, args.packet, actor=args.actor)
        elif command == "collection-status":
            result = set_participant_status(state, args.participant, args.part, args.status, note=args.note, actor=args.actor)
        elif command == "collection-add":
            result = add_expected_participant(state, load_json(args.participant), actor=args.actor)
        else:
            result = approve_partial_collection(state, **load_json(args.decision), actor=args.actor)
    elif command == "workflow-source-template":
        from .migration import MigrationStore
        from .source_coverage import source_coverage_template
        result = source_coverage_template(MigrationStore(args.journey_store).load(), load_json(args.collection))
    elif command == "workflow-common-create":
        from .common_profile import CommonStore, create_common, add_source, common_view
        from .contributions import approved_projection_baseline
        collection = load_json(args.collection)
        cv = collection_view(collection)
        require(cv["ready_for_common_review"], "Wait for expected parts or explicitly agree partial scope")
        partial = collection.get("partial_decision")
        omissions = []
        require(bool(args.source_coverage) == bool(args.journey_store), "Source coverage and journey store must be supplied together")
        if args.source_coverage:
            from .migration import MigrationStore
            from .source_coverage import validate_source_coverage
            coverage = validate_source_coverage(MigrationStore(args.journey_store).load(), collection, load_json(args.source_coverage))
            omissions = coverage["omitted_sources"]
        notes = ([partial["user_message"]] if partial else []) + [
            item["label"] + ": " + item["user_decision"]["user_message"] for item in omissions]
        selected_memory = load_json(args.memory)
        baseline = approved_projection_baseline(collection, selected_memory)
        state = create_common(collection["coordinator"], previous=baseline, allow_partial=bool(cv["missing"] or omissions),
            scope_note="; ".join(notes) if notes else None)
        state = add_source(state, {"id": "selected-collection", "label": "Selected reviewed sender contributions",
            "status": "provided", "note": "Input collection " + cv["collection_sha256"]}, selected_memory,
            expected_revision=state["revision"], actor=state["coordinator"])
        CommonStore.create(args.store, state)
        return common_view(state)
    elif command == "workflow-event":
        result = overview_event(load_json(args.overview), load_json(args.event))
    elif command == "workflow-delivery-check":
        return verify_user_delivery(load_json(args.result), load_json(args.receipt))
    else:
        from .common_profile import CommonStore
        from .migration import MigrationStore
        from .cli import handoff_assets
        memory = load_json(args.memory)
        checked = CommonStore(args.common_store).export_review()
        require(digest(memory) == digest(checked["memory"]), "Use the latest common review result")
        journey, selection, collection = MigrationStore(args.journey_store).load(), load_json(args.selection), load_json(args.collection)
        options = {"assets": args.assets, "preview": load_json(args.preview) if args.preview else None,
                   "source_coverage": load_json(args.source_coverage)}
        if command == "workflow-overview":
            result = build_overview(memory, checked["review"], journey, selection, collection, **options)
        else:
            require(not Path(args.result).exists(), "Choose a new workflow report path")
            result = export_workflow(memory, checked["review"], journey, selection, collection, load_json(args.overview),
                output=args.out, instruction=handoff_assets("gigaagent")["instruction"],
                projection=load_json(args.projection) if args.projection else None, **options)
            write_new(args.result, json_bytes(result))
            return result
    write_new(args.out, json_bytes(result))
    return result
