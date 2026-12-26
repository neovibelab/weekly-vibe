#!/usr/bin/env python3
"""radar_items 풀 유지보수 - 현황 집계(--stats) + pending 상한 + 픽 시효 + 시제 시효(--apply)

집계: status × collector × 나이 분포.
정리 ①: 자동수집 pending을 collector별 상한만 남기고 초과분 → status=archived.
  자르는 순서는 시제 우선(바이브 > 시그널 > 미판정 > 배경), 같은 층에서 최신순.
  manual 등 사람이 만든 status는 영구 보존.
정리 ②: picked가 PICKED_MAX_DAYS(20일, status_updated_at 기준) 넘게 머물면 → archived.
  인터뷰 픽은 면제. 픽 버튼은 2026-09-10에 없앴고 남은 2건을 이 규칙이 정리한다.
정리 ②-b: 시제별 나이 시효. 바이브 14일 · 시그널 7일 · 뉴스 3일. 미판정은 면제.
  인터뷰는 collector 통째로 면제.
면제: 살아있는 타깃(aims open·drafting)의 근거 신호는 ①·②-b에서 빼 준다.
  타깃을 세워뒀는데 근거가 사라지면 2 리서치 보고서가 빈손으로 시작한다.

  매일 자동 실행. --apply 없으면 대상 미리보기만(DB 변경 0).
  매일 자동 실행. --apply 없으면 대상 미리보기만(DB 변경 0).

대시보드는 archived를 기본 뷰에서 숨긴다(app.py status!=archived·dashboard inPool).
?status=archived로 조회·복구 가능(status를 pending으로 되돌리면 부활).

env: SUPABASE_URL, SUPABASE_KEY
사용:
  python scripts/pool_maintenance.py --stats           # 분포 + 정리 대상 미리보기
  python scripts/pool_maintenance.py --stats --apply    # + 실제 전환·삭제
"""
import datetime
import os
import sys
from collections import Counter

import requests

# 자동수집 pending 풀에서 created_at 최신순 POOL_KEEP개만 유지, 초과분(오래된 것) → archived.
# MANAGED_COLLECTORS 밖(manual)은 정리 대상 아님(영구 보존).
POOL_KEEP = 50
MANAGED_COLLECTORS = {"newsletter", "newsroom", "vibe_search", "interview", "gnews", "feed"}
# gnews·feed는 2026-09-10까지 이 집합에 없어 상한도 시효도 없이 쌓였다.
# gnews는 질의 31개로 유입이 가장 커서 별도 상한을 준다(실측 하루 40~180건).
# 상한은 폭주 안전판일 뿐이다. 실제 관리는 시제 시효가 한다.
# 100은 당일 들어온 좋은 신호를 잘랐다(2026-09-10 미리보기 실측).
# 풀 뷰는 gnews + vibe_search + feed 셋이다(나머지는 별도 탭).
# 140 + 50 + 30이라 실측 규모는 200 안쪽이다 (2026-09-10 대표 지시).
GNEWS_KEEP = 140
FEED_KEEP = 30
# interview 전용 상한 - 뉴스성 수집과 성격이 달라 같은 50을 쓰지 않는다.
# 인터뷰는 에버그린 소재라 픽 시효도 면제받는다(picked_expiry_targets 참조).
# 상한 관리 자체는 2026-08-26 대표 결정(pending 504건이 대시보드 노이즈).
INTERVIEW_KEEP = 200
# 픽 시효(일) - status_updated_at(픽 시점) 기준. 인터뷰 픽은 면제. (2026-07-09 대표 확정: 20일)
PICKED_MAX_DAYS = 20



def _base() -> str:
    return os.environ["SUPABASE_URL"].rstrip("/") + "/rest/v1/radar_items"


def _hdr() -> dict:
    k = os.environ["SUPABASE_KEY"]
    return {"apikey": k, "Authorization": f"Bearer {k}"}


def _fetch_paged(url: str, params: dict) -> list[dict]:
    # PostgREST는 limit과 무관하게 서버 max-rows(기본 1,000)로 응답을 자른다 -
    # 테이블이 1,000행을 넘으면 부분 데이터로 계산해 정리 대상을 놓친다(2026-07-14 실측).
    # Range 헤더로 전 행을 페이지 순회. 고정 정렬로 페이지 간 중복·누락 방지
    # (기본 id.asc, id 없는 테이블은 params의 order가 우선).
    out: list[dict] = []
    page = 1000
    lo = 0
    while True:
        r = requests.get(url, headers={**_hdr(), "Range": f"{lo}-{lo + page - 1}"},
                         params={"order": "id.asc", **params}, timeout=30)
        r.raise_for_status()
        rows = r.json()
        out.extend(rows)
        if len(rows) < page:
            return out
        lo += page


