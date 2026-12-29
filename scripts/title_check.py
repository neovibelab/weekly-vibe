#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""옮긴 제목 확인 - 기사를 표에 넣기 전에 한국어 제목과 나라를 원래 제목과 맞춰 본다
(2026-12-30 신설 · 우진님 「앞으로도 번역, 숫자, 출처, 지역 등등 신뢰도 문제가 발생하지 않게 해줘」).

왜 - 바이브 요약과 사례는 옮긴 제목만 읽는다. 제목 하나가 틀리면 요약, 사례, 영어판이 다 따라 틀린다.
  12-30에 화면에 나온 것을 원문과 맞춰 보니 기사 제목 약 200개가 틀렸다(1조 달러가 된 100억 달러, 예정을 한 일로 쓴 것, 매체의 나라).

어떻게
  ① 코드 - 한국어 제목의 큰 수와 통화가 원제에 있나(hints). 단위가 언어마다 달라 값으로 바꿔 견준다
  ② 다른 모델 - 옮긴 모델이 아닌 MODEL이 원제와 옮긴 제목을 나란히 읽고 틀린 것만 고친다. 나라는 앞 값을 안 보이고 새로 적게 한다
     (12-30 시험 - 앞 값을 보였더니 틀린 나라 여섯을 하나도 못 고쳤다)
  ③ 다시 코드 - 고친 제목의 수도 ①로 본다. 그래도 큰 수가 원제와 다르면 원제를 그대로 싣는다(틀린 수를 안 싣는다)

못 물으면(한도 · 오류) 옮긴 제목을 그대로 두고, 큰 수가 다른 것만 원제로 돌린다.
안 보는 것 - 기사 본문. 원제가 틀렸거나 과장했으면 여기서는 모른다. 보는 자리 = nvl-vibe-radar/fact_check.py(요약과 사례의 원문을 연다).

쓰는 법 - gnews_ingest · regate · newsroom_ingest · newsletter_ingest가 apply()를 부른다. python scripts/title_check.py --selftest
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata

MODEL = "claude-sonnet-5-6"
BATCH = 25
WORKERS = 4

# 단위 → 값. 긴 것부터 맞춘다. billion은 영어(10억), billón/Billion(독)은 1조라 언어를 못 가르면 둘 다 넣는다
UNIT = {"万亿": [1e12], "萬億": [1e12], "千万": [1e7], "千萬": [1e7], "百万": [1e6], "百萬": [1e6], "천만": [1e7], "백만": [1e6], "만": [1e4], "억": [1e8], "조": [1e12], "천": [1e3],
        "万": [1e4], "萬": [1e4], "億": [1e8], "亿": [1e8], "兆": [1e12], "千": [1e3], "mil millones": [1e9], "thousand": [1e3], "million": [1e6], "millions": [1e6], "mn": [1e6], "mio": [1e6], "m": [1e6],
        "billion": [1e9, 1e12], "billions": [1e9], "bn": [1e9], "b": [1e9], "bi": [1e9], "mrd": [1e9], "md": [1e9], "trillion": [1e12], "tn": [1e12], "t": [1e12], "k": [1e3], "lakh": [1e5], "crore": [1e7], "cr": [1e7],
        "millones": [1e6], "millón": [1e6], "billones": [1e12], "billón": [1e12], "mil": [1e3], "milhões": [1e6], "milhão": [1e6], "mi": [1e6], "bilhões": [1e9], "bilhão": [1e9], "trilhões": [1e12], "trilhão": [1e12],
        "millionen": [1e6], "milliarden": [1e9], "milliarde": [1e9], "milliards": [1e9], "milliard": [1e9], "milioni": [1e6], "miliardi": [1e9], "miliardo": [1e9], "milyon": [1e6], "milyar": [1e9],
        "juta": [1e6], "miliar": [1e9], "triliun": [1e12], "ribu": [1e3], "triệu": [1e6], "tỷ": [1e9], "tỉ": [1e9], "nghìn": [1e3], "ngàn": [1e3],
        "พันล้าน": [1e9], "หมื่นล้าน": [1e10], "แสนล้าน": [1e11], "ล้านล้าน": [1e12], "ล้าน": [1e6], "แสน": [1e5], "หมื่น": [1e4], "พัน": [1e3],
        "مليون": [1e6], "ملايين": [1e6], "مليار": [1e9], "مليارات": [1e9], "تريليون": [1e12], "ألف": [1e3], "الف": [1e3], "آلاف": [1e3],
        "लाख": [1e5], "करोड़": [1e7], "млн": [1e6], "млрд": [1e9], "тыс": [1e3]}
