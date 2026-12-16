#!/usr/bin/env python3
"""생활 계산소 - 데이터 자동 갱신 스크립트.

만드는 파일
  1) data/yangsan-courses.html  : 양산시 통합예약포털 교육·강좌 목록(접수 상태·기간)
  2) data/schedule-board.html   : 생활·세무·자격증 주요 공식 일정 D-day 판

동작 방식
  - 표준 라이브러리만 사용한다. (requests, bs4 없이 urllib + re)
  - 외부 요청이 실패하면 data/cache/ 에 남은 마지막 성공 데이터로 페이지를 다시 만들고,
    페이지 상단에 "마지막 성공 데이터" 안내를 붙인다. 오류는 data/cache/last-run.json 에 기록한다.
  - 일정 데이터의 원본은 data/schedule-events.json 이다. 이 파일만 고치면 일정 판이 바뀐다.

사용법
  python3 scripts/update_daily_data.py            # 전체 갱신
  python3 scripts/update_daily_data.py --no-net   # 네트워크 없이 캐시로만 렌더
  python3 scripts/update_daily_data.py --check    # 파일을 쓰지 않고 결과만 확인
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
SITE = "https://smartkimgm-byte.github.io"
KST = timezone(timedelta(hours=9))

YANGSAN_URL = "https://www.yangsan.go.kr/booking/lecture/list.do?mid=0301000000&page={page}"
YANGSAN_MAX_PAGES = int(os.environ.get("YANGSAN_MAX_PAGES", "6"))
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

ACTIVE_STATES = {"접수전", "접수중", "대기자 접수 중", "정원마감"}
STATE_ORDER = {"접수중": 0, "접수전": 1, "대기자 접수 중": 2, "정원마감": 3}
STATE_CLASS = {
    "접수중": "ing",
    "접수전": "before",
    "대기자 접수 중": "wait",
    "정원마감": "full",
}


# ---------------------------------------------------------------- 공통 유틸


def now_kst() -> datetime:
    return datetime.now(KST)


def stamp(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M")


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, value) -> None:
    write_atomic(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def strip_tags(value: str) -> str:
    value = re.sub(r"<[^>]+>", " ", value)
    value = value.replace("&nbsp;", " ").replace("&amp;", "&")
    return re.sub(r"\s+", " ", value).strip()


def fetch(url: str, timeout: int = 25) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "ko-KR,ko;q=0.9",
            "Accept-Encoding": "identity",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.headers.get("Content-Encoding", "identity") != "identity":
            raise ValueError("지원하지 않는 응답 인코딩")
        raw = resp.read(3_000_001)
    if len(raw) > 3_000_000:
        raise ValueError("응답이 너무 큼")
    return raw.decode("utf-8", "replace")


# ---------------------------------------------------------------- 양산시 강좌


def parse_yangsan_page(html: str) -> list[dict]:
    """강좌 목록 ul.lec-list 안의 li를 파싱한다."""
    m = re.search(r'<ul class="lec-list">(.*?)<div class="bod_page">', html, re.S)
    if not m:
        raise ValueError("강좌 목록 영역을 찾지 못함")
    body = m.group(1)
    chunks = re.split(r'<li>\s*<p class="org">', body)[1:]
    items: list[dict] = []

    for chunk in chunks:
        link = re.search(
            r'<strong class="tit">\s*<a href="([^"]+)"[^>]*>(.*?)</a>', chunk, re.S
        )
        if not link:
            continue
        href, title = link.group(1), strip_tags(link.group(2))
        idx_m = re.search(r"idx=(\d+)", href)
        if not title:
            continue

        state_m = re.search(r'<span class="state_[a-z]+">([^<]+)</span>', chunk)
        state = strip_tags(state_m.group(1)) if state_m else ""

        org_block = chunk.split("</p>")[0]
        org_block = re.sub(r'<span class="state_[a-z]+">[^<]+</span>', " ", org_block)
        org = strip_tags(org_block)

        fields: dict[str, str] = {}
        for label, value in re.findall(
            r"<strong>([^<]+)</strong>\s*<span>(.*?)</span>", chunk, re.S
        ):
            key = strip_tags(label)
            if key and key not in fields:
                fields[key] = strip_tags(value)

        items.append(
            {
                "idx": int(idx_m.group(1)) if idx_m else None,
                "title": title,
                "url": href if href.startswith("http") else "https://www.yangsan.go.kr" + href,
                "org": org,
                "state": state,
                "period": fields.get("교육기간", ""),
                "time": fields.get("교육시간", ""),
                "place": fields.get("교육장소", ""),
                "teacher": fields.get("강사", ""),
                "target": fields.get("수강대상", ""),
                "fee": fields.get("수강료", ""),
                "apply_period": fields.get("접수기간", ""),
                "online": fields.get("온라인", ""),
                "offline": fields.get("오프라인", ""),
            }
        )
    return items


def collect_yangsan(use_net: bool = True) -> tuple[list[dict], dict]:
    """강좌 목록을 모은다. 실패하면 캐시를 쓴다."""
    cache_file = CACHE_DIR / "yangsan-courses.json"
    cache = read_json(cache_file, {})
    meta = {
        "ok": False,
        "source": "cache" if cache.get("items") else "none",
        "fetched_at": cache.get("fetched_at"),
        "error": None,
        "pages": 0,
    }

    if use_net:
        seen: dict[int, dict] = {}
        errors: list[str] = []
        pages = 0
        for page in range(1, YANGSAN_MAX_PAGES + 1):
            try:
                html = fetch(YANGSAN_URL.format(page=page))
                rows = parse_yangsan_page(html)
            except (urllib.error.URLError, ValueError, OSError, TimeoutError) as err:
                errors.append(f"page {page}: {err}")
                break
            if not rows:
                break
            pages += 1
            new = 0
            for row in rows:
                key = row["idx"] if row["idx"] is not None else hash(row["title"])
                if key not in seen:
                    seen[key] = row
                    new += 1
            if new == 0:
                break

        if seen:
            items = sorted(seen.values(), key=lambda r: (r["idx"] or 0), reverse=True)
            fetched_at = stamp(now_kst())
            write_json(
                cache_file,
                {"fetched_at": fetched_at, "items": items, "pages": pages},
            )
            meta.update(ok=True, source="live", fetched_at=fetched_at, pages=pages)
            if errors:
                meta["error"] = "; ".join(errors)
            return items, meta

        meta["error"] = "; ".join(errors) or "수집된 강좌 없음"

    items = cache.get("items") or []
    if items:
        meta.update(
            ok=True,
            source="cache",
            fetched_at=cache.get("fetched_at"),
            pages=cache.get("pages", 0),
        )
    return items, meta


def active_yangsan(items: list[dict]) -> list[dict]:
    rows = [r for r in items if r.get("state") in ACTIVE_STATES]
    rows.sort(key=lambda r: (STATE_ORDER.get(r["state"], 9), -(r["idx"] or 0)))
    return rows


# ---------------------------------------------------------------- 일정 판


def load_events() -> dict:
    src = DATA_DIR / "schedule-events.json"
    data = read_json(src, {"events": []})
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        return {"events": []}
    return data


def to_date(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def event_status(ev: dict, today: date) -> tuple[str, int | None]:
    """(상태, 남은 일수) 를 돌려준다. 남은 일수는 종료일 기준."""
    start = to_date(ev["start"])
    end = to_date(ev["end"]) if ev.get("end") else start
    if today > end:
        return "지남", (end - today).days
    if start <= today <= end:
        return "진행중", (end - today).days
    left = (start - today).days
    if left <= 14:
        return "임박", left
    return "예정", left


def dday_label(status: str, left: int | None, ev: dict, today: date) -> str:
    if status == "진행중":
        end = to_date(ev["end"]) if ev.get("end") else to_date(ev["start"])
        return "오늘 마감" if end == today else f"마감 D-{left}"
    if status == "지남":
        return "종료"
    if left == 0:
        return "D-DAY"
    return f"D-{left}"


def month_label(d: date) -> str:
    return f"{d.year}년 {d.month}월"


# ---------------------------------------------------------------- HTML 틀

HEAD = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{desc}">
<meta name="keywords" content="{keywords}">
<link rel="canonical" href="{canonical}">
<meta property="og:type" content="article">
<meta property="og:title" content="{og_title}">
<meta property="og:description" content="{desc}">
<meta property="og:url" content="{canonical}">
<meta name="robots" content="index, follow">
<link rel="stylesheet" href="/assets/style.css">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='14' fill='%230f172a'/%3E%3Ctext x='50%25' y='56%25' font-family='sans-serif' font-size='34' font-weight='700' fill='white' text-anchor='middle' dominant-baseline='middle'%3E%C2%B7%3C/text%3E%3C/svg%3E">
<script async src="https://www.googletagmanager.com/gtag/js?id=G-GY7LCYFGV1"></script>
<script>
window.dataLayer = window.dataLayer || [];
function gtag(){{dataLayer.push(arguments);}}
gtag('js', new Date());
gtag('config', 'G-GY7LCYFGV1');
</script>
</head>
<body>
<header class="site-header">
  <div class="wrap header-inner">
    <a class="brand" href="/">
      <span class="brand-mark" aria-hidden="true">계</span>
      생활 계산소
    </a>
    <nav class="site-nav" aria-label="주요 메뉴">
      <a href="/#tools">계산기</a>
      <a href="/#board">정보판</a>
      <a href="/about.html">사이트 소개</a>
      <a href="/privacy.html">개인정보</a>
    </nav>
  </div>
</header>

<main>
  <div class="wrap">
"""

