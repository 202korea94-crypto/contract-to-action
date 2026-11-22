
from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI, AuthenticationError
import csv

from common import (
    MODEL, MAX_CHARS, DEV_CONTRACTS,
    load_cuad, split_expiration_sets, parse_json_object,
    verify_evidence, exact_match, best_f1, normalize_answer,
)
from prompts import EXPIRATION_PROMPTS

# ===== 1. 기본 설정 =====
folder = Path(__file__).parent
load_dotenv(folder / ".env")

client = OpenAI()

# 처음에는 3으로 테스트하고, 성공하면 30으로 변경
MAX_NEW_CALLS = 30

# [수정] 사용할 프롬프트 버전 (prompts.py 참고).
# 개발셋(prompt_experiment.py)에서 더 나은 버전을 확인한 뒤에만 바꾼다.
PROMPT_NAME = "p2"
INSTRUCTIONS = EXPIRATION_PROMPTS[PROMPT_NAME]

# [수정] 결과 파일 이름에 프롬프트 버전을 넣는다.
# 버전이 다른 결과가 한 파일에 섞이지 않게 하고, 어떤 프롬프트의 점수인지 바로 알기 위함.
output_path = folder / f"batch_results_test_{PROMPT_NAME}.csv"

# ===== 2. 평가셋 준비 =====
# [수정] 평가셋 선정을 common.split_expiration_sets 로 옮겼다.
# 개발셋과 평가셋을 한 곳에서 나눠야 두 집합이 겹치지 않음을 보장할 수 있다.
# 선정 기준은 이전과 같다: 15,000자 이하, 개발용 계약서 제외, 앞에서부터 15+15건.
# 주의: 이 결과는 "짧은 계약서에서의 성능"으로 해석해야 한다.
sets = split_expiration_sets(load_cuad())
samples = sets["test"]
eligible = sets["eligible"]

positive = [s for s in samples if s["answers"]]
negative = [s for s in samples if not s["answers"]]

print("사용 프롬프트:", PROMPT_NAME)
print("제외한 개발용 계약서:", len(DEV_CONTRACTS), "+ 개발셋 보충분")
print("선정된 정답 있음:", len(positive))
print("선정된 정답 없음:", len(negative))

if not samples:
    raise ValueError("평가할 계약서를 찾지 못했습니다.")


# ===== 3. 이전 결과 불러오기 =====
results = {}

if output_path.exists():
    with open(
        output_path,
        "r",
        encoding="utf-8-sig",
        newline=""
    ) as f:
        for row in csv.DictReader(f):
            results[row["contract"]] = row

print("기존 완료된 계약서:", len(results))


# ===== 4. LLM 분석 =====
fieldnames = [
    "contract",
    "has_answer",
    "ground_truth",
    "prediction",
    "exact_match",
    "token_f1",
    "negative_correct",
    "evidence_verified",
    "input_tokens",
    "output_tokens"
]


def save_results():
    with open(
        output_path,
        "w",
        newline="",
        encoding="utf-8-sig"
    ) as f:
        writer = csv.DictWriter(
            f,
            fieldnames=fieldnames
        )
        writer.writeheader()
        writer.writerows(results.values())


new_calls = 0
failed = []

