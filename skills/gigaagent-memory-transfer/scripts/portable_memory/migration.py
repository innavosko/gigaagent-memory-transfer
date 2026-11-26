"""One resumable journey, dataset jobs and a single local transactional authority.

SQLite coordinates workers sharing this store. Exported JSON snapshots do not
coordinate separate computers or SaaS sessions; handoff must stop the old owner.
"""
import copy
import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

from .errors import ValidationError
from .model import canonical, check_no_secret_fields, digest, now, require
from .sources import normalize_sources, resolve_identity, validate_source

STATUSES = {"needs_identity", "needs_input", "needs_choice", "ready", "running",
            "waiting", "deferred", "collected", "failed"}
ANSWER_KEYS = {"scope", "scope_version", "destination", "delivery", "recipient", "skill_packaging",
               "obsidian", "prepare_obsidian", "save_format"}
SCOPE_CATEGORIES = {"profile", "rules", "works", "skills"}


def effective_scope(answers):
    """Read old combined-profile choices without losing their formerly included rules."""
    values = set(answers.get("scope", []))
    if answers.get("scope_version", 1) == 1:
        if "profile" in values:
            values.add("rules")
        if "projects" in values:
            values.add("works")
    return sorted(values & SCOPE_CATEGORIES)


def raw_answers_for_actor(state, actor):
    return state["answers"] if actor == state["coordinator"] else state.get("actor_answers", {}).get(actor, {})


def answers_for_actor(state, actor):
    """Only actual, evidenced user choices advance the conversation.

    Old guessed/default values remain recoverable, but are proposals, not consent.
    Legacy receipts without a content binding are proposals too. The host can
    re-record an available original user message without asking the user again.
    """
    raw = raw_answers_for_actor(state, actor)
    evidence = state.get("choice_evidence", {}).get(actor, {})
    confirmed = {}
    for key, value in raw.items():
        proof = evidence.get(key, {})
        if not isinstance(proof, dict) or not isinstance(proof.get("evidence"), str) or not proof["evidence"].strip():
            continue
        if proof.get("value_sha256") is not None and proof["value_sha256"] != digest(value):
            continue
        modern = bool(isinstance(proof.get("user_text"), str) and proof["user_text"].strip()
                      and proof.get("value_sha256") == digest(value))
        if modern:
            confirmed[key] = copy.deepcopy(value)
    if "scope" in confirmed:
        scope_proof = evidence.get("scope", {})
        actual_version = raw.get("scope_version", 1)
        if scope_proof.get("scope_version") == actual_version:
            confirmed["scope_version"] = actual_version
        else:
            confirmed.pop("scope", None)
    return confirmed


def configured_participant_role(state, actor):
    participants = state.get("participants", [{"actor": state["coordinator"], "role": "main"}])
    return next((p["role"] for p in participants if p["actor"] == actor), "worker")


def participant_role(state, actor):
    assigned = configured_participant_role(state, actor)
    if assigned == "worker":
        return assigned
    proof = state.get("role_confirmations", {}).get(actor, {})
    participants = state.get("participants", [{"actor": state["coordinator"], "role": "main"}])
    if (not isinstance(proof, dict) or proof.get("participants_sha256") != digest(participants)
            or not isinstance(proof.get("user_text"), str) or not proof["user_text"].strip()
            or not isinstance(proof.get("evidence"), str) or not proof["evidence"].strip()):
        return "unknown"
    mode = proof.get("mode")
    if mode == "single_sender" and assigned == "main" and len(participants) == 1:
        return mode
    if mode in {"main", "contributor"} and (mode == assigned or
            (mode == "contributor" and actor == state["coordinator"] and len(participants) == 1)):
        return mode
    return "unknown"


def role_question(state, actor):
    return {"id": "journey:role_choice:" + digest({"actor": actor, "participants": state.get("participants")})[:16],
            "answer_key": "role_choice", "title": "Какую роль выполняет этот агент-отправитель?",
            "why": "Уточним это до выбора материалов: один агент готовит весь комплект, главный объединяет части, вспомогательный готовит свою часть. Число папок и приложений само по себе не определяет роль.",
            "options": [{"label": "Единственный агент-отправитель", "value": "single_sender"},
                        {"label": "Главный агент-отправитель: объединить несколько выгрузок", "value": "main"},
                        {"label": "Вспомогательный агент-отправитель: подготовить свою часть", "value": "contributor"}]}


def participants_ready(state, actor):
    role = participant_role(state, actor)
    participants = state.get("participants", [])
    if role == "single_sender":
        return len(participants) == 1
    if role == "main":
        return len(participants) > 1
    return role == "contributor" and configured_participant_role(state, actor) == "contributor"


def participants_question(state, actor):
    contributor = participant_role(state, actor) == "contributor"
    return {"id": "journey:participating_agents:" + digest({"actor": actor, "mode": participant_role(state, actor), "participants": state.get("participants")})[:16],
            "answer_key": "participating_agents",
            "title": "Кому передадим подготовленную часть?" if contributor else "Какие ещё агенты-отправители участвуют в переносе?",
            "why": "Назовите главного агента-отправителя, чтобы пометить, кому предназначена ваша часть." if contributor else
                "Назовите остальных агентов-отправителей и аккаунты. Это позволит дождаться выбранных частей и не объявить неполный сбор завершённым.",
            "options": []}


