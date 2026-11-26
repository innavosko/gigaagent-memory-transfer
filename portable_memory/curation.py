"""Evidence-bound shortlist ledger. A model finds works; this code checks the handoff.

Reference excerpts and the declared second pass are attestations from the host,
not proof that the model understood their meaning. No source discovery occurs here.
"""
import copy

from .model import digest, require


def _text(value, label):
    require(isinstance(value, str) and bool(value.strip()), f"{label}: nonempty text required")


def curation_basis(state, actor, scope):
    sources = [s for s in state["sources"] if s["selected"]]
    if actor != state["coordinator"]:
        owned = {j["source_id"] for j in state["jobs"] if j["owner"] == actor}
        sources = [s for s in sources if s["id"] in owned]
    jobs = {j["source_id"]: j for j in state["jobs"]}
    return digest({"actor": actor, "scope": sorted(scope), "sources": [
        {"id": s["id"], "identity": s["identity"], "inputs": s["inputs"],
         "result": jobs[s["id"]].get("result"), "locations": s.get("locations")}
        for s in sorted(sources, key=lambda s: s["id"])]})


def validate_result(data, *, basis, source_ids, scope):
    require(isinstance(data, dict) and data.get("basis") == basis,
            "Shortlist does not match the current sources and selection")
    require(data.get("outcome") in {"candidates", "no_candidates", "unavailable"}, "Invalid shortlist outcome")
    candidates = data.get("candidates", [])
    require(isinstance(candidates, list), "Shortlist candidates must be a list")
    require(bool(candidates) == (data["outcome"] == "candidates"), "Shortlist outcome and candidates disagree")
    if not candidates:
        _text(data.get("reason"), "Explain why no candidates were produced")
    checked = data.get("checked_sources")
    require(isinstance(checked, list) and set(checked) <= set(source_ids), "Unknown checked source")
    require(bool(checked) or data["outcome"] == "unavailable", "Record which sources were checked")
    seen = set()
    for candidate in candidates:
        require(isinstance(candidate, dict), "Invalid shortlist candidate")
        for key in ("id", "title", "result", "reason"):
            _text(candidate.get(key), "candidate." + key)
        require(candidate["id"] not in seen, "Duplicate candidate id")
        seen.add(candidate["id"])
        kind = candidate.get("kind")
        require(kind in {"work", "existing_skill", "new_skill"}, "Invalid candidate kind")
        require((kind == "work" and "works" in scope) or (kind != "work" and "skills" in scope),
                "Candidate lies outside the selected categories")
        refs = candidate.get("source_refs")
        require(isinstance(refs, list) and refs, "Candidate needs source references")
        for ref in refs:
            require(isinstance(ref, dict) and ref.get("source_id") in checked,
                    "Candidate reference must identify a checked source")
            _text(ref.get("locator"), "source reference locator")
            _text(ref.get("evidence"), "source reference evidence")
        originals = candidate.get("originals", [])
        require(isinstance(originals, list) and all(isinstance(x, str) and x.strip() for x in originals),
                "Originals must be explicit file references")
        for key in ("record_ids", "asset_paths"):
            values = candidate.get(key, [])
            require(isinstance(values, list) and all(isinstance(x, str) and x.strip() for x in values)
                    and len(values) == len(set(values)), f"Invalid candidate {key}")
        require(candidate.get("record_ids") or candidate.get("asset_paths") or
                (kind == "new_skill" and candidate.get("validation") == "not_created") or
                bool(candidate.get("unavailable_reason")),
                "Link candidate to export record IDs/files, or explain unavailable originals")
        review = candidate.get("verification")
        require(isinstance(review, dict) and review.get("mode") in {"independent", "second_pass"},
                "Record the semantic verification pass and its limitation")
        _text(review.get("evidence"), "verification evidence")
        if kind == "new_skill":
            require(candidate.get("validation") in {"not_created", "structure_only", "behavior_tested"},
                    "New skills need an honest validation status")
            if candidate["validation"] == "behavior_tested":
                _text(candidate.get("test_evidence"), "skill behavioral test evidence")
    result = copy.deepcopy(data)
    result["candidates"] = candidates
    result["result_hash"] = digest(data)
    return result


