# Bid Stream Viewer

**Real-time public procurement discovery**

`Python 3.10+` · `FastAPI` · `SSE` · `ThreadPoolExecutor`

조달청/공공데이터포털 입찰공고를 병렬 수집하고, 검색·정렬·필터를 통해 탐색하는 경량 웹 애플리케이션입니다. 서버는 Server-Sent Events(SSE)로 수집 결과를 스트리밍합니다.

## Architecture

```mermaid
flowchart LR
  Browser["Browser · keyword filters"] --> API["FastAPI /stream"]
  API --> Workers["Parallel collectors"]
  Workers --> Source["Public procurement APIs"]
  Source --> Workers
  Workers --> API
  API -->|SSE events| Browser
```


## Engineering focus

- 전체 결과를 기다리지 않고 수집된 행부터 표시하는 SSE 기반 점진적 렌더링.
- 분류·페이지 병렬 수집 및 TLS 연결 재사용.
- 키워드 및 마감일 필터를 적용한 결과 탐색.

## 기능

- **실시간 스트리밍(SSE)**: (용역/공사/물품/외자) 분류별 페이지 병렬 수집 → 즉시 테이블에 행 추가
- **테이블 UI**
  - 키워드 **칩**(추가/삭제/붙여넣기 분할), 전체 텍스트 검색
  - 컬럼 **정렬**, **분류/계약방식** 팝업 필터(다중선택/전체/해제/초기화)
- **필터링 로직**
  - 제목에 키워드 포함
  - **마감일 경과 공고 자동 제외**
- **고성능 수집**: `ThreadPoolExecutor` + 커스텀 TLS 세션 풀(keep-alive)

---

## 요구사항

- Python **3.10+**
- 패키지: `fastapi`, `uvicorn[standard]`, `requests`, `certifi`

~~~bash
pip install fastapi "uvicorn[standard]" requests certifi
~~~

> `requirements.txt`가 있다면:
>
> ~~~bash
> pip install -r requirements.txt
> ~~~

---

## 환경 변수

| 변수명        | 설명                                                      | 필수 |
|---------------|-----------------------------------------------------------|:----:|
| `BID_API_KEY` | 공공데이터포털 **조달청 입찰공고 API 서비스키(Decoding)** |  ✅  |

> 소스의 기본값 `"일반 인증키(decoding)"`는 **샘플**입니다.  
> 운영 시 반드시 환경변수로 실제 키를 주입하세요.

---

## 실행

~~~bash
uvicorn app:app --host 0.0.0.0 --port 8000
~~~

- 웹 UI: `http://127.0.0.1:8000`
- 헬스체크: `http://127.0.0.1:8000/health`

---

## 엔드포인트

### `GET /`
단일 HTML 페이지(UI).  
키워드 칩/검색/정렬/필터 제공, **[실시간 조회 시작]** 클릭 시 `/stream` SSE 구독.

### `GET /health`
헬스 상태 반환.

~~~json
{ "ok": true, "time": "2025-09-24T05:00:00.000000" }
~~~

### `GET /stream` (SSE)
**쿼리 파라미터**

| 파라미터   | 타입 | 기본 | 설명                                   |
|------------|------|------|----------------------------------------|
| `keywords` | str  | ""   | 쉼표 구분 키워드 목록 (제목 포함 매칭) |
| `days`     | int  | 14   | 조회 기간(오늘 포함, 1~60)             |
| `workers`  | int  | 8    | 병렬 요청 스레드 수(1~16)              |

**이벤트 타입**
- `info` : 진행상태/통계 메시지  
- `row`  : 공고 1건 데이터  
- `done` : 수집 완료 신호

**`row` 데이터 예시**
~~~json
{
  "kind": "용역",
  "title": "하수관로 기술진단 용역",
  "inst": "○○시",
  "ntce_dt": "20250918",
  "close_raw": "2025-10-01 10:00:00",
  "bid_no": "R25BK01057595-000",
  "detail_url": "https://...",
  "url": "https://...",
  "cntrct_mthd": "일반경쟁"
}
~~~

---

## 프론트 동작

- **키워드 칩**: Tab/Enter로 추가, 붙여넣기 시 `탭/쉼표/줄바꿈` 기준 분할 → 일괄 추가  
- **검색**: 제목/발주처/분류/계약방식/공고번호/날짜 전체 텍스트 매칭  
- **정렬**: 헤더 클릭(공고일/마감일은 타임스탬프 비교)  
- **필터**: `분류/계약방식` 헤더 클릭 → 팝업(다중 선택, 전체/해제/초기화/적용)

---

## 서버 로직 핵심

~~~python
# ENDPOINTS
BASE = "https://apis.data.go.kr/1230000/ad/BidPublicInfoService"
ENDPOINTS = {
    "용역":  f"{BASE}/getBidPblancListInfoServc",
    "공사":  f"{BASE}/getBidPblancListInfoCnstwk",
    "물품":  f"{BASE}/getBidPblancListInfoThng",
    "외자":  f"{BASE}/getBidPblancListInfoFrgcpt",
}
~~~

- **키워드 매칭**: `any(k in title for k in keywords)`  
- **마감 필터**: `bidClseDt` 파싱 → 현재 시각 이전이면 제외  
- **페이지 수 계산**: `totalCount` 기반  
- **병렬 수집**: `ThreadPoolExecutor(max_workers=workers)`  
- **HTTP 세션**: 커스텀 `TLSHttpAdapter` + 풀/keep-alive/재시도

---

## 커스터마이징

~~~python
# 초기 칩
KEYWORDS = ["초기", "고정", "키워드"]

# 기본 파라미터
PUBLIC_DAYS   = 14
MAX_WORKERS   = 8
ROWS_PER_PAGE = 200
REQ_TIMEOUT_S = (3.05, 12)  # (connect, read)
~~~

CORS 제한이 필요하면:

~~~python
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://example.com"],  # 필요 도메인만 허용
    allow_methods=["*"],
    allow_headers=["*"]
)
~~~

---

## 빠른 테스트

헬스체크:
~~~bash
curl -s -i http://127.0.0.1:8000/health
~~~

SSE(터미널):
~~~bash
curl -N "http://127.0.0.1:8000/stream?keywords=AI,하수&days=7&workers=8"
~~~

브라우저에서 직접 구독:
~~~html
<script>
  const es = new EventSource('/stream?keywords=AI,하수&days=7&workers=8');
  es.addEventListener('info', e => console.log('INFO', JSON.parse(e.data)));
  es.addEventListener('row',  e => console.log('ROW',  JSON.parse(e.data)));
  es.addEventListener('done', e => { console.log('DONE'); es.close(); });
</script>
~~~

---

## 트러블슈팅

- **응답 200인데 화면 비어 있음** → 키워드가 너무 좁을 수 있음. 키워드를 비우고 재시도.  
- **간헐적 에러 메시지** → 공공 API 속도/일시 오류(내장 재시도 있음). 일시적이면 자동 회복.  
- **시간/날짜 파싱 문제** → `bidClseDt` 포맷 변동 대비: 숫자만 추출 후 14/12/8자리 순으로 파싱(`parse_dt_any`).  

---
