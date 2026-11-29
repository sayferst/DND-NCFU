"""Conservative validation of physical document possession."""

import re


DOCUMENTS = {
    "artifact_list": r"\bспис(?:ок|к[а-я]*)\s+артефакт",
    "list": r"\bспис(?:ок|к[а-я]*)\b",
    "scroll": r"\bсвит(?:ок|к[а-я]*)\b",
    "letter": r"\bписьм[а-я]*\b",
    "note": r"\bзаписк[а-я]*\b",
    "map": r"\bкарт[а-я]*\b",
    "paper": r"\bлист[а-я]*\s+бумаг[а-я]*\b",
}

POSSESSION = re.compile(
    r"\b(?:"
    r"(?:в|из)\s+ваш[а-я]*\s+(?:карман|сумк|рюкзак)[а-я]*"
    r"|(?:в|из)\s+карман[а-я]*\s+ваш[а-я]*"
    r"|вы\s+(?:достаете|вынимаете)\s+из\s+"
    r"(?:(?:внутренн|нагрудн|боков)[а-я]*\s+)?"
    r"(?:карман|сумк|рюкзак)[а-я]*"
    r")\b"
)


def validate_document_possession(text, inventory):
    text = text.casefold().replace("ё", "е")
    inventory = inventory.casefold().replace("ё", "е")

    for sentence in re.split(r"[.!?\n]+", text):
        match = POSSESSION.search(sentence)
        if not match:
            continue

        claim = sentence[match.end():]

        if re.search(r"\b(?:нет|отсутствует|не обнаруживаете)\b", claim):
            continue

        for kind, pattern in DOCUMENTS.items():
            if not re.search(pattern, claim):
                continue

            if kind == "list" and re.search(
                DOCUMENTS["artifact_list"], claim
            ):
                continue

            if not re.search(pattern, inventory):
                raise ValueError(
                    "Неподтвержденный документ у героя: " + kind
                    + ". Используй фактический инвентарь."
                )
