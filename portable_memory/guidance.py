"""Progressive conversation prompts; no account access, user consent or uploads.

The host presents notices and questions and records actual answers through the
migration store. Generating this view never means a notice was shown or accepted.
"""
import copy

from .migration import (answers_for_actor, effective_scope, journey_basis, migration_view,
                        participant_role, participants_ready, participants_question, raw_answers_for_actor,
                        role_question, shown_for_actor, validate_migration)
from .destinations import destination_missing
from .model import digest, require


def _question(key, title, why, options, suffix=""):
    return {"id": "journey:" + key + suffix, "answer_key": key,
            "title": title, "why": why, "options": options}


def _locations_known(source):
    locations = source.get("locations", [])
    return bool(locations) and all(location["kind"] != "unknown" for location in locations)


def journey_view(state, actor=None):
    validate_migration(state)
    actor = actor or state["coordinator"]
    require(actor in state["actors"], "Unknown actor")
    base = migration_view(state, actor)
    answers = answers_for_actor(state, actor)
    selected = [s for s in state["sources"] if s["selected"]]
    if actor != state["coordinator"]:
        owned = {j["source_id"] for j in state["jobs"] if j["owner"] == actor}
        selected = [s for s in selected if s["id"] in owned]
    participants = state.get("participants", [{"actor": state["coordinator"], "role": "main"}])
    role = participant_role(state, actor)
    mode = role
    role_key = digest({"actor": actor, "participants": participants})[:16]
    roles = {
        "single_sender": "Я — единственный агент-отправитель. Помогу выбрать доступные мне материалы, проверю их и подготовлю итоговый комплект. У одного агента может быть несколько источников: аккаунт, проекты, папки на компьютере и в облаке.",
        "main": "Я — главный агент-отправитель. Другие агенты-отправители подготовят свои части; я объединю полученные материалы, проверю повторы и противоречия и подготовлю итоговый комплект. Доступа к другим аккаунтам это не даёт: передайте готовые части сюда либо укажите общую папку, которую я смогу прочитать.",
        "contributor": "Я — вспомогательный агент-отправитель. Помогу выбрать и проверить только доступные мне данные, затем подготовлю часть для главного агента-отправителя. Итоговый комплект и общий профиль подготовит он после получения согласованных частей.",
        "worker": "Обрабатываю назначенные материалы; диалог ведёт агент-отправитель."
    }
    role_confirmed = mode in {"single_sender", "main", "contributor"}
    roster_confirmed = participants_ready(state, actor)
    unconfirmed = {k: copy.deepcopy(v) for k, v in raw_answers_for_actor(state, actor).items() if k not in answers}
    if mode == "unknown" or role_confirmed and not roster_confirmed:
        item = role_question(state, actor) if mode == "unknown" else participants_question(state, actor)
        pending = item if item["id"] in shown_for_actor(state, actor) else None
        question = None if pending else item
        return {**base, "coordinator": state["coordinator"], "role": mode,
                "role_confirmed": role_confirmed, "participants_confirmed": roster_confirmed,
                "known_choices": copy.deepcopy(answers), "unconfirmed_choices": unconfirmed,
                "notices": [], "source_locations": [], "automatic_actions": [],
                "question": question, "awaiting_answer": pending, "export_choices_ready": False,
                "effective_scope": effective_scope(answers), "scope_version": answers.get("scope_version", 1),
                "participants": copy.deepcopy(participants),
                "next_action": {"action": "await_answer", "question_id": item["id"]} if pending else {"action": "ask", "question": item},
                "curation_ready": False, "journey_basis": journey_basis(state, actor), "prepare_obsidian": False,
                "preparation_mode": None, "export_command": None, "recommendation": None,
                "semantic_review_required": True, "native_memory_applied": False}
    notices = [{"id": "journey:role:" + role_key, "kind": "role", "message": roles[mode]}]
    location_map = [{"source_id": s["id"], "label": s["label"], "interfaces": copy.deepcopy(s["surfaces"]),
                     "locations": copy.deepcopy(s.get("locations", [])), "inventory_checked": _locations_known(s)}
                    for s in selected]
    if any(surface["interface"] in {"desktop", "cli"} for s in selected for surface in s["surfaces"]):
        notices.append({"id": "journey:locations:" + digest(location_map)[:16], "kind": "source_locations", "message":
            "Веб- и настольная версии одного аккаунта могут использовать общую историю. Её учту один раз; дополнительные файлы на компьютере и в облаке — отдельно. Покажу, какие материалы удалось прочитать, какие недоступны и какие ещё не проверены."})
    if not answers.get("scope"):
        notices.append({"id": "journey:start", "kind": "start_offer", "message":
            "Предлагаю начать перенос вашего контекста. Покажу доступные источники, помогу выбрать состав переноса и перед созданием итоговых файлов покажу найденное на проверку."})
    notices.append({"id": "journey:history-export", "kind": "history_export", "message":
        "Из бесед переносим контекст, а не сами чаты: сведения о вас, ваши предпочтения, правила работы и важное о ваших задачах из доступных бесед. Навык не скачивает всю историю аккаунта. Если нужны исходные чаты, отдельно запросите архив в настройках ChatGPT или Claude, пока доступ к аккаунту есть. Сохраните архив у себя и передайте в этот чат нужные беседы или файлы из него."})
    # A common export prepares both file sets; it does not select or connect a receiver.
    target = answers.get("recipient", "both")
    dual_output = target in {"both", "gigaagent"}
    if mode == "contributor":
        notices.append({"id": "journey:preparation:contribution", "kind": "preparation", "message":
            "Подготовлю переносимый пакет моей части: выбранные сведения, доступные оригиналы и отчёт проверки. Его нужно передать главному агенту-отправителю. Финальные файлы для ГигаАгента сейчас не создаю."})
    elif target == "both":
        notices.append({"id": "journey:preparation:both", "kind": "preparation", "message":
            "Подготовлю полный архив client-memory-export-full.zip и два файла для ГигаАгента: client-memory-export.md и import-instruction.md. Получателя можно выбрать при импорте: ГигаАгенту нужны два MD-файла, ГигаАгенту Про — полный ZIP."})
    elif target == "gigaagent":
        notices.append({"id": "journey:target:gigaagent", "kind": "target", "message":
            "Для ГигаАгента подготовлю отдельно профиль client-memory-export.md и инструкцию import-instruction.md. Полный ZIP выбранного контекста сохраню для вас. Работы, навыки и исходные беседы останутся в вашем архиве; полезные факты из них включу в профиль после проверки."})
    elif target == "gigaagent_pro":
        notices.append({"id": "journey:target:gigaagent_pro", "kind": "target", "message":
            "Для ГигаАгента Про (Ouroboros) подготовлю выгрузку с вашими данными. Прикрепите её в чат Ouroboros и запустите Amberkeep: carry memory. Отдельный NEXT_STEPS.md для этого не требуется."})
    questions = []
    if not effective_scope(answers):
        questions.append(_question("scope", "Какие материалы переносим?", "Помогу выбрать профиль, правила, полезные работы и навыки, прежде чем что-либо упаковывать.", [
            {"label": "Профиль и предпочтения", "value": "profile"},
            {"label": "Инструкции и правила", "value": "rules"},
            {"label": "Полезные работы и исходные файлы", "value": "works"},
            {"label": "Готовые и новые навыки", "value": "skills"}]))
        questions[-1].update(multiple=True, proposed=["profile", "rules", "works", "skills"], scope_version=2,
                             proposal_is_consent=False)
    if not selected:
        questions.append(_question("sources", "Какие беседы, проекты и файлы включить?", "Проверьте список доступных источников и добавьте пропущенное. Уже названные материалы повторно перечислять не нужно.", []))
    unchecked_desktop = [s for s in selected if not _locations_known(s) and any(
        surface["interface"] in {"desktop", "cli"} for surface in s["surfaces"])]
    if unchecked_desktop:
        questions.append(_question("source_locations", "Из настольного приложения переносим только историю аккаунта или также файлы на компьютере и в облаке?", "Уточню только неизвестные места: " + ", ".join(s["label"] for s in unchecked_desktop) + ". Уже названные папки и источники использую без повторного вопроса.",
                                   ["Только история аккаунта", "Добавить локальные папки", "Добавить облачные файлы", "Указать и локальные, и облачные файлы"],
                                   ":" + digest([{ "id": s["id"], "locations": s.get("locations", []) } for s in unchecked_desktop])[:16]))
    scope = effective_scope(answers)
    if set(scope) & {"works", "skills"} and "skill_packaging" not in answers:
        questions.append(_question("skill_packaging", "Показать подборку полезных работ и навыков?", "Найду полезные работы и готовые навыки в доступных материалах. Создание новых навыков согласуем отдельно по каждому кандидату; от него можно отказаться и сохранить сами работы.", [
            {"label": "Да, покажи подборку", "value": "accept"},
            {"label": "Без подборки — сохранить уже выбранное", "value": "decline"},
            {"label": "Вернуться позже", "value": "later"}], ":" + digest(scope)[:12]))
    curation = state.get("curation", {}).get(actor)
    basis = journey_basis(state, actor)
    current_curation = curation if curation and curation.get("basis") == basis else None
    curation_needed = bool(set(scope) & {"works", "skills"} and answers.get("skill_packaging") == "accept")
    curation_ready = not curation_needed or bool(current_curation and current_curation.get("shown_evidence") and
        (current_curation["outcome"] != "candidates" or current_curation.get("selection")))
    destination_gaps = destination_missing(answers.get("destination"))
    if destination_gaps:
        questions.append(_question("destination", "Где сохранить результат?", "Выберите удобный способ забрать готовые файлы. Для папки на компьютере уточню путь; для облака — хранилище и папку, затем проверю доступ.", [
            {"label": "Файлами в чате", "value": {"kind": "upload", "label": "Скачать из текущего чата"}},
            {"label": "На компьютере — укажите папку", "kind": "folder"},
            {"label": "В моём облаке — Google Диск, Яндекс Диск, Mail, OneDrive или другое", "kind": "drive"}], ":" + digest({"scope": scope, "destination": answers.get("destination")})[:12]))
        if "destination" in answers:
            questions[-1].update(title="Уточните место сохранения готовых файлов", missing_fields=destination_gaps,
                why="Способ сохранения уже выбран. Осталось указать: " + ", ".join({"path": "путь к папке на компьютере", "provider": "облачное хранилище", "folder": "папку или её идентификатор"}.get(k, k) for k in destination_gaps) + ".")
        questions[-1]["optional_settings"] = [{"answer_key": "prepare_obsidian", "default": False,
            "label": "Дополнительно подготовить связанные Markdown-заметки для Obsidian внутри полного ZIP"}]
    format_invalid = (dual_output and answers.get("save_format") not in {None, "markdown"}) or (
        not dual_output and answers.get("save_format") not in {None, "portable_bundle"})
    if format_invalid:
        options = [{"label": "Два Markdown-файла для ГигаАгента и полный ZIP для меня", "value": "markdown"}] if dual_output else [
            {"label": "Подготовить полный ZIP выбранного контекста", "value": "portable_bundle"}]
        questions.append(_question("save_format", "Подготовить стандартный комплект для этого маршрута?", "Ранее выбран другой формат. Проверенный маршрут для ГигаАгента Про готовит полный ZIP; заметки входят в него. Отдельные MD можно подготовить вручную, но такой результат не будет объявлен завершённым экспортом этого маршрута." if not dual_output else "ГигаАгент принимает два MD; полный ZIP останется у вас. Подтвердите этот комплект вместо ранее выбранного формата.", options, ":" + (target or "unknown")))
    # Source questions and partial-delivery choices still use the shared job state.
    legacy = base["question"] or base["awaiting_answer"]
    if legacy and legacy["id"] not in {"scope", "sources", "destination"}:
        questions.append(legacy)
    if mode == "worker":
        questions, notices = [], []
    # Curation is an action, not another interview. Do not skip directly from
    # accepting the offer to a destination question without a shown result.
    if not curation_ready:
        questions = [q for q in questions if q.get("answer_key") not in {"destination", "save_format"}]
    shown = set(shown_for_actor(state, actor))
    pending = next((q for q in questions if q["id"] in shown), None)
    question = None if pending else (questions[0] if questions else None)
    offer_resolved = not (set(scope) & {"works", "skills"}) or "skill_packaging" in answers
    ready = bool(role_confirmed and roster_confirmed and scope and selected and not unchecked_desktop and
                 not destination_gaps and offer_resolved and curation_ready and not format_invalid)
    if not curation_ready and (not questions or questions[0].get("answer_key") not in {"scope", "sources", "source_locations"}):
        question = pending = None
        action = ("discover_works" if not current_curation else "show_shortlist" if not current_curation.get("shown_evidence")
                  else "select_works")
        next_action = {"action": action, "basis": basis, "shortlist": copy.deepcopy(current_curation)}
    elif pending:
        next_action = {"action": "await_answer", "question_id": pending["id"]}
    elif question:
        next_action = {"action": "ask", "question": question}
    elif base["automatic_actions"]:
        next_action = base["automatic_actions"][0]
    else:
        next_action = {"action": "review_source" if mode == "contributor" else "review_combined_profile"}
    prepare_obsidian = answers.get("prepare_obsidian", answers.get("obsidian", {}).get("choice") in {"existing", "create"}
                                   or answers.get("save_format") == "obsidian_vault")
    return {**base, "coordinator": state["coordinator"], "role": mode,
            "role_confirmed": role_confirmed, "participants_confirmed": roster_confirmed,
            "known_choices": copy.deepcopy(answers), "unconfirmed_choices": unconfirmed,
            "notices": [n for n in notices if n["id"] not in shown],
            "source_locations": location_map,
            "question": question, "awaiting_answer": pending, "export_choices_ready": ready,
            "effective_scope": scope, "scope_version": answers.get("scope_version", 1),
            "participants": copy.deepcopy(participants), "next_action": next_action,
            "curation_ready": curation_ready, "journey_basis": basis, "prepare_obsidian": prepare_obsidian,
            "preparation_mode": "contribution" if mode == "contributor" else target,
            "export_command": "contribution-export" if mode == "contributor" else "workflow-export",
            "recommendation": "client-memory-export.md" if dual_output else "Перенос памяти/",
            "semantic_review_required": True, "native_memory_applied": False}


