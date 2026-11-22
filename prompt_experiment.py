"""
prompt_experiment.py

목적: 프롬프트 버전(p1, p2 …)을 "개발셋"에서 같은 조건으로 비교한다.
      평가셋(batch_evaluate.py 가 쓰는 30건)은 절대 사용하지 않는다.

흐름:
  1. 개발셋 25건 (정답 있음 15 + 정답 없음 10) 준비   ← common.split_expiration_sets
  2. 프롬프트 버전마다 같은 계약서로 LLM 호출          [LLM]
  3. 같은 기준으로 채점                                [PY]
  4. 버전별 요약 비교 → 더 나은 버전을 batch_evaluate 에 적용

과다 추출 지표 (이번 개선의 핵심):
  over_extracted = 정답 문장을 통째로 포함하지만, 예측이 정답보다 20% 넘게 긴 경우
  → "맞는 조항을 찾았지만 불필요한 문장까지 가져온" 상황을 직접 센다.

실행 (API 비용 발생, 25건 × 버전 수 만큼 호출):
  python prompt_experiment.py                  → p1, p2 모두
  python prompt_experiment.py --prompts p2     → p2 만
  중간에 멈춰도 다시 실행하면 이어서 진행한다.
"""

from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI, AuthenticationError
import argparse
import csv

from common import (
    MODEL, load_cuad, split_expiration_sets, parse_json_object,
    verify_evidence, exact_match, best_f1, normalize_answer,
)
from prompts import EXPIRATION_PROMPTS

folder = Path(__file__).parent
load_dotenv(folder / ".env")

OUTPUT = folder / "prompt_experiment_results.csv"
OVER_EXTRACTION_RATIO = 1.2   # 예측이 정답보다 20% 넘게 길면 과다 추출

FIELDNAMES = [
    "prompt", "contract", "has_answer", "ground_truth", "prediction",
    "exact_match", "token_f1", "over_extracted", "length_ratio",
    "negative_correct", "evidence_verified", "input_tokens", "output_tokens",
]


def over_extraction(prediction, golds):
    """정답을 통째로 포함하면서 정답보다 많이 긴지 확인한다.
    반환: (과다 추출 여부, 길이 비율). 정답을 포함하지 않으면 (False, 비율)."""
    pred = normalize_answer(prediction)
    best_ratio = ""

    for g in golds:
        gold = normalize_answer(g)
        if not gold:
            continue
        ratio = len(pred.split()) / len(gold.split())
        if gold in pred:
            return ratio > OVER_EXTRACTION_RATIO, round(ratio, 2)
        best_ratio = round(ratio, 2)

    return False, best_ratio