def fetch_all() -> list[dict]:
    # **면제·시효에 쓰는 칸은 여기 실려야 한다** - 안 실으면 그 판정이 조용히 전부 거짓이 된다.
    # 2026-12-06 실측 - `tags`가 빠져 `_is_report`가 26,833행에서 전부 False였고
    # 상한 대상 251건 중 **79건이 리포트**였다(같은 행에 tags만 실으면 0건이다).
    # 에러도 경고도 안 나고 **면제 호출 세 자리를 지워도 결과가 같다.**
    # `tense`는 아직 안 싣는다 - 넣으면 시제 시효가 그날 바로 돌아 이번 변경과 무관한
    # archive가 난다(pending 중 시제가 있는 행 519 · 그중 지금 시효에 걸리는 것 41건).
    # 그 자리는 따로 본다.
    return _fetch_paged(_base(), {
        "select": "id,status,collector,created_at,status_updated_at,source,title,tags",
    })


def _age_days(row, now):
    ca = row.get("created_at")
    if not ca:
        return None
    try:
        dt = datetime.datetime.fromisoformat(ca.replace("Z", "+00:00"))
        return (now - dt).days
    except Exception:
        return None


def _bucket(days):
    if days is None:
        return "미상"
    if days <= 2:
        return "0-2일"
    if days < 7:
        return "3-6일"
    if days < 14:
        return "7-13일"
    if days < 30:
        return "14-29일"
    return "30일+"


def print_stats(rows, now):
    print(f"총 {len(rows)}건\n")
    print("[status별]")
    for s, n in Counter(r.get("status") for r in rows).most_common():
        print(f"  {s}: {n}")
    print("\n[collector별]")
    for c, n in Counter(r.get("collector") for r in rows).most_common():
        print(f"  {c}: {n}")
    print("\n[나이별]")
    ab = Counter(_bucket(_age_days(r, now)) for r in rows)
    for b in ["0-2일", "3-6일", "7-13일", "14-29일", "30일+", "미상"]:
        if ab.get(b):
            print(f"  {b}: {ab[b]}")
    print("\n[status × collector]")
    for (s, c), n in Counter((r.get("status"), r.get("collector")) for r in rows).most_common():
        print(f"  {s} / {c}: {n}")


# 상한 초과분을 자를 때의 우선순위 (2026-09-10 대표 지시).
# created_at 최신순으로만 남기면 5일 된 바이브가 오늘 들어온 단신에 밀린다.
# 레이더의 목적이 「곧」 포착이라 그 반대여야 한다. 숫자가 작을수록 오래 남긴다.
TENSE_RANK = {"soon": 0, "now": 1, None: 2, "brief": 3, "done": 3}
TENSE_RANK_DEFAULT = 2


def _keep_rank(row):
    """정렬 키 - (시제 우선순위, 최신순). 앞쪽이 남고 뒤쪽이 잘린다."""
    r = TENSE_RANK.get(row.get("tense"), TENSE_RANK_DEFAULT)
    return (r, _neg_ts(row.get("created_at") or ""))


def _neg_ts(s: str):
    """문자열 타임스탬프를 내림차순 정렬용으로 뒤집는다."""
    return tuple(-ord(c) for c in s)


def archive_targets(rows, now, exempt_ids=frozenset()):
    # 자동수집 collector의 pending을 created_at 최신순 POOL_KEEP개만 남기고
    # 초과분(오래된 것)을 archived 대상으로. manual·기타 status는 여기서 안 다룸.
    #
    # exempt_ids - 살아있는 타깃(aims)의 근거 신호. 타깃을 세워뒀는데 근거가
    # 사라지면 2 리서치 보고서가 빈손으로 시작한다. 2026-09-02에 신설했고 그때는 보호
    # 묶음 멤버도 함께 면제했는데, 묶음이 폐기돼 09-10에 타깃 하나만 남겼다.
    over = []
    for coll in sorted(MANAGED_COLLECTORS):
        keep = {"interview": INTERVIEW_KEEP, "gnews": GNEWS_KEEP,
                "feed": FEED_KEEP}.get(coll, POOL_KEEP)
        pend = [r for r in rows
                if r.get("status") == "pending" and r.get("collector") == coll
                and r.get("id") not in exempt_ids and not _is_report(r)]
        # 시제 우선, 같은 층에서 최신순. 뒤쪽이 잘린다.
        pend.sort(key=_keep_rank)
        over.extend(pend[keep:])  # 상한 초과분 = 오래된 것
    return [(r, _age_days(r, now)) for r in over]