_U = "|".join(re.escape(u) for u in sorted(UNIT, key=len, reverse=True))
NUM = re.compile(r"(\d[\d.,]*(?:\s\d{3})*)\s*(?:(" + _U + r")(?:(?<![a-zà-ÿ])|(?![a-zà-ÿ])))?", re.I)
KO_BIG = re.compile(r"\d[\d.,]*\s*(?:천만|백만|만|억|조)(?:\s*\d[\d.,]*\s*(?:천만|백만|만|억|천))*")
MONEY = {"달러": r"\$|dollar|dólar|dolar|usd|ドル|美元|美金|澳元|加元|港元|港币|新元|元|دولار|ดอลลาร์|đô|доллар|डॉलर|doll", "위안": r"元|yuan|rmb|cny|块|人民币|юан|¥|หยวน|يوان|tệ",
         "엔": r"円|yen|jpy|日元|日圓|¥|เยน|ين", "유로": r"€|euro|eur|欧元|歐元|ユーロ|ยูโร|يورو", "파운드": r"£|pound|gbp|英镑|英鎊|ポンド|libra|livre|pfund|sterling|جنيه|ปอนด์", "루피": r"₹|rs\b|rs\.|inr|rupee|rupia|crore|lakh|रु|卢比"}


def flat(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    return "".join(str(unicodedata.digit(c)) if c.isdigit() and not c.isascii() and unicodedata.digit(c, None) is not None else c for c in s)


def _reads(raw: str) -> set:
    """쉼표와 마침표의 쓰임이 나라마다 달라 둘 다 읽는다 - 10.000은 만일 수도 10일 수도 있다."""
    raw, out = re.sub(r"\s", "", raw).rstrip(".,"), set()
    for x in (raw.replace(",", ""), raw.replace(".", "").replace(",", ".")):
        try:
            out.add(float(x))
        except ValueError:
            pass
    return out


def _groups(s: str) -> list:
    """이어 적은 수(7억 7천만, 1兆2000億)는 합쳐서도 읽는다 → [(끝 자리, 값들)]"""
    got = []
    for m in NUM.finditer(s):
        ks = UNIT.get((m[2] or "").lower(), [1.0])
        got.append((m.start(), m.end(), {x * k for x in _reads(m[1]) for k in ks}, m[2]))
    return got


def values(s: str) -> set:
    s, out, run, last = flat(s), set(), None, None
    for a, b, vs, unit in _groups(s):
        out |= vs
        if run and last is not None and not s[last:a].strip() and max(vs) < min(run):
            run = {x + y for x in run for y in vs}
            out |= run
        else:
            run = vs if unit else None
        last = b
    # 단위 없이 떨어진 수(「$10,000 million」의 가운데 말)는 못 읽는다 - 힌트만 헛돌고 싣는 데는 지장이 없다
    return out


def big(ko: str) -> list:
    """한국어 제목의 큰 수(만 이상) → [(적힌 꼴, 값)]"""
    out = []
    for m in KO_BIG.finditer(flat(ko)):
        parts = [(x, UNIT[u][0]) for x, u in re.findall(r"(\d[\d.,]*)\s*(천만|백만|만|억|조|천)", m[0])]
        try:
            out.append((m[0].strip(), sum(float(x.rstrip(".,").replace(",", "")) * k for x, k in parts)))
        except ValueError:
            continue
    return out


def off(title: str, ko: str) -> list:
    """옮긴 제목의 큰 수 가운데 원제에 없는 것. 원제에 숫자가 하나도 없으면(글자로 적은 수) 판정하지 않는다."""
    have = values(title)
    return [s for s, v in big(ko) if have and not any(abs(h - v) <= abs(v) * .02 for h in have)]


def hints(title: str, ko: str) -> list:
    low = flat(title).lower()
    return [f"'{s}'이 원제에 없다" for s in off(title, ko)] + \
           [f"원제에 '{w}' 표시가 없다" for w, pat in MONEY.items() if re.search(r"\d[^ ]*\s?" + w, ko) and not re.search(pat, low)]


PROMPT = """기사 제목을 한국어로 옮긴 것을 확인하고, 그 기사가 어느 나라 일인지 적는다. 줄마다 원래 제목, 옮긴 제목, 매체가 있다. 모든 줄에 답한다.

title - 옮긴 제목이 맞으면 빈 문자열, 틀렸으면 고친 제목. 표현이 조금 어색하거나 더 나은 말이 있다는 것은 틀린 것이 아니다. 틀린 것은 이런 것이다.
- 수와 단위가 다르다. 단위는 언어마다 다르다: 스페인어 mil millones는 10억, billón은 1조, 독일어 Milliarde는 10억, 인도 crore는 1000만, lakh는 10만, 중국어 万亿는 1조, 베트남어 tỷ는 10억, 태국어 ล้าน은 100만.
- 통화가 다르다. 중국 기사의 元은 위안, 싱가포르 매체의 元은 싱가포르달러, 대만 매체의 元은 대만달러다.
- 누가 누구에게 했는지가 뒤집혔다(소송을 낸 쪽과 당한 쪽, 산 쪽과 판 쪽).
- 하겠다는 일, 추진, 검토, 소문, 물음을 이미 한 일로 옮겼다. 또는 한 일을 할 일로 옮겼다.
- 해와 기간이 다르다(올해와 지난해, 상반기와 한 해).
- 뜻이 다른 말로 옮겼다. 贺岁档은 연말연시 극장가, 元旦과 元日은 1월 1일, 配信은 공개나 생방송, 推し는 최애, affiliate는 제휴다. 스페인어 EU와 EE.UU.는 미국이고 유럽연합은 UE다.
- 회사, 사람, 작품 이름이 다른 것이 됐다. 원제에 없는 사실이 더해졌다.
고친 제목은 자연스러운 한국어로 쓰고 옮긴 제목에 이미 있는 이름 표기는 틀리지 않았으면 그대로 둔다. 원문 글자로 되돌리지 않는다. 괄호로 붙인 원문 표기는 남긴다. 원제에 있는 것만 쓴다. 줄표를 쓰지 않는다. 뒤에 붙은 매체 이름은 옮기지 않는다.
[볼 것]이 붙은 줄은 코드가 수나 통화가 다르다고 본 줄이다. 코드가 틀릴 수도 있으니 원제를 다시 읽고 판단한다.

country - 일이 일어난 나라, 또는 숫자를 센 나라의 두 글자 코드. 제목이 쓰인 언어나 매체가 있는 나라가 답이 아닐 때가 많다.
- 제목에 나온 사람, 회사, 기관, 장소가 어느 나라 것인지부터 본다. 영국 BBC 소식을 독일 매체가 전하면 GB, 미국 배우 이야기를 영국 신문이 전하면 US, 독일 크리스마스 마켓 이야기를 홍콩이나 일본 매체가 전하면 DE다.
- 회사가 다른 나라에 진출하거나 다른 나라에서 공연한 일이면 그 일이 벌어진 나라다.
- 제목에 그런 단서가 없고 매체가 자기 나라 말로 자기 나라 안의 이야기를 하는 것으로 읽히면 매체의 나라를 적는다.
- 어느 한 나라의 일이 아니거나(세계 시장, 여러 나라, 「AI 가수가 시장을 흔든다」처럼 어디에나 맞는 말) 알 수 없으면 "?"를 적는다. 짐작으로 채우지 않는다.

basis - country를 무엇으로 정했나. 제목에 나온 사람, 회사, 기관, 장소, 통화로 정했으면 "title", 매체를 보고 정했으면 "outlet", "?"면 "none".
lang - 원래 제목이 쓰인 언어의 두 글자 코드(de, vi, zh, en).

items의 칸 - i: 줄 번호 · title · country · basis · lang · why: 제목을 고쳤을 때만 무엇이 틀렸나 한 마디, 아니면 빈 문자열

{lines}"""
SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {
    "type": "object", "properties": {"i": {"type": "integer"}, "title": {"type": "string"}, "country": {"type": "string"},
                                     "basis": {"type": "string", "enum": ["title", "outlet", "none"]}, "lang": {"type": "string"}, "why": {"type": "string"}},
    "required": ["i", "title", "country", "basis", "lang", "why"], "additionalProperties": False}}}, "required": ["items"], "additionalProperties": False}


