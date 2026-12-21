"""태극 1장 API 실험의 응답과 자산 로드 횟수를 검증한 뒤 summary.csv를 작성한다.

python benchmarks/taegeuk1_report.py <raw.json이 들어 있는 폴더>
"""
import argparse
import csv
import json
import math
from pathlib import Path
from statistics import fmean, median


MODES = {
    "score": ("uncached", "lazy", "before", "after", "selective"),
    "camera": ("before", "after", "selective"),
}
STAGES = ("start", "first", "total")


def expected_reads(route, mode, repeats):
    initial = 9 if mode in ("before", "after") else 0
    first = initial or int(route == "score")
    total = first + repeats if mode == "uncached" else first
    prototype = int(mode in ("after", "selective"))
    used = prototype or int(route == "camera")
    return {
        "lstm": (initial, first, total),
        "template": (initial, first, total),
        "prototype": (prototype, used, used),
        "stgcn": (0, 0, 0),
    }


def validate(samples):
    groups = {(r, m): {} for r, modes in MODES.items() for m in modes}
    responses = {}
    lengths = set()
    if not isinstance(samples, list) or not samples:
        raise ValueError("Expected a nonempty list of measurements")
    for row in samples:
        route, mode, run = row["route"], row["mode"], row["round"]
        key = (route, mode)
        label = f"{route}/{mode}/{run}"
        if key not in groups or type(run) is not int or run < 1 or run in groups[key]:
            raise ValueError(f"{label}: unexpected or duplicate round")
        response = row["response"]
        if not isinstance(response, dict) or not response or responses.setdefault(route, response) != response:
            raise ValueError(f"{label}: missing or different API response")
        times = row["repeat_ms"]
        if not isinstance(times, list) or len(times) < 10:
            raise ValueError(f"{label}: expected at least ten repeated requests")
        lengths.add(len(times))
        for value in (row["startup_ms"], row["first_ms"], row["rss_ready_mib"], row["peak_mib"], *times):
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{label}: invalid time or memory reading")
        for asset, expected in expected_reads(route, mode, len(times)).items():
            actual = tuple(row[f"reads_{stage}"][asset] for stage in STAGES)
            if any(type(count) is not int for count in actual) or actual != expected:
                raise ValueError(f"{label}: {asset} reads {actual}, expected {expected}")
        groups[key][run] = row
    if len(lengths) != 1:
        raise ValueError("Different repeat counts")
    rounds = set(range(1, max(map(len, groups.values())) + 1))
    for key, group in groups.items():
        if group.keys() != rounds:
            raise ValueError(f"{key}: missing or nonconsecutive rounds")
    return groups


def summarize(route, mode, group):
    times = sorted(t for row in group.values() for t in row["repeat_ms"])
    result = {
        "route": route, "mode": mode, "rounds": len(group), "repeat_n": len(times),
        "startup_median_ms": median(row["startup_ms"] for row in group.values()),
        "first_median_ms": median(row["first_ms"] for row in group.values()),
        "repeat_mean_ms": fmean(times), "repeat_p95_ms": times[math.ceil(len(times) * 0.95) - 1],
        "rss_ready_median_mib": median(row["rss_ready_mib"] for row in group.values()),
        "peak_max_mib": max(row["peak_mib"] for row in group.values()),
    }
    # 누적 로드 횟수는 모든 회차에서 동일함을 검증했다. 프로세스 한 개의 횟수를 표기한다.
    for asset in ("lstm", "prototype"):
        for stage in STAGES:
            result[f"{asset}_{stage}"] = group[1][f"reads_{stage}"][asset]
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    directory = cli.parse_args().directory
    try:
        groups = validate(json.loads((directory / "raw.json").read_text(encoding="utf-8-sig")))
        rows = [summarize(route, mode, group) for (route, mode), group in groups.items()]
        with (directory / "summary.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        cli.error(str(exc))
    print("route  mode       runs    n  startup   first   mean    p95    RSS   peak  LSTM  proto")
    for row in rows:
        print("{route:6} {mode:10} {rounds:4} {repeat_n:4} {startup_median_ms:8.2f} {first_median_ms:7.2f}"
              " {repeat_mean_ms:6.2f} {repeat_p95_ms:6.2f} {rss_ready_median_mib:6.1f} {peak_max_mib:6.1f}"
              "  {lstm_start}/{lstm_first}/{lstm_total}  {prototype_start}/{prototype_first}/{prototype_total}"
              .format(**row))


if __name__ == "__main__":
    main()
