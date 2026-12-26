#!/usr/bin/env python3
"""유튜브에서 받은 인터뷰 자료를 30일마다 새로 받거나 지운다 (2026-12-27 신설).

왜 - 유튜브 API 정책은 받은 자료를 30일 넘게 그대로 두지 못하게 한다. 새로 받거나 지워야 한다
  (https://developers.google.com/youtube/terms/developer-policies). interview_ingest.py가 2026-07부터 쌓기만 해서
  12-27에 세어 보니 유튜브 행 1,100건 가운데 988건이 30일을 넘겼다. 설계 = NVL 바이브-레이더/2-수집과-분석/60 표 5번.

무엇을 하나 (collector=interview이고 주소가 유튜브 영상인 행만)
  - 안 쓰는 행(filtered_out · archived 등) - AGE일이 지나면 지운다. 다시 들어오지 않는다(수집은 최근 14일 영상만 받는다).
  - 쓰는 행(pending · picked)과 살아 있는 타깃의 근거 - AGE일마다 제목과 설명을 다시 받아 한국어 제목과 요약을 새로 쓴다.
    유튜브에서 없어진 영상이면 지운다. 다시 받은 날은 filter_reason에 「유튜브 확인 2026-12-27」로 적는다.
  AGE = 22 - 화 · 금에 돈다. 한 번을 빠뜨려 이레가 비어도 30일을 안 넘긴다.

안전 - 타깃의 근거를 못 읽으면 아무것도 안 지운다. 유튜브가 답을 안 주거나 물은 영상의 절반도 안 돌려주면 「없어진 영상」을
  하나도 안 지운다(열쇠나 한도 문제로 본다). 다시 받지 못한 행이 남으면 끝 코드 1이라 GitHub가 실패 메일을 보낸다.
안 보는 것 - 다른 수집기가 메일이나 기사에서 가져온 유튜브 주소(API로 받은 자료가 아니다) · 메인 추천 영상(레이더 appendix_pick.py가 매일 다시 받는다).

사용 (--apply가 없으면 세기만 한다)
  python scripts/youtube_tidy.py              # 지울 것과 다시 받을 것의 수
  python scripts/youtube_tidy.py --apply      # 실제로 지우고 다시 받는다 (interview-ingest.yml 끝 단계)
  python scripts/youtube_tidy.py --selftest   # 네트워크 안 탄다
env: SUPABASE_URL · SUPABASE_KEY · YOUTUBE_API_KEY · ANTHROPIC_API_KEY(다시 받은 글의 한국어 제목과 요약)
"""
from __future__ import annotations

import datetime
import os
import re
import sys
from collections import Counter

import requests

AGE = 22
LIVE = ("pending", "picked")
MARK = "유튜브 확인 "
VIDEO = re.compile(r"^https?://(?:www\.|m\.)?(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/)|youtu\.be/)([\w-]{11})")


def video_id(url: str) -> str | None:
    m = VIDEO.match(url or "")
    return m.group(1) if m else None


def _when(row: dict) -> datetime.datetime:
    """마지막으로 유튜브에서 받은 때 - 다시 받은 표시가 있으면 그날, 없으면 처음 쌓은 때."""
    m = re.fullmatch(re.escape(MARK) + r"(\d{4}-\d{2}-\d{2})", row.get("filter_reason") or "")
    if m:
        return datetime.datetime.fromisoformat(m.group(1) + "T00:00:00+00:00")
    return datetime.datetime.fromisoformat(row["created_at"].replace("Z", "+00:00"))


def plan(rows: list, now: datetime.datetime, keep_ids=frozenset()) -> tuple:
    """(지울 행, 다시 받을 행)."""
    cut = now - datetime.timedelta(days=AGE)
    due = [r for r in rows if video_id(r.get("url")) and _when(r) < cut]
    live = [r for r in due if r.get("status") in LIVE or r["id"] in keep_ids]
    return [r for r in due if r not in live], live


def gone(asked: list, got: dict) -> list:
    """유튜브가 안 돌려준 영상의 행. 절반도 안 돌아왔으면 빈 목록 - 영상이 없어진 것이 아니라 답이 이상한 것이다."""
    if len(got) * 2 < len({video_id(r["url"]) for r in asked}):
        return []
    return [r for r in asked if video_id(r["url"]) not in got]


