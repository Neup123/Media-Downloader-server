"""Plain-text choice descriptor for a cooperating, owner-controlled source."""


def interactive_choice(payload):
    if not isinstance(payload, dict) or set(payload) != {"prompt", "choices"}:
        return None
    prompt, choices = payload["prompt"], payload["choices"]
    if (not _visible_text(prompt, 240) or not isinstance(choices, list)
            or not 2 <= len(choices) <= 6
            or not all(_visible_text(choice, 80) for choice in choices)
            or len(set(choices)) != len(choices)):
        return None
    return {"prompt": prompt, "choices": choices.copy()}


def _visible_text(value, limit):
    return (type(value) is str and 1 <= len(value) <= limit
            and value.isprintable() and bool(value.strip()))


def valid_choice_answer(answer, count):
    return isinstance(answer, str) and len(answer) == 1 and "1" <= answer <= str(count)
