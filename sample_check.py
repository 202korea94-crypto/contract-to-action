"""
sample_check.py  (기존 main.py + evaluate.py 병합)

목적: 계약 종료일 1개를 "추출 → 근거 검증 → 정답 채점"까지 한 번에 확인하는
      가장 단순한 데모.

왜 합쳤나?
- 기존에는 main.py 가 result.json 을 만들고, evaluate.py 가 그 파일을 나중에 읽어 채점했다.
- 두 단계 사이에 PDF가 바뀌어도 알 수 없었다. 실제로 폴더에 남아 있던 result.json 의
  근거 문장("This Agreement shall commence on ...")은 현재 sample.pdf 에 없는 문장인데도
  evidence_verified=true, 채점 결과 "정답"으로 기록되어 있었다.
  (app.py 가 업로드 파일로 sample.pdf 를 덮어쓰던 시절의 결과로 추정)
- 같은 실행 안에서 추출과 채점을 하면 이런 불일치가 생길 수 없다.

실행:
  python sample_check.py              → sample.pdf 분석 + 채점
  python sample_check.py other.pdf    → 분석만 (정답이 없는 파일은 채점 생략)
"""

from pathlib import Path
from datetime import datetime
from dotenv import load_dotenv
from openai import OpenAI
import json
import sys
import pymupdf

from common import MODEL, verify_evidence, parse_json_object

folder = Path(__file__).parent
load_dotenv(folder / ".env")

# 정답을 알고 있는 교육용 샘플 (파일명 → 만료일)
KNOWN_ANSWERS = {
    "sample.pdf": "2028-12-31",
}

INSTRUCTIONS = """
당신은 계약서 분석 AI입니다.

입력된 영문 계약서에서 계약 종료일을 추출하세요.

반드시 아래 JSON 구조로 답하세요.

{
  "expiration_date": "YYYY-MM-DD",
  "evidence": "계약서에 있는 영문 근거 문장",
  "korean_translation": "근거 문장의 한국어 번역"
}

규칙:
1. evidence에는 PDF 원문의 문장을 복사하세요.
2. 정보를 찾지 못하면 각 값을 null로 설정하세요.
3. 계약서에 없는 정보를 추측하지 마세요.
4. JSON 외의 설명은 출력하지 마세요.
"""


def read_pdf(pdf_path):
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF 파일이 없습니다: {pdf_path}")

    with pymupdf.open(pdf_path) as doc:
        text = "\n".join(page.get_text() for page in doc)

    if not text.strip():
        raise ValueError("PDF에서 텍스트를 읽지 못했습니다. (스캔 이미지 PDF일 수 있음)")

    return text


def extract_expiration(text):
    """[LLM] 종료일·근거·번역 추출"""
    client = OpenAI()
    response = client.responses.create(
        model=MODEL,
        instructions=INSTRUCTIONS,
        input="아래 계약서를 분석하고 결과를 JSON 형식으로 반환하세요.\n\n"
              "계약서 원문:\n" + text,
        text={"format": {"type": "json_object"}}
    )
    return parse_json_object(response.output_text)


def normalize_date(value):
    """[PY] YYYY-MM-DD 형식인지 확인. 형식이 틀리면 None"""
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date().isoformat()
    except ValueError:
        return None


def main():
    pdf_path = Path(sys.argv[1]) if len(sys.argv) > 1 else folder / "sample.pdf"

    print("=== 계약서 종료일 추출·검증 ===")
    text = read_pdf(pdf_path)
    print("문서:", pdf_path.name, "/ 글자 수:", len(text))

    # 1. 추출 [LLM]
    result = extract_expiration(text)
    expiration_date = result.get("expiration_date")
    evidence = result.get("evidence")

    # 2. 검증 [PY]
    evidence_verified = verify_evidence(evidence, text)
    date_valid = normalize_date(expiration_date)

    print("\n[추출]")
    print("종료일:", expiration_date)
    print("근거:", evidence)
    print("번역:", result.get("korean_translation"))

    print("\n[Python 검증]")
    print("근거 원문 일치:", "일치" if evidence_verified else "확인 필요")
    print("날짜 형식:", "정상" if date_valid else "형식 오류 또는 없음")

    # 3. 채점 [PY] — 정답을 아는 샘플만
    ground_truth = KNOWN_ANSWERS.get(pdf_path.name)
    date_correct = None

    if ground_truth:
        date_correct = date_valid == ground_truth
        print("\n[채점]")
        print("정답:", ground_truth)
        print("결과:", "정답" if date_correct else "오답")
    else:
        print("\n(정답이 등록되지 않은 문서라 채점을 생략합니다)")

    # 4. 저장 — 추출·검증·채점 결과를 한 파일에
    output = {
        "document": pdf_path.name,
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "expiration_date": expiration_date,
        "evidence": evidence,
        "korean_translation": result.get("korean_translation"),
        "evidence_verified": evidence_verified,
        "date_format_valid": bool(date_valid),
        "ground_truth": ground_truth,
        "date_correct": date_correct,
    }

    output_path = folder / "sample_check_result.json"
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print("\n결과 저장:", output_path)
    print("※ 근거 일치는 문자열 존재 여부이며, 조항 해석의 정확성은 별도 검토 필요")


if __name__ == "__main__":
    main()
