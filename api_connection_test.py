"""
api_connection_test.py — OpenAI API 키와 연결이 정상인지 확인한다.

비용이 드는 스크립트(renewal_evaluate.py 등)를 실행하기 전에 먼저 돌려 보면,
키 문제로 여러 건이 한꺼번에 실패하는 일을 막을 수 있다. (호출 1회, 비용은 거의 없음)

실행:
  python api_connection_test.py
"""

from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI

# .env 파일에서 API 키를 읽어온다 (코드에 키를 직접 쓰지 않기 위함)
load_dotenv(Path(__file__).parent / ".env")

client = OpenAI()

response = client.responses.create(
    model="gpt-4.1-mini",
    input="안녕하세요. API 연결 테스트입니다."
)

print(response.output_text)