def _record_role_choice(state, actor, choice):
    require(isinstance(choice, dict), "The user's role choice is required")
    mode = choice.get("mode")
    require(mode in {"single_sender", "main", "contributor"}, "Invalid sender role")
    _text(choice.get("user_text"), "Actual user words selecting the role")
    _text(choice.get("evidence"), "Reference to the user's role choice")
    state.setdefault("participants", [{"actor": state["coordinator"], "role": "main"}])
    assigned = configured_participant_role(state, actor)
    require((mode in {"single_sender", "main"} and assigned == "main") or
            (mode == "contributor" and (assigned == "contributor" or
             actor == state["coordinator"] and len(state["participants"]) == 1)),
            "Role does not match the participating agents; update participants first")
    require(mode != "single_sender" or len(state["participants"]) == 1, "A sole sender cannot have other participating senders")
    state.setdefault("role_confirmations", {})[actor] = {"mode": mode,
        "user_text": choice["user_text"], "evidence": choice["evidence"],
        "participants_sha256": digest(state["participants"])}


def _collection_authority(state, actor):
    owner = state["coordinator"] if configured_participant_role(state, actor) == "worker" else actor
    require(participant_role(state, owner) in {"single_sender", "main", "contributor"},
            "Clarify the sender role with the user before collecting materials")
    require(participants_ready(state, owner), "Clarify the participating senders before collecting materials")
    require(bool(answers_for_actor(state, owner).get("scope")),
            "Agree the desired scope with the user before collection")


def shown_for_actor(state, actor):
    return state["shown_questions"] if actor == state["coordinator"] else state.get("actor_shown_questions", {}).get(actor, [])


def journey_basis(state, actor=None):
    from .curation import curation_basis
    actor = actor or state["coordinator"]
    return curation_basis(state, actor, effective_scope(answers_for_actor(state, actor)))


def _participants(value, actors):
    require(isinstance(value, list) and value, "Participants must identify the agents, not their files")
    require(all(isinstance(p, dict) and set(p) == {"actor", "role"} and
                isinstance(p["actor"], str) and p["actor"].strip() and
                p["role"] in {"main", "contributor"} for p in value), "Invalid participant")
    require(len({p["actor"] for p in value}) == len(value), "Duplicate participant")
    require(sum(p["role"] == "main" for p in value) == 1, "Exactly one main agent is required")
    require(any(p["actor"] in actors for p in value), "No local participant registered")


def _text(value, label):
    require(isinstance(value, str) and bool(value.strip()), f"{label}: nonempty text required")


def _answers(answers):
    require(isinstance(answers, dict) and not set(answers) - ANSWER_KEYS, "Unknown answer key")
    if "scope" in answers:
        require(isinstance(answers["scope"], list) and bool(answers["scope"]) and
                all(isinstance(x, str) and x in SCOPE_CATEGORIES | {"projects", "history"} for x in answers["scope"]), "Invalid scope")
        require(len(set(answers["scope"])) == len(answers["scope"]), "Duplicate scope category")
        if answers.get("scope_version", 1) == 2:
            require(set(answers["scope"]) <= SCOPE_CATEGORIES, "Modern scope has four independent categories")
    if "scope_version" in answers:
        require(type(answers["scope_version"]) is int and answers["scope_version"] in {1, 2}, "Invalid scope version")
    if "destination" in answers:
        route = answers["destination"]
        require(isinstance(route, dict) and route.get("kind") in {"upload", "drive", "folder", "chat", "computer", "cloud"}, "Invalid destination")
        _text(route.get("label"), "destination.label")
    if "delivery" in answers:
        require(answers["delivery"] in {"as_ready", "together"}, "Invalid delivery choice")
    if "recipient" in answers:
        require(answers["recipient"] in {"gigaagent", "gigaagent_pro"}, "Invalid recipient")
    if "skill_packaging" in answers:
        require(answers["skill_packaging"] in {"accept", "decline", "later"}, "Invalid skill packaging choice")
    if "obsidian" in answers:
        choice = answers["obsidian"]
        require(isinstance(choice, dict) and not set(choice) - {"choice", "location"} and
                choice.get("choice") in {"existing", "create", "skip", "later"}, "Invalid Obsidian choice")
        if "location" in choice:
            _text(choice["location"], "obsidian.location")
    if "prepare_obsidian" in answers:
        require(type(answers["prepare_obsidian"]) is bool, "Invalid optional notes choice")
    if "save_format" in answers:
        require(answers["save_format"] in {"portable_bundle", "markdown", "obsidian_vault"}, "Invalid save format")
    check_no_secret_fields(answers)


def _input(candidate):
    return {key: copy.deepcopy(value) for key, value in candidate.items() if key != "observation_ids"}


def _initial_status(source):
    if not source["selected"]:
        return "deferred"
    if source["identity_status"] != "verified":
        return "needs_identity"
    return {"missing": "needs_input", "choice_required": "needs_choice", "ready": "ready"}[source["input_status"]]


def _sync_jobs(state):
    old = {j["source_id"]: j for j in state["jobs"]}
    updated = []
    for source in state["sources"]:
        job = old.get(source["id"])
        if job is None:
            job = {"id": "job-" + digest(source["id"])[:20], "source_id": source["id"],
                   "owner": state["coordinator"], "status": _initial_status(source),
                   "input": _input(source["inputs"][0]) if len(source["inputs"]) == 1 else None,
                   "input_chosen": False,
                   "attempt": 0, "run_token": None, "result": None, "error": None,
                   "reason": None, "history": []}
        elif not source["selected"]:
            require(job["status"] != "running", "Stop the running owner before deselecting its source")
            job["status"] = "deferred"
        elif job["status"] == "ready" and source["input_status"] == "choice_required" and not job.get("input_chosen", False):
            job.update(status="needs_choice", input=None)
        elif job["status"] in {"needs_identity", "needs_input", "needs_choice", "waiting"}:
            candidate_status = _initial_status(source)
            if job["status"] != "waiting" or candidate_status == "ready":
                job["status"] = candidate_status
                job["input"] = _input(source["inputs"][0]) if len(source["inputs"]) == 1 else None
        updated.append(job)
    kept = {j["id"] for j in updated}
    for job in state["jobs"]:
        require(job["id"] in kept or job["attempt"] == 0,
                "Cannot merge an already collected source implicitly; reconcile its results explicitly")
    state["jobs"] = updated


