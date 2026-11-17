from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI

# [수정] .env 파일에서 API 키를 읽어온다.
# 기존 코드는 load_dotenv()가 없어서 시스템 환경변수에
# 키를 따로 등록하지 않으면 인증 오류가 났다.
load_dotenv(Path(__file__).parent / ".env")

client = OpenAI()

response = client.responses.create(
    model="gpt-4.1-mini",
    input="안녕하세요. API 연결 테스트입니다."
)

print(response.output_text)