def validate_journey_ready(state, actor=None):
    """Validate choice stages only; source, semantic and delivery checks remain mandatory."""
    view = journey_view(state, actor)
    require(view["export_choices_ready"], "Confirm the sender role, participating agents, sources, current selection, shortlist and destination before export")
    return view


def render_journey_view(view):
    lines = [n["message"] for n in view["notices"]]
    lines += [view["summary"]]
    if view["question"]:
        question = view["question"]
        lines += ["", question["title"], question["why"]]
        for option in question["options"]:
            lines.append("- " + (option["label"] if isinstance(option, dict) else option))
    elif view["awaiting_answer"]:
        if view["awaiting_answer"].get("answer_key") in {"role_choice", "participating_agents", "scope"}:
            lines += ["", "Жду вашего ответа. К выбору и обработке материалов пока не перехожу."]
        else:
            lines += ["", "Жду ответа на предыдущий вопрос; согласованные доступные материалы можно обрабатывать дальше."]
    elif view.get("next_action", {}).get("action") in {"discover_works", "show_shortlist", "select_works"}:
        action = view["next_action"]
        if action["action"] == "discover_works":
            lines += ["", "Следующее действие агента: прочитать доступные выбранные материалы, найти полезные работы и навыки, сверить кандидатов с источниками и подготовить подборку. Если источники недоступны или кандидатов нет, показать это явно. Переход к выбору места сохранения пока закрыт."]
        else:
            result = action["shortlist"]
            lines += ["", "Подборка полезных работ и навыков"]
            for candidate in result["candidates"]:
                lines += [f"- {candidate['title']}: {candidate['result']} Почему сохранить: {candidate['reason']}",
                          "  Источники: " + "; ".join(r["locator"] for r in candidate["source_refs"])]
            if not result["candidates"]:
                lines.append(result["reason"])
            elif action["action"] == "select_works":
                lines.append("Сохраните выбор пользователя по каждому кандидату: оставить, исключить или отложить. Новые навыки выбираются отдельно от работ и готовых навыков.")
    return "\n\n".join(lines) + "\n"