# 매체의 나라를 일이 일어난 나라로 쳐도 되나 (2026-12-30 우진님 「독일어 AI 가수 기사 나라 바뀌는 것 어떻게 방지할 수 있나」).
# 세계 소식을 여러 언어로 옮겨 싣는 매체는 매체의 나라가 아무것도 말해 주지 않는다 - Vietnam.vn의 같은 AI 가수 기사가 언어마다 베트남, 독일, 빈칸으로 갈렸다
RELAY = {"vietnam.vn": "VN", "karlobag.eu": "HR"}   # 매체 → 그 매체의 나라
# 언어 → 그 말로 자기 나라 소식을 내는 나라. 여기 없는 언어(영어 등 여러 나라가 쓰는 말)는 언어로 안 거른다
LOCAL = {"de": "DE AT CH", "vi": "VN", "ja": "JP", "ko": "KR", "th": "TH", "id": "ID", "ms": "MY SG", "zh": "CN HK TW MO SG MY", "it": "IT CH", "nl": "NL BE", "sv": "SE", "da": "DK", "no": "NO", "fi": "FI",
         "pl": "PL", "tr": "TR", "hi": "IN", "pt": "BR PT AO MZ", "fr": "FR BE CH CA LU SN CI CM MA DZ TN", "es": "ES MX AR CO CL PE EC VE UY PY BO CR PA GT HN SV NI DO CU PR US",
         "ar": "SA AE EG QA KW BH OM JO LB IQ MA DZ TN LY SY YE PS SD"}


