"""
renewal_extract.py — 계약서에서 자동갱신 정보를 LLM으로 추출 [LLM]

역할:
  계약서 텍스트를 LLM에 보내 자동갱신 여부, 만료일 또는 계약기간, 기산일, 통지일수,
  근거 문장 목록을 받아온다.
  여기서는 "형식 정리"만 하고 옳고 그름은 판단하지 않는다.
  판단은 renewal_rules.validate_renewal 이 한다 (LLM과 Python의 역할 분리).

출력 형식은 fixtures/sample_renewal_ok.json 과 같고, 여기에 _meta(추적 정보)가 붙는다.
  _meta: 어떤 모델·프롬프트로, 언제, 어떤 문서(지문)를, 토큰 몇 개로 추출했는지
  → 나중에 "이 업무는 어떤 AI 결과에서 나왔나"를 거슬러 확인할 수 있다 (감사 추적).

단독 실행 (추출만 하고 파일로 저장, API 비용 발생):
  python renewal_extract.py                     → sample.pdf
  python renewal_extract.py --pdf 다른계약서.pdf
"""

from datetime import datetime
from pathlib import Path
import argparse
import hashlib
import json

import pymupdf
from dotenv import load_dotenv

from common import MODEL, parse_json_object
from prompts import RENEWAL_PROMPTS

folder = Path(__file__).parent
load_dotenv(folder / ".env")

DEFAULT_PROMPT = "r2"
OUTPUT_DIR = folder / "extractions"

FIELDS = ["auto_renewal", "expiration_date", "term_length", "term_start_text",
          "term_start_date", "notice_days",
          "expiration_evidence", "renewal_evidence", "start_evidence"]
EVIDENCE_FIELDS = ("expiration_evidence", "renewal_evidence", "start_evidence")
# r1 은 앞의 5개 항목만 반환한다. 없는 항목은 None/빈 값으로 둔다.
R1_FIELDS = ["auto_renewal", "expiration_date", "notice_days",
             "expiration_evidence", "renewal_evidence"]


def read_pdf(path):
    """PDF 텍스트와 파일 지문(SHA-256)을 함께 돌려준다.
    지문은 '같은 문서인지'를 파일 이름이 아닌 내용으로 판단하기 위해 쓴다."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"PDF 파일이 없습니다: {path}")

    data = path.read_bytes()
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        text = "\n".join(page.get_text() for page in doc)

    if not text.strip():
        raise ValueError("PDF에서 텍스트를 읽지 못했습니다. (스캔 이미지 PDF일 수 있음)")

    return text, hashlib.sha256(data).hexdigest()


def tidy(raw):
    """LLM 응답에서 필요한 항목만 꺼낸다.
    값을 고치거나 추측해서 채우지 않는다 — 없는 항목은 None 으로 두고 목록에 기록한다.
    (예: auto_renewal 이 빠지면 None → renewal_rules 가 BLOCKED 로 보낸다)"""
    extraction = {field: raw.get(field) for field in FIELDS}

    for field in EVIDENCE_FIELDS:
        if extraction[field] is None:
            extraction[field] = []
    if extraction["term_start_text"] is None:
        extraction["term_start_text"] = ""

    return extraction


def missing_fields(raw, prompt_name):
    expected = R1_FIELDS if prompt_name == "r1" else FIELDS
    return [f for f in expected if f not in raw]


def extract_renewal(text, prompt_name=DEFAULT_PROMPT, client=None):
    """[LLM] 계약서 텍스트 → 추출 결과 dict.
    client 를 넘기면 그것을 쓴다 (테스트에서 가짜 client 로 API 없이 확인하기 위함)."""
    if prompt_name not in RENEWAL_PROMPTS:
        raise ValueError(f"없는 프롬프트 버전입니다: {prompt_name}")

    if client is None:
        from openai import OpenAI    # 실제 호출할 때만 불러온다
        client = OpenAI()

    response = client.responses.create(
        model=MODEL,
        instructions=RENEWAL_PROMPTS[prompt_name],
        input="다음 계약서에서 자동갱신 정보를 추출해 JSON으로 답하세요.\n\n" + text,
        text={"format": {"type": "json_object"}},
    )

    raw = parse_json_object(response.output_text)
    extraction = tidy(raw)
    missing = missing_fields(raw, prompt_name)

    usage = getattr(response, "usage", None)
    extraction["_meta"] = {
        "model": MODEL,
        "prompt": prompt_name,
        "extracted_at": datetime.now().isoformat(timespec="seconds"),
        "missing_fields": missing,
        "input_tokens": getattr(usage, "input_tokens", None),
        "output_tokens": getattr(usage, "output_tokens", None),
    }
    return extraction


def save_extraction(extraction, document, sha):
    """추출 결과를 extractions/ 폴더에 저장한다.
    파일 이름에 문서명·프롬프트·시각을 넣어 덮어쓰지 않고 쌓이게 한다."""
    OUTPUT_DIR.mkdir(exist_ok=True)
    extraction["_meta"]["document"] = document
    extraction["_meta"]["document_sha256"] = sha

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = OUTPUT_DIR / f"{Path(document).stem}_{extraction['_meta']['prompt']}_{stamp}.json"
    path.write_text(json.dumps(extraction, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf", default=str(folder / "sample.pdf"))
    parser.add_argument("--prompt", default=DEFAULT_PROMPT, choices=list(RENEWAL_PROMPTS))
    args = parser.parse_args()

    text, sha = read_pdf(args.pdf)
    extraction = extract_renewal(text, args.prompt)
    path = save_extraction(extraction, Path(args.pdf).name, sha)

    print(json.dumps(extraction, ensure_ascii=False, indent=2))
    print("\n저장:", path)
    print("다음: python renewal_workflow.py --extraction", path)


if __name__ == "__main__":
    main()
