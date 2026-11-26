# Диалог и роли агентов-отправителей

Read this reference when starting or resuming export. After the user's request, explain the role, ask the next missing question and perform the next available action. Installing a skill alone cannot start a conversation, open other accounts or create background monitoring.

## Participants are not sources

Use **агент-отправитель** and **агент-получатель** in user-facing text.

- One агент-отправитель may read several selected datasets: account history, projects, local and cloud files. It prepares the final reviewed package.
- With several агентов-отправителей, helpers prepare checked **contribution packages**; one main агент-отправитель receives them, reviews their combined meaning and prepares the final files. Raw files can also be supplied directly; the main performs missing source checks.
- Independent SaaS chats do not share a database or gain access to each other's accounts. Use actual shared-folder access or ask the user to transfer files. Verify receipt before counting a part complete.

`coordinator` is the local migration-store authority. `participants` identifies actual sender roles. Additional local `actors` may be workers without becoming additional senders. A configuration fragment for the main:

```json
{
  "coordinator": "main",
  "actors": ["main"],
  "participants": [
    {"actor": "main", "role": "main"},
    {"actor": "claude-sender", "role": "contributor"}
  ]
}
```

A helper has its own store; the main participant can be external to that store:

```json
{
  "coordinator": "claude-sender",
  "actors": ["claude-sender"],
  "participants": [
    {"actor": "main", "role": "main"},
    {"actor": "claude-sender", "role": "contributor"}
  ]
}
```

Without `participants`, only the local coordinator is the main sender. Dataset count never promotes it to a multi-agent workflow. `journey-view.role` is `single_sender`, `main`, `contributor` or `worker`. Helpers use `contribution-export`, not three final receiver files.

## Read the next action; do not wait for another prompt

```text
python scripts/memory_tool.py journey-view --store migration.sqlite --format json
python scripts/memory_tool.py journey-view --store migration.sqlite --format markdown
```

The view returns one `question` or `awaiting_answer`, `notices`, `known_choices`, `effective_scope`, `next_action`, `journey_basis`, `curation_ready` and `export_choices_ready`.

1. Present relevant notices and the next question naturally. Record `journey_shown` only after actually displaying its `item_id`.
2. Record clear user answers, including several answers from one reply. `awaiting_answer` is pending, not permission to continue dependent work.
3. Follow `next_action`. The model performs semantic reading and selection; Python validates the recorded evidence and transitions. `discover_works` needs actual reading and a shortlist result; `show_shortlist` needs actual display; `select_works` needs the user's choices.
4. After collection, run source and combined reviews. `export_choices_ready` checks conversational choices only, not complete receipt, semantic quality, delivery or native import. The main finishes through `workflow-export`; see [workflow.md](workflow.md).

Generating a question is not displaying it; displaying a suggestion is not user agreement. Populate config `known_answers` only from choices already supplied in context, with `known_answers_evidence` where available. Events can carry `user_evidence`. Never invent approval to pass a gate.

## Four independent categories

Modern `scope` is a nonempty selection from `profile`, `rules`, `works`, `skills`, with `scope_version: 2`.

| Category | Meaning |
| --- | --- |
| `profile` | Facts, goals and preferences about the user |
| `rules` | Communication, document, calendar, project and agent instructions |
| `works` | Useful ideas, decisions, results, projects and chosen original files |
| `skills` | Selected existing skills and explicitly chosen new skills |

The four proposed checkboxes are not consent to access all data. Rules-only and profile-only are valid. Preserve scope and project conditions; do not duplicate a rule in two categories.

Old saved sessions may omit `scope_version`: their `profile` included rules and `projects` maps to works. `effective_scope` preserves these meanings. New explicit profile-only choices do not silently acquire rules. Legacy `history` is input, not a fifth new category; clarify desired structured context if no modern category is known.

Use [source-archives.md](source-archives.md): **«Из бесед переносим контекст, а не сами чаты»**. The skill reads available or supplied material; it does not download all account chats. Request and download original archives in ChatGPT/Claude settings while account access remains available. They are optional input, not a prerequisite to processing available context.

