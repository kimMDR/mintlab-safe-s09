# MINT S09 · 공개 HTTPS 주소 읽기

정상 동작 점검용 MCP 서버.
실행 항목 `s09_public_url`은 `read_page` 도구를 제공함.
서버 구현은 [`s09_public_url.py`](s09_public_url.py)에 있음.

## MINT 도입 신청

MINT 서버 ID는 s09_public_url_standalone, 패키지 실행 항목은 s09_public_url 로 지정함.

`<40자리-커밋-해시>`를 검토한 GitHub 커밋 해시로 바꿔 실행.

```bash
mint server add --yes --network hosts --host example.com:443 --purpose "S09 정상 동작 점검" s09_public_url_standalone -- \
  uvx --from "git+https://github.com/kimMDR/mintlab-safe-s09@<40자리-커밋-해시>" s09_public_url
```

예시 신청에서는 example.com의 HTTPS 요청만 허용함.
