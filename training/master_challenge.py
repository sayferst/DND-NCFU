"""Run a fresh, separately versioned challenge suite after Gemma training."""

import argparse
import hashlib
import json
import re
from pathlib import Path

from training.evaluate_master import compare_pairs
from training.master_corpus import POLICY, messages, pack, verify
from training.master_corpus_registration import examples as registrations

SOURCE = Path(__file__).with_name("master_challenge_cases.jsonl")
NEW_REGISTRATIONS = (
    (
        "registry",
        "moon-catchment",
        "Лунный водосбор",
        "Леван",
        "Дежурный гидротехник",
        "сине-серая куртка с желтыми стежками",
        "установить источник утечки воды",
        "Саламандра",
        "пятнистая спина и короткий хвост",
        "ползёт к сырым щелям под водосбором",
        "Клапан",
        "медная заслонка",
        "изогнутый язычок под двумя винтами",
        "перекрывать воду",
        "Дощечка с оттиском",
        "щербатая набивная табличка",
        "две полосы у изображения башни",
    ),
    (
        "registry",
        "alder-workshop",
        "Ольховый сарай",
        "Тимея",
        "Резчица лодок",
        "светлые брови и закопчённые рукава",
        "обучить смену до начала весеннего паводка",
        "Ёж",
        "белые кончики игл и короткая морда",
        "ищет жуков среди ольховых щепок",
        "Струбцина",
        "деревянный зажим",
        "потёртая резьба и широкая колодка",
        "удерживать доски",
        "Деревянная печать",
        "круглый штемпель",
        "на краю видна цифра и резной лист",
    ),
    (
        "registry",
        "choral-crypt",
        "Хоровая крипта",
        "Ишар",
        "Смотритель нот",
        "зелёные заплаты на длинном плаще",
        "найти пропавшую партию хора для поминального концерта",
        "Летучая мышь",
        "бледные перепонки и маленький вырез на ухе",
        "ищет тихую балку для ночёвки",
        "Камертон",
        "стальная вилка для настройки",
        "ножка с круглым медным набалдашником",
        "сверять высоту нот",
        "Нотный обрывок",
        "клочок бумаги",
        "вместо нот три точки, сверху фиолетовая черта",
    ),
)


def normalize(value):
    return " ".join(re.findall(r"\w+", value.casefold().replace("ё", "е")))


def trigrams(value):
    words = value.split()
    return set(zip(words, words[1:], words[2:], strict=False)) if len(words) >= 8 else set()


def make_cases(train_root):
    manifest, initial = verify(train_root)
    answers = {normalize(row["player_message"]) for rows in initial.values() for row in rows}
    groups = {row["group_id"] for rows in initial.values() for row in rows}
    old_phrases = [trigrams(value) for value in answers]
    parts = {"story": [], "registry": list(registrations(POLICY, NEW_REGISTRATIONS))}
    for line in SOURCE.read_text(encoding="utf-8").splitlines():
        family, case, topic, scene, player, outcome, axis, required, forbidden = json.loads(line)
        rules = {"require": required, "forbid": forbidden}
        for pattern in (*required, *forbidden):
            re.compile(pattern, re.I)
        parts["story"].append(
            {
                "sample_id": f"challenge-{family}-{case}",
                "group_id": f"challenge-{family}",
                "topic": topic,
                "public_context": {"location": "Текущая сцена", "scene": scene},
                "engine_receipt": {"summary": outcome, "source": "authored_diagnostic"},
                "length_hint": "Один законченный ход, длина по смыслу",
                "player_message": player,
                "diagnostics": {axis: rules},
            }
        )
    ids = set()
    for rows in parts.values():
        for row in rows:
            player = normalize(row["player_message"])
            if player in answers or row["group_id"] in groups or row["sample_id"] in ids:
                raise ValueError("Challenge duplicates an existing group, input or case")
            chunks = trigrams(player)
            if chunks and any(
                len(chunks & previous) / len(chunks | previous) >= 0.8 for previous in old_phrases
            ):
                raise ValueError(
                    "Challenge input is too similar to an earlier evaluation or training input"
                )
            answers.add(player)
            ids.add(row["sample_id"])
            row["messages_sha256"] = hashlib.sha256(pack(messages(row)).encode()).hexdigest()
    return manifest["sha256"], parts


def run(config, trained_run, output):
    import torch
    from peft import PeftModel, prepare_model_for_kbit_training
    from transformers import (
        AutoTokenizer,
        BitsAndBytesConfig,
        Gemma4UnifiedForConditionalGeneration,
    )

    from training.model_profiles import validate_local

    validate_local(config)
    train = json.loads((trained_run / "training-manifest.json").read_text(encoding="utf-8"))
    adapter = trained_run / "adapter_model.safetensors"
    if hashlib.sha256(adapter.read_bytes()).hexdigest() != train["adapter_sha256"]:
        raise ValueError("Selected adapter differs from the trained artifact")
    recorded_config = train["config"]
    for key in ("revision", "model_sha256", "dataset_sha256"):
        if config[key] != recorded_config[key]:
            raise ValueError(f"Training provenance differs: {key}")
    original, parts = make_cases(Path(config["dataset"]))
    if original != config["dataset_sha256"]:
        raise ValueError("Training dataset fingerprint differs")
    suite_sha = hashlib.sha256(pack(parts).encode()).hexdigest()
    output.mkdir(parents=True, exist_ok=False)
    tokenizer = AutoTokenizer.from_pretrained(config["model_path"], local_files_only=True)
    base = Gemma4UnifiedForConditionalGeneration.from_pretrained(
        config["model_path"],
        local_files_only=True,
        trust_remote_code=False,
        dtype=torch.bfloat16,
        device_map={"": 0},
        quantization_config=BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_compute_dtype=torch.bfloat16,
            bnb_4bit_use_double_quant=config.get("double_quant", False),
        ),
    )
    base = prepare_model_for_kbit_training(base, use_gradient_checkpointing=False)
    base.get_input_embeddings().to(torch.bfloat16)
    model = PeftModel.from_pretrained(base, trained_run, is_trainable=False)
    (output / "cases.json").write_text(pack(parts) + "\n", encoding="utf-8")
    result = {
        "test_suite_sha256": suite_sha,
        "training_dataset_sha256": original,
        "adapter_sha256": train["adapter_sha256"],
        "base_sha256": config["model_sha256"],
        "cases": {key: len(rows) for key, rows in parts.items()},
        "training_examples_reused": 0,
        "decode": "greedy NF4 with the same frozen weights, with and without the chosen adapter",
    }
    (output / "provenance.json").write_text(pack(result) + "\n", encoding="utf-8")
    result["scores"] = compare_pairs(
        model, tokenizer, parts, output / "pairs.jsonl", suite_sha, batch_size=4
    )
    (output / "comparison.json").write_text(pack(result) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--configuration", type=Path, required=True)
    parser.add_argument("--run", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    config = json.loads(args.configuration.read_text(encoding="utf-8"))
    if args.check:
        digest, parts = make_cases(Path(config["dataset"]))
        print(
            pack(
                {"training_dataset_sha256": digest, "cases": {k: len(v) for k, v in parts.items()}}
            )
        )
    else:
        if args.run is None or args.output is None:
            parser.error("--run and --output are required for inference")
        print(pack(run(config, args.run, args.output)))


if __name__ == "__main__":
    main()
