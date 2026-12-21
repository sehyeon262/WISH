"""외부 API 없이 WISH의 실제 임베딩 모델과 합성 질문으로 점수 하한을 정한다.

ai/에서 python benchmarks/rag_calibration.py --model <로컬 모델 디렉터리> --output <새 CSV 경로>
모델은 jhgan/ko-sroberta-multitask 8fca7c9c98c26599be0e14b9916b11a756a26f19를 사용했다.
"""
import argparse
import csv
import os
import sys
import tempfile
from pathlib import Path

from rag_cases import cases


def prepare(model_dir, work):
    model_dir = model_dir.resolve(strict=True)
    if not (model_dir / "model.safetensors").is_file():
        raise ValueError("Expected a local ko-sroberta-multitask snapshot")
    os.environ.update(
        HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
        CUDA_VISIBLE_DEVICES="", GMS_KEY="", GMS_ANTHROPIC_BASE_URL="https://wish.invalid/v1",
        OMP_NUM_THREADS="2", MKL_NUM_THREADS="2", TOKENIZERS_PARALLELISM="false",
        DIALOGUE_EMBEDDING_WARMUP="false", DIALOGUE_CHAT_MODEL="claude-haiku-4-5-20251001",
    )
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.services.dialogue import embedder, vector_store

    embedder.MODEL_NAME = str(model_dir)
    vector_store.VECTOR_STORE_BASE = Path(work) / "vectors"
    return vector_store.dialogue_vector_store


def seed(store, profile, memories):
    store.add_session(profile, 1, "YEONGCHEOL", [
        {"question_text": "무슨 이야기를 해 줄래?", "choice_text": text, "npc_response": "그랬구나!"}
        for text in memories
    ])


def calibrate(store):
    memories, questions = cases("calibration")
    seed(store, 1, memories)
    ranked = []
    for question, target in questions:
        matches = store.search(1, question, top_k=3)
        if len(matches) != 3:
            raise RuntimeError("Check local model and FAISS")
        ranked.append((target, [(memories.index(m["user_input"]), m["score"]) for m in matches]))
    rows = []
    for step in range(17):
        threshold = step / 20
        picks = [(target, [i for i, score in group if score >= threshold]) for target, group in ranked]
        rows.append({
            "threshold": threshold,
            "hits": sum(target in ids for target, ids in picks),
            "new_topic_empty": sum(not ids for target, ids in picks if target is None),
            "selected": sum(len(ids) for _, ids in picks),
        })
    # 최대한 기존 검색 성공 건수를 지키고, 표본이 작은 점을 고려해 한 칸의 여유를 둔다.
    best = max(i for i, row in enumerate(rows) if row["hits"] == rows[0]["hits"])
    return rows, rows[max(0, best - 1)]["threshold"]


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--model", required=True, type=Path)
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as work:
        rows, chosen = calibrate(prepare(args.model, work))
    with args.output.open("x", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print("Selected threshold:", chosen)


if __name__ == "__main__":
    main()