def relayed(source: str) -> bool:
    return (source or "").strip().lower() in RELAY


def outlet_ok(source: str, lang: str, land: str) -> bool:
    """매체를 보고 적은 나라를 믿을 수 있나. 옮겨 싣는 매체가 아니고, 제목의 언어가 그 나라 말이라야 한다."""
    return not relayed(source) and land in LOCAL.get((lang or "").strip().lower()[:2], land).split()


def line(i: int, r: dict) -> str:
    h = hints(r["title"], r["ko"])
    return f"{i}. 원제: {r['title']}\n   옮긴 제목: {r['ko']}\n   매체: {r['source']}" + (f"\n   [볼 것] {' · '.join(h)}" if h else "")


def take(r: dict, got: dict | None) -> dict:
    """고친 답을 받을지 정한다 → {"ko", "country", "why"}. 큰 수가 원제와 다르면 원제로 돌린다."""
    ko, land, why = r["ko"], r["country"], ""
    if got:
        new, c = re.sub(r"\s+", " ", got.get("title") or "").strip().replace("—", "-").replace("–", "-"), (got.get("country") or "").strip().upper()
        if new and new != ko and len(off(r["title"], new)) <= len(off(r["title"], ko)):
            ko, why = new, got.get("why") or ""
        c = {"UK": "GB"}.get(c, c)
        if got.get("basis") == "outlet" and not outlet_ok(r["source"], got.get("lang") or "", c):
            c = "?"
        # 옮겨 싣는 매체의 기사는 앞 나라가 그 매체의 나라나 제목 언어의 나라면 짐작한 것이다 - 모르면 비운다(틀린 나라보다 빈칸이 낫다)
        home = [RELAY.get((r["source"] or "").strip().lower(), "")] + LOCAL.get((got.get("lang") or "").strip().lower()[:2], "").split()
        if land and relayed(r["source"]) and land in home and not re.fullmatch(r"[A-Z]{2}", c):
            land, why = "", why or f"나라 {r['country']} → 빈칸(제목으로 알 수 없다)"
        # 모른다("?")고 하면 앞 나라를 둔다. 한국으로도 안 바꾼다 - 레이더는 국내 소식을 빼므로 한국 회사가 해외에서 한 일
        # (카카오와 픽코마, YG와 텐센트)이 통째로 사라진다. 국내 소식인지는 앞 판정이 가른다
        if c not in (land, "KR") and re.fullmatch(r"[A-Z]{2}", c):
            land, why = c, why or f"나라 {r['country'] or '빈칸'} → {c}"
    if off(r["title"], ko):
        ko, why = r["title"], "큰 수가 원제와 달라 원제를 싣는다"
    return {"ko": ko, "country": land, "why": why}


