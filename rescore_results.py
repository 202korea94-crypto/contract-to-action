"""
rescore_results.py

목적: 이미 저장된 AI 추출 결과(CSV)를 API 호출 없이 common.py 의 현재 기준으로 다시 채점한다.

왜 필요한가?
- 채점 기준(정규화, 근거 검증)이 바뀔 때마다 API를 다시 호출하면 비용과 시간이 든다.
- AI의 답변(prediction)은 그대로 두고, 채점만 새로 하면 된다.
- 개발용 계약서(common.DEV_CONTRACTS)는 자동으로 제외한다.

실행:
  python rescore_results.py archive/batch_results_v2.csv
  → batch_results_v2_rescored.csv 생성
  → 이어서: python error_analysis.py --input batch_results_v2_rescored.csv
"""

from pathlib import Path
import argparse
import csv

from common import (
    DEV_CONTRACTS, load_cuad, get_expiration_qa,
    verify_evidence, exact_match, best_f1, normalize_answer,
)

folder = Path(__file__).parent

FIELDNAMES = [
    "contract", "has_answer", "ground_truth", "prediction",
    "exact_match", "token_f1", "negative_correct", "evidence_verified",
    "input_tokens", "output_tokens",
]


def is_true(value):
    return str(value).strip().lower() == "true"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input", help="다시 채점할 결과 CSV (prediction 열 필요)")
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        raise FileNotFoundError(f"파일이 없습니다: {input_path}")

    output_path = folder / f"{input_path.stem}_rescored.csv"

    with open(input_path, "r", encoding="utf-8-sig", newline="") as f:
        old_rows = list(csv.DictReader(f))

    # 정답과 원문은 CSV가 아니라 CUAD 원본에서 다시 가져온다.
    # (CSV의 ground_truth 는 " | " 로 합쳐 저장돼 있어 정확한 분리가 어렵고,
    #  근거 검증에는 계약서 원문이 필요하기 때문)
    dataset = load_cuad()
    cuad = {c["title"]: c for c in dataset["data"]}

    rows = []
    excluded = []
    missing = []

    for old in old_rows:
        title = old["contract"]

        if title.startswith(DEV_CONTRACTS):
            excluded.append(title)
            continue

        if title not in cuad:
            missing.append(title)
            continue

        context, golds = get_expiration_qa(cuad[title])
        prediction = old.get("prediction") or ""
        has_prediction = bool(normalize_answer(prediction))

        if golds:
            exact = exact_match(prediction, golds)
            f1 = round(best_f1(prediction, golds), 4)
            negative_correct = ""
        else:
            exact = ""
            f1 = ""
            negative_correct = not has_prediction

        rows.append({
            "contract": title,
            "has_answer": bool(golds),
            "ground_truth": " | ".join(golds),
            "prediction": prediction,
            "exact_match": exact,
            "token_f1": f1,
            "negative_correct": negative_correct,
            "evidence_verified": verify_evidence(prediction, context) if has_prediction else "",
            "input_tokens": old.get("input_tokens", 0) or 0,
            "output_tokens": old.get("output_tokens", 0) or 0,
        })

    with open(output_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)

    # ===== 요약 =====
    pos = [r for r in rows if r["has_answer"]]
    neg = [r for r in rows if not r["has_answer"]]
    extracted = [r for r in rows if r["evidence_verified"] != ""]

    print("===== 재채점 결과 =====")
    print("입력:", input_path.name, f"({len(old_rows)}건)")
    print("개발용 계약서 제외:", len(excluded), "건")
    if missing:
        print("CUAD에서 찾지 못해 제외:", len(missing), "건")
    print("채점 대상:", len(rows), "건")

    if pos:
        em = sum(r["exact_match"] for r in pos)
        avg_f1 = sum(r["token_f1"] for r in pos) / len(pos)
        missed = sum(not normalize_answer(r["prediction"]) for r in pos)
        print(f"\n[정답 있음] {len(pos)}건")
        print(f"  Exact Match : {em}/{len(pos)} = {em / len(pos):.3f}")
        print(f"  평균 Token F1: {avg_f1:.3f}")
        print(f"  누락(미추출): {missed}건")

    if neg:
        ok = sum(r["negative_correct"] for r in neg)
        print(f"\n[정답 없음] {len(neg)}건")
        print(f"  정답 없음 판정: {ok}/{len(neg)} = {ok / len(neg):.3f}")
        print(f"  오탐(없는데 추출): {len(neg) - ok}건")

    if extracted:
        ok = sum(r["evidence_verified"] for r in extracted)
        print(f"\n근거 원문 일치 (추출한 건 기준): {ok}/{len(extracted)}")

    tokens_in = sum(int(r["input_tokens"]) for r in rows)
    tokens_out = sum(int(r["output_tokens"]) for r in rows)
    print(f"\n토큰: 입력 {tokens_in:,} / 출력 {tokens_out:,}")
    print("저장:", output_path)


if __name__ == "__main__":
    main()