def _reconcile_source_jobs(state, previous_sources):
    """Refining identity changes source IDs, never the existing client's choices."""
    current_ids = {s["id"] for s in state["sources"]}
    previous = {s["id"]: s for s in previous_sources}
    for job in list(state["jobs"]):
        if job["source_id"] in current_ids:
            continue
        old_source = previous[job["source_id"]]
        replacements = [s for s in state["sources"]
                        if set(s["observation_ids"]) & set(old_source["observation_ids"])]
        require(len(replacements) == 1, "Identity refinement must resolve to one source")
        replacement = replacements[0]
        existing = next((j for j in state["jobs"] if j["source_id"] == replacement["id"]), None)
        if existing is None:
            job["source_id"] = replacement["id"]
        else:
            require(job["attempt"] == 0, "Cannot implicitly merge an already attempted job")
            state["jobs"].remove(job)


def create_migration(config):
    require(isinstance(config, dict), "Config must be an object")
    coordinator = config.get("coordinator")
    _text(coordinator, "coordinator")
    actors = config.get("actors", [coordinator])
    require(isinstance(actors, list) and actors and all(isinstance(a, str) and a.strip() for a in actors), "Invalid actors")
    require(len(set(actors)) == len(actors) and coordinator in actors, "Coordinator must be a registered actor")
    answers = copy.deepcopy(config.get("known_answers", {}))
    _answers(answers)
    if "scope" in answers and "scope_version" not in answers:
        # Old configurations used projects/history and a combined profile. New
        # configurations may explicitly select just profile without adding rules.
        if "scope_version" in config or not set(answers["scope"]) & {"projects", "history"}:
            answers["scope_version"] = config.get("scope_version", 2)
    _answers(answers)
    participants = copy.deepcopy(config.get("participants", [{"actor": coordinator, "role": "main"}]))
    _participants(participants, actors)
    state = {"format": "portable-memory-migration", "schema_version": 1,
             "id": config.get("id") or str(uuid.uuid4()), "revision": 0,
             "coordinator": coordinator, "actors": actors, "answers": answers,
             "participants": participants, "actor_answers": {}, "actor_shown_questions": {}, "curation": {},
             "choice_evidence": {}, "role_confirmations": {},
             "sources": normalize_sources(config.get("sources", [])), "jobs": [],
             "shown_questions": [], "events": [], "created_at": now()}
    supplied = config.get("known_answers_evidence", {})
    require(isinstance(supplied, (dict, str)), "Invalid known answer evidence")
    for key, value in answers.items():
        proof = supplied if isinstance(supplied, dict) and "user_text" in supplied else (
            supplied.get(key) if isinstance(supplied, dict) else None)
        if key == "scope_version" and isinstance(supplied, dict) and "user_text" not in supplied:
            proof = supplied.get("scope", proof)
        if isinstance(proof, dict):
            _text(proof.get("user_text"), "Actual user words for a known choice")
            _text(proof.get("evidence"), "Reference to a known user choice")
            receipt = {"source": "provided_context", "user_text": proof["user_text"],
                       "evidence": proof["evidence"], "value_sha256": digest(value)}
            if key == "scope":
                receipt["scope_version"] = answers.get("scope_version", 1)
            state["choice_evidence"].setdefault(coordinator, {})[key] = receipt
    if "role_choice" in config:
        _record_role_choice(state, coordinator, config["role_choice"])
    _sync_jobs(state)
    validate_migration(state)
    return state