def review(client, rows: list, model: str = MODEL) -> list:
    """rows = [{"title": 원제, "ko": 옮긴 제목, "source", "country"}] → 같은 순서의 take() 결과."""
    from concurrent.futures import ThreadPoolExecutor
    chunks = [list(range(a, min(a + BATCH, len(rows)))) for a in range(0, len(rows), BATCH)]

    def ask(ix: list) -> dict:
        try:
            m = client.messages.create(model=model, max_tokens=8000, output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
                                       messages=[{"role": "user", "content": PROMPT.replace("{lines}", "\n".join(line(n, rows[k]) for n, k in enumerate(ix)))}])
            got = json.loads("".join(b.text for b in m.content if getattr(b, "type", "") == "text"))
            return {ix[x["i"]]: x for x in got.get("items") or [] if isinstance(x.get("i"), int) and 0 <= x["i"] < len(ix)}
        except Exception as e:   # noqa: BLE001 - 한 묶음을 못 물어도 수집은 계속한다. 큰 수가 다른 것은 take가 원제로 돌린다
            print("::warning::제목 확인 실패 %d건 - %s" % (len(ix), str(e)[:120]))
            return {}
    fixed: dict = {}
    if client and rows:
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            for got in ex.map(ask, chunks):
                fixed.update(got)
    return [take(r, fixed.get(k)) for k, r in enumerate(rows)]


REGION = {**{c: "north-america" for c in ("US", "CA")}, "KR": "korea", "JP": "japan", "CN": "china", **{c: "southeast-asia" for c in "TH VN ID PH MY SG".split()},
          **{c: "europe" for c in "GB DE FR ES IT NL SE NO DK FI PL PT AT CH BE IE".split()}, **{c: "latin" for c in "MX BR AR CO CL PE PR".split()},
          **{c: "mena" for c in "SA AE EG QA KW MA".split()}, **{c: "africa-ssa" for c in "NG ZA KE GH".split()}, **{c: "india-sa" for c in "IN PK BD".split()}, "AU": "oceania", "NZ": "oceania"}


def maker():
    """키가 있으면 클라이언트, 없으면 None(코드 확인만 한다)."""
    import os
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    import anthropic
    return anthropic.Anthropic()