def snippets(ids: list) -> dict:
    """{영상: (제목, 설명)}. 못 받으면 예외를 그대로 올린다. 50개에 1단위다."""
    out = {}
    for i in range(0, len(ids), 50):
        r = requests.get("https://www.googleapis.com/youtube/v3/videos", timeout=20,
                         params={"part": "snippet", "id": ",".join(ids[i:i + 50]), "key": os.environ["YOUTUBE_API_KEY"]})
        if r.status_code != 200:
            raise RuntimeError(f"유튜브 답 {r.status_code}")   # 주소에 열쇠가 들어 있어 예외 글을 그대로 안 찍는다
        for it in r.json().get("items") or []:
            out[it["id"]] = (it["snippet"].get("title") or "", it["snippet"].get("description") or "")
    return out


def delete(rows: list) -> int:
    from pool_maintenance import _base, _hdr
    n = 0
    for i in range(0, len(rows), 100):
        r = requests.delete(_base(), headers={**_hdr(), "Prefer": "count=exact,return=minimal"}, timeout=30,
                            params={"id": "in.(%s)" % ",".join(x["id"] for x in rows[i:i + 100])})
        r.raise_for_status()
        n += int((r.headers.get("Content-Range") or "*/0").split("/")[-1] or 0)
    return n


def renew(rows: list, got: dict, today: str) -> int:
    """다시 받은 제목과 설명으로 한국어 제목과 요약을 새로 쓴다. 못 쓴 행은 표시를 안 남겨 다음 실행이 다시 한다."""
    from interview_ingest import classify, html_to_text
    from pool_maintenance import _base, _hdr
    n = 0
    for r in rows:
        title, desc = got.get(video_id(r["url"]), ("", ""))
        if not title:
            continue
        c = classify(title, html_to_text(desc)[:2000], "video")
        if c.get("_failed") or not c.get("title_ko") or not c.get("summary_ko"):
            continue
        summary = f"{c['person_ko']} - {c['summary_ko']}" if c.get("person_ko") else c["summary_ko"]
        p = requests.patch(_base(), headers={**_hdr(), "Content-Type": "application/json", "Prefer": "return=minimal"}, timeout=15,
                           params={"id": f"eq.{r['id']}"}, json={"title": c["title_ko"][:500], "summary": summary, "filter_reason": MARK + today})
        n += p.status_code in (200, 204)
    return n


def main() -> int:
    return _selftest() if "--selftest" in sys.argv else run("--apply" in sys.argv)


def run(apply: bool, now: datetime.datetime | None = None) -> int:
    from pool_maintenance import _base, _fetch_paged, aim_source_ids
    rows = _fetch_paged(_base(), {"select": "id,url,status,created_at,filter_reason", "collector": "eq.interview"})
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        aims = aim_source_ids(strict=True)
    except Exception as e:   # noqa: BLE001
        print("[멈춤] 타깃의 근거를 못 읽어 아무것도 안 지운다 - %s" % type(e).__name__)
        return 1
    drop, live = plan(rows, now, aims)
    print("인터뷰 %d행 가운데 유튜브 %d행" % (len(rows), sum(1 for r in rows if video_id(r.get("url")))))
    print("지울 것(안 쓰는 행) %d - %s" % (len(drop), dict(Counter(r["status"] for r in drop))))
    print("다시 받을 것(쓰는 행) %d - %s" % (len(live), dict(Counter(r["status"] for r in live))))
    if not apply:
        print("--apply가 없어 아무것도 안 바꿨다")
        return 0
    print("[지움] 안 쓰는 행 %d" % delete(drop))
    if not live:
        return 0
    try:
        got = snippets(sorted({video_id(r["url"]) for r in live}))
    except Exception as e:   # noqa: BLE001
        print("[건너뜀] 유튜브에 못 물었다 - %s" % str(e)[:60])
        return 1
    lost = gone(live, got)
    print("[지움] 유튜브에서 없어진 영상 %d" % (delete(lost) if lost else 0))
    done = renew(live, got, now.date().isoformat())
    print("[다시 받음] %d / %d" % (done, len(live) - len(lost)))
    return 0 if done == len(live) - len(lost) else 1


