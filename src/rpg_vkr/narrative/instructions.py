"""Editable storyteller instructions, read as data for each new request."""

import hashlib
import sys
from pathlib import Path

from rpg_vkr.resources import RESOURCE_ROOT
from rpg_vkr.storage.slots import default_save_directory

PROMPTS = RESOURCE_ROOT / "prompts"
DEFAULT_PATH = PROMPTS / "master_system_prompt.txt"
LOCAL_PATH = (
    default_save_directory().parent / "prompts/master_system_prompt.local.txt"
    if getattr(sys, "frozen", False)
    else PROMPTS / "master_system_prompt.local.txt"
)
MAX_BYTES = 65536
MAX_CHARACTERS = 24000
DEFAULT_MASTER_REVISION = "e086863be0536e2542bedc24f0d2cae919d27716ba1a0515c04a056d761db593"
STORY_INSTRUCTIONS = (
    "Ты рассказчик текущего хода настольной игры. Сначала прямо ответь на вопрос или передай "
    "подтверждённый результат, затем добавь одну-две выразительные наблюдаемые детали. "
    "Говорят только присутствующие персонажи. Рассказ об обстановке не требует нового собеседника. "
    "Профессия героя принадлежит герою. Его действия, реплики, решения и чувства задаёт игрок. "
    "Улики, имена, сроки, тарифы и наличие товара используй только из подтверждённых данных. "
    "Если нужных сведений нет, естественно сохрани неизвестность. "
    "Осмотр не открывает тайных свойств, а взлом ещё не является осмотром содержимого. "
    "Сроки, владение, размещение вещей и состояния жив, без сознания, погиб сохрани точно. "
    "В подтверждённом бою передай установленную причину: уклонение, броню, магию или попадание. "
    "Числа и расчёты показываются отдельно. Вымышленную гибель и последствия описывай "
    "сдержанно и по исходу сцены. Неподтверждённое намерение остаётся попыткой. "
    "NPC отвечает со своей целью и доступными ему знаниями, не читая чужие мысли. "
    "Юмор строится на конкретной ситуации. Избегай повторов жестов, тяжёлых метафор и "
    "пустой панорамы. Соблюдай запрошенную длину и закончи ответ перед следующим выбором."
)


def load_instructions(*, default_path=None, local_path=None):
    default_path = DEFAULT_PATH if default_path is None else Path(default_path)
    local_path = LOCAL_PATH if local_path is None else Path(local_path)
    path = local_path if local_path.exists() else default_path
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("Файл инструкции слишком большой.")
        text = raw.decode("utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise ValueError("Не удалось прочитать инструкцию мастера в UTF-8: " + path.name) from error
    if not text.strip() or len(text) > MAX_CHARACTERS:
        raise ValueError("Инструкция мастера пуста или превышает 24000 символов.")
    if any(ord(c) < 32 and c not in "\n\r\t" for c in text):
        raise ValueError("В инструкции мастера есть недопустимые управляющие символы.")
    return text.replace("\r\n", "\n").strip()


def instruction_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_story_instructions():
    text = load_instructions()
    if instruction_hash(text) == DEFAULT_MASTER_REVISION:
        return STORY_INSTRUCTIONS
    return text