def apply(client, rows: list, land: bool = True) -> int:
    """표에 넣을 줄을 넣기 전에 고친다. 줄마다 `_raw`에 원제가 있어야 하고 여기서 걷는다 → 고친 수.
    엔터로 거른 줄은 안 본다(화면에 안 선다). 원제는 notes에 남긴다 - 나중에 번역을 다시 볼 때 쓴다(회원에게는 안 보이는 칸).
    land=False면 나라를 안 건드린다(뉴스레터와 뉴스룸은 나라 태그가 없는 수집이다)."""
    code = lambda r: next((g[2:] for g in r.get("tags") or [] if isinstance(g, str) and g.startswith("c:")), "")
    todo, n = [r for r in rows if r.get("_raw") and r.get("is_entertainment") and r.get("status", "pending") == "pending"], 0
    for r, got in zip(todo, review(client, [{"title": r["_raw"], "ko": r["title"], "source": r.get("source") or "", "country": code(r)} for r in todo])):
        old, new = code(r), got["country"] if land else code(r)
        if got["ko"] != r["title"] or new != old:
            n += 1
            print("  [제목 확인] %s%s → %s · %s" % (r["title"][:60], " (" + old + ")" if land else "", (got["ko"][:60] if got["ko"] != r["title"] else "") + (" (" + new + ")" if new != old else ""), got["why"][:60]))
        r["title"] = got["ko"][:500]
        if new != old:
            r["tags"] = [g for g in r.get("tags") or [] if not str(g).startswith("c:")] + (["c:" + new] if new else [])
            r["region"] = REGION.get(new, r.get("region")) if new else "multinational"   # 나라를 비우면 지역도 비운다 - 남기면 매체의 지역 탭에 그대로 선다
        if r["_raw"] != r["title"]:
            r["notes"] = "원제: " + r["_raw"][:480]
    for r in rows:
        r.pop("_raw", None)
        r.setdefault("notes", "")   # 한 번에 넣는 줄은 칸이 모두 같아야 한다(다르면 PostgREST가 묶음째 거부한다)
    print("[제목 확인] %d건 중 %d건 고침" % (len(todo), n))
    return n


