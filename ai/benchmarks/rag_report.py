"""로컬 RAG 실험의 samples.csv를 검증하고 같은 폴더에 summary.csv를 만든다.

품질은 첫 회차의 고유 질문만, 시간은 모든 회차의 요청을 집계한다.
simulated_usd_per_1000은 대리 토큰 100만 개당 1달러를 가정한 입력 비용이다.
실제 Claude 토큰 수, 계약 단가, 응답 비용을 측정하지 않는다.
"""
import argparse
import csv
import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from statistics import fmean

MODES = ("all", "top3", "budget")
QIDS = range(36)
MEMORY_BYTES_LIMIT = 1600


@dataclass(frozen=True)
class Sample:
    expected: int
    selected: tuple[int, ...]
    candidates: tuple[int, ...]
    scores: tuple[float, ...]
    body_bytes: int
    memory_bytes: int
    proxy_tokens: int
    elapsed_ms: float = field(compare=False)  # 반복 측정에서 시간만 달라질 수 있다.


def require(ok, message):
    if not ok:
        raise ValueError(message)


def load_samples(path):
    groups = defaultdict(dict)
    answers = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        for row in reader:
            try:
                size, mode = int(row["size"]), row["mode"]
                run, qid = int(row["round"]), int(row["qid"])
                expected = int(row["expected"])
                raw = row["selected"].strip()
                selected = tuple(map(int, raw.split(","))) if raw else ()
                candidates = tuple(map(int, row["candidates"].split(","))) if row["candidates"] else ()
                scores = tuple(map(float, row["scores"].split(","))) if row["scores"] else ()
                sample = Sample(expected, selected, candidates, scores, int(row["body_bytes"]), int(row["memory_bytes"]),
                                int(row["proxy_tokens"]), float(row["elapsed_ms"]))
                require(size in (12, 100) and mode in MODES, "invalid size or mode")
                require(run >= 1 and qid in QIDS, "invalid round or qid")
                require(-1 <= expected < size and answers.setdefault(qid, expected) == expected,
                        "invalid or inconsistent expected index")
                require(len(set(selected)) == len(selected) and all(0 <= i < size for i in selected),
                        "duplicate or invalid selected index")
                if mode == "all":
                    require(len(selected) == size and not candidates and not scores, "invalid full context")
                else:
                    require(len(candidates) == len(scores) == 3 and all(math.isfinite(s) for s in scores),
                            "missing retrieval result")
                    require(len(selected) <= 3, "more than three selected memories")
                if mode == "budget":
                    require(sample.memory_bytes <= MEMORY_BYTES_LIMIT, "memory budget exceeded")
                require(sample.body_bytes > 0 and 0 <= sample.memory_bytes <= sample.body_bytes
                        and sample.proxy_tokens > 0, "invalid byte or token count")
                require(math.isfinite(sample.elapsed_ms) and sample.elapsed_ms >= 0, "invalid elapsed_ms")
                group = groups[size, mode, run]
                require(qid not in group, "duplicate sample")
                group[qid] = sample
            except (KeyError, AttributeError, TypeError, ValueError) as exc:
                raise ValueError(f"{path.name} line {reader.line_num}: {exc}") from exc

    require(set(answers) == set(QIDS), "expected qids 0..35")
    require(sum(i == -1 for i in answers.values()) == 12, "expected 24 answerable and 12 new topics")
    require(sum(answers[i] >= 0 for i in QIDS if i % 2 == 0) == 12, "expected 12 easy and 12 hard")
    sizes = sorted({size for size, _, _ in groups})
    require(sizes == [12, 100], "expected both corpus sizes")
    runs = sorted({run for _, _, run in groups})
    require(runs == list(range(1, len(runs) + 1)), "rounds must start at 1 and be consecutive")
    for size in sizes:
        for run in runs:
            for mode in MODES:
                group = groups[size, mode, run]
                require(group.keys() == set(QIDS), f"{size}/{mode}/{run}: incomplete question set")
                require(group == groups[size, mode, 1], f"{size}/{mode}/{run}: non-deterministic results")
            for qid in QIDS:
                budget = groups[size, "budget", run][qid]
                top3 = groups[size, "top3", run][qid]
                require(top3.selected == top3.candidates == budget.candidates and top3.scores == budget.scores,
                        f"{size}/{run}/{qid}: retrieval differed")
                require(set(budget.selected).issubset(top3.selected), f"{size}/{run}/{qid}: unexpected memory")
    return groups, sizes, runs


def summarize(groups, size, mode, runs):
    first = groups[size, mode, 1]
    hits = [qid for qid, item in first.items() if item.expected in item.selected]
    sent = sum(len(item.selected) for item in first.values())
    empty = sum(item.expected == -1 and not item.selected for item in first.values())
    times = sorted(groups[size, mode, run][qid].elapsed_ms for run in runs for qid in QIDS)
    tokens = fmean(item.proxy_tokens for item in first.values())
    return {
        "size": size, "mode": mode, "queries": len(first), "rounds": len(runs), "samples": len(times),
        "hits": len(hits), "easy_hits": sum(i % 2 == 0 for i in hits), "hard_hits": sum(i % 2 for i in hits),
        "new_topic_empty": empty, "selected_total": sent,
        "precision": round(len(hits) / sent, 6) if sent else "",
        "mean_body_bytes": round(fmean(item.body_bytes for item in first.values()), 6),
        "mean_memory_bytes": round(fmean(item.memory_bytes for item in first.values()), 6),
        "mean_proxy_tokens": round(tokens, 6),
        "simulated_usd_per_1000": round(tokens * 1000 / 1_000_000, 9),
        "mean_ms": round(fmean(times), 6), "p95_ms": times[math.ceil(len(times) * 0.95) - 1],
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    folder = cli.parse_args().directory
    try:
        groups, sizes, runs = load_samples(folder / "samples.csv")
        rows = [summarize(groups, size, mode, runs) for size in sizes for mode in MODES]
        with (folder / "summary.csv").open("w", encoding="utf-8", newline="") as out:
            writer = csv.DictWriter(out, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
    except (OSError, ValueError, csv.Error) as exc:
        cli.error(str(exc))
    print("First round quality. Simulated USD per 1000 assumes $1 per 1M proxy input tokens.")
    print("size mode    hit    easy   hard    empty   sent  precision    body B   memory B   tokens   sim USD   n    mean/p95 ms")
    for row in rows:
        print("{size:4} {mode:6} {hits:2}/24  {easy_hits:2}/12  {hard_hits:2}/12   {new_topic_empty:2}/12"
              "  {selected_total:5}  {precision!s:>9}  {mean_body_bytes:8.1f}  {mean_memory_bytes:9.1f}"
              "  {mean_proxy_tokens:7.1f}  {simulated_usd_per_1000:8.5f} {samples:4}"
              "  {mean_ms:7.3f}/{p95_ms:.3f}".format(**row))


if __name__ == "__main__":
    main()