FOOT = """  </div>
</main>

<footer class="site-footer">
  <div class="wrap footer-inner">
    <div class="footer-note">
      <p><strong>생활 계산소</strong> · 운영자 김경민</p>
      <p>문의: <a href="mailto:smartkimgm@gmail.com">smartkimgm@gmail.com</a></p>
      <p class="small">이 페이지는 공개 자료를 정리한 참고용 정보이며, 실제 조건과 금액은 안내 기관의 공고를 따릅니다.</p>
    </div>
    <nav class="footer-links" aria-label="바닥글 메뉴">
      <a href="/">홈</a>
      <a href="/data/schedule-board.html">생활 일정판</a>
      <a href="/data/yangsan-courses.html">양산 강좌</a>
      <a href="/tools/salary-calc.html">실수령액</a>
      <a href="/tools/vat-margin.html">부가세·마진</a>
      <a href="/tools/image-resize.html">이미지 변환</a>
      <a href="/about.html">사이트 소개</a>
      <a href="/privacy.html">개인정보처리방침</a>
    </nav>
  </div>
</footer>
</body>
</html>
"""


def page(title: str, desc: str, keywords: str, canonical: str, body: str) -> str:
    head = HEAD.format(
        title=escape(title),
        desc=escape(desc),
        keywords=escape(keywords),
        canonical=canonical,
        og_title=escape(title.split(" - ")[0]),
    )
    return head + body + FOOT


