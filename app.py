# app.py
import os, json, re, ssl, certifi, datetime, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Any, List, Tuple, Optional

import requests
from requests.adapters import HTTPAdapter

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware

# ===================== 기본 설정 =====================
API_KEY   = os.getenv("BID_API_KEY", "일반 인증키(decoding)")
BASE      = "https://apis.data.go.kr/1230000/ad/BidPublicInfoService"
ENDPOINTS = {
    "용역":  f"{BASE}/getBidPblancListInfoServc",
    "공사":  f"{BASE}/getBidPblancListInfoCnstwk",
    "물품":  f"{BASE}/getBidPblancListInfoThng",
    "외자":  f"{BASE}/getBidPblancListInfoFrgcpt",
}

KEYWORDS        = ["초기", "고정","키워드"]
PUBLIC_DAYS     = 14
ROWS_PER_PAGE   = 200
MAX_WORKERS     = 8
REQ_TIMEOUT_S   = (3.05, 12)

# ===================== HTTP 세션 (TLS + 풀) =====================
class TLSHttpAdapter(HTTPAdapter):
    def __init__(self, *a, **kw):
        kw.setdefault("pool_connections", 64)
        kw.setdefault("pool_maxsize", 64)
        super().__init__(*a, **kw)
    def init_poolmanager(self, connections, maxsize, block=False, **kw):
        # TLS 1.2/1.3 자동협상
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS)
        ctx.set_ciphers('HIGH:!aNULL:!eNULL:!EXPORT:!DES:!3DES:!RC4:!MD5:!PSK')
        kw["ssl_context"] = ctx
        return super().init_poolmanager(connections, maxsize, block, **kw)

