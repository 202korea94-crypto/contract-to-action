
from pathlib import Path
import argparse
import csv
from collections import Counter

# 1. 결과 파일 읽기
folder = Path(__file__).parent

# 분석할 결과 파일을 --input 으로 지정한다.
#   python error_analysis.py --input batch_results_test_p1.csv
#   python error_analysis.py --input batch_results_v2_rescored.csv
parser = argparse.ArgumentParser()
parser.add_argument("--input", required=True,
                    help="batch_evaluate.py 또는 rescore_results.py 가 만든 CSV")
args = parser.parse_args()

input_path = Path(args.input)
output_path = folder / f"error_analysis_{input_path.stem}.csv"

if not input_path.exists():
    raise FileNotFoundError(
        f"{input_path} 이 없습니다. batch_evaluate.py 를 먼저 실행하거나 --input 을 확인하세요."
    )

with open(input_path, "r", encoding="utf-8-sig", newline="") as f:
    rows = list(csv.DictReader(f))


def is_true(value):
    return str(value).strip().lower() == "true"


# 2. 오류 유형 분류 함수
def classify_error(row):
    has_answer = is_true(row["has_answer"])
    prediction = row["prediction"].strip()

    # [수정] 가장 먼저 확인할 오류: 추출한 문장이 원문에 없음.
    # LLM 이 원문을 바꾸거나 지어냈을 가능성이 있으므로
    # 점수(F1)와 관계없이 최우선 검토 대상으로 분류한다.
    if prediction and str(row["evidence_verified"]) != "" \
            and not is_true(row["evidence_verified"]):
        return "원문 불일치 - 변형·생성 의심"

    # 정답이 없는 계약서
    if not has_answer:
        if prediction:
            return "오탐 - 조항이 없는데 추출"
        return "정상"

    # 정답이 있는 계약서
    if is_true(row["exact_match"]):
        return "정상"

    if not prediction:
        return "누락 - 조항이 있는데 미추출"

    # [수정] token_f1 이 비어 있어도 오류 없이 0으로 처리
    f1 = float(row["token_f1"] or 0)

    if f1 >= 0.8:
        return "높은 단어 중복 - 범위 검토 필요"

    if f1 >= 0.5:
        return "부분 일치 - 조항 선택 검토 필요"

    return "낮은 단어 중복 - 오추출 의심"


# 3. 오류 사례 추출
errors = []

for row in rows:
    error_type = classify_error(row)

    if error_type == "정상":
        continue

    errors.append({
        "contract": row["contract"],
        "error_type": error_type,
        "ground_truth": row["ground_truth"],
        "prediction": row["prediction"],
        "token_f1": row["token_f1"],
        "evidence_verified": row["evidence_verified"],
        # 사람이 직접 읽고 원인을 적는 칸 (예: 개정서 종료일 선택, 갱신 기간 혼동)
        "review_notes": ""
    })


# 4. 오류 유형별 건수 집계
counts = Counter(
    row["error_type"] for row in errors
)

print("===== CUAD 오류 분석 =====")
print("전체 평가 계약서:", len(rows))
print("우선 검토 대상:", len(errors))

print("\n===== 오류 유형별 건수 =====")
for error_type, count in counts.most_common():
    print(f"{error_type}: {count}건")


# 5. 검토할 사례 출력
print("\n===== 오류 상세 =====")

for i, row in enumerate(errors, start=1):
    print(f"\n[{i}] {row['contract']}")
    print("분류:", row["error_type"])
    print("Token F1:", row["token_f1"])
    print("근거 검증:", row["evidence_verified"])
    print("CUAD 정답:", row["ground_truth"])
    print("AI 예측:", row["prediction"])


# 6. 오류 분석 CSV 저장
fieldnames = [
    "contract",
    "error_type",
    "ground_truth",
    "prediction",
    "token_f1",
    "evidence_verified",
    "review_notes"
]

with open(
    output_path,
    "w",
    newline="",
    encoding="utf-8-sig"
) as f:
    writer = csv.DictWriter(f, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(errors)

print("\n오류 분석 파일 저장 완료:", output_path)
