"""Progressive conversation prompts; no account access, user consent or uploads.

The host presents notices and questions and records actual answers through the
migration store. Generating this view never means a notice was shown or accepted.
"""
import copy

from .migration import migration_view, validate_migration
from .model import digest, require


def _question(key, title, why, options, suffix=""):
    return {"id": "journey:" + key + suffix, "answer_key": key,
            "title": title, "why": why, "options": options}


def journey_view(state, actor=None):
    validate_migration(state)
    actor = actor or state["coordinator"]
    require(actor in state["actors"], "Unknown actor")
    base = migration_view(state, actor)
    answers = state["answers"]
    selected = [s for s in state["sources"] if s["selected"]]
    unresolved = any(s["identity_status"] != "verified" for s in selected)
    mode = "unresolved" if not selected or unresolved else "single_source" if len(selected) == 1 else "coordinator"
    role_key = digest({"coordinator": state["coordinator"], "sources": [
        {"id": s["id"], "identity_status": s["identity_status"]} for s in selected]})[:16]
    roles = {
        "single_source": "Источник один. Соберу доступный контекст здесь и покажу подготовленный профиль на проверку. Если останутся противоречия или пробелы, уточню только их.",
        "coordinator": "Я — агент-отправитель: соберу материалы выбранных источников и подготовлю общий профиль — сведения о вас, ваши предпочтения и правила работы. Передайте выбранные выгрузки бесед и файлы в этот чат. Самостоятельно объединять профили не нужно; запускать навык у каждого агента необязательно. После добавления материалов проверю общий профиль, сохранив ваши прежние решения.",
        "unresolved": "Помогу перенести ваш контекст. Сначала покажу доступные источники и помогу выбрать состав переноса. Если источников несколько, передайте выбранные материалы в этот чат — здесь подготовлю общий профиль и итоговые файлы."
    }
    notices = [{"id": "journey:role:" + role_key, "kind": "role", "message": roles[mode]}]
    location_map = [{"source_id": s["id"], "label": s["label"], "interfaces": copy.deepcopy(s["surfaces"]),
                     "locations": copy.deepcopy(s.get("locations", [])), "inventory_checked": "locations" in s}
                    for s in selected]
    if any(surface["interface"] in {"desktop", "cli"} for s in selected for surface in s["surfaces"]):
        notices.append({"id": "journey:locations:" + digest(location_map)[:16], "kind": "source_locations", "message":
            "Веб- и настольная версии одного аккаунта могут использовать общую историю. Её учту один раз; дополнительные файлы на компьютере и в облаке — отдельно. Покажу, какие материалы удалось прочитать, какие недоступны и какие ещё не проверены."})
    if not answers.get("scope"):
        notices.append({"id": "journey:start", "kind": "start_offer", "message":
            "Предлагаю начать перенос вашего контекста. Покажу доступные источники, помогу выбрать состав переноса и перед созданием итоговых файлов покажу найденное на проверку."})
    notices.append({"id": "journey:history-export", "kind": "history_export", "message":
        "Из бесед переносим контекст, а не сами чаты: сведения о вас, ваши предпочтения, правила работы и важное о ваших задачах из доступных бесед. Навык не скачивает всю историю аккаунта. Если нужны исходные чаты, отдельно запросите архив в настройках ChatGPT или Claude, пока доступ к аккаунту есть. Сохраните архив у себя и передайте в этот чат нужные беседы или файлы из него."})
    target = answers.get("recipient")
    if target == "gigaagent":
        notices.append({"id": "journey:target:gigaagent", "kind": "target", "message":
            "Для ГигаАгента подготовлю отдельно профиль client-memory-export.md и инструкцию import-instruction.md. Полный ZIP выбранного контекста сохраню для вас. Работы, навыки и исходные беседы останутся в вашем архиве; полезные факты из них включу в профиль после проверки."})
    elif target == "gigaagent_pro":
        notices.append({"id": "journey:target:gigaagent_pro", "kind": "target", "message":
            "Для ГигаАгента Про (Ouroboros) подготовлю выгрузку с вашими данными. Прикрепите её в чат Ouroboros и запустите Amberkeep: carry memory. Отдельный NEXT_STEPS.md для этого не требуется."})
    questions = []
    if "scope" not in answers:
        questions.append(_question("scope", "Какие материалы переносим?", "Помогу выбрать профиль, правила, полезные работы и навыки, прежде чем что-либо упаковывать.", [
            {"label": "Профиль и правила", "value": ["profile"]},
            {"label": "Профиль, важные работы и навыки", "value": ["profile", "projects", "skills"]},
            {"label": "Добавить исходные чаты из скачанного архива", "value": ["profile", "projects", "skills", "history"]}]))
    if not selected:
        questions.append(_question("sources", "Какие беседы, проекты и файлы включить?", "Проверьте список доступных источников и добавьте пропущенное. Уже названные материалы повторно перечислять не нужно.", []))
    unchecked_desktop = [s for s in selected if "locations" not in s and any(
        surface["interface"] in {"desktop", "cli"} for surface in s["surfaces"])]
    if unchecked_desktop:
        questions.append(_question("source_locations", "Из настольного приложения переносим только историю аккаунта или также файлы на компьютере и в облаке?", "Уточню только неизвестные места: " + ", ".join(s["label"] for s in unchecked_desktop) + ". Уже названные папки и источники использую без повторного вопроса.",
                                   ["Только история аккаунта", "Добавить локальные папки", "Добавить облачные файлы", "Указать и локальные, и облачные файлы"],
                                   ":" + digest([s["id"] for s in unchecked_desktop])[:16]))
    if "recipient" not in answers:
        questions.append(_question("recipient", "Кому передаём контекст?", "Под ваш выбор подготовлю файлы и инструкцию импорта.", [
            {"label": "ГигаАгент", "value": "gigaagent"},
            {"label": "ГигаАгент Про (Ouroboros)", "value": "gigaagent_pro"}]))
    scope = answers.get("scope", [])
    if scope and ("projects" in scope or "skills" in scope or "history" in scope) and "skill_packaging" not in answers:
        questions.append(_question("skill_packaging", "Показать полезные работы и предложить, что оформить в навык?", "Покажу короткую подборку: что сохранить как материалы, а что можно оформить в навык. Сначала согласуем кандидатов.", [
            {"label": "Да, покажи подборку", "value": "accept"},
            {"label": "Сохранить материалы без новых навыков", "value": "decline"},
            {"label": "Вернуться позже", "value": "later"}]))
    if "obsidian" not in answers:
        questions.append(_question("obsidian", "Пользуетесь Obsidian?", "Obsidian — приложение для заметок: в нём можно хранить материалы и связывать их между собой. Для переноса оно не обязательно — можно сохранить обычные файлы.", [
            {"label": "Да, есть хранилище", "value": {"choice": "existing"}},
            {"label": "Нет, хочу папку для Obsidian", "value": {"choice": "create"}},
            {"label": "Нет, обычные файлы", "value": {"choice": "skip"}},
            {"label": "Решить позже", "value": {"choice": "later"}}]))
    if "destination" not in answers:
        questions.append(_question("destination", "Где сохранить результат?", "Выберите удобный способ забрать готовые файлы. Для папки на компьютере уточню путь; для облака — хранилище и папку, затем проверю доступ.", [
            {"label": "Файлами в чате", "value": {"kind": "upload", "label": "Скачать из текущего чата"}},
            {"label": "На компьютере — укажите папку", "kind": "folder"},
            {"label": "В моём облаке — Google Диск, Яндекс Диск, Mail, OneDrive или другое", "kind": "drive"}]))
    format_invalid = target == "gigaagent" and answers.get("save_format") not in {None, "markdown"}
    if "save_format" not in answers or format_invalid:
        options = [{"label": "Два Markdown-файла для ГигаАгента и полный ZIP для меня", "value": "markdown"}] if target == "gigaagent" else [
            {"label": "Полный ZIP выбранного контекста", "value": "portable_bundle"},
            {"label": "Отдельные Markdown-файлы", "value": "markdown"}]
        if target != "gigaagent" and answers.get("obsidian", {}).get("choice") in {"existing", "create"}:
            options.append({"label": "Папка Markdown со связями для Obsidian", "value": "obsidian_vault"})
        questions.append(_question("save_format", "Как сохранить результат?", "Выберите формат готовых файлов. Полный выбранный контекст и доступные оригиналы сохраняются отдельно от профиля для ГигаАгента.", options, ":" + (target or "unknown")))
    # Source questions and partial-delivery choices still use the shared job state.
    legacy = base["question"] or base["awaiting_answer"]
    if legacy and legacy["id"] not in {"scope", "sources", "destination"}:
        questions.append(legacy)
    if actor != state["coordinator"]:
        questions, notices = [], []
    shown = set(state["shown_questions"])
    pending = next((q for q in questions if q["id"] in shown), None)
    question = None if pending else (questions[0] if questions else None)
    ready = bool(target and "scope" in answers and "destination" in answers and "save_format" in answers and not format_invalid)
    return {**base, "coordinator": state["coordinator"], "role": mode,
            "known_choices": copy.deepcopy(answers), "notices": [n for n in notices if n["id"] not in shown],
            "source_locations": location_map,
            "question": question, "awaiting_answer": pending, "export_choices_ready": ready,
            "recommendation": "client-memory-export.md" if target == "gigaagent" else "Перенос памяти/",
            "semantic_review_required": True, "native_memory_applied": False}


def render_journey_view(view):
    lines = [n["message"] for n in view["notices"]]
    lines += [view["summary"]]
    if view["question"]:
        question = view["question"]
        lines += ["", question["title"], question["why"]]
        for option in question["options"]:
            lines.append("- " + (option["label"] if isinstance(option, dict) else option))
    elif view["awaiting_answer"]:
        lines += ["", "Жду ответа на предыдущий вопрос; доступные материалы можно обрабатывать дальше."]
    return "\n\n".join(lines) + "\n"