def validate_migration(state):
    require(isinstance(state, dict) and state.get("format") == "portable-memory-migration" and
            type(state.get("schema_version")) is int and state["schema_version"] == 1, "Unsupported migration")
    _text(state.get("id"), "migration.id")
    require(isinstance(state.get("actors"), list) and state.get("coordinator") in state["actors"], "Invalid coordinator")
    require(all(isinstance(x, str) and x for x in state["actors"]) and len(set(state["actors"])) == len(state["actors"]), "Invalid actors")
    _answers(state.get("answers"))
    if "participants" in state:
        _participants(state["participants"], state["actors"])
    for actor, answers in state.get("actor_answers", {}).items():
        require(actor in state["actors"] and actor != state["coordinator"], "Unknown dialogue owner")
        _answers(answers)
    require(isinstance(state.get("curation", {}), dict), "Invalid curation ledger")
    for actor, result in state.get("curation", {}).items():
        from .curation import validate_decision, validate_result
        require(actor in state["actors"] and isinstance(result, dict), "Invalid shortlist owner")
        raw = {k: v for k, v in result.items() if k not in {"result_hash", "shown_evidence", "selection"}}
        checked = validate_result(raw, basis=result.get("basis"), source_ids=result.get("checked_sources", []),
                                  scope=SCOPE_CATEGORIES)
        require(result.get("result_hash") == checked["result_hash"], "Shortlist content changed after review")
        if "shown_evidence" in result:
            _text(result["shown_evidence"], "shortlist display evidence")
        if "selection" in result:
            validate_decision(result["selection"], result)
    require(isinstance(state.get("sources"), list) and isinstance(state.get("jobs"), list), "Missing sources or jobs")
    source_ids = []
    observations = []
    for source in state["sources"]:
        validate_source(source)
        source_ids.append(source["id"])
        observations.extend(source["observations"])
    require(len(set(source_ids)) == len(source_ids), "Duplicate source ids")
    require(normalize_sources(observations) == state["sources"], "Source inventory is inconsistent")
    require(len(state["jobs"]) == len(source_ids), "Every source must have one job")
    jobs_seen, job_sources = set(), set()
    for job in state["jobs"]:
        require(isinstance(job, dict), "Invalid job")
        _text(job.get("id"), "job.id")
        require(job["id"] not in jobs_seen and job.get("source_id") in source_ids and job["source_id"] not in job_sources, "Duplicate or unknown job source")
        jobs_seen.add(job["id"]); job_sources.add(job["source_id"])
        require(job.get("owner") in state["actors"] and job.get("status") in STATUSES, "Invalid job owner or state")
        require(type(job.get("attempt")) is int and job["attempt"] >= 0 and isinstance(job.get("history"), list), "Invalid job attempts")
        source = next(s for s in state["sources"] if s["id"] == job["source_id"])
        if job["input"] is not None:
            require(job["input"] in [_input(x) for x in source["inputs"]], "Job input not in its source inventory")
        if job["status"] in {"ready", "running", "collected"}:
            require(source["identity_status"] == "verified" and source["selected"] and job["input"] is not None, "Job lacks verified selected input")
        if job["status"] == "running":
            _text(job.get("run_token"), "run_token")
        else:
            require(job.get("run_token") is None, "Only running jobs may hold a claim")
        if job["status"] == "collected":
            require(isinstance(job.get("result"), dict), "Collected job requires a result")
    require(isinstance(state.get("events"), list) and type(state.get("revision")) is int and state["revision"] == len(state["events"]), "Invalid event revision")
    require(len({e["id"] for e in state["events"]}) == len(state["events"]), "Duplicate event ids")
    require(isinstance(state.get("shown_questions"), list) and all(isinstance(x, str) for x in state["shown_questions"]), "Invalid question ledger")
    canonical(state)


def _job(state, job_id):
    matches = [j for j in state["jobs"] if j["id"] == job_id]
    require(len(matches) == 1, "Unknown job")
    return matches[0]


def _source(state, source_id):
    matches = [s for s in state["sources"] if s["id"] == source_id]
    require(len(matches) == 1, "Unknown source")
    return matches[0]


def _record_event(state, event):
    state["events"].append({"id": event["id"], "sha256": digest(event),
                            "actor": event["actor"], "type": event["type"], "at": now()})
    state["revision"] += 1


def _reset(job, status):
    if job.get("result") is not None or job.get("error") is not None:
        job["history"].append({"attempt": job["attempt"], "result": job["result"], "error": job["error"]})
    job.update(status=status, result=None, error=None, run_token=None, reason=None)


