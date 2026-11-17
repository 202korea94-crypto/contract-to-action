
from pathlib import Path
from datetime import datetime
from html import escape
import argparse
import json
import webbrowser

# 1. 파일 경로
folder = Path(__file__).parent

# [수정] 입력/출력 파일, 보고서에 표시할 문서명을 실행 인자로 받는다.
# - 기존에는 보고서 헤더에 "문서: sample.pdf"가 고정되어 있어서
#   다른 계약서를 분석해도 sample.pdf 로 표시됐다.
# - 브라우저 자동 열기는 --open 을 줄 때만 한다.
#   app.py(Streamlit)에서 실행할 때마다 새 탭이 열리는 문제를 막기 위함.
#   python report_generator.py --open      → 단독 실행 + 브라우저로 열기
parser = argparse.ArgumentParser()
parser.add_argument("--input", default=str(folder / "multi_clause_result.json"))
parser.add_argument("--output", default=str(folder / "contract_report.html"))
parser.add_argument("--doc-name", default="sample.pdf")
parser.add_argument("--open", action="store_true")
args = parser.parse_args()

input_path = Path(args.input)
output_path = Path(args.output)

if not input_path.exists():
    raise FileNotFoundError(
        f"{input_path} 가 없습니다. multi_clause.py 를 먼저 실행하세요."
    )

# 2. 분석 결과 불러오기
with open(input_path, "r", encoding="utf-8") as f:
    results = json.load(f)

# 3. HTML에 안전하게 텍스트 삽입
def safe(value):
    return escape(str(value or ""))

# 4. 조항별 카드 생성
cards = []

for key, item in results.items():
    name = safe(item.get("name_ko", key))
    summary = safe(item.get("summary_ko"))
    evidence = safe(item.get("evidence"))
    review = safe(item.get("review_point"))
    status = item.get("status", "확인 필요")

    if status == "원문 일치":
        status_class = "verified"
    elif status == "미검출":
        status_class = "missing"
    else:
        status_class = "warning"

    if not evidence:
        evidence = "인용된 원문 없음"

    cards.append(f"""
    <section class="clause">
        <div class="clause-header">
            <h2>{name}</h2>
            <span class="status {status_class}">
                {safe(status)}
            </span>
        </div>

        <h3>분석 요약</h3>
        <p>{summary}</p>

        <h3>계약서 원문 근거</h3>
        <blockquote>{evidence}</blockquote>

        <h3>추가 검토 사항</h3>
        <p>{review}</p>
    </section>
    """)

# 5. HTML 보고서 구성
html = """
<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<title>AI 계약서 검토 보고서</title>
<style>
body {
    font-family: "Malgun Gothic", Arial, sans-serif;
    background: #f3f5f9;
    color: #253047;
    margin: 0;
    padding: 36px 20px;
}
.container {
    max-width: 900px;
    margin: auto;
}
header {
    background: #183354;
    color: white;
    padding: 35px;
    border-radius: 12px;
    margin-bottom: 25px;
}
header h1 {
    margin: 0 0 12px;
}
.clause {
    background: white;
    padding: 25px;
    margin-bottom: 18px;
    border-radius: 12px;
    box-shadow: 0 2px 8px #0000000d;
}
.clause-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
}
h2 {
    font-size: 20px;
}
h3 {
    font-size: 14px;
    color: #566780;
    margin-top: 22px;
}
p, blockquote {
    line-height: 1.7;
    white-space: pre-wrap;
}
blockquote {
    background: #f0f4f8;
    border-left: 4px solid #376a9e;
    margin: 0;
    padding: 16px;
}
.status {
    font-size: 12px;
    padding: 7px 12px;
    border-radius: 20px;
    white-space: nowrap;
}
.verified {
    background: #e4f3ea;
    color: #216846;
}
.missing {
    background: #eeeeee;
    color: #555555;
}
.warning {
    background: #fff1d7;
    color: #8a5700;
}
footer {
    color: #687587;
    text-align: center;
    padding: 25px;
    font-size: 12px;
}
@media print {
    body { background: white; padding: 0; }
    .clause { box-shadow: none; border: 1px solid #ddd; }
}
</style>
</head>
<body>
<div class="container">
<header>
    <h1>AI 계약서 검토 보고서</h1>
    <p>문서: __DOC__</p>
    <p>작성일: __DATE__</p>
    <p>분석 범위: 7개 핵심 계약 조항</p>
</header>

__CARDS__

<footer>
    교육용 AI 생성 초안입니다.<br>
    원문 일치는 문자열 존재 여부만 의미하며,
    법률적 정확성 및 조항 누락 여부는
    담당자가 최종 검토해야 합니다.
</footer>
</div>
</body>
</html>
"""

html = html.replace(
    "__DATE__",
    datetime.now().strftime("%Y-%m-%d")
)
# 파일명도 HTML 특수문자를 escape 해서 넣는다.
html = html.replace("__DOC__", safe(args.doc_name))
html = html.replace("__CARDS__", "\n".join(cards))

# 6. HTML 파일 저장
output_path.write_text(html, encoding="utf-8")

print("보고서 생성 완료:", output_path)

# 7. 브라우저로 열기 (--open 옵션을 준 경우만)
if args.open:
    webbrowser.open(output_path.resolve().as_uri())
