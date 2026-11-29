import pytest

from rpg_vkr.domain.document_grounding import validate_document_possession


@pytest.mark.parametrize("text", [
    "В кармане вашего плаща ощущается тяжесть зашифрованного списка артефактов.",
    "Вы достаете из внутреннего кармана куртки помятый лист бумаги.",
    "В вашей сумке лежит письмо.",
    "В вашем кармане находится свиток."
])
def test_unregistered_document_rejected(text):
    with pytest.raises(ValueError):
        validate_document_possession(
            text, "Меч ×1; Щит ×1; Бинт ×2"
        )


@pytest.mark.parametrize("text,inventory", [
    ("В вашем кармане находится свиток.", "Свиток с печатями ×1"),
    ("В кармане Вариана лежит письмо.", "Меч ×1"),
    ("На прилавке лежит свиток.", "Меч ×1"),
    ("В вашем кармане нет списка.", "Меч ×1"),
])
def test_valid_document_description(text, inventory):
    validate_document_possession(text, inventory)


def test_other_list_does_not_confirm_artifact_list():
    with pytest.raises(ValueError):
        validate_document_possession(
            "В вашем кармане лежит список артефактов.",
            "Список покупок ×1"
        )