def load_previous():
    """이미 끝난 (프롬프트, 계약서) 조합은 다시 호출하지 않는다."""
    done = {}
    if OUTPUT.exists():
        with open(OUTPUT, "r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                done[(row["prompt"], row["contract"])] = row
    return done


def save(results):
    with open(OUTPUT, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(results.values())


def is_true(value):
    return str(value).strip().lower() == "true"


def summarize(results, prompt_names, dev):
    print("\n===== 개발셋 프롬프트 비교 =====")
    print(f"개발셋 {len(dev)}건 (평가셋과 겹치지 않음)\n")

    header = f"{'지표':<22}" + "".join(f"{p:>12}" for p in prompt_names)
    print(header)
    print("-" * len(header))

    def rows_for(p):
        return [results[(p, s["contract"])] for s in dev if (p, s["contract"]) in results]

    def line(label, fn):
        cells = []
        for p in prompt_names:
            rows = rows_for(p)
            cells.append(fn(rows) if rows else "-")
        print(f"{label:<22}" + "".join(f"{c:>12}" for c in cells))

    def pos(rows):
        return [r for r in rows if is_true(r["has_answer"])]

    def neg(rows):
        return [r for r in rows if not is_true(r["has_answer"])]

    def ratio(a, b):
        return f"{a}/{b}" if b else "-"

    line("완료 건수", lambda rows: str(len(rows)))
    line("[정답 있음] Exact Match", lambda rows: ratio(
        sum(is_true(r["exact_match"]) for r in pos(rows)), len(pos(rows))))
    line("[정답 있음] 평균 F1", lambda rows: f"{sum(float(r['token_f1']) for r in pos(rows)) / len(pos(rows)):.3f}" if pos(rows) else "-")
    line("[정답 있음] 과다 추출", lambda rows: ratio(
        sum(is_true(r["over_extracted"]) for r in pos(rows)), len(pos(rows))))
    line("[정답 있음] 누락", lambda rows: ratio(
        sum(not normalize_answer(r["prediction"]) for r in pos(rows)), len(pos(rows))))
    line("[정답 없음] 정확 판정", lambda rows: ratio(
        sum(is_true(r["negative_correct"]) for r in neg(rows)), len(neg(rows))))

    def evidence(rows):
        checked = [r for r in rows if str(r["evidence_verified"]) != ""]
        return ratio(sum(is_true(r["evidence_verified"]) for r in checked), len(checked))

    line("근거 원문 일치", evidence)
    line("출력 토큰 합계", lambda rows: f"{sum(int(r['output_tokens']) for r in rows):,}")

    print("\n해석 시 주의: 개발셋 25건의 1회 실행 결과입니다. 차이가 1~2건이면 우연일 수 있습니다.")
    print("새 버전이 과다 추출을 줄이면서 누락·정답 없음 판정을 악화시키지 않았는지 함께 보세요.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--prompts", nargs="+", default=list(EXPIRATION_PROMPTS),
                        choices=list(EXPIRATION_PROMPTS))
    args = parser.parse_args()

    dev = split_expiration_sets(load_cuad())["dev"]
    results = load_previous()
    client = OpenAI()
    failed = 0

    for prompt_name in args.prompts:
        instructions = EXPIRATION_PROMPTS[prompt_name]
        print(f"\n===== 프롬프트 {prompt_name} =====")

        for sample in dev:
            key = (prompt_name, sample["contract"])
            if key in results:
                continue

            print("분석 중:", sample["contract"][:70])

            try:
                response = client.responses.create(
                    model=MODEL,
                    instructions=instructions,
                    input=("다음 계약서에서 Expiration Date 관련 조항을 "
                           "찾아 JSON으로 반환하세요.\n\n" + sample["context"]),
                    text={"format": {"type": "json_object"}},
                )
                answer = str(parse_json_object(response.output_text).get("answer") or "")
            except AuthenticationError:
                # API 키 문제는 다시 시도해도 계속 실패하므로 즉시 중단한다.
                print("\n[중단] API 키 인증 실패 (401)."
                      "\n.env 의 OPENAI_API_KEY 를 확인하고 api_connection_test.py 로 먼저 점검하세요.")
                return
            except Exception as e:
                failed += 1
                print("  오류:", type(e).__name__, e, "→ 다음 실행 때 재시도")
                continue

            golds = sample["answers"]
            has_prediction = bool(normalize_answer(answer))

            if golds:
                over, length_ratio = over_extraction(answer, golds)
                row_scores = {
                    "exact_match": exact_match(answer, golds),
                    "token_f1": round(best_f1(answer, golds), 4),
                    "over_extracted": over,
                    "length_ratio": length_ratio,
                    "negative_correct": "",
                }
            else:
                row_scores = {
                    "exact_match": "", "token_f1": "",
                    "over_extracted": "", "length_ratio": "",
                    "negative_correct": not has_prediction,
                }

            usage = response.usage
            results[key] = {
                "prompt": prompt_name,
                "contract": sample["contract"],
                "has_answer": bool(golds),
                "ground_truth": " | ".join(golds),
                "prediction": answer,
                **row_scores,
                "evidence_verified": verify_evidence(answer, sample["context"]) if has_prediction else "",
                "input_tokens": usage.input_tokens if usage else 0,
                "output_tokens": usage.output_tokens if usage else 0,
            }
            save(results)   # 1건마다 저장 → 중간에 멈춰도 이어서 실행 가능

    summarize(results, args.prompts, dev)

    if failed:
        print(f"\n이번 실행에서 {failed}건 실패. 다시 실행하면 실패한 건만 재시도합니다.")
    print("결과 저장:", OUTPUT)


if __name__ == "__main__":
    main()