def _picked_age_days(row, now):
    """픽 시효 나이 - status_updated_at(픽 시점) 우선, 없으면 created_at 폴백."""
    ts = row.get("status_updated_at") or row.get("created_at")
    if not ts:
        return None
    try:
        dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return (now - dt).days
    except Exception:
        return None


def aim_source_ids(strict: bool = False) -> set:
    """살아있는 타깃(open·drafting)의 근거 신호 id. aims 테이블이 없으면 빈 집합.
    strict면 못 읽었을 때 예외를 올린다 - 지우는 쪽(youtube_tidy.py)은 빈 집합을 받으면 근거까지 지운다.

    타깃이 레이더의 출구가 되면서(v15) 근거 보존의 기준도 묶음에서 타깃으로 옮겨간다.
    이관 기간에는 둘 다 면제한다.
    """
    try:
        url = os.environ["SUPABASE_URL"].rstrip("/") + "/rest/v1/aims"
        rows = _fetch_paged(url, {"select": "id,status,source_ids", "order": "id.asc"})
    except Exception as e:
        if strict:
            raise
        log_skip = str(e)[:80]
        print(f"  (aims 조회 생략: {log_skip})")
        return set()
    out = set()
    for a in rows:
        if a.get("status") in ("open", "drafting"):
            for sid in (a.get("source_ids") or []):
                out.add(sid)
    return out


# 시제별 나이 시효 (2026-09-10 신설, 대표 판단).
# 구 묶음 시효(10일)는 묶음에 걸리는데 묶음이 2026-09-02 폐기라
# 실질 무효였다. pending에는 나이 규칙이 아예 없었다.
# 시제 축을 수명에 쓴다 - 바이브(아직 안 온 것)는 며칠 지나도 유효하고,
# 배경(끝났거나 한 번 있는 일)은 재료라 금방 낡는다.
TENSE_MAX_DAYS = {"soon": 14, "now": 7, "brief": 3, "done": 3}
# 미판정은 시효를 걸지 않는다(2026-09-10 미리보기 실측).
# 판정을 안 돌려서 지워지는 일이 생기면 안 된다.
# 판정이 붙으면 그때부터 위 표가 적용된다. 상한이 안전판이다.
TENSE_MAX_DAYS_DEFAULT = None
# 인터뷰는 시제 시효에서 면제한다 - classify_tense가 인터뷰를 판정 대상에서 빼기
# 때문에(2026-09-02 대표 결정: 릴스 소재에 「곧」을 묻는 건 축이 안 맞는다)
# 시제가 늘 비어 있고, 기본값 7일을 걸면 203건이 통째로 날아간다.
# 인터뷰 관리는 INTERVIEW_KEEP 상한이 맡는다.
TENSE_EXEMPT_COLLECTORS = {"interview"}

# 리포트는 뉴스가 아니다 - 상한 · 시제 시효 · 픽 시효 셋에서 면제한다 (2026-12-06).
# 주간 `/report-scan`이 드롭으로 올리고 `send_report_drop.py`가 `tags`에 `report`를 남긴다.
# **면제 전 실측** - kocca.kr URL 10건 중 archived 8 · pending 2 · picked 0이고
# 콕핏에서 고른 것이 0건이다. 리포트는 발행 반년 뒤에도 자료라 뉴스 3일 · 시그널 7일
# 시효에 걸릴 물건이 아니었다. 인터뷰 면제(위)와 같은 사유다.
# 관리 수단은 발행처 수 자체가 적다는 것(주간 드롭 1~5건)이고 상한을 따로 두지 않는다.
# 되돌림 = `weekly-vibe/CLAUDE.md` 「되돌림 조건」의 「리포트 시효 면제」 행.
REPORT_TAG = "report"


def _is_report(row) -> bool:
    tags = row.get("tags")
    return isinstance(tags, list) and REPORT_TAG in tags


def tense_expiry_targets(rows, now, exempt_ids=frozenset()):
    """시제별 나이를 넘긴 pending을 archived 대상으로."""
    out = []
    for r in rows:
        if r.get("status") != "pending":
            continue
        if (r.get("collector") not in MANAGED_COLLECTORS or r.get("collector") in TENSE_EXEMPT_COLLECTORS):
            continue
        if r.get("id") in exempt_ids or _is_report(r):
            continue
        age = _age_days(r, now)
        if age is None:
            continue
        limit = TENSE_MAX_DAYS.get(r.get("tense"), TENSE_MAX_DAYS_DEFAULT)
        if limit is None:
            continue
        if age >= limit:
            out.append((r, age, limit))
    return out

