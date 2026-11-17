
from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI
import argparse
import pymupdf
import json

from common import MODEL, verify_evidence, parse_json_object

# ===== 1. 기본 설정 =====
folder = Path(__file__).parent
load_dotenv(folder / ".env")

# [수정] 분석할 PDF와 결과 파일 경로를 실행 인자로 받는다.
# 기존에는 sample.pdf 로 고정되어 있어서, app.py 가 업로드 파일을
# sample.pdf 이름으로 덮어써야 했다 (→ 원래 샘플과 evaluate.py 정답이 깨짐).
#   python multi_clause.py                         → sample.pdf 분석
#   python multi_clause.py --pdf uploads/a.pdf     → 지정한 PDF 분석
parser = argparse.ArgumentParser()
parser.add_argument("--pdf", default=str(folder / "sample.pdf"))
parser.add_argument("--output", default=str(folder / "multi_clause_result.json"))
args = parser.parse_args()

PDF_PATH = Path(args.pdf)
OUTPUT_PATH = Path(args.output)

CLAUSES = {
    "contract_term": "계약기간 및 만료일",
    "auto_renewal": "자동갱신",
    "termination": "중도해지",
    "confidentiality": "비밀유지",
    "assignment": "계약상 권리·의무의 양도 제한",
    "liability": "책임 제한",
    "governing_law": "준거법"
}

# ===== 2. PDF 텍스트 추출 =====
if not PDF_PATH.exists():
    raise FileNotFoundError(f"PDF 파일이 없습니다: {PDF_PATH}")

with pymupdf.open(PDF_PATH) as doc:
    text = "\n".join(
        page.get_text() for page in doc
    )

if not text.strip():
    raise ValueError("PDF에서 텍스트를 추출하지 못했습니다. (스캔 이미지 PDF일 수 있음)")

print("계약서 글자 수:", len(text))

client = OpenAI()

# ===== 3. LLM에 조항 추출 요청 =====
instructions = """
당신은 영문 계약서를 분석하는 AI입니다.

다음 7개 항목을 분석하세요.

1. contract_term: 계약기간, 만료일
2. auto_renewal: 자동갱신 조건
3. termination: 중도해지 조건
4. confidentiality: 비밀유지 의무
5. assignment: 계약상 권리·의무 양도 제한
6. liability: 손해배상 및 책임 제한
7. governing_law: 준거법

각 항목에 대해 아래 정보를 반환하세요.

- found: 조항 존재 여부 (true/false)
- evidence: 계약서에 실제로 있는 영문 원문
- summary_ko: 핵심 내용의 한국어 요약
- review_point: 사람이 추가로 검토할 사항

규칙:
1. 계약서에 실제로 존재하는 내용만 추출하세요.
2. evidence는 원문 문장을 그대로 복사하세요.
3. 없는 조항은 found=false로 설정하세요.
4. 없는 조항의 evidence는 빈 문자열로 설정하세요.
5. 정보가 없다는 이유로 내용을 추측하지 마세요.
6. 검토 의견은 확정적인 법률 판단이 아닌
   추가 확인이 필요한 사항으로 작성하세요.
7. 7개 항목을 모두 포함하세요.
8. 반드시 JSON 형식으로 응답하세요.

출력 구조:
{
  "contract_term": {
    "found": true,
    "evidence": "...",
    "summary_ko": "...",
    "review_point": "..."
  }
}

나머지 6개 항목도 같은 구조로 반환하세요.
"""

response = client.responses.create(
    model=MODEL,
    instructions=instructions,
    input=(
        "다음 계약서에서 7개 항목을 분석하고 "
        "결과를 JSON으로 반환하세요.\n\n"
        + text
    ),
    text={"format": {"type": "json_object"}}
)

# ===== 4. LLM 결과 변환 =====
result = parse_json_object(response.output_text)

# ===== 5. Python 근거 검증 =====
# [수정] 공통 verify_evidence 사용.
# 기존에는 evidence 가 "Agreement" 처럼 한 단어여도 "원문 일치"였다.
verified_result = {}

for key, label in CLAUSES.items():
    item = result.get(key, {})

    if not isinstance(item, dict):
        item = {}

    found = item.get("found") is True
    evidence = item.get("evidence") or ""
    summary = item.get("summary_ko") or ""
    review = item.get("review_point") or ""

    source_verified = verify_evidence(evidence, text)

    if not found:
        status = "미검출"
    elif source_verified:
        status = "원문 일치"
    else:
        status = "원문 확인 필요"

    verified_result[key] = {
        "name_ko": label,
        "found": found,
        "evidence": evidence,
        "summary_ko": summary,
        "review_point": review,
        "source_verified": source_verified,
        "status": status
    }

# ===== 6. 분석 결과 출력 =====
print("\n===== 계약서 7개 항목 분석 =====")

for key, item in verified_result.items():
    print("\n항목:", item["name_ko"])
    print("상태:", item["status"])
    print("한국어 요약:", item["summary_ko"])
    print("근거 원문:", item["evidence"])
    print("검토 사항:", item["review_point"])

# ===== 7. 결과 저장 =====
with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
    json.dump(
        verified_result,
        f,
        ensure_ascii=False,
        indent=2
    )

print("\n결과 저장 완료:", OUTPUT_PATH)

if response.usage:
    print("입력 토큰:", response.usage.input_tokens)
    print("출력 토큰:", response.usage.output_tokens)