def _run_test(now: datetime.datetime, rows: list) -> dict:
    """run이 실제로 보내는 요청 - 데이터베이스와 유튜브, 분류를 가짜로 끼운다."""
    from types import SimpleNamespace as NS
    from unittest import mock
    import interview_ingest
    import pool_maintenance
    said = {"title_ko": "새 제목", "summary_ko": "새 요약", "person_ko": "사람"}

    def go(apply=True, aims=lambda strict=False: {"aim"}, items=None, answer=said):
        sent = []

        def seen(kind):
            return lambda url, params=None, **k: sent.append((kind, params["id"], k.get("json"))) or NS(
                status_code=204, headers={"Content-Range": "*/1"}, raise_for_status=lambda: None)
        got = {"items": [{"id": v, "snippet": {"title": "t", "description": "d"}} for v in items or []]}
        with mock.patch.dict(os.environ, {"SUPABASE_URL": "http://x", "SUPABASE_KEY": "k", "YOUTUBE_API_KEY": "y"}), \
                mock.patch.object(pool_maintenance, "_fetch_paged", lambda *a: rows), mock.patch.object(pool_maintenance, "aim_source_ids", aims), \
                mock.patch.object(interview_ingest, "classify", lambda *a: answer), mock.patch("builtins.print"), \
                mock.patch.object(requests, "delete", seen("지움")), mock.patch.object(requests, "patch", seen("고침")), \
                mock.patch.object(requests, "get", lambda *a, **k: NS(status_code=200, json=lambda: got)):
            return run(apply, now), sent

    def broken(strict=False):
        if strict:
            raise OSError("x")
        return set()
    fixed = [("고침", "eq." + i, {"title": "새 제목", "summary": "사람 - 새 요약", "filter_reason": MARK + now.date().isoformat()}) for i in ("old-live", "renewed-old", "aim")]
    return {"세기만": go(apply=False) == (0, []), "근거를 못 읽으면 멈춤": go(aims=broken) == (1, []),
            "지우고 다시 받기": go(items=["v" * 11]) == (0, [("지움", "in.(old-out)", None)] + fixed),
            "못 받으면 실패로 끝": go(items=[]) == (1, [("지움", "in.(old-out)", None)]) and go(items=["v" * 11], answer={"_failed": True})[0] == 1}


def _selftest() -> int:
    now = datetime.datetime(2026, 12, 27, tzinfo=datetime.timezone.utc)

    def row(i, status, day, vid="v" * 11, mark=None):
        return {"id": i, "status": status, "url": "https://www.youtube.com/watch?v=" + vid, "created_at": day + "T00:00:00Z", "filter_reason": mark}
    rows = [row("old-out", "filtered_out", "2026-11-01"), row("new-out", "filtered_out", "2026-12-20"), row("old-live", "pending", "2026-11-01"),
            row("renewed", "pending", "2026-07-01", mark=MARK + "2026-12-06"), row("renewed-old", "picked", "2026-07-01", mark=MARK + "2026-11-20"),
            row("aim", "archived", "2026-10-01"), dict(row("article", "archived", "2026-07-01"), url="https://a.com/youtubes-battle/")]
    drop, live = plan(rows, now, {"aim"})
    asked = [row(str(i), "pending", "2026-11-01", vid=str(i) * 11) for i in range(4)]
    res = {
        "한 번 빠져도 30일 안": AGE + 7 < 30,
        "지울 것": [r["id"] for r in drop] == ["old-out"],
        "다시 받을 것": [r["id"] for r in live] == ["old-live", "renewed-old", "aim"],
        "주소": [video_id(u) for u in ("https://youtu.be/abcdefghijk", "https://www.youtube.com/shorts/abcdefghijk", "https://www.youtube.com/watch?t=1&v=abcdefghijk",
                                     "https://a.com/youtube", "")] == ["abcdefghijk"] * 3 + [None, None],
        "없어진 영상": [r["id"] for r in gone(asked, {"0" * 11: 1, "1" * 11: 1, "2" * 11: 1})] == ["3"],
        "답이 이상하면 안 지운다": gone(asked, {"0" * 11: 1}) == [] and gone(asked, {}) == [],
    }
    res.update(_run_test(now, rows))
    good = all(res.values())
    print("selftest %s - %s" % ("OK" if good else "FAIL", " · ".join(f"{k} {v}" for k, v in res.items())))
    return 0 if good else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:   # noqa: BLE001
        pass
    raise SystemExit(main())