def validate_decision(data, result):
    require(result.get("shown_evidence"), "Show the shortlist before recording its selection")
    require(data.get("result_hash") == result["result_hash"], "Selection refers to a stale shortlist")
    _text(data.get("user_evidence"), "The user's selection or deferral")
    decisions = data.get("decisions")
    require(isinstance(decisions, dict), "Candidate decisions required")
    require(set(decisions) == {c["id"] for c in result["candidates"]},
            "Every shown candidate needs an explicit choice")
    require(all(v in {"keep", "exclude", "later"} for v in decisions.values()), "Invalid candidate choice")
    return copy.deepcopy(data)


def selected_curation_items(state, actor=None):
    """Return selected provenance targets; callers enforce these in the real package."""
    from .migration import journey_basis
    actor = actor or state["coordinator"]
    result = state.get("curation", {}).get(actor)
    empty = {"include_record_ids": [], "include_asset_paths": [], "exclude_record_ids": [],
             "exclude_asset_paths": [], "unavailable": [], "new_skills": []}
    if not result or result.get("basis") != journey_basis(state, actor) or not result.get("selection"):
        return {**empty, "status": "not_selected"}
    choices = result["selection"]["decisions"]
    sets = {k: set() for k in ("include_record_ids", "include_asset_paths", "exclude_record_ids", "exclude_asset_paths")}
    for candidate in result["candidates"]:
        prefix = "include" if choices[candidate["id"]] == "keep" else "exclude"
        for key in ("record_ids", "asset_paths"):
            sets[f"{prefix}_{key}"].update(candidate.get(key, []))
        if choices[candidate["id"]] == "keep" and candidate.get("unavailable_reason"):
            empty["unavailable"].append({"id": candidate["id"], "reason": candidate["unavailable_reason"],
                                         "record_ids": candidate.get("record_ids", []), "asset_paths": candidate.get("asset_paths", [])})
        if choices[candidate["id"]] == "keep" and candidate["kind"] == "new_skill":
            empty["new_skills"].append(copy.deepcopy(candidate))
    return {**empty, **{k: sorted(v) for k, v in sets.items()}, "status": "selected"}


def enforce_curation_selection(state, record_ids, asset_paths, *, actor=None,
                               available_record_ids=None, available_asset_paths=None,
                               record_origins=None, asset_origins=None):
    """Enforce exactly the same shortlist choices for helper packets and final output.

    Included targets must exist (unless the shown candidate explicitly explained
    unavailable content). Rejected targets need not exist, but must never leak.
    Optional origin maps resolve namespaced collection IDs without guessing when
    two participants used the same original identifier.
    """
    chosen = selected_curation_items(state, actor)
    included_records, included_assets = set(record_ids), set(asset_paths)
    candidates = state.get("curation", {}).get(actor or state["coordinator"], {})
    if candidates and candidates.get("selection") and chosen["status"] != "selected":
        require(False, "Shortlist selection is stale; review changed source content")
    unavailable = {"record_ids": set(), "asset_paths": set()}
    for item in chosen["unavailable"]:
        for kind in unavailable:
            unavailable[kind].update(item[kind])

    def normalize(value, kind):
        return value.removeprefix("assets/") if kind == "asset_paths" else value

    def resolve(targets, available, mapping, kind, required):
        found = set()
        for target in targets:
            matches = [target] if target in available else [key for key in available if
                       normalize(key, kind) == normalize(target, kind) or
                       (mapping or {}).get(key) == target or
                       ((mapping or {}).get(key) is not None and
                        normalize(mapping[key], kind) == normalize(target, kind))]
            if not matches and (not required or target in unavailable[kind]):
                continue
            if not required:
                found.update(matches)
                continue
            require(len(matches) == 1, "Shortlist target is missing or ambiguous: " + target)
            found.add(matches[0])
        return found

    for kind, included, available, origins in (
        ("record_ids", included_records, set(available_record_ids) if available_record_ids is not None else included_records, record_origins),
        ("asset_paths", included_assets, set(available_asset_paths) if available_asset_paths is not None else included_assets, asset_origins),
    ):
        wanted = resolve(chosen["include_" + kind], available, origins, kind, True)
        rejected = resolve(chosen["exclude_" + kind], available, origins, kind, False)
        require(wanted <= included, "A selected shortlist item is missing from the package")
        require(not rejected & included, "A rejected shortlist item reappeared in the package")
    for candidate in chosen["new_skills"]:
        require(candidate.get("validation") != "not_created", "Selected new skill has not been created; finish it or agree to defer")
    return chosen
