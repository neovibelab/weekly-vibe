#!/usr/bin/env python3
"""드롭에서 올린 리포트 행에 `report` 표시를 달고 시효에 밀린 것을 되살린다.

**왜 있나** (2026-12-06 대표 「뉴스와 리서치 등을 파악하는 용도」). 주간 `/report-scan`의
리포트는 `send_report_drop.py`가 `collector='newsroom'`으로 적재해 왔는데 **표시가 없어
뉴스와 구분되지 않았다.** 그래서 뉴스와 같은 상한 · 시제 시효를 맞았다 - 2026-12-06 실측에서
kocca.kr URL 10건 중 **archived 8 · pending 2 · picked 0**이다. 표시를 그날 붙였고
(`send_report_drop.py` · `pool_maintenance.py` 면제) **이 스크립트는 그 앞에 쌓인 행을 맞춘다.**

**무엇을 하나** - `drops/*.md`를 전부 파싱해 URL 집합을 만들고 그 URL의 radar_items 행에
ⓐ `tags`에 `report`를 더하고 ⓑ `status='archived'`이면 `pending`으로 되살린다.
`filtered_out` · `rejected`는 **건드리지 않는다** - 사람이나 게이트가 내린 판정이다.

**드롭 파일이 정본이다.** 발행처 이름이나 도메인으로 추정하지 않는다 - KOCCA는 뉴스룸
수집기에도 있어 추정하면 뉴스가 섞인다.

**URL만으로도 모자라 `collector='newsroom'`을 같이 본다** (2026-12-06 · run-audit 1바퀴 지적 8).
첫 판이 URL만 맞춰 **다른 수집기가 같은 주소로 들인 2행(Luminate · vibe_search와 newsletter)**에도
표시를 붙였고, 그중 하나는 풀 탭과 리서치 탭에 같이 떴다. 드롭이 적재한 행은 전부 newsroom이다.

**다시 돌려도 안전하다** - 이미 표시가 있고 pending인 행은 건너뛴다.

사용:
    python scripts/tag_report_rows.py              # 미리보기만
    python scripts/tag_report_rows.py --apply      # 실제로 고친다
    python scripts/tag_report_rows.py --apply --limit 1   # 한 건만

env - `SUPABASE_URL` · `SUPABASE_KEY`(secret key). 로컬은 `nvl-vibe-radar/.env`에서 읽는다.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

from send_report_drop import parse_drop_items  # noqa: E402  드롭 파싱 정본을 복제하지 않는다

TAG = "report"


def _load_env():
    if os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_KEY"):
        return
    env = ROOT.parent / "nvl-vibe-radar" / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def _req(path, method="GET", body=None):
    url = os.environ["SUPABASE_URL"].rstrip("/") + "/rest/v1/" + path
    key = os.environ["SUPABASE_KEY"]
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers={
        "apikey": key, "Authorization": f"Bearer {key}",
        "Content-Type": "application/json", "Prefer": "return=representation",
    })
    with urllib.request.urlopen(r, timeout=30) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw) if raw.strip() else []


def drop_urls():
    urls = {}
    for p in sorted((ROOT / "drops").glob("*.md")):
        try:
            for it in parse_drop_items(p.read_text(encoding="utf-8")):
                urls[it["url"]] = p.name
        except Exception as e:
            print(f"  [경고] {p.name} 파싱 실패: {str(e)[:80]}")
    return urls


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="실제로 고친다(없으면 미리보기)")
    ap.add_argument("--limit", type=int, default=0, help="고칠 건수 상한(시험용)")
    ap.add_argument("--unmark-stray", action="store_true",
                    help="드롭이 적재하지 않은 행(newsroom이 아닌데 표시가 붙은 것)에서 표시를 뗀다")
    args = ap.parse_args()

    _load_env()
    if not os.environ.get("SUPABASE_URL") or not os.environ.get("SUPABASE_KEY"):
        print("[중단] SUPABASE_URL/KEY 가 없다")
        return 1

    urls = drop_urls()
    print(f"드롭 파일에서 URL {len(urls)}개를 받았다")
    tagged = restored = skipped = 0
    for url, drop_name in urls.items():
        q = ("radar_items?select=id,title,status,tags,collector&collector=eq.newsroom&url=eq."
             + urllib.parse.quote(url, safe=""))
        try:
            rows = _req(q)
        except urllib.error.HTTPError as e:
            print(f"  [경고] 조회 실패 {url[:60]}: {e}")
            continue
        for row in rows:
            tags = row.get("tags") or []
            if not isinstance(tags, list):
                tags = []
            need_tag = TAG not in tags
            need_restore = row.get("status") == "archived"
            if not need_tag and not need_restore:
                skipped += 1
                continue
            patch = {}
            if need_tag:
                patch["tags"] = tags + [TAG]
            if need_restore:
                patch["status"] = "pending"
            mark = []
            if need_tag:
                mark.append("표시")
            if need_restore:
                mark.append("되살림")
            print(f"  {'·'.join(mark)} | {row.get('status')} | {drop_name} | {row.get('title', '')[:50]}")
            if args.apply:
                try:
                    _req("radar_items?id=eq." + row["id"], method="PATCH", body=patch)
                except urllib.error.HTTPError as e:
                    print(f"    [실패] {e}")
                    continue
            if need_tag:
                tagged += 1
            if need_restore:
                restored += 1
            if args.limit and (tagged + restored) >= args.limit:
                print("  (상한 도달)")
                break
        else:
            continue
        break

    if args.unmark_stray:
        try:
            stray = _req("radar_items?select=id,title,tags,collector"
                         "&tags=cs.%7B" + TAG + "%7D&collector=neq.newsroom")
        except urllib.error.HTTPError as e:
            stray = []
            print(f"  [경고] 잘못 붙은 표시 조회 실패: {e}")
        for row in stray:
            tags = [t for t in (row.get("tags") or []) if t != TAG]
            print(f"  표시 뗀다 | {row.get('collector')} | {row.get('title', '')[:50]}")
            if args.apply:
                _req("radar_items?id=eq." + row["id"], method="PATCH", body={"tags": tags})
        print(f"  드롭이 적재하지 않은 행 {len(stray)}건")

    head = "고쳤다" if args.apply else "고칠 것"
    print(f"\n{head} - 표시 {tagged}건 · 되살림 {restored}건 · 그대로 {skipped}건")
    if not args.apply and (tagged or restored):
        print("실제로 고치려면 --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