def render_yangsan(items: list[dict], meta: dict) -> str:
    today = now_kst()
    rows = active_yangsan(items)
    counts = {key: sum(1 for r in rows if r["state"] == key) for key in ACTIVE_STATES}

    if meta["source"] == "live":
        updated = f"마지막 갱신 {meta['fetched_at']} (양산시 통합예약포털 조회)"
        freshness = '<p class="data-note ok">자동 수집에 성공했습니다. 접수 상태와 인원은 조회 시점 기준입니다.</p>'
    elif meta["source"] == "cache":
        updated = f"마지막 성공 수집 {meta['fetched_at']} · 자동 갱신 실패로 저장된 자료를 표시합니다"
        freshness = (
            '<p class="data-note warn">지금은 양산시 사이트에서 새 자료를 받지 못해 '
            f'마지막 성공 자료({escape(str(meta["fetched_at"]))})를 보여 주고 있습니다. '
            "접수 상태가 실제와 다를 수 있으니 신청 전에 원문을 확인하세요.</p>"
        )
    else:
        updated = "수집된 자료 없음"
        freshness = (
            '<p class="data-note warn">강좌 자료를 한 번도 받지 못했습니다. '
            "아래 원문 링크에서 직접 확인하세요.</p>"
        )

    cards = []
    for label, key, cls in (
        ("접수중", "접수중", "ing"),
        ("접수 예정", "접수전", "before"),
        ("대기 접수", "대기자 접수 중", "wait"),
        ("정원 마감", "정원마감", "full"),
    ):
        cards.append(
            f'<div class="stat"><dt>{label}</dt><dd>{counts.get(key, 0)}<small>건</small></dd></div>'
        )

    trs = []
    for r in rows:
        state = escape(r["state"] or "-")
        cls = STATE_CLASS.get(r["state"], "etc")
        cap = escape(r.get("online") or r.get("offline") or "-")
        trs.append(
            "<tr>"
            f'<td><span class="status {cls}">{state}</span></td>'
            f'<td class="title"><a href="{escape(r["url"])}" target="_blank" rel="noopener">{escape(r["title"])}</a>'
            f'<span class="sub-line">{escape(r.get("place") or "-")} · {escape(r.get("target") or "-")}</span></td>'
            f'<td>{escape(r.get("org") or "-")}</td>'
            f'<td class="nowrap">{escape(r.get("period") or "-")}</td>'
            f'<td class="nowrap">{escape(r.get("apply_period") or "-")}</td>'
            f'<td class="nowrap">{cap}</td>'
            f'<td class="num nowrap">{escape(r.get("fee") or "-")}</td>'
            "</tr>"
        )

    if not trs:
        trs.append(
            '<tr><td colspan="7" class="empty">지금 접수 중이거나 접수 예정인 강좌가 없습니다. '
            "원문에서 전체 목록을 확인하세요.</td></tr>"
        )

    body = f"""    <nav class="crumbs" aria-label="위치">
      <a href="/">홈</a><span>/</span>양산시 교육·강좌
    </nav>

    <section class="tool-head">
      <h1>양산시 교육·강좌 접수 현황</h1>
      <p class="lead">
        양산시 통합예약포털에 공개된 교육·강좌 가운데 접수 중이거나 접수 예정인 강좌를
        접수 상태와 기간 순으로 정리합니다. 매일 자동으로 다시 받아 옵니다.
      </p>
      <p class="meta-line">{escape(updated)}</p>
    </section>

    <section style="padding-top:20px">
      {freshness}
      <dl class="stats">
        {''.join(cards)}
        <div class="stat"><dt>표시 강좌</dt><dd>{len(rows)}<small>건</small></dd></div>
      </dl>

      <div class="table-wrap board-table">
        <table>
          <caption>양산시 통합예약포털 교육·강좌 (접수 가능 상태만 표시, 강좌명을 누르면 원문으로 이동)</caption>
          <thead>
            <tr>
              <th scope="col">상태</th>
              <th scope="col">강좌명</th>
              <th scope="col">기관</th>
              <th scope="col">교육기간</th>
              <th scope="col">접수기간</th>
              <th scope="col">정원·접수</th>
              <th scope="col" class="num">수강료</th>
            </tr>
          </thead>
          <tbody>
            {''.join(trs)}
          </tbody>
        </table>
      </div>

      <h3>이 표를 읽는 법</h3>
      <ul>
        <li><strong>접수중</strong>은 지금 신청할 수 있는 강좌, <strong>접수 예정</strong>은 접수 시작일이 남은 강좌, <strong>정원 마감</strong>은 온라인 정원이 찬 강좌입니다. 정원이 차도 오프라인 접수나 대기 접수가 열려 있는 경우가 있습니다.</li>
        <li>정원·접수 인원은 <strong>온라인 접수분</strong>을 먼저 보여 주고, 없으면 오프라인 접수분을 표시합니다. 두 접수가 함께 열린 강좌는 원문에서 확인하세요.</li>
        <li>수강료와 접수 시간(예: 09:00~15:00)은 강좌마다 다릅니다. 신청 직전에 원문을 한 번 더 확인하는 편이 안전합니다.</li>
        <li>양산시는 강좌를 수시로 추가합니다. 표에 없는 강좌는 아래 원문에서 확인할 수 있습니다.</li>
      </ul>

      <div class="callout">
        <strong>신청은 양산시 통합예약포털에서 합니다.</strong>
        표의 강좌명을 누르면 그 강좌의 접수 화면으로 이동합니다.
        전체 목록은 <a href="https://www.yangsan.go.kr/booking/lecture/list.do?mid=0301000000" target="_blank" rel="noopener">양산시 통합예약포털 교육·강좌</a>에서 볼 수 있습니다.
      </div>

      <h3>자료 기준</h3>
      <ul>
        <li>출처: 양산시 통합예약포털 교육·강좌 목록 (<a href="https://www.yangsan.go.kr/booking/lecture/list.do?mid=0301000000" target="_blank" rel="noopener">yangsan.go.kr</a>), 최근 {meta.get('pages', 0)}페이지 수집</li>
        <li>접수 상태·인원·기간은 조회한 시점의 화면 값이며, 이후 바뀔 수 있습니다.</li>
        <li>표시 대상: 접수전·접수중·대기자 접수 중·정원마감 상태의 강좌</li>
      </ul>
      <p class="small">조회 시각: {escape(meta.get('fetched_at') or '자료 없음')} (한국 표준시)</p>

      <h3>다른 정보판</h3>
      <div class="related">
        <a href="/data/schedule-board.html">생활·세무 일정판</a>
        <a href="/">계산기 전체 보기</a>
      </div>
    </section>
"""
    return page(
        "양산시 교육·강좌 접수 현황 - 생활 계산소",
        "양산시 통합예약포털 교육·강좌 가운데 접수 중·접수 예정 강좌의 상태, 접수기간, 교육기간, 정원, 수강료를 매일 자동으로 정리합니다.",
        "양산시 강좌, 양산 교육 신청, 통합예약포털, 시민정보화교육, 평생교육 강좌",
        f"{SITE}/data/yangsan-courses.html",
        body,
    )