def apply_migration_event(state, event, *, expected_revision):
    validate_migration(state)
    require(isinstance(event, dict) and set(event) == {"id", "actor", "type", "data"}, "Invalid event envelope")
    _text(event["id"], "event.id")
    require(event["actor"] in state["actors"] and isinstance(event["data"], dict), "Unknown actor or event data")
    for previous in state["events"]:
        if previous["id"] == event["id"]:
            require(previous["sha256"] == digest(event), "Event id reused for different content")
            return copy.deepcopy(state)
    require(type(expected_revision) is int and expected_revision == state["revision"], "Stale migration; reload the current store")
    updated = copy.deepcopy(state)
    actor, kind, data = event["actor"], event["type"], event["data"]
    if kind in {"register_sources", "source_locations", "resolve_identity", "choose_input", "provide_input", "select_source", "question_shown", "participants"}:
        require(actor == state["coordinator"], "The coordinator records client choices and the shared inventory")
    if kind == "answer":
        require(participant_role(state, actor) in {"single_sender", "main", "contributor"} and participants_ready(state, actor),
                "Clarify the sender role and participating agents before choosing materials")
        require(data.get("key") in ANSWER_KEYS and "value" in data, "Invalid answer")
        _text(data.get("user_text"), "Actual user words for this choice")
        _text(data.get("user_evidence"), "Reference to the user's choice")
        _answers({data["key"]: data["value"]})
        answers = updated["answers"] if actor == state["coordinator"] else updated.setdefault("actor_answers", {}).setdefault(actor, {})
        if (data["key"] == "save_format" and answers_for_actor(state, actor).get("save_format") == "obsidian_vault"
                and "prepare_obsidian" not in answers):
            answers["prepare_obsidian"] = True
            previous_proof = copy.deepcopy(state.get("choice_evidence", {}).get(actor, {}).get("save_format", {}))
            if "value_sha256" in previous_proof:
                previous_proof["value_sha256"] = digest(True)
            updated.setdefault("choice_evidence", {}).setdefault(actor, {})["prepare_obsidian"] = previous_proof
        answers[data["key"]] = copy.deepcopy(data["value"])
        if data["key"] == "scope":
            answers["scope_version"] = data.get("scope_version", 1 if set(data["value"]) & {"projects", "history"} else 2)
        _answers(answers)
        updated.setdefault("choice_evidence", {}).setdefault(actor, {})[data["key"]] = {
            "source": "user_answer", "user_text": data["user_text"], "evidence": data["user_evidence"],
            "value_sha256": digest(data["value"]), "event_id": event["id"]}
        if data["key"] == "scope":
            updated["choice_evidence"][actor]["scope"]["scope_version"] = answers["scope_version"]
    elif kind == "role_choice":
        require(configured_participant_role(state, actor) != "worker", "Workers do not own a user dialogue")
        _record_role_choice(updated, actor, data)
    elif kind == "participants":
        _text(data.get("user_text"), "Actual user words selecting the participating agents")
        _text(data.get("user_evidence"), "The user's choice of participating agents and main agent")
        _participants(data.get("participants"), state["actors"])
        updated["participants"] = copy.deepcopy(data["participants"])
        for participant in updated["participants"]:
            if participant["actor"] in state["actors"]:
                mode = participant["role"]
                if mode == "main" and len(updated["participants"]) == 1:
                    mode = data.get("mode", "single_sender")
                _record_role_choice(updated, participant["actor"], {
                    "mode": mode, "user_text": data["user_text"], "evidence": data["user_evidence"]})
    elif kind in {"curation_result", "curation_shown", "curation_decision"}:
        from .curation import validate_decision, validate_result
        require(participant_role(state, actor) in {"single_sender", "main", "contributor"} and participants_ready(state, actor),
                "Confirm the sender role before preparing a shortlist")
        ledger = updated.setdefault("curation", {})
        basis = journey_basis(state, actor)
        if kind == "curation_result":
            owned = {j["source_id"] for j in state["jobs"] if actor == state["coordinator"] or j["owner"] == actor}
            source_ids = [s["id"] for s in state["sources"] if s["selected"] and s["id"] in owned]
            require(answers_for_actor(state, actor).get("skill_packaging") == "accept", "Agree the shortlist before preparing it")
            ledger[actor] = validate_result(data, basis=basis, source_ids=source_ids, scope=effective_scope(answers_for_actor(state, actor)))
        else:
            result = ledger.get(actor)
            require(result and result["basis"] == basis and result["result_hash"] == data.get("result_hash"), "Shortlist is missing or stale")
            if kind == "curation_shown":
                _text(data.get("display_evidence"), "Evidence that the shortlist or limitation was actually shown")
                result["shown_evidence"] = data["display_evidence"]
            else:
                result["selection"] = validate_decision(data, result)
    elif kind == "register_sources":
        previous_sources = updated["sources"]
        observations = [o for s in updated["sources"] for o in s["observations"]]
        require(isinstance(data.get("observations"), list), "observations required")
        updated["sources"] = normalize_sources(observations + data["observations"])
        # Discovering another surface is not a new client selection. Preserve an
        # existing selection until an explicit select_source event changes it.
        preserved = []
        for source in updated["sources"]:
            prior = next((s for s in previous_sources if s["id"] == source["id"]), None)
            if prior is None:
                matches = [s for s in previous_sources if set(s["observation_ids"]) & set(source["observation_ids"])]
                selected = all(s["selected"] for s in matches) if matches else source["selected"]
            else:
                selected = prior["selected"]
            for observation in source["observations"]:
                preserved.append({**observation, "selected": selected})
        updated["sources"] = normalize_sources(preserved)
        _reconcile_source_jobs(updated, previous_sources)
        _sync_jobs(updated)
    elif kind == "source_locations":
        _text(data.get("user_text"), "Actual user words clarifying source locations")
        _text(data.get("user_evidence"), "Reference to the user's source location choice")
        source = _source(updated, data.get("source_id"))
        observations = []
        for original_source in updated["sources"]:
            for observation in original_source["observations"]:
                observation = copy.deepcopy(observation)
                if original_source["id"] == source["id"]:
                    observation["locations"] = copy.deepcopy(data.get("locations"))
                observations.append(observation)
        updated["sources"] = normalize_sources(observations)
        updated.setdefault("source_location_choices", {})[source["id"]] = {
            "user_text": data["user_text"], "evidence": data["user_evidence"],
            "locations_sha256": digest(data.get("locations"))}
        _sync_jobs(updated)
    elif kind == "resolve_identity":
        previous_sources = updated["sources"]
        updated["sources"] = resolve_identity(updated["sources"], data.get("source_id"), data.get("identity"), data.get("evidence"))
        _reconcile_source_jobs(updated, previous_sources)
        _sync_jobs(updated)
    elif kind in {"choose_input", "provide_input"}:
        source = _source(updated, data.get("source_id"))
        job = next(j for j in updated["jobs"] if j["source_id"] == source["id"])
        require(job["status"] != "running", "Stop or finish the current owner before changing its input")
        require(source["identity_status"] == "verified" and source["selected"], "Resolve and select the source first")
        if kind == "provide_input":
            _text(data.get("evidence"), "input evidence")
            observation = copy.deepcopy(source["observations"][0])
            observation.update(id="input-" + digest(event["id"])[:24], input=copy.deepcopy(data.get("input")))
            observation["identity"] = copy.deepcopy(source["identity"])
            observation["identity_evidence"] = "; ".join(x["evidence"] for x in source["identity_evidence"])
            observation["selected"] = True
            require(observation["input"] is not None, "A provided input is required")
            all_obs = [o for s in updated["sources"] for o in s["observations"]] + [observation]
            updated["sources"] = normalize_sources(all_obs)
            source = _source(updated, source["id"])
            chosen = next(x for x in source["inputs"] if observation["id"] in x["observation_ids"])
        else:
            index = data.get("index")
            require(type(index) is int and 0 <= index < len(source["inputs"]), "Invalid input index")
            chosen = source["inputs"][index]
        new_input = _input(chosen)
        changed_snapshot = False
        if job["status"] == "collected" and new_input == job["input"]:
            from .collection import fingerprint_input
            try:
                changed_snapshot = fingerprint_input(new_input) != job["result"].get("input_sha256")
            except (ValidationError, OSError):
                changed_snapshot = True
        if new_input != job["input"] or changed_snapshot or job["status"] not in {"collected", "ready"}:
            job["input"] = new_input
            _reset(job, "ready")
        job["input_chosen"] = True
    elif kind == "select_source":
        source = _source(updated, data.get("source_id"))
        require(type(data.get("selected")) is bool, "selected must be boolean")
        observations = [copy.deepcopy(o) for s in updated["sources"] for o in s["observations"]]
        for observation in observations:
            if observation["id"] in source["observation_ids"]:
                observation["selected"] = data["selected"]
        updated["sources"] = normalize_sources(observations)
        _sync_jobs(updated)
        if data["selected"]:
            job = next(j for j in updated["jobs"] if j["source_id"] == source["id"])
            if job["status"] == "deferred":
                resolved = _source(updated, source["id"])
                job["status"] = "collected" if job["result"] else (
                    "ready" if job["input"] and resolved["identity_status"] == "verified" and job.get("input_chosen")
                    else _initial_status(resolved))
    elif kind in {"assign", "defer", "wait", "retry", "release"}:
        job = _job(updated, data.get("job_id"))
        require(actor in {updated["coordinator"], job["owner"]}, "Only coordinator or job owner may change this job")
        if kind == "assign":
            require(job["status"] != "running", "A running job must finish or be explicitly released before handoff")
            require(data.get("owner") in state["actors"], "Unknown new owner")
            job["owner"] = data["owner"]
        elif kind in {"defer", "wait"}:
            require(job["status"] != "running", "Stop the running operation before deferring it")
            _text(data.get("reason"), "reason")
            job["status"] = "deferred" if kind == "defer" else "waiting"
            job["reason"] = data["reason"]
        elif kind == "release":
            require(job["status"] == "running", "No running claim to release")
            _text(data.get("reason"), "Confirm why the previous worker has stopped")
            _reset(job, "failed")
            job["error"] = "Previous worker explicitly released: " + data["reason"]
        else:
            require(job["status"] in {"failed", "deferred", "waiting", "collected"}, "Job is not retryable")
            source = _source(updated, job["source_id"])
            require(source["selected"], "Select the source before retrying")
            if not job.get("input_chosen"):
                job["input"] = _input(source["inputs"][0]) if len(source["inputs"]) == 1 else None
            _reset(job, "ready" if job["input"] and source["identity_status"] == "verified" else _initial_status(source))
    elif kind == "journey_shown":
        from .guidance import journey_view
        require(participant_role(state, actor) != "worker", "Workers do not own a user dialogue")
        view = journey_view(state, actor)
        items = list(view["notices"])
        if view["question"]:
            items.append(view["question"])
        item_id = data.get("item_id")
        require(any(item["id"] == item_id for item in items), "Journey item is stale or already shown")
        ledger = updated["shown_questions"] if actor == state["coordinator"] else updated.setdefault("actor_shown_questions", {}).setdefault(actor, [])
        ledger.append(item_id)
    elif kind == "question_shown":
        question = migration_view(state)["question"]
        require(question is not None and data.get("question_id") == question["id"], "Question is stale or already shown")
        updated["shown_questions"].append(question["id"])
    else:
        raise ValidationError("Unsupported migration event")
    _record_event(updated, event)
    validate_migration(updated)
    return updated


