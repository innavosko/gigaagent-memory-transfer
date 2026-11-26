"""Explicit synthetic conversation evidence for end-to-end journey fixtures."""
import copy
import json


def with_user_choices(config, *, mode="single_sender"):
    config = copy.deepcopy(config)
    config["role_choice"] = {
        "mode": mode,
        "user_text": "Fictional user explicitly chooses this sender role: " + mode,
        "evidence": "synthetic:role-message",
    }
    config["known_answers_evidence"] = {
        key: {"user_text": "Fictional user chooses " + key + ": " + json.dumps(value),
              "evidence": "synthetic:choice-message:" + key}
        for key, value in config.get("known_answers", {}).items()
    }
    return config