for sample in samples:
    title = sample["contract"]

    # 이미 분석한 계약서면 건너뛰기
    if title in results:
        continue

    if new_calls >= MAX_NEW_CALLS:
        break

    new_calls += 1
    print("\n분석 중:", title)

    try:
        response = client.responses.create(
            model=MODEL,
            instructions=INSTRUCTIONS,
            input=(
                "다음 계약서에서 Expiration Date "
                "관련 조항을 찾아 JSON으로 반환하세요.\n\n"
                + sample["context"]
            ),
            text={
                "format": {
                    "type": "json_object"
                }
            }
        )

        prediction = parse_json_object(response.output_text)
        answer = str(prediction.get("answer") or "")
        golds = sample["answers"]
        has_prediction = bool(normalize_answer(answer))

        # 정답 있는 계약서
        if golds:
            exact = exact_match(answer, golds)
            f1 = round(best_f1(answer, golds), 4)
            negative_correct = ""

        # 정답 없는 계약서: 아무것도 추출하지 않아야 정답
        else:
            exact = ""
            f1 = ""
            negative_correct = not has_prediction

        # [수정] 근거 검증은 "무언가를 추출했을 때"만 의미가 있다.
        # 기존에는 정답 없는 계약서에서 빈 답(=정답)을 내도 False 로 기록되어
        # 근거 검증 통과율이 실제보다 낮게 보였다. 추출이 없으면 빈칸으로 둔다.
        evidence_verified = (
            verify_evidence(answer, sample["context"])
            if has_prediction else ""
        )

        usage = response.usage
        input_tokens = usage.input_tokens if usage else 0
        output_tokens = usage.output_tokens if usage else 0

        results[title] = {
            "contract": title,
            "has_answer": bool(golds),
            "ground_truth": " | ".join(golds),
            "prediction": answer,
            "exact_match": exact,
            "token_f1": f1,
            "negative_correct": negative_correct,
            "evidence_verified": evidence_verified,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens
        }

        # 계약서 1건 완료할 때마다 저장
        save_results()

        print("정답 존재:", bool(golds))
        print("AI 추출:", answer[:150])
        print("Token F1:", f1)
        print("입력 토큰:", input_tokens)
        print("출력 토큰:", output_tokens)

    except AuthenticationError:
        # API 키 문제는 다시 시도해도 계속 실패하므로 즉시 중단한다.
        raise SystemExit(
            "\n[중단] API 키 인증 실패 (401). "
            ".env 의 OPENAI_API_KEY 를 확인하고 api_connection_test.py 로 먼저 점검하세요."
        )

    except Exception as e:
        failed.append(title)
        print("오류 발생:", type(e).__name__, str(e))
        print("이 계약서는 다음 실행 때 재시도합니다.")


# ===== 5. 평가 결과 요약 =====
def is_true(value):
    return str(value).lower() == "true"


evaluated = [
    results[s["contract"]]
    for s in samples
    if s["contract"] in results
]

positive_rows = [r for r in evaluated if is_true(r["has_answer"])]
negative_rows = [r for r in evaluated if not is_true(r["has_answer"])]

print("\n===== 최종 평가 =====")
print("완료:", len(evaluated), "/", len(samples))
print(f"평가 대상 범위: {MAX_CHARS:,}자 이하 계약서 (조건 충족 {eligible}건 중 앞에서부터 선정)")

if failed:
    print("이번 실행 실패:", len(failed), "건 → 다시 실행하면 재시도")

if positive_rows:
    avg_f1 = sum(
        float(r["token_f1"]) for r in positive_rows
    ) / len(positive_rows)

    exact_count = sum(is_true(r["exact_match"]) for r in positive_rows)

    # 정답이 있는데 아무것도 추출하지 않은 경우 (누락)
    missed = sum(
        not normalize_answer(r["prediction"]) for r in positive_rows
    )

    print("\n[정답 있는 계약서]", len(positive_rows), "건")
    print("Exact Match:", round(exact_count / len(positive_rows), 3))
    print("평균 Token F1:", round(avg_f1, 3))
    print("누락(추출 없음):", missed, "건")

if negative_rows:
    negative_correct_count = sum(
        is_true(r["negative_correct"]) for r in negative_rows
    )

    print("\n[정답 없는 계약서]", len(negative_rows), "건")
    print("정답 없음 판정 정확도:", round(
        negative_correct_count / len(negative_rows), 3
    ))
    print("오탐(없는데 추출):", len(negative_rows) - negative_correct_count, "건")

# [수정] 근거 검증률은 무언가를 추출한 경우만 분모로 삼는다.
checked = [r for r in evaluated if str(r["evidence_verified"]) != ""]
if checked:
    verified_count = sum(is_true(r["evidence_verified"]) for r in checked)
    print(
        "\n근거 원문 일치율 (추출한 건 기준):",
        f"{verified_count}/{len(checked)}"
    )

total_input = sum(int(r["input_tokens"]) for r in evaluated)
total_output = sum(int(r["output_tokens"]) for r in evaluated)

print("\n총 입력 토큰:", total_input)
print("총 출력 토큰:", total_output)
print("CSV 파일:", output_path)