def _questions(state):
    answers = answers_for_actor(state, state["coordinator"])
    if participant_role(state, state["coordinator"]) == "unknown":
        return [role_question(state, state["coordinator"])]
    if not participants_ready(state, state["coordinator"]):
        return [participants_question(state, state["coordinator"])]
    if "scope" not in answers:
        return [{"id": "scope", "title": "Что хотите сохранить в новом агенте?",
                 "why": "Выберем нужный объём и не будем собирать лишнее.",
                 "options": ["Профиль и правила", "Профиль, важные работы и навыки", "Добавить исходную историю"]}]
    if not state["sources"]:
        return [{"id": "sources", "title": "Из каких сервисов или проектов переносим данные?",
                 "why": "Составлю карту источников; приложения с общей историей учтём один раз.",
                 "options": ["ChatGPT и Claude", "Добавить проекты Claude Code и Codex"]}]
    selected = {s["id"]: s for s in state["sources"] if s["selected"]}
    questions = []
    for job in state["jobs"]:
        source = selected.get(job["source_id"])
        if source is None:
            continue
        label = source["label"]
        if job["status"] == "needs_identity":
            questions.append({"id": "identity:" + source["id"],
                              "title": f"Уточним, к какому аккаунту и пространству относится «{label}»?",
                              "why": "Это позволит распознать повторный источник и сохранить личное и рабочее отдельно.",
                              "options": ["Уточнить источник", "Отложить этот источник"]})
        elif job["status"] == "needs_choice":
            questions.append({"id": "input:" + source["id"] + ":" + digest(source["inputs"])[:12],
                              "title": f"Для «{label}» есть несколько файлов. Какой используем?",
                              "why": "Сохраним выбранную версию и не обработаем один набор дважды.",
                              "options": [str(Path(x["path"]).name) for x in source["inputs"]] + ["Выбрать позже"]})
    missing = [j for j in state["jobs"] if j["source_id"] in selected and j["status"] == "needs_input"]
    if missing:
        labels = ", ".join(selected[j["source_id"]]["label"] for j in missing)
        questions.append({"id": "files:" + digest(sorted(j["id"] for j in missing))[:16],
                          "title": f"Материалы для {labels} уже готовы или ещё ожидаются?",
                          "why": "Готовое обработаем сейчас; остальные источники смогут подождать.",
                          "options": ["Передать готовые файлы", "Архивы ещё готовятся", "Займёмся ими позже"]})
    if not questions and any(j["status"] == "collected" for j in state["jobs"]) and "destination" not in answers:
        questions.append({"id": "destination", "title": "Как удобнее передать проверенную память получателю?",
                          "why": "Материалы уже собраны; теперь подготовим подходящий способ передачи.",
                          "options": ["Файлом в чат", "Через выбранную папку"]})
    if (not questions and any(j["status"] == "collected" for j in state["jobs"]) and
            any(j["status"] in {"waiting", "needs_input", "failed", "running"} for j in state["jobs"]) and
            "delivery" not in answers):
        questions.append({"id": "delivery", "title": "Передать готовую часть после проверки или дождаться остальных?",
                          "why": "Можно начать пользоваться подтверждённым профилем раньше.",
                          "options": ["Готовое — по мере проверки", "Дождаться всех выбранных источников"]})
    return questions