def _selftest() -> int:
    from types import SimpleNamespace as N
    good = [("Los ingresos de las 100 mayores giras superan los 10.000 millones de dólares", "100대 투어 수익 100억 달러 돌파"), ("微短剧用户达7.7亿", "마이크로 숏드라마 이용자 7억 7천만 명"),
            ("市場規模1兆2000億円", "시장 규모 1조 2000억 엔"), ("Netflix's $5 billion anime", "넷플릭스 애니 50억 달러"), ("36亿美元市场", "36억 달러 시장"), ("Doanh thu 50 tỷ đồng", "매출 500억 동"),
            ("รายได้ 1,500 ล้านบาท", "매출 15억 밧"), ("Rs 200 crore box office", "흥행 20억 루피"), ("إيرادات 5 مليارات دولار", "매출 50억 달러"), ("Umsatz von 2,3 Milliarden Euro", "매출 23억 유로"),
            ("Ten million fans", "팬 1000만 명"), ("200万人動員", "200만 명 동원"), ("Fans bought 1.2M CDs", "팬들이 CD 120만 장을 샀다"), ("２５０万部突破", "250만 부 돌파"), ("IP 联名近2 亿GMV后", "콜라보 GMV 2억 근접")]
    bad = [("Los ingresos de las 100 mayores giras superan los 10.000 millones de dólares", "100대 투어 수익 1조 달러 돌파"), ("票房破15亿", "흥행 150억 위안 돌파"), ("Rs 200 crore", "200억 루피"), ("1.2M CDs", "CD 12만 장"), ("１４０億回再生企業も", "1400억 회 재생 기업도")]
    r = {"title": bad[0][0], "ko": bad[0][1], "source": "IndustriaMusical", "country": "ES"}
    say = lambda t, c="", b="title", g="": {"i": 0, "title": t, "country": c, "basis": b, "lang": g, "why": "단위"}
    vn = {"title": "KI-Sänger mischen den Markt auf", "ko": "AI 가수들이 시장을 흔든다", "source": "Vietnam.vn", "country": "DE"}
    land_of = lambda row, *a: take(row, say("", *a))["country"]

    def client(text):
        return N(messages=N(create=lambda **k: N(content=[N(type="text", text=text)])))
    def dead(**k):
        raise RuntimeError("한도")
    cases = [("맞는 수는 안 건드린다", [off(a, b) for a, b in good], [[]] * len(good)),
             ("틀린 단위를 잡는다", [bool(off(a, b)) for a, b in bad], [True] * len(bad)),
             ("통화가 다르면 알린다", (bool(hints("票房15亿元", "흥행 15억 달러")), hints("賞金5億円", "상금 5억 엔"), bool(hints("賞金5億円", "상금 5억 위안"))), (False, [], True)),
             ("고친 제목과 나라를 받는다", take(r, say(good[0][1], "US")), {"ko": good[0][1], "country": "US", "why": "단위"}),
             ("고친 것도 틀렸으면 원제를 싣는다", take(r, say("100대 투어 수익 10조 달러"))["ko"], r["title"]),
             ("못 물었는데 큰 수가 다르면 원제를 싣는다", review(N(messages=N(create=dead)), [r])[0]["ko"], r["title"]),
             ("못 물었고 수가 맞으면 그대로 둔다", review(None, [{**r, "ko": good[0][1]}])[0], {"ko": good[0][1], "country": "ES", "why": ""}),
             ("모른다거나 나라 꼴이 아니거나 한국이면 앞 나라를 둔다", [take(r, say(good[0][1], c))["country"] for c in ("스페인", "?", "", "KR")], ["ES"] * 4),
             ("옮겨 싣는 매체는 매체의 나라도 언어의 나라도 안 적는다", [land_of(vn, "VN", "outlet", "de"), land_of(vn, "?", "none", "de"), land_of({**vn, "country": "VN"}, "VN", "outlet", "vi")], ["", "", ""]),
             ("짐작이 아닌 앞 나라는 안 비운다", land_of({**vn, "country": "US"}, "?", "none", "de"), "US"),
             ("옮겨 싣는 매체라도 제목에 단서가 있으면 그 나라다", land_of(vn, "US", "title", "de"), "US"),
             ("매체의 나라는 제목의 언어가 그 나라 말일 때만 받는다", [land_of({**vn, "source": "x", "country": "GB"}, *a) for a in (("VN", "outlet", "de"), ("DE", "outlet", "de"), ("SG", "outlet", "en"), ("CN", "outlet", "zh-CN"))], ["GB", "DE", "SG", "CN"]),
             ("앞 나라를 모델에게 안 보인다", "ES" in line(0, r), False),
             ("답이 제 줄에 붙는다", [x["country"] for x in review(client(json.dumps({"items": [{"i": 1, "title": "둘", "country": "GB", "why": "BBC"}]})), [{"title": "a", "ko": "하나", "source": "", "country": "DE"}, {"title": "b", "ko": "둘", "source": "", "country": "DE"}])], ["DE", "GB"])]
    rows = [{"_raw": "BBC reform", "title": "BBC 개편", "source": "KarloBag", "tags": ["교차산업", "c:DE"], "region": "europe", "is_entertainment": True}, {"_raw": "x", "title": "x", "tags": [], "is_entertainment": False}]
    k = apply(client(json.dumps({"items": [{"i": 0, "title": "", "country": "GB", "why": ""}]})), rows)
    cases += [("표에 넣을 줄의 나라와 지역을 고치고 원제를 남긴다", (k, rows[0]["tags"], rows[0]["notes"], "_raw" in rows[0] or "_raw" in rows[1]), (1, ["교차산업", "c:GB"], "원제: BBC reform", False)),
              ("거른 기사는 안 보고, 넣을 줄의 칸은 모두 같다", (rows[1]["notes"], rows[1]["title"]), ("", "x"))]
    row = [{"_raw": vn["title"], "title": vn["ko"], "source": "Vietnam.vn", "tags": ["c:VN"], "region": "southeast-asia", "is_entertainment": True}]
    apply(client(json.dumps({"items": [say("", "VN", "outlet", "de")]})), row)
    cases.append(("나라를 비우면 지역도 비운다", (row[0]["tags"], row[0]["region"]), ([], "multinational")))
    n = 0
    for name, got, want in cases:
        if got != want:
            n += 1
            print("FAIL %s - 받은 것 %r · 기대 %r" % (name, got, want))
    print("표본 %d/%d" % (len(cases) - n, len(cases)))
    return 1 if n else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(_selftest() if "--selftest" in sys.argv else print(__doc__) or 0)