def render_schedule(data: dict) -> str:
    today = now_kst().date()
    events = []
    skipped = 0
    for ev in data.get("events", []):
        try:
            status, left = event_status(ev, today)
        except (KeyError, ValueError):
            continue
        if status == "지남":
            skipped += 1
            continue
        events.append((to_date(ev["start"]), ev, status, left))
    events.sort(key=lambda t: (t[0], t[1].get("title", "")))

    upcoming = events[:6]

    highlight = []
    for start, ev, status, left in upcoming:
        cls = "ing" if status == "진행중" else ("soon" if status == "임박" else "plan")
        highlight.append(
            f'<li class="board-item {cls}">'
            f'<span class="board-cat">{escape(ev.get("category", "일정"))}</span>'
            f'<strong>{escape(ev["title"])}</strong>'
            f'<span class="board-date">{start.month}월 {start.day}일'
            + (f"~{to_date(ev['end']).month}월 {to_date(ev['end']).day}일" if ev.get("end") and ev["end"] != ev["start"] else "")
            + f' · <b data-date="{escape(ev.get("end") or ev["start"])}">{escape(dday_label(status, left, ev, today))}</b></span>'
            "</li>"
        )

    groups: dict[str, list[str]] = {}
    for start, ev, status, left in events:
        end = to_date(ev["end"]) if ev.get("end") else start
        cls = {"진행중": "ing", "임박": "soon", "예정": "plan"}.get(status, "plan")
        when = f"{start.month}.{start.day:02d}"
        if end != start:
            when += f" ~ {end.month}.{end.day:02d}"
        source = escape(ev.get("source", ""))
        url = ev.get("url", "")
        src_html = (
            f'<a href="{escape(url)}" target="_blank" rel="noopener">{source}</a>'
            if url
            else source
        )
        row = (
            "<tr>"
            f'<td class="nowrap">{when}</td>'
            f'<td><span class="status {cls}">{escape(status)}</span> '
            f'<b class="dday" data-date="{escape(ev.get("end") or ev["start"])}">{escape(dday_label(status, left, ev, today))}</b></td>'
            f'<td class="title"><strong>{escape(ev["title"])}</strong>'
            f'<span class="sub-line">{escape(ev.get("note", ""))}</span></td>'
            f'<td class="nowrap">{escape(ev.get("who", ""))}</td>'
            f'<td>{src_html}<span class="sub-line">{escape(ev.get("basis", ""))}</span></td>'
            "</tr>"
        )
        groups.setdefault(month_label(start), []).append(row)

    tables = []
    for label, rows in groups.items():
        tables.append(
            f'<h3>{escape(label)}</h3>\n'
            '<div class="table-wrap board-table">\n'
            "  <table>\n"
            "    <thead><tr>"
            '<th scope="col">날짜</th><th scope="col">상태</th>'
            '<th scope="col">일정</th><th scope="col">대상</th><th scope="col">근거</th>'
            "</tr></thead>\n"
            "    <tbody>\n      " + "\n      ".join(rows) + "\n    </tbody>\n"
            "  </table>\n"
            "</div>"
        )

    body = f"""    <nav class="crumbs" aria-label="위치">
      <a href="/">홈</a><span>/</span>생활·세무 일정판
    </nav>

    <section class="tool-head">
      <h1>생활·세무·자격증 일정판</h1>
      <p class="lead">
        신고·납부 기한, 연말정산, 지원금 신청, 자격증 시험처럼 날짜를 놓치면 손해가 생기는
        일정을 공식 자료로 확인해 D-day와 함께 정리합니다. 매일 날짜를 다시 계산합니다.
      </p>
      <p class="meta-line">기준일 {today.isoformat()} (한국 표준시) · 확정된 공식 일정만 표시{' · 지난 일정 ' + str(skipped) + '건은 표시하지 않음' if skipped else ''}</p>
    </section>

    <section style="padding-top:20px">
      <h2 class="compact">가까운 일정</h2>
      <ul class="board-list">
        {''.join(highlight) if highlight else '<li class="board-item plan">가까운 일정이 없습니다.</li>'}
      </ul>

      {''.join(tables)}

      <h3>일정을 읽을 때 주의할 점</h3>
      <ul>
        <li>기한이 <strong>토요일·일요일·공휴일</strong>이면 다음 평일로 밀립니다(국세기본법 제5조). 표의 날짜는 확정된 기한이며, 임시공휴일이 생기면 달라질 수 있습니다.</li>
        <li>일정 옆 <strong>근거</strong>는 법 조문이나 안내 기관 자료입니다. 금액이 걸린 신고는 근거 링크의 원문을 함께 확인하세요.</li>
        <li>아직 공고되지 않은 일정은 넣지 않았습니다. 예를 들어 2027년 근로·자녀장려금 <strong>정기 신청</strong> 날짜는 12월 현재 공고 전이라 표에 없습니다.</li>
        <li>지방세(자동차세·재산세)는 지자체 고지에 따라 금액과 납부 방법이 다르므로 위택스에서 본인 고지 내역을 확인하세요.</li>
      </ul>

      <div class="callout">
        <strong>날짜만 보고 넘기지 마세요.</strong>
        같은 신고라도 대상과 기간이 다릅니다. 부가세 2기 확정신고는 개인 일반과세자가 7~12월분,
        간이과세자가 1~12월분을 같은 날 신고합니다. 표의 &lsquo;대상&rsquo; 칸을 먼저 확인하세요.
      </div>

      <h3>자료 기준</h3>
      <ul>
        <li>국세청 세무일정(2027년), 국세청 보도자료(2026.12.2. 연말정산 간소화 일괄제공), 국세청 장려금 안내</li>
        <li>부가가치세법 제49조·제67조, 소득세법 제70조·제164조, 법인세법 제60조, 지방세법 제128조, 국세기본법 제5조</li>
        <li>고용노동부고시 제2026-60호(2027년 적용 최저임금), 한국생산성본부(KPC) 자격시험 일정</li>
      </ul>
      <p class="small">일정 원본: data/schedule-events.json · 마지막 갱신 {stamp(now_kst())}</p>

      <h3>다른 정보판</h3>
      <div class="related">
        <a href="/data/yangsan-courses.html">양산시 교육·강좌</a>
        <a href="/tools/salary-calc.html">실수령액 계산기</a>
        <a href="/">계산기 전체 보기</a>
      </div>
    </section>

    <script>
    (function () {{
      "use strict";
      function todayKst() {{
        var n = new Date();
        var k = new Date(n.getTime() + (n.getTimezoneOffset() * 60000) + 9 * 3600000);
        return new Date(k.getFullYear(), k.getMonth(), k.getDate());
      }}
      var t = todayKst();
      var nodes = document.querySelectorAll("[data-date]");
      for (var i = 0; i < nodes.length; i++) {{
        var parts = nodes[i].getAttribute("data-date").split("-");
        var d = new Date(+parts[0], +parts[1] - 1, +parts[2]);
        var diff = Math.round((d - t) / 86400000);
        var label = diff === 0 ? "D-DAY" : (diff > 0 ? "D-" + diff : "마감 D+" + (-diff));
        if (nodes[i].classList.contains("dday")) {{
          var sib = nodes[i].previousElementSibling;
          if (diff < 0 && sib) {{ sib.textContent = "지남"; sib.className = "status plan"; }}
        }}
        nodes[i].textContent = label;
      }}
    }})();
    </script>
"""
    return page(
        "생활·세무·자격증 일정판 (D-day) - 생활 계산소",
        "부가세·종합소득세 신고, 연말정산 간소화, 근로장려금, 자동차세, 최저임금, CAT 시험까지 공식 일정을 D-day로 매일 다시 계산해 보여 줍니다.",
        "부가세 신고기한, 종합소득세 신고, 연말정산 간소화, 근로장려금 신청, 자동차세 납부, 2027 최저임금, CAT 시험일정",
        f"{SITE}/data/schedule-board.html",
        body,
    )