s = requests.Session()
s.mount("https://", TLSHttpAdapter())
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json,text/plain,*/*",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
}

# ===================== 유틸/파싱 =====================
def match_title(title: str, keywords: List[str]) -> bool:
    if not keywords: return True
    t = (title or "").lower()
    return any(k.lower() in t for k in keywords)

def parse_dt_any(sdt: str) -> Optional[datetime.datetime]:
    if not sdt: return None
    digits = re.sub(r"\D", "", sdt)
    try:
        if len(digits) >= 14: return datetime.datetime.strptime(digits[:14], "%Y%m%d%H%M%S")
        if len(digits) >= 12: return datetime.datetime.strptime(digits[:12], "%Y%m%d%H%M")
        if len(digits) >= 8:  return datetime.datetime.strptime(digits[:8] + "235959", "%Y%m%d%H%M%S")
    except Exception:
        return None
    return None

def _date_range(days: int) -> Tuple[str, str]:
    today = datetime.date.today()
    beg   = today - datetime.timedelta(days=days-1)
    return beg.strftime("%Y%m%d") + "0000", today.strftime("%Y%m%d") + "2359"

def fetch_page(url: str, page: int, rows: int, inq_bgn: str, inq_end: str) -> Optional[Dict[str, Any]]:
    params = {
        "serviceKey": API_KEY, "type": "json",
        "pageNo": page, "numOfRows": rows,
        "inqryDiv": 1,
        "inqryBgnDt": inq_bgn, "inqryEndDt": inq_end,
    }
    for attempt in range(3):
        try:
            r = s.get(url, params=params, headers=HEADERS, timeout=REQ_TIMEOUT_S, verify=certifi.where())
            r.raise_for_status()
            return r.json()
        except Exception:
            if attempt == 2:
                return None
            time.sleep(0.25 * (2 ** attempt))

def get_total_pages(url: str, rows: int, inq_bgn: str, inq_end: str) -> int:
    data = fetch_page(url, 1, 1, inq_bgn, inq_end)
    if not data: return 0
    body = data.get("response", {}).get("body", {})
    total_count = int(body.get("totalCount") or 0)
    if total_count == 0: return 0
    pages = (total_count // rows) + (1 if total_count % rows else 0)
    return max(1, pages)

# ===================== FastAPI 앱 =====================
app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)

@app.get("/health")
def health():
    return {"ok": True, "time": datetime.datetime.now().isoformat()}

# ---- 프론트 (칩 + 컬러뱃지 + 링크 + 정렬 + 검색 + 분류/계약방식 필터) ----
INDEX_HTML = f"""
<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<title>입찰 공고 실시간 조회</title>
<meta name="viewport" content="width=device-width, initial-scale=1" />
<style>
  :root {{
    --bg:#fff; --text:#111; --muted:#666; --line:#e5e7eb;
    --chip:#eee; --chip-text:#111; --chip-x:#888;
    --svc-bg:#e6f0ff; --svc-fg:#0b53bf;
    --cnst-bg:#fff1e6; --cnst-fg:#b45309;
    --thng-bg:#e8f7ef; --thng-fg:#0f8a5f;
    --frg-bg:#f1e8ff; --frg-fg:#6b21a8;
  }}
  body {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; padding:16px; }}
  h1 {{ margin:0 0 12px; }}
  .row {{ display:flex; gap:8px; align-items:center; flex-wrap:wrap; }}
  input, button {{ padding:8px; font-size:14px; }}
  .chips {{ display:flex; gap:6px; flex-wrap:wrap; align-items:center; border:1px solid var(--line); border-radius:10px; padding:6px 8px; min-height:40px; }}
  .chip {{ background:var(--chip); color:var(--chip-text); padding:6px 10px; border-radius:999px; display:inline-flex; gap:8px; align-items:center; }}
  .chip button {{ all:unset; cursor:pointer; color:var(--chip-x); font-weight:bold; }}
  .chips input {{ border:none; outline:none; min-width:160px; }}
  .toolbar {{ display:flex; gap:12px; align-items:center; margin-top:8px; }}
  .search {{ border:1px solid var(--line); border-radius:8px; padding:6px 10px; width:260px; }}
  table {{ border-collapse:collapse; width:100%; margin-top:12px; position:relative; }}
  th, td {{ border:1px solid var(--line); padding:8px; font-size:13px; }}
  th {{ background:#f8fafc; position:sticky; top:0; user-select:none; }}
  th.sortable {{ cursor:pointer; }}
  th .dir {{ margin-left:6px; color:#888; }}
  tr:hover td {{ background:#fcfdfd; }}
  .badge {{ display:inline-block; padding:4px 10px; border-radius:999px; font-size:12px; font-weight:600; }}
  .badge.svc {{ background:var(--svc-bg); color:var(--svc-fg); }}
  .badge.cnst{{ background:var(--cnst-bg); color:var(--cnst-fg); }}
  .badge.thng{{ background:var(--thng-bg); color:var(--thng-fg); }}
  .badge.frg {{ background:var(--frg-bg); color:var(--frg-fg); }}
  .muted {{ color:var(--muted) }}
  a.title {{ color:inherit; text-decoration:underline; }}
  .links a {{ margin-left:6px; text-decoration:none; }}
  /* 필터 팝업 */
  .filter-pop {{
    position:absolute; z-index:10; background:#fff; border:1px solid var(--line);
    border-radius:10px; padding:8px; box-shadow:0 8px 24px rgba(0,0,0,.08); min-width:220px; max-height:300px; overflow:auto;
  }}
  .filter-pop h4 {{ margin:0 0 6px; font-size:12px; color:#333; }}
  .filter-actions {{ display:flex; gap:8px; justify-content:flex-end; margin-top:6px; }}
  .filter-item {{ display:flex; align-items:center; gap:8px; padding:4px 2px; }}
  .pill {{ display:inline-block; padding:3px 8px; border-radius:999px; border:1px solid var(--line); background:#fff; cursor:pointer; font-size:12px; }}
</style>
</head>
<body>
  <h1>입찰 공고 실시간 조회</h1>

  <div class="row" style="gap:12px;margin-bottom:6px;">
    <label style="min-width:70px;">키워드:</label>
    <div id="kwBox" class="chips"></div>
    <button id="clearKw">모두 지우기</button>
    <span class="muted" id="status"></span>
  </div>

  <div class="toolbar">
    <label>최근 일수:</label>
    <input id="days" type="number" value="{PUBLIC_DAYS}" min="1" max="60" />
    <label>동시요청:</label>
    <input id="workers" type="number" value="{MAX_WORKERS}" min="1" max="16" />
    <button id="start">실시간 조회 시작</button>
    <input id="tableSearch" class="search" placeholder="테이블 검색 (제목/발주처/번호/날짜/계약방식 등)" />
  </div>

  <table id="tbl">
    <thead>
      <tr>
        <th data-key="#" class="sortable"># <span class="dir"></span></th>
        <th data-key="kind" class="sortable filterable">분류 <span class="dir"></span></th>
        <th data-key="title" class="sortable">제목 / 링크 <span class="dir"></span></th>
        <th data-key="inst" class="sortable">발주처 <span class="dir"></span></th>
        <th data-key="cntrct_mthd" class="sortable filterable">계약방식 <span class="dir"></span></th>
        <th data-key="ntce_ts" class="sortable">공고일 <span class="dir"></span></th>
        <th data-key="close_ts" class="sortable">마감일 <span class="dir"></span></th>
        <th data-key="bid_no" class="sortable">공고번호 <span class="dir"></span></th>
      </tr>
    </thead>
    <tbody></tbody>
  </table>

  <script>
    // ===== 키워드 칩 =====
    const kwBox = document.getElementById('kwBox');
    const clearKw = document.getElementById('clearKw');
    let keywords = new Set({json.dumps(KEYWORDS, ensure_ascii=False)});

    function renderChips() {{
      kwBox.innerHTML = '';
      for (const k of keywords) {{
        const chip = document.createElement('span'); chip.className='chip';
        const txt = document.createElement('span'); txt.textContent = k;
        const btn = document.createElement('button'); btn.textContent='×'; btn.title='제거';
        btn.onclick = () => {{ keywords.delete(k); renderChips(); }};
        chip.appendChild(txt); chip.appendChild(btn); kwBox.appendChild(chip);
      }}
      const input = document.createElement('input'); input.placeholder='Tab/Enter로 추가';
      input.onkeydown = (e) => {{
        if ((e.key==='Tab'||e.key==='Enter') && input.value.trim()) {{
          e.preventDefault();
          input.value.split(/[\\t,\\n,]/).map(s=>s.trim()).filter(Boolean).forEach(v=>keywords.add(v));
          input.value=''; renderChips();
        }}
      }};
      input.onpaste = (e) => {{
        const t = (e.clipboardData||window.clipboardData).getData('text');
        if (t && /[\\t,\\n,]/.test(t)) {{ e.preventDefault(); t.split(/[\\t,\\n,]/).map(s=>s.trim()).filter(Boolean).forEach(v=>keywords.add(v)); renderChips(); }}
      }};
      kwBox.appendChild(input);
    }}
    clearKw.onclick = () => {{ keywords.clear(); renderChips(); }};
    renderChips();

    // ===== 상태 & 데이터 =====
    let es, count = 0;
    const btn = document.getElementById('start');
    const status = document.getElementById('status');
    const tbody = document.querySelector('#tbl tbody');
    const thead = document.querySelector('#tbl thead');
    const searchBox = document.getElementById('tableSearch');

    const rowsData = [];               // 전체 누적
    let sortKey = "close_ts";
    let sortDir = "asc";
    let searchQ = "";
    const activeFilters = {{}};        // key -> Set(values)

    function setStatus(msg) {{ status.textContent = msg; }}
    const kindClass = (k) => (k==='용역')?'svc':(k==='공사')?'cnst':(k==='물품')?'thng':(k==='외자')?'frg':'';

    function toTS(s) {{
      if (!s) return 0;
      const d = String(s).replace(/\\D/g,'');
      if (d.length>=14) return +new Date(d.slice(0,4), d.slice(4,6)-1, d.slice(6,8), d.slice(8,10), d.slice(10,12), d.slice(12,14));
      if (d.length>=8)  return +new Date(d.slice(0,4), d.slice(4,6)-1, d.slice(6,8), 23,59,59);
      return 0;
    }}

    function isPassFilters(row) {{
      for (const key in activeFilters) {{
        const set = activeFilters[key];
        if (set && set.size>0) {{
          const v = String(row[key] ?? '');
          if (!set.has(v)) return false;
        }}
      }}
      return true;
    }}

    function compare(a,b) {{
      const dir = (sortDir==='asc') ? 1 : -1;
      const va = a[sortKey], vb = b[sortKey];
      if (sortKey==='ntce_ts' || sortKey==='close_ts') return dir * ((va||0)-(vb||0));
      return dir * String(va||'').localeCompare(String(vb||''), 'ko', {{sensitivity:'base', numeric:true}});
    }}

    function renderTable() {{
      const q = (searchQ||'').toLowerCase();
      let list = rowsData;
      if (q) {{
        list = list.filter(r =>
          (r.title||'').toLowerCase().includes(q) ||
          (r.inst||'').toLowerCase().includes(q) ||
          (r.kind||'').toLowerCase().includes(q) ||
          (r.cntrct_mthd||'').toLowerCase().includes(q) ||
          (r.bid_no||'').toLowerCase().includes(q) ||
          (r.ntce_dt||'').toLowerCase().includes(q) ||
          (r.close_raw||'').toLowerCase().includes(q)
        );
      }}
      list = list.filter(isPassFilters).sort(compare);

      tbody.innerHTML = '';
      const frag = document.createDocumentFragment();
      let idx = 0;
      for (const row of list) {{
        idx += 1;
        const tr = document.createElement('tr');

        const tdNo = document.createElement('td'); tdNo.textContent=String(idx); tr.appendChild(tdNo);

        const tdKind = document.createElement('td');
        const badge = document.createElement('span'); badge.className='badge'; badge.classList.add(kindClass(row.kind)); badge.textContent=row.kind;
        tdKind.appendChild(badge); tr.appendChild(tdKind);

        const tdTitle = document.createElement('td');
        const mainUrl = row.detail_url || row.url || '';
        const extraUrl = (row.detail_url && row.url && row.url !== row.detail_url) ? row.url : '';
        if (mainUrl) {{ const a=document.createElement('a'); a.className='title'; a.href=mainUrl; a.target='_blank'; a.rel='noopener'; a.textContent=row.title; tdTitle.appendChild(a); }}
        else {{ tdTitle.textContent=row.title; }}
        if (extraUrl) {{ const span=document.createElement('span'); span.className='links'; const a2=document.createElement('a'); a2.href=extraUrl; a2.target='_blank'; a2.rel='noopener'; a2.textContent='🔗'; span.appendChild(a2); tdTitle.appendChild(span); }}
        tr.appendChild(tdTitle);

        const tdInst=document.createElement('td'); tdInst.textContent=row.inst||''; tr.appendChild(tdInst);
        const tdM=document.createElement('td'); tdM.textContent=row.cntrct_mthd||''; tr.appendChild(tdM);
        const tdNtce=document.createElement('td'); tdNtce.textContent=row.ntce_dt||''; tr.appendChild(tdNtce);
        const tdClose=document.createElement('td'); tdClose.textContent=row.close_raw||''; tr.appendChild(tdClose);
        const tdNo2=document.createElement('td'); tdNo2.textContent=row.bid_no||''; tr.appendChild(tdNo2);

        frag.appendChild(tr);
      }}
      tbody.appendChild(frag);

      // f-string/템플릿리터럴 충돌 피하려고 문자열 연결 사용
      document.querySelectorAll('th .dir').forEach(el=>el.textContent='');
      const active = document.querySelector('th[data-key="' + sortKey + '"] .dir');
      if (active) active.textContent = sortDir==='asc' ? '▲' : '▼';
    }}

    // ===== 정렬 & 필터: 헤더 클릭 =====
    // 필터 가능 헤더: 클릭=필터 팝업 / Shift+클릭=정렬
    // 그 외 헤더: 클릭=정렬
    let currentPop = null;
    function closePop() {{
      if (currentPop) {{
        currentPop.remove(); currentPop=null;
        document.querySelectorAll('th.filter-open').forEach(x=>x.classList.remove('filter-open'));
      }}
    }}
    document.addEventListener('click', (e) => {{
      if (currentPop && !currentPop.contains(e.target) && !e.target.closest('th.filterable')) closePop();
    }});
    thead.addEventListener('click', (e) => {{
      const th = e.target.closest('th');
      if (!th) return;
      const key = th.getAttribute('data-key');
      if (!key) return;

      if (th.classList.contains('filterable') && !e.shiftKey) {{
        const title = th.textContent.replace(/\\s+▲|▼\\s*/g,'').trim();
        openFilter(th, key, title);
        return;
      }}
      if (!th.classList.contains('sortable')) return;
      if (sortKey === key) sortDir = (sortDir === 'asc') ? 'desc' : 'asc';
      else {{ sortKey = key; sortDir = 'asc'; }}
      renderTable();
    }});

    function uniqueValues(key) {{
      const set = new Set(rowsData.map(r => String(r[key]||'')));
      set.delete('');
      return Array.from(set).sort((a,b)=>a.localeCompare(b,'ko', {{sensitivity:'base',numeric:true}}));
    }}

    function openFilter(th, key, title) {{
      closePop();
      th.classList.add('filter-open');

      const values = uniqueValues(key);
      const wrap = document.createElement('div'); wrap.className = 'filter-pop';

      // 위치: 헤더 바로 아래
      const rect = th.getBoundingClientRect();
      const trect = thead.getBoundingClientRect();
      wrap.style.left = (rect.left - trect.left) + 'px';
      wrap.style.top  = (rect.bottom - trect.top) + 'px';

      wrap.innerHTML = `<h4>${{title}} 필터</h4>`;
      const allBtn = document.createElement('span'); allBtn.className='pill'; allBtn.textContent='전체';
      const noneBtn= document.createElement('span'); noneBtn.className='pill'; noneBtn.textContent='해제';
      const btnBar = document.createElement('div'); btnBar.style.display='flex'; btnBar.style.gap='6px'; btnBar.style.margin='6px 0';
      btnBar.appendChild(allBtn); btnBar.appendChild(noneBtn); wrap.appendChild(btnBar);

      const list = document.createElement('div');
      const selected = activeFilters[key] ? new Set(activeFilters[key]) : new Set(values); // 기본 전체 선택
      function addItem(v) {{
        const row = document.createElement('label'); row.className='filter-item';
        const cb = document.createElement('input'); cb.type='checkbox'; cb.checked = selected.has(v);
        const sp = document.createElement('span'); sp.textContent = v;
        cb.onchange = () => {{ if (cb.checked) selected.add(v); else selected.delete(v); }};
        row.appendChild(cb); row.appendChild(sp); list.appendChild(row);
      }}
      values.forEach(addItem);
      wrap.appendChild(list);

      const actions = document.createElement('div'); actions.className='filter-actions';
      const apply = document.createElement('button'); apply.textContent='적용';
      const clear = document.createElement('button'); clear.textContent='초기화';
      actions.appendChild(clear); actions.appendChild(apply); wrap.appendChild(actions);

      allBtn.onclick  = () => {{ selected.clear(); values.forEach(v=>selected.add(v)); list.querySelectorAll('input[type=checkbox]').forEach(c=>c.checked=true); }};
      noneBtn.onclick = () => {{ selected.clear(); list.querySelectorAll('input[type=checkbox]').forEach(c=>c.checked=false); }};
      clear.onclick   = () => {{ delete activeFilters[key]; renderTable(); closePop(); }};
      apply.onclick   = () => {{
        activeFilters[key] = new Set(selected);
        if (activeFilters[key].size === values.length) delete activeFilters[key]; // 모두 선택 == 필터 없음
        renderTable(); closePop();
      }};

      thead.appendChild(wrap);
      currentPop = wrap;
    }}

    // ===== 검색 =====
    searchBox.addEventListener('input', (e) => {{ searchQ = e.target.value || ''; renderTable(); }});

    // ===== SSE =====
    btn.onclick = () => {{
      if (es) {{ es.close(); es = null; }}
      tbody.innerHTML=''; count=0; rowsData.length = 0; searchQ = ''; searchBox.value = '';
      for (const k of Object.keys(activeFilters)) delete activeFilters[k];
      sortKey='close_ts'; sortDir='asc';
      document.querySelectorAll('th .dir').forEach(el=>el.textContent='');

      const kw = encodeURIComponent(Array.from(keywords).join(','));
      const days = parseInt(document.getElementById('days').value || {PUBLIC_DAYS});
      const workers = parseInt(document.getElementById('workers').value || {MAX_WORKERS});
      const url = `/stream?keywords=`+kw+`&days=`+days+`&workers=`+workers;

      es = new EventSource(url);
      setStatus('요청 시작…');

      es.addEventListener('row',  (ev) => {{
        const r = JSON.parse(ev.data);
        r.ntce_ts  = toTS(r.ntce_dt);
        r.close_ts = toTS(r.close_raw);
        rowsData.push(r);
        renderTable();
      }});
      es.addEventListener('info', (ev) => {{ const d=JSON.parse(ev.data); setStatus(d.message||''); }});
      es.addEventListener('done', () => {{ setStatus('완료'); es.close(); }});
      es.onerror = () => {{ setStatus('에러 또는 연결 종료'); es.close(); }};
    }};
  </script>
</body>
</html>
"""

@app.get("/", response_class=HTMLResponse)
def index():
    return INDEX_HTML

# ---- SSE 스트림 ----
@app.get("/stream")
def stream(keywords: str = "", days: int = PUBLIC_DAYS, workers: int = MAX_WORKERS):
    kw_list = [k.strip() for k in (keywords.split(",") if keywords else []) if k.strip()]
    days = max(1, min(60, days))
    workers = max(1, min(16, workers))
    inq_bgn, inq_end = _date_range(days)

    def sse_event(event: str, data: Dict[str, Any]) -> bytes:
        return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")

    def generate():
        yield sse_event("info", {"message": f"조회기간 {inq_bgn} ~ {inq_end} | 키워드: {', '.join(kw_list) or '없음'} | 동시요청 {workers}"})

        per_kind_pages: Dict[str, int] = {}
        total_pages = 0
        for kind, url in ENDPOINTS.items():
            pages = get_total_pages(url, ROWS_PER_PAGE, inq_bgn, inq_end)
            per_kind_pages[kind] = pages
            total_pages += pages

        yield sse_event("info", {"message": f"총 페이지: {total_pages} (분류별: {per_kind_pages})"})
        if total_pages == 0:
            yield sse_event("done", {}); return

        now = datetime.datetime.now()
        processed = 0
        processed_lock = threading.Lock()

        def task(kind: str, url: str, page: int) -> List[Tuple]:
            nonlocal processed
            data = fetch_page(url, page, ROWS_PER_PAGE, inq_bgn, inq_end)
            out = []
            if data:
                body = data.get("response", {}).get("body", {})
                items = body.get("items", [])
                if items and isinstance(items, dict):
                    items = [items]
                for it in (items or []):
                    title = it.get("bidNtceNm", "") or ""
                    if not match_title(title, kw_list):
                        continue
                    close_raw = it.get("bidClseDt")
                    close_dt  = parse_dt_any(close_raw)
                    if close_dt and close_dt < now:
                        continue
                    detail_url = it.get("bidNtceDtlUrl") or ""
                    url_plain  = it.get("bidNtceUrl") or ""
                    cntrct     = it.get("cntrctCnclsMthdNm") or ""  # 계약방식

                    out.append((
                        close_dt, kind, title, it.get("ntceInsttNm"), it.get("bidNtceDt"),
                        close_raw if close_raw else "(마감일 미기재)",
                        f"{it.get('bidNtceNo')}-{it.get('bidNtceOrd')}",
                        detail_url, url_plain, cntrct
                    ))
            with processed_lock:
                processed += 1
            return out

        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = []
            for kind, url in ENDPOINTS.items():
                pages = per_kind_pages.get(kind, 0)
                for page in range(1, pages + 1):
                    futures.append(ex.submit(task, kind, url, page))

            for fut in as_completed(futures):
                try:
                    rows = fut.result()
                    for (_close_dt, kind, title, inst, ntce_dt, close_raw, bid_no, detail_url, url_plain, cntrct) in rows:
                        payload = {
                            "kind": kind, "title": title, "inst": inst,
                            "ntce_dt": ntce_dt, "close_raw": close_raw, "bid_no": bid_no,
                            "detail_url": detail_url, "url": url_plain,
                            "cntrct_mthd": cntrct,
                        }
                        yield sse_event("row", payload)
                except Exception as e:
                    yield sse_event("info", {"message": f"에러: {e}"})
                with processed_lock:
                    yield sse_event("info", {"message": f"수집 진행 {processed} / {total_pages} 페이지"})

        yield sse_event("done", {})

    return StreamingResponse(generate(), media_type="text/event-stream")