def picked_expiry_targets(rows, now):
    # 픽 시효: PICKED_MAX_DAYS 초과 → archived. 나이 미상은 보존(안전 우선).
    # 묶음 면제는 2026-09-10 제거(묶음 폐기). 픽 버튼도 같은 날 없앴고 남은 2건을
    # 이 규칙이 정리한다.
    # collector='interview'는 면제 - 인터뷰는 에버그린 소재라 소스 뱅크 이관 전까지 픽 보존
    #   (2026-07-09 인터뷰 수집기 신설). 20일 시효는 뉴스성 픽에만 적용.
    out = []
    for r in rows:
        if r.get("status") != "picked" or r.get("collector") == "interview" or _is_report(r):
            continue
        age = _picked_age_days(r, now)
        if age is not None and age >= PICKED_MAX_DAYS:
            out.append((r, age))
    out.sort(key=lambda t: -(t[1] or 0))
    return out


def _archive(item_id) -> int:
    r = requests.patch(
        _base(),
        headers={**_hdr(), "Content-Type": "application/json", "Prefer": "return=minimal"},
        params={"id": f"eq.{item_id}"}, json={"status": "archived"}, timeout=15,
    )
    return r.status_code


def main() -> int:
    do_apply = "--apply" in sys.argv
    rows = fetch_all()
    now = datetime.datetime.now(datetime.timezone.utc)

    if "--stats" in sys.argv:
        print_stats(rows, now)

    # 상한 면제 - 살아있는 타깃(aims)의 근거 신호. 조회 실패는 빈 집합(면제 없음)이
    # 아니라 정리 자체를 건너뛰는 쪽이 안전하지만, 상한은 노이즈 관리라 면제 없이 진행한다.
    # 묶음 멤버 면제는 2026-09-10 제거(묶음 폐기 - 면제할 멤버가 없다).
    exempt = aim_source_ids()

    targets = archive_targets(rows, now, exempt)
    tense_targets = tense_expiry_targets(rows, now, exempt)
    # 상한 초과분과 겹칠 수 있으니 id로 합친다
    _seen = {r.get('id') for r, _ in targets}
    tense_targets = [t for t in tense_targets if t[0].get('id') not in _seen]
    mc = "·".join(sorted(MANAGED_COLLECTORS))
    print(f"\n[archive 대상 ① pending 상한] {len(targets)}건 (최신 {POOL_KEEP}개 유지 · {mc} pending 대상 · manual 영구 · 근거 면제 {len(exempt)}건)")
    for r, age in targets[:30]:
        print(f"  [{r.get('collector')}] {age}일 | {(r.get('title') or '')[:50]}")
    if len(targets) > 30:
        print(f"  … 외 {len(targets) - 30}건")

    picked_targets = picked_expiry_targets(rows, now)
    print(f"\n[archive 대상 ② 픽 시효] {len(picked_targets)}건 (picked {PICKED_MAX_DAYS}일+)")
    for r, age in picked_targets[:30]:
        print(f"  {age}일 | {(r.get('title') or '')[:50]}")
    if len(picked_targets) > 30:
        print(f"  … 외 {len(picked_targets) - 30}건")

    print(f"\n[archive 대상 ② 시제 시효] {len(tense_targets)}건 (바이브 {TENSE_MAX_DAYS['soon']}일 · 시그널 {TENSE_MAX_DAYS['now']}일 · 배경 {TENSE_MAX_DAYS['brief']}일)")
    for r, age, lim in tense_targets[:20]:
        print(f"  [{r.get('tense') or '미판정'}] {age}일/{lim} | {(r.get('title') or '')[:46]}")
    if len(tense_targets) > 20:
        print(f"  … 외 {len(tense_targets) - 20}건")
    targets = targets + [(r, a) for r, a, _ in tense_targets]

    if do_apply:
        all_targets = targets + picked_targets
        done = sum(1 for r, _ in all_targets if _archive(r["id"]) in (200, 204))
        print(f"\narchived 전환 완료: {done}/{len(all_targets)} (pending {len(targets)} + 픽시효 {len(picked_targets)})")
    else:
        print("\n(미리보기 - 실제 전환·삭제는 --apply)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