# ---------------------------------------------------------------- 실행


def main() -> int:
    ap = argparse.ArgumentParser(description="생활 계산소 데이터 갱신")
    ap.add_argument("--no-net", action="store_true", help="네트워크 요청 없이 캐시로만 렌더")
    ap.add_argument("--check", action="store_true", help="파일을 쓰지 않고 결과만 확인")
    args = ap.parse_args()

    items, meta = collect_yangsan(use_net=not args.no_net)
    courses_html = render_yangsan(items, meta)

    schedule = load_events()
    schedule_html = render_schedule(schedule)

    errors = []
    if meta.get("error"):
        errors.append(meta["error"])

    outputs = {
        DATA_DIR / "yangsan-courses.html": courses_html,
        DATA_DIR / "schedule-board.html": schedule_html,
    }

    changed = []
    for path, text in outputs.items():
        old = path.read_text(encoding="utf-8") if path.exists() else ""
        if old != text:
            changed.append(path.name)
            if not args.check:
                write_atomic(path, text)

    run_log = {
        "ran_at": stamp(now_kst()),
        "yangsan_source": meta.get("source"),
        "yangsan_fetched_at": meta.get("fetched_at"),
        "yangsan_items_total": len(items),
        "yangsan_items_active": len(active_yangsan(items)),
        "yangsan_pages": meta.get("pages"),
        "schedule_events": len(schedule.get("events", [])),
        "changed": changed,
        "errors": errors,
    }
    if not args.check:
        write_json(CACHE_DIR / "last-run.json", run_log)

    print(json.dumps(run_log, ensure_ascii=False))
    return 0 if meta.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