def migration_view(state, actor=None):
    validate_migration(state)
    actor = actor or state["coordinator"]
    require(actor in state["actors"], "Unknown actor")
    selected_ids = {s["id"] for s in state["sources"] if s["selected"]}
    selected_jobs = [j for j in state["jobs"] if j["source_id"] in selected_ids]
    counts = {status: sum(j["status"] == status for j in selected_jobs) for status in sorted(STATUSES)}
    ready = [j["id"] for j in selected_jobs if j["status"] == "ready" and j["owner"] == actor]
    owner = state["coordinator"] if configured_participant_role(state, actor) == "worker" else actor
    collection_allowed = participants_ready(state, owner) and bool(answers_for_actor(state, owner).get("scope"))
    missing_outputs = [j["id"] for j in selected_jobs if j["status"] == "collected" and
                       not Path(j["result"].get("output", "__missing__")).is_dir()]
    questions = _questions(state) if actor == state["coordinator"] else []
    pending = next((q for q in questions if q["id"] in state["shown_questions"]), None)
    question = None if pending else (questions[0] if questions else None)
    summary = f"Собрано источников: {counts['collected']} из {len(selected_jobs)}."
    if counts["running"]:
        summary += f" Обрабатываются: {counts['running']}."
    if counts["waiting"]:
        summary += f" Ожидаются: {counts['waiting']}."
    if counts["deferred"]:
        summary += f" Отложены вами: {counts['deferred']}."
    if counts["failed"]:
        summary += f" Нужна помощь с получением: {counts['failed']}."
    summary += " Собранные данные ещё нужно проверить и согласовать перед переносом."
    return {"migration_id": state["id"], "revision": state["revision"], "summary": summary,
            "counts": counts, "sources": [{"id": s["id"], "label": s["label"], "kind": s["kind"],
                                            "selected": s["selected"], "identity_status": s["identity_status"],
                                            "surfaces": s["surfaces"], "observation_count": len(s["observation_ids"])} for s in state["sources"]],
            "jobs": copy.deepcopy(state["jobs"]), "question": question, "awaiting_answer": pending,
            "automatic_actions": ([{"action": "collect", "job_ids": ready}] if ready and collection_allowed else []),
            "missing_outputs": missing_outputs,
            "limitations": ["Collection is not native-memory import.",
                            "Only workers using this local store are coordinated; separate SaaS snapshots are not synchronized."]}


def render_migration_view(view):
    labels = {s["id"]: s["label"] for s in view["sources"]}
    names = {"needs_identity": "нужно уточнить источник", "needs_input": "нужен файл",
             "needs_choice": "нужно выбрать версию", "ready": "можно обработать", "running": "обрабатывается",
             "waiting": "ожидаем", "deferred": "отложено", "collected": "собрано, ждёт проверки", "failed": "нужно повторить получение"}
    lines = [view["summary"], ""]
    for job in view["jobs"]:
        lines.append(f"- {labels[job['source_id']]} — {names[job['status']]}")
    if view["automatic_actions"]:
        lines += ["", "Могу продолжить обработку уже доступных материалов."]
    if view["question"]:
        lines += ["", view["question"]["title"], view["question"]["why"]]
    elif view["awaiting_answer"]:
        lines += ["", "Предыдущий вопрос сохранён; повторно отвечать на уже согласованное не нужно."]
    if view["missing_outputs"]:
        lines += ["", "Часть ранее собранных файлов недоступна в этой среде; их нужно передать вместе с состоянием."]
    return "\n".join(lines) + "\n"