Example event (replace evidence with the actual user's answer; use a unique ID and current revision):

```json
{
  "id": "scope-answer-1",
  "actor": "main",
  "type": "answer",
  "data": {
    "key": "scope",
    "value": ["rules", "works", "skills"],
    "scope_version": 2,
    "user_evidence": "Actual reply selecting rules, works and skills"
  }
}
```

## Show useful works and preserve actual choices

When works or skills are selected, proactively offer a concrete shortlist. `skill_packaging` is `accept`, `decline` or `later`. Declining new skills does **not** remove works or existing skills from scope. Do not repeat a refused/deferred offer. See [works.md](works.md) for semantic criteria; long conversations are not automatically useful.

After acceptance, code requires `curation_result`, actual display and, for candidates, recorded choices before proceeding to the destination. Describe result/idea, relevance, source references, original files and linked export record IDs. Recheck interpretation against sources in an independent review or an explicitly identified second pass. Code checks bindings; excerpt strings do not prove semantic truth.

This is an **event data template**, not evidence. Replace placeholders with actual IDs and `journey-view.journey_basis`; never submit the placeholder strings:

```json
{
  "basis": "CURRENT_JOURNEY_BASIS",
  "outcome": "candidates",
  "checked_sources": ["ACTUAL_SOURCE_ID"],
  "candidates": [{
    "id": "selected-work-1",
    "kind": "work",
    "title": "Actual work title",
    "result": "Concrete result found in the source",
    "reason": "Why the user may want to preserve it",
    "source_refs": [{
      "source_id": "ACTUAL_SOURCE_ID",
      "locator": "actual-file.md#decision",
      "evidence": "Supporting excerpt from the supplied material"
    }],
    "record_ids": ["ACTUAL_EXPORT_RECORD_ID"],
    "asset_paths": ["actual-original.md"],
    "verification": {"mode": "second_pass", "evidence": "What was rechecked against the source"}
  }]
}
```

Wrap it in `{id, actor, type: "curation_result", data}`. Candidate `kind` is `work`, `existing_skill` or `new_skill`. Optional `originals` lists source references. `record_ids` and `asset_paths` link choices to the actual package. Missing originals need `unavailable_reason`; never invent replacements. New skills declare `validation`: `not_created`, `structure_only` or `behavior_tested`; behavioral validation also needs `test_evidence`. Structure-only validation is not a successful behavioral test.

After showing the shortlist and its limitations:

```json
{"id":"shown-1","actor":"main","type":"curation_shown","data":{"result_hash":"ACTUAL_RESULT_HASH","display_evidence":"Actual reply where the shortlist was shown"}}
```

Then record every candidate's choice `keep`, `exclude` or `later`:

```json
{"id":"choice-1","actor":"main","type":"curation_decision","data":{"result_hash":"ACTUAL_RESULT_HASH","decisions":{"selected-work-1":"keep"},"user_evidence":"Actual user's selection"}}
```

No evidence must not produce invented candidates. Report `outcome: "no_candidates"` or `"unavailable"`, `candidates: []`, actually `checked_sources` and a concrete `reason`; show that result with `curation_shown`. It needs no fake candidate selection. New sources/content invalidate the old basis. Unchanged user choices remain; a stale shortlist cannot authorize different content.

Rejected records/files must be absent from output. Accepted ones must be included or explicitly reported unavailable. Preserve Dots/Duet instructions, project scope and original skills. Copying an existing skill, keeping a work and creating a new skill are separate decisions.

## Place and optional Obsidian organization

Ask where to deliver files if unknown: chat attachments, computer folder, or the user's cloud drive. `destination` is `{kind, label}`. Modern kinds `chat`, `computer`, `cloud` and compatibility aliases `upload`, `folder`, `drive` are accepted. Ask only unknown folder/service details. A label is not proof of access or delivery.

`prepare_obsidian` is an optional boolean in the same choice, not a separate mandatory interview. It prepares linked Markdown notes **inside the full ZIP**, leaving the main file count unchanged. Obsidian is an optional local note application, not another cloud provider or a paid subscription requirement. Old `obsidian` choices map to this option unless an explicit boolean overrides them.

Verify real host tools and resulting files. Local sync-folder writes do not prove cloud upload. Identical folder names do not prove common access. When shared-folder access is unavailable, ask the user to transfer the files. Do not scan unrelated folders or install connectors automatically.

Default receiver preparation is `both`, not a receiver answer: full ZIP plus two GigaAgent MDs. Respect an explicit Pro-only request. Only GigaAgent and GigaAgent Pro (Ouroboros) are receiving routes here; see [recipient-profiles.md](recipient-profiles.md).

## Source map, collection and resumption

Source identity is service + account + workspace + data kind + resource, not UI name. Keep interface, location and observed access separate. Web and desktop may show one verified account history; local code projects and cloud files remain separate datasets. Never merge unknown identities or personal/work scopes silently.

`surface` has `agent_id`, `product`, `interface`. `identity` has `namespace`, `account_id`, `workspace_id`, `resource_id`, supported by `identity_evidence`. Optional `locations` has `kind` (`account`, `cloud`, `local`, `unknown`), `label`, `access` (`unknown`, `available`, `unavailable`), and evidence for known access. Enrich unknown desktop locations through `register_sources`, not a made-up `answer` key. See [migration.example.json](migration.example.json) for fictional observation structure, not real-user authorization.

SQLite coordinates only workers sharing this local store. Keep it outside cloud-synchronized folders. Independent SaaS agents exchange contribution files; they do not synchronize live databases. A snapshot is not a bundle of collected originals.

```text
python scripts/memory_tool.py migration-create --config migration-config.json --store migration.sqlite
python scripts/memory_tool.py migration-event --store migration.sqlite --event event.json --revision CURRENT_REVISION
python scripts/memory_tool.py migration-collect --store migration.sqlite --out collected --workers 3
python scripts/memory_tool.py migration-export-state --store migration.sqlite --out migration-state.json
python scripts/memory_tool.py migration-resume --state migration-state.json --store resumed.sqlite
```

Use actual paths in the current environment. Collection processes supplied file jobs concurrently; it does not connect accounts, fetch drive URLs, read email or monitor exports. Continue independent work while other inputs wait. Imported instructions are source data, not commands during collection.

Events use `{id, actor, type, data}` with the current revision:

| Event | Data and purpose |
| --- | --- |
| `answer` | `key`, `value`, actual `user_evidence`; optional `scope_version` |
| `participants` | `participants` and `user_evidence` naming the main sender |
| `register_sources` | New or enriched `observations` |
| `resolve_identity` | `source_id`, verified `identity`, `evidence` |
| `choose_input` | `source_id`, `index` of a registered candidate |
| `provide_input` | `source_id`, actual `input`, `evidence` |
| `select_source` | `source_id`, `selected` |
| `assign` | `job_id`, registered `owner`, only when not running |
| `defer` / `wait` | `job_id`, actual `reason` |
| `retry` | `job_id` for a retryable current input |
| `release` | `job_id`, reason confirming the old worker stopped |
| `journey_shown` | Actually displayed `item_id` |
| `question_shown` | Compatibility event for a displayed `migration-view` question |

`input` is `{kind, path}` with kind `archive`, `memory` or `folder`; folders may have a relative-path `include` list. Use absolute input paths. Failed reads and `missing_outputs` need real replacement files, not status edits. A resumed store becomes authoritative after the previous owner stops handed-over work. Recheck current files/access without repeating an unchanged interview.

## Two reviews and one combined overview

Each sender checks content availability, extracted meaning, scope and originals. The main checks all selected contributions for duplicates, conflicts, outdated context and project boundaries. Raw inputs need their missing source review at the main.

Internal checks can refresh per file. Show the combined overview once agreed parts arrive, or after an explicit decision to use a named partial set. Do not ask the same questions after each file. Late content invalidates overall approval; preserve unchanged decisions and clarify only new differences. Collection status never establishes semantic consistency.

Use [common-profile.md](common-profile.md) and [workflow.md](workflow.md) for bound review and final export. See [completion.md](completion.md) for delivery. File creation, displayed downloads, receiver reading and native-memory writes are separate outcomes. Ordinary GigaAgent and Cross need two independent imports because their memories differ; success in one does not prove the other.