class MigrationStore:
    """Transactional coordination on one filesystem. Do not share a live DB via sync drives."""
    def __init__(self, path):
        self.path = Path(path)
        require(self.path.is_file(), "Migration store not found")

    @classmethod
    def create(cls, path, state):
        validate_migration(state)
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb"):
            pass
        with closing(sqlite3.connect(path, timeout=15)) as connection:
            with connection:
                connection.execute("CREATE TABLE migration (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL)")
                connection.execute("INSERT INTO migration VALUES(1, ?)", (canonical(state).decode("utf-8"),))
        return cls(path)

    def _transaction(self, transform=None):
        with closing(sqlite3.connect(self.path, timeout=15)) as connection:
            with connection:
                if transform:
                    connection.execute("BEGIN IMMEDIATE")
                row = connection.execute("SELECT body FROM migration WHERE id=1").fetchone()
                require(row is not None, "Invalid migration database")
                state = json.loads(row[0])
                validate_migration(state)
                if transform:
                    state = transform(state)
                    validate_migration(state)
                    connection.execute("UPDATE migration SET body=? WHERE id=1", (canonical(state).decode("utf-8"),))
                return state

    def load(self):
        return self._transaction()

    def event(self, event, *, expected_revision):
        return self._transaction(lambda state: apply_migration_event(state, event, expected_revision=expected_revision))

    def claim_ready(self, actor, *, limit=4):
        from .collection import fingerprint_input
        require(type(limit) is int and 1 <= limit <= 8, "Worker limit must be 1..8")
        claimed = []
        def claim(state):
            require(actor in state["actors"], "Unknown actor")
            _collection_authority(state, actor)
            attempted = []
            for job in state["jobs"]:
                if job["status"] == "ready" and job["owner"] == actor and len(attempted) < limit:
                    attempted.append(job["id"])
                    try:
                        snapshot_hash = fingerprint_input(job["input"])
                    except (ValidationError, OSError) as exc:
                        job.update(status="failed", error=str(exc), attempt=job["attempt"] + 1)
                        continue
                    job.update(status="running", attempt=job["attempt"] + 1, run_token=str(uuid.uuid4()))
                    job["input_sha256"] = snapshot_hash
                    claimed.append(copy.deepcopy(job))
            if attempted:
                _record_event(state, {"id": str(uuid.uuid4()), "actor": actor, "type": "jobs_claimed",
                                      "data": {"jobs": [j["id"] for j in claimed], "examined": attempted}})
            return state
        self._transaction(claim)
        return claimed

    def finish(self, claim, outcome):
        def finish_job(state):
            job = _job(state, claim["id"])
            require(job["status"] == "running" and job["run_token"] == claim["run_token"] and job["owner"] == claim["owner"],
                    "Collection claim is no longer current")
            require(isinstance(outcome, dict) and type(outcome.get("ok")) is bool, "Invalid outcome")
            require(outcome.get("job_id") == job["id"], "Outcome belongs to another job")
            if outcome["ok"]:
                result = outcome.get("result")
                require(isinstance(result, dict) and Path(result.get("output", "__missing__")).is_dir(), "Collected output unavailable")
                output = Path(result["output"])
                require(output.parent.name == job["id"] and output.name == f"attempt-{job['attempt']:04d}", "Outcome directory belongs to another attempt")
                require(not (output / ".incomplete").exists(), "Collection did not finish writing its output")
                require(result.get("kind") == job["input"]["kind"] and result.get("input_sha256") == job.get("input_sha256"), "Outcome does not match the claimed snapshot")
                job.update(status="collected", result=copy.deepcopy(result), error=None, run_token=None)
            else:
                job.update(status="failed", result=None, error=str(outcome.get("error", "Collection failed")), run_token=None)
            _record_event(state, {"id": "finish-" + claim["run_token"], "actor": claim["owner"],
                                  "type": "collection_finished", "data": {"job_id": job["id"], "ok": outcome["ok"]}})
            return state
        return self._transaction(finish_job)


def collect_migration(store, output_root, *, actor=None, max_workers=4):
    from .collection import collect_many, fingerprint_input
    actor = actor or store.load()["coordinator"]
    outcomes = []
    state = store.load()
    require(actor in state["actors"], "Unknown actor")
    _collection_authority(state, actor)
    # Compare only already selected, explicitly supplied inputs. No account scans.
    for job in state["jobs"]:
        if job["owner"] == actor and job["status"] == "collected":
            try:
                changed = fingerprint_input(job["input"]) != job["result"].get("input_sha256")
            except (ValidationError, OSError):
                changed = False  # The existing collected snapshot may still be usable.
            if changed:
                latest = store.load()
                store.event({"id": str(uuid.uuid4()), "actor": actor, "type": "retry", "data": {"job_id": job["id"]}}, expected_revision=latest["revision"])
    # Identical supplied copies need no extra client question. Versions that differ do.
    if actor == state["coordinator"]:
        for source in store.load()["sources"]:
            job = next(j for j in store.load()["jobs"] if j["source_id"] == source["id"])
            if job["status"] != "needs_choice":
                continue
            try:
                hashes = {(item["kind"], fingerprint_input(_input(item))) for item in source["inputs"]}
            except (ValidationError, OSError):
                continue
            if len(hashes) == 1:
                latest = store.load()
                store.event({"id": str(uuid.uuid4()), "actor": actor, "type": "choose_input",
                             "data": {"source_id": source["id"], "index": 0, "reason": "Provided copies have identical content"}}, expected_revision=latest["revision"])
    # Drain runnable jobs in bounded batches; waiting/deferred jobs never block.
    while True:
        claims = store.claim_ready(actor, limit=max_workers)
        if not claims:
            if any(j["status"] == "ready" and j["owner"] == actor for j in store.load()["jobs"]):
                continue
            break
        by_id = {claim["id"]: claim for claim in claims}
        def completed(outcome):
            store.finish(by_id[outcome["job_id"]], outcome)
        batch = collect_many(claims, output_root, max_workers=max_workers, on_result=completed)
        outcomes.extend(batch)
    return {"outcomes": outcomes, "view": migration_view(store.load(), actor)}
