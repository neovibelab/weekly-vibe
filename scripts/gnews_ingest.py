#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""구글 뉴스 RSS 수집기 (collector='gnews', 2026-09-02 신설).

대표가 브라우저 첫 화면으로 쓰던 구글 뉴스 커스텀 검색을 자동 수집으로 옮긴다.
질의 정본 = nvl-vibe-radar/google-news-queries.md (18질의 실측 확정
+ 2026-09-10 신흥시장 5질의 = 23).

**vibe_search와 다른 것** - vibe_search는 Anthropic web_search 도구로 검색+분석을
한 번에 하고, 이쪽은 RSS를 그대로 받는다. 키가 필요 없고 쿼터가 없다.
대신 분류(엔터 여부·좌표·시제)는 따로 붙여야 한다.

**질의는 2단어 이내** - 실측에서 다단어 AND가 통째로 죽었다.
  music catalog                                30건
  music catalog acquisition                     2건
  music catalog acquisition merger investment    0건
질의를 정교하게 쓰면 수확이 사라진다. 넓게 걷고 판정에서 좁힌다.

환경변수:
  SUPABASE_URL / SUPABASE_KEY
  ANTHROPIC_API_KEY        엔터 게이트용(없으면 미분류로 filtered_out)
  GNEWS_LOOKBACK_DAYS      기본 3 (매일 실행 + URL upsert 중복제거라 겹쳐도 안전)

사용: python scripts/gnews_ingest.py [--dry-run] [--limit N]
"""
from __future__ import annotations

import argparse
import datetime
import html
import io
import logging
import os
import re
import sys
import urllib.parse
import urllib.request
import uuid

import requests

import title_check
from llm_json import answer_text, parse_obj
from name_gate import NAMES_RULE, NAME_STOP, name_tags  # noqa: F401 - NAME_STOP은 외부 참조 호환

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace",
                              line_buffering=True)
logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("gnews")

LOOKBACK = int(os.environ.get("GNEWS_LOOKBACK_DAYS", "3"))
UA = "Mozilla/5.0 (compatible; NVLVibeRadar/1.0)"

# 「사람」 표시는 이 언어 판 질의에서 온 기사에만 붙인다 (2026-10-13 대표 - 「주요 언어를 영어, 일본어,
# 한국어로」). 중국어 · 아랍어 · 스페인어 · 포르투갈어 판 기사는 엔터 판정은 그대로 받고 표시만 안 붙는다.
PERSON_LANGS = ("en", "ja", "ko")


def person_lang_ok(hl: str) -> bool:
    return (hl or "").split("-")[0].lower() in PERSON_LANGS


def hl_of_query(name: str) -> str:
    """질의 이름(tags의 q:) → hl. 모르는 이름이면 빈 문자열."""
    for _f, n, _q, hl, _gl, _c in QUERIES:
        if n == name:
            return hl
    return ""


# (요인, 이름, 질의, hl, gl, ceid) - 정본은 nvl-vibe-radar/google-news-queries.md
# 요인 힌트는 radar의 GRID_FACTORS(IP·포맷·테크·자본·정책·교차산업·교차정체성) + 넓은 산업
# 스캔용 "기존"뿐이다. 2026-09-10에 붙인 신흥시장 5질의도 요인 없는 넓은 산업 스캔이라
# "기존"을 쓴다. 새 요인 어휘를 만들면 radar 격자와 어긋난다.
QUERIES = [
    ("기존",       "미국·레이블", "record label",                   "en-US", "US", "US:en"),
    ("기존",       "일본·IP",       "音楽 IP",                          "ja",    "JP", "JP:ja"),
    ("IP",         "IP·영어",       "music IP licensing catalog",       "en-US", "US", "US:en"),
    # 기사가 쓰는 말로 고른다 (2026-10-08). 「음악 IP 라이선스」는 우리 분류 용어라
    # 51건을 긁고도 10/07 카카오엔터x아틀란틱 제휴를 0건 잡았다.
    # 중복을 걷고 「100건당 서로 다른 사건」으로 재면 - 레이더가 event_key로 사건을
    # 접으니 이게 진짜 수확이다 - 엔터테인먼트 IP 95 · 음악 IP 93 · K팝 IP 82 ·
    # 엔터 IP 81이다. 「엔터 IP」는 구글이 토큰으로 매칭해 「카카오엔터」에 걸려
    # K팝 IP보다도 중복이 심하다.
    ("IP",         "IP·한국",       "엔터테인먼트 IP",                  "ko",    "KR", "KR:ko"),
    # 한국에 자본 축이 없었다. 다만 자본 **주제어**로는 안 잡힌다(「음악 투자」·
    # 「엔터 투자」등 6개 적중 0) - 제휴는 당사자명과 업계 관용어로 보도된다.
    ("자본",       "자본·한국",     "엔터 파트너십",                    "ko",    "KR", "KR:ko"),
    ("포맷",       "포맷·한국",     "숏폼 음악",                        "ko",    "KR", "KR:ko"),
    ("테크",       "테크·영어",     "AI music technology tools",        "en-US", "US", "US:en"),
    ("테크",       "테크·중국",     "AI 音乐",                     "zh-CN", "CN", "CN:zh-Hans"),
    ("자본",       "자본·영어",     "music catalog",                    "en-US", "US", "US:en"),
    ("자본",       "자본·일본",     "音楽 買収",                        "ja",    "JP", "JP:ja"),
    ("정책",       "정책·중국",     "音乐 版权",                        "zh-CN", "CN", "CN:zh-Hans"),
    ("포맷",       "포맷·중국",     "微短剧",                           "zh-CN", "CN", "CN:zh-Hans"),
    ("자본",       "자본·중국",     "音乐 融资",                        "zh-CN", "CN", "CN:zh-Hans"),
    ("정책",       "정책·한국",     "음악 저작권 정책",                 "ko",    "KR", "KR:ko"),
    ("테크",       "테크·한국",     "AI 음악",                          "ko",    "KR", "KR:ko"),
    ("교차정체성", "정체성·한국",   "팬덤 경제",                        "ko",    "KR", "KR:ko"),
    ("정책",       "정책·영어",     "music copyright policy regulation","en-US", "US", "US:en"),
    ("정책",       "정책·일본",     "音楽 著作権 政策",                 "ja",    "JP", "JP:ja"),
    ("포맷",       "포맷·일본",     "TikTok 音楽",                      "ja",    "JP", "JP:ja"),
    ("테크",       "테크·일본",     "AI 音楽",                          "ja",    "JP", "JP:ja"),
    ("교차정체성", "정체성·일본",   "推し活",                           "ja",    "JP", "JP:ja"),
    ("교차산업",   "교차·일본",     "ゲーム 音楽",                      "ja",    "JP", "JP:ja"),
    ("교차산업",   "교차·중국",     "潮玩 市场",                        "zh-CN", "CN", "CN:zh-Hans"),
    ("교차정체성", "정체성·중국1",  "虚拟偶像",                         "zh-CN", "CN", "CN:zh-Hans"),
    ("교차정체성", "정체성·영어",   "music fandom",                     "en-US", "US", "US:en"),
    ("포맷",       "포맷·영어",     "TikTok music",                     "en-US", "US", "US:en"),
    ("교차산업",   "교차·영어",     "game soundtrack",                  "en-US", "US", "US:en"),
    ("교차정체성", "정체성·중국2",  "谷子经济",                         "zh-CN", "CN", "CN:zh-Hans"),
    # 신흥시장 5질의 (2026-09-10 추가). 전부 현지어다. 영어 `music industry`를 지역
    # 에디션에 넣으면 같은 국제 기사가 복제되는 것을 실측으로 확인해 넣지 않았다.
    # 괄호는 2026-09-10 실측 최근 2개월 건수.
    ("기존",       "신흥·중동아랍어", "صناعة الموسيقى",                 "ar",    "AE", "AE:ar"),        # 63
    ("기존",       "신흥·나이지리아", "Afrobeats",                       "en-NG", "NG", "NG:en"),       # 66
    ("기존",       "신흥·멕시코",     "industria musical",               "es-419", "MX", "MX:es-419"),  # 49
    ("기존",       "신흥·인도",       "music label India",               "en-IN", "IN", "IN:en"),       # 37
    ("기존",       "신흥·브라질",     "indústria musical",               "pt-BR", "BR", "BR:pt-419"),   # 34
    # 신흥시장 둘째 묶음 (2026-12-01 · 레이더 웹서비스 0단계). 지역 12종 중 동남아·유럽·
    # 오세아니아를 겨냥한 질의가 0개라 그 지역 흐름이 서지 않았다(동남아 8행·유럽 8행·흐름 0).
    # 후보 18을 2개월 수확과 상위 제목 3으로 재고 열을 넣었다. 뺀 것과 이유는 정본 md의
    # 「2026-12-01 추가」. 괄호는 2026-12-01 실측 2개월 건수(100은 피드 상한).
    ("기존",       "신흥·베트남",     "V-pop",                           "vi",    "VN", "VN:vi"),        # 48
    ("기존",       "신흥·필리핀", "Philippine creative economy", "en-PH", "PH", "PH:en"),        # 20
    ("기존",       "신흥·필리핀영화", "Philippine film industry", "en-PH", "PH", "PH:en"),        # 37
    ("기존",       "신흥·태국", "ธุรกิจเพลง", "th", "TH", "TH:th"),        # 17
    ("기존",       "신흥·태국공연", "ธุรกิจคอนเสิร์ต", "th", "TH", "TH:th"),        # 13
    ("기존",       "신흥·인도네시아", "industri musik",                  "id",    "ID", "ID:id"),        # 64
    ("기존",       "신흥·독일",       "Musikindustrie",                  "de",    "DE", "DE:de"),        # 19
    ("기존",       "신흥·프랑스",     "industrie musicale",              "fr",    "FR", "FR:fr"),        # 45
    ("기존",       "신흥·스페인",     "sector musical",                  "es",    "ES", "ES:es"),        # 33
    ("기존",       "신흥·영국",       "UK music industry",               "en-GB", "GB", "GB:en"),        # 13
    ("기존",       "신흥·남아공", "SA music industry", "en-ZA", "ZA", "ZA:en"),        # 11
    ("기존",       "신흥·남아공영화", "SA film industry", "en-ZA", "ZA", "ZA:en"),        # 29
    ("기존",       "신흥·사우디", "قطاع الترفيه", "ar", "SA", "SA:ar"),        # 69
    ("기존",       "신흥·사우디영화", "السينما السعودية", "ar", "SA", "SA:ar"),        # 87
    # 세대 축 (2026-12-01 · 대표 「모든 지역에 공통으로 z세대, a세대 등 세대, 정체성 키워드를 넣어보면 어때」).
    # 요인은 교차정체성이다. 세대어 단독은 직장·연애·시위가 대부분이라 음악어를 붙이거나
    # 소비 쪽으로 오는 말만 골랐다. 영어 `Gen Z`는 어느 판이든 같은 국제 기사라 안 넣었다.
    # 후보 37을 재고 여덟을 넣었다 - 뺀 것은 정본 md의 「2026-12-01 세대 축」. 괄호 = 2개월 수확.
    ("교차정체성", "세대·일본Z",     "Z世代 音楽",                      "ja",    "JP", "JP:ja"),        # 7
    ("교차정체성", "세대·베트남Z",   "Gen Z âm nhạc",                   "vi",    "VN", "VN:vi"),        # 13
    ("교차정체성", "세대·인니Z",     "Gen Z musik",                     "id",    "ID", "ID:id"),        # 48
    ("교차정체성", "세대·태국Z",     "Gen Z เพลง",                       "th",    "TH", "TH:th"),        # 7
    ("교차정체성", "세대·프랑스Z",   "génération Z musique",            "fr",    "FR", "FR:fr"),        # 17
    # 정체성 축 (2026-12-01 · 대표 「정체성 축 질의도 재봐」). 후보 22를 재고 일곱을 넣었다.
    # 뺀 것은 정본 md의 「2026-12-01 정체성 축」. 괄호 = 2개월 수확.
    ("교차정체성", "정체성·일본오타쿠", "オタク",                         "ja",    "JP", "JP:ja"),        # 78
    ("교차정체성", "정체성·일본BL",   "BLドラマ",                        "ja",    "JP", "JP:ja"),        # 46
    ("교차정체성", "정체성·중국팬권", "饭圈",                            "zh-CN", "CN", "CN:zh-Hans"),   # 63
    ("교차정체성", "정체성·태국Y",    "ซีรีส์วาย",                        "th",    "TH", "TH:th"),        # 5
    ("교차정체성", "정체성·인니팬덤", "fandom",                          "id",    "ID", "ID:id"),        # 25
    ("교차정체성", "정체성·브라질팬덤", "fandom",                        "pt-BR", "BR", "BR:pt-419"),    # 23
    ("교차정체성", "정체성·영어라틴", "Latin music",                     "en-US", "US", "US:en"),        # 77
    # 관심 주제 렌즈 (2026-12-04 · 대표 「AI 엔터테인먼트, 글로벌 팬덤 등 관심 주제만 따로 볼 수 있게」).
    # 이름 머리가 「주제AI·」 · 「주제팬덤·」이다 - radar_flows.py --theme이 이 머리(tags의 q:)로 주제 기사를 알아본다.
    # 바꾸면 nvl-vibe-radar/service_themes.json의 query_prefix도 같이 바꾼다. 후보 21을 재고 열을 넣었다(정본 md 「2026-12-04 관심 주제」).
    ("테크",       "주제AI·미국배우", "AI actor",                        "en-US", "US", "US:en"),        # 42
    ("테크",       "주제AI·할리우드", "AI Hollywood",                    "en-US", "US", "US:en"),        # 29
    ("테크",       "주제AI·일본가수", "AI 歌手",                         "ja",    "JP", "JP:ja"),        # 37
    ("테크",       "주제AI·일본애니", "生成AI アニメ",                    "ja",    "JP", "JP:ja"),        # 58
    ("테크",       "주제AI·중국숏드", "AI 短剧",                         "zh-CN", "CN", "CN:zh-Hans"),   # 95
    ("테크",       "주제AI·독일",     "KI Musik",                        "de",    "DE", "DE:de"),        # 82
    ("테크",       "주제AI·브라질",   "IA música",                       "pt-BR", "BR", "BR:pt-419"),    # 52
    ("테크",       "주제AI·인니",     "AI musik",                        "id",    "ID", "ID:id"),        # 57
    ("교차정체성", "주제팬덤·미국",   "K-pop fans",                      "en-US", "US", "US:en"),        # 40
    ("교차정체성", "주제팬덤·멕시코", "fans K-pop",                      "es-419", "MX", "MX:es-419"),  # 51
    # 엔터 전반 (2026-12-07 · 대표 「분야도 엔터 전반으로 넓혀줘」). 그때까지 질의가 음악어뿐이라 영상 · 게임 · 공연 · 웹툰 ·
    # 크리에이터 산업은 다른 질의에 우연히 걸린 것만 왔다. 이름 머리 「분야·」. 후보 31을 2개월 수확과 상위 제목 3으로 재고
    # 열일곱을 넣었다 - 뺀 것과 이유는 정본 md의 「2026-12-07 엔터 전반」. 괄호 = 2개월 수확(100은 피드 상한).
    ("기존",       "분야·영국영화",   "UK film industry",                "en-GB", "GB", "GB:en"),        # 28
    ("기존",       "분야·한국콘텐츠수출", "K콘텐츠 수출",                 "ko",    "KR", "KR:ko"),        # 81
    ("정책",       "분야·영국게임",   "UK games industry",               "en-GB", "GB", "GB:en"),        # 35
    ("교차산업",   "분야·중국게임",   "游戏 出海",                        "zh-CN", "CN", "CN:zh-Hans"),   # 36
    ("기존",       "분야·미국공연",   "concert industry",                "en-US", "US", "US:en"),        # 22
    ("기존",       "분야·중국공연",   "演出 市场",                        "zh-CN", "CN", "CN:zh-Hans"),   # 22
    ("기존",       "분야·한국공연",   "공연 시장",                        "ko",    "KR", "KR:ko"),        # 53
    ("교차산업",   "분야·웹툰",       "webtoon",                         "en-US", "US", "US:en"),        # 60
    ("교차산업",   "분야·만화",       "manga industry",                  "en-US", "US", "US:en"),        # 18
    ("포맷",       "분야·크리에이터", "creator economy",                 "en-US", "US", "US:en"),        # 80
    ("IP",         "분야·라이선싱",   "licensing industry",              "en-US", "US", "US:en"),        # 24
    # 업계 세 질문 (2026-12-13 · 대표 「전부 넣어」). 업계가 꼽은 세 질문 - 지역별 마케팅 · 엔터 결합 · 해외 소비자 -
    # 을 받는 질의가 없었다(미국은 게임 음악 · AI, 중국은 숏드라마로 쏠림). 후보 41을 재고 열아홉을 넣었다.
    # 이름 머리 = 진출· 결합· 소비자· 경쟁·. 「경쟁·」은 한국 입장 기준 - 같은 시장을 노리는 경쟁국의
    # 출발 쪽(出海 · 海外展開)과 도착 쪽(microdrama · 縦型ショートドラマ)이다. 뺀 것과 이유 = 정본 md
    # 「2026-12-13 업계 세 질문」 · 실측 = NVL projects/2026-11-30-레이더-웹서비스-진행중/25 11 · 12절.
    ("기존",       "진출·미국음악마케팅", "music marketing",                "en-US", "US", "US:en"),        # 46
    ("기존",       "진출·미국케이팝마케팅", "K-pop marketing",              "en-US", "US", "US:en"),        # 10
    ("기존",       "진출·미국엔터마케팅", "entertainment marketing",       "en-US", "US", "US:en"),        # 38
    ("기존",       "진출·일본엔터",   "エンタメ 海外展開",                "ja",    "JP", "JP:ja"),        # 8
    ("기존",       "진출·중국엔터마케팅", "娱乐 营销",                     "zh-CN", "CN", "CN:zh-Hans"),   # 5
    ("교차산업",   "결합·미국케이팝", "K-pop collaboration",             "en-US", "US", "US:en"),        # 24
    ("교차산업",   "결합·일본애니",   "アニメ コラボ",                    "ja",    "JP", "JP:ja"),        # 62
    ("교차산업",   "결합·일본캐릭터", "キャラクター コラボ",              "ja",    "JP", "JP:ja"),        # 25
    ("교차산업",   "결합·중국IP",     "IP 联名",                          "zh-CN", "CN", "CN:zh-Hans"),   # 23
    ("교차정체성", "소비자·미국팬지출", "fan spending",                   "en-US", "US", "US:en"),        # 21
    ("교차정체성", "소비자·일본오시카츠", "推し活 調査",                  "ja",    "JP", "JP:ja"),        # 26
    ("교차정체성", "소비자·중국공연", "演唱会 消费",                      "zh-CN", "CN", "CN:zh-Hans"),   # 42
    ("IP",         "경쟁·중국IP출해", "IP 出海",                          "zh-CN", "CN", "CN:zh-Hans"),   # 49
    ("IP",         "경쟁·일본애니",   "アニメ 海外",                      "ja",    "JP", "JP:ja"),        # 38
    ("IP",         "경쟁·일본IP",     "IP 海外展開",                      "ja",    "JP", "JP:ja"),        # 31
    ("포맷",       "경쟁·미국숏드",   "microdrama",                      "en-US", "US", "US:en"),        # 96
    ("포맷",       "경쟁·일본숏드",   "縦型ショートドラマ",               "ja",    "JP", "JP:ja"),        # 67
    # --- 행위자 축 (2026-10-08). 목록 **끝**에 둔다 - 앞 질의가 URL을 선점하므로
    # 이 줄들의 「신규」가 곧 「행위자 축이 더해 주는 양」이고 query_yield에서도
    # 한계 기여로 읽힌다. 순서를 바꾸면 그 측정이 깨진다.
    # 회사명을 더 넣지 않는다 - 하이브·SM·YG·JYP·티빙은 룩백 3일 신규가
    # 57~86건이고 활동·주가 기사다. 그쪽은 scripts/actor_watch.py가 수집 없이
    # 「구글 뉴스에 있는데 우리 풀에 없는 것」만 보고한다.
    # 닫힌 씬 여섯 (2026-11-05 대표 지시). 실측·뺀 것 열은 정본 md의 「2026-11-05 추가」.
    # 이미 있던 推し活·谷子经济·虚拟偶像·潮玩 市场이 오타쿠 경제를 걷고 있었고
    # 비어 있던 자리가 애니메이션과 한국의 버추얼·실연자다.
    ("교차산업",   "교차·일본애니",   "アニソン",                       "ja",    "JP", "JP:ja"),
    ("교차산업",   "교차·영어애니산업", "anime industry",              "en-US", "US", "US:en"),
    ("교차산업",   "교차·영어애니음악", "anime music",                 "en-US", "US", "US:en"),
    ("교차산업",   "교차·한국서브컬처", "서브컬처 음악",                 "ko",    "KR", "KR:ko"),
    ("교차정체성", "정체성·한국버추얼", "버추얼 아이돌",                 "ko",    "KR", "KR:ko"),
    ("교차정체성", "정체성·한국성우",  "성우",                          "ko",    "KR", "KR:ko"),
    ("자본",       "자본·지분",     "엔터 지분 투자",                   "ko",    "KR", "KR:ko"),
    ("자본",       "자본·전속",     "기획사 계약",                      "ko",    "KR", "KR:ko"),
    # 나라를 넘는 신호 (2026-12-29 · 우진님). 사우디 국부펀드의 투자는 사우디가 아니라 투자받는 나라 매체가 쓴다. 고른 표와 되돌림 = 정본 md 「2026-12-29 나라를 넘는 신호」
    ("자본", "자본·사우디게임", "PIF gaming", "en-US", "US", "US:en"),        # 76
    ("자본", "자본·사우디스포츠", "PIF sports", "en-US", "US", "US:en"),        # 29
    ("자본", "자본·사우디일본", "サウジ ゲーム", "ja", "JP", "JP:ja"),        # 30
    ("자본", "자본·사우디한국", "사우디 게임", "ko", "KR", "KR:ko"),        # 14
    ("자본", "자본·사우디중국", "沙特 游戏", "zh-CN", "CN", "CN:zh-Hans"),        # 20
    ("교차산업", "횡단·공연관광", "concert tourism", "en-SG", "SG", "SG:en"),        # 68
    # 나라에 안 묶이는 변화 (2026-12-30 · 우진님 「6개 넣기」). 후보 22를 2주치로 재고 여섯을 골랐다 - 뺀 것과 되돌림 = 정본 md 「2026-12-30 나라에 안 묶이는 변화」. 괄호 = 2주 수확.
    ("정책", "횡단·암표규제", "ticket resale law when:7d", "en-US", "US", "US:en"),        # 52
    ("교차산업", "횡단·감상바", '(intitle:"listening bar" OR intitle:"listening bars" OR intitle:"vinyl bar") when:7d', "en-US", "US", "US:en"),        # 66
    ("교차산업", "횡단·체험공간", '("location-based entertainment" OR "immersive venue" OR "immersive entertainment") when:7d', "en-US", "US", "US:en"),        # 51
    ("기존", "횡단·소규모공연장", '("grassroots music venues" OR "grassroots music venue" OR "Music Venue Trust") when:7d', "en-GB", "GB", "GB:en"),        # 40
    ("교차산업", "횡단·일본성지순례", "intitle:聖地巡礼 アニメ -画像 when:7d", "ja", "JP", "JP:ja"),        # 48
    ("교차산업", "횡단·중국공연문여", "intitle:演唱会 文旅 when:7d", "zh-CN", "CN", "CN:zh-Hans"),        # 48
    ("기존",       "행위자·카카오엔터", "카카오엔터테인먼트",            "ko",    "KR", "KR:ko"),
    ("기존",       "행위자·네이버웹툰", "네이버웹툰",                    "ko",    "KR", "KR:ko"),
    # 숨은 사례 (2026-12-29 · 우진님 「좀 더 숨어 있는 사례」). 인디 · 중소 아이돌 · 버추얼을 직접 받는 질의가 적었다.
    # 이름 머리 「숨은·」. 후보 23을 재고 아홉을 넣었다 - 뺀 것과 되돌림은 정본 md 「2026-12-29 숨은 사례」. 괄호 = 2주 수확.
    ("기존",       "숨은·한국인디",   "인디 뮤지션",                    "ko",    "KR", "KR:ko"),        # 30
    ("교차정체성", "숨은·한국중소돌", "중소돌",                         "ko",    "KR", "KR:ko"),        # 22
    ("교차정체성", "숨은·한국버추얼밴드", "버추얼 밴드",                "ko",    "KR", "KR:ko"),        # 14
    ("기존",       "숨은·일본인디",   "インディーズ バンド",            "ja",    "JP", "JP:ja"),        # 43
    ("교차정체성", "숨은·일본개인브이튜버", "VTuber 個人勢",            "ja",    "JP", "JP:ja"),        # 48
    ("기존",       "숨은·인니인디",   "band indie",                     "id",    "ID", "ID:id"),        # 39
    ("기존",       "숨은·인니펑크",   "band punk",                      "id",    "ID", "ID:id"),        # 37
    ("기존",       "숨은·미국DIY",    "DIY music scene",                "en-US", "US", "US:en"),        # 35
    ("교차정체성", "숨은·미국독립팬", "independent artist fans",        "en-US", "US", "US:en"),        # 55
    # 베트남 매체 (2026-12-30 · 우진님 「Vietnam.vn을 다른 베트남 매체 몇 개로 교체하는 건?」). Vietnam.vn이 옮겨 싣던 원래 매체에서 바로 받는다(DROP_SOURCES).
    # 매체만 묶으면 가십이 절반이 넘어 제목에 산업 낱말이 든 것만 받는다. 재 본 표와 되돌림 = 정본 md 「2026-12-30 베트남 매체」. 괄호 = 사흘 수확. when:7d - 없으면 옛 기사가 피드 100건을 채워 최근 것이 밀린다.
    # 셋으로 나눈 까닭 - 한 줄에 다 묶으면 구글이 when:을 무시하고 옛 기사 100건을 준다(사흘 3건, 나누면 11건).
    ("테크", "매체·베트남AI", 'intitle:AI (intitle:nhạc OR intitle:"ca sĩ" OR intitle:phim) (site:kenh14.vn OR site:tuoitre.vn OR site:thanhnien.vn OR site:vnexpress.net OR site:znews.vn) when:7d', "vi", "VN", "VN:vi"),        # 6
    ("기존", "매체·베트남음악", '(intitle:"nhạc Việt" OR intitle:Vpop OR intitle:concert) (site:kenh14.vn OR site:tuoitre.vn OR site:thanhnien.vn OR site:vnexpress.net OR site:znews.vn) when:7d', "vi", "VN", "VN:vi"),        # 5
    ("정책", "매체·베트남산업", '(intitle:"công nghiệp văn hóa" OR intitle:"bản quyền" OR intitle:"thị trường nhạc") (site:kenh14.vn OR site:tuoitre.vn OR site:thanhnien.vn OR site:vnexpress.net OR site:znews.vn) when:7d', "vi", "VN", "VN:vi"),        # 2
    ("기존",       "신흥·베트남시장", '"thị trường âm nhạc" when:7d',    "vi",    "VN", "VN:vi"),        # 8
]

# 폴백 전용 (2026-09-10). 원래는 이 표가 region을 정했는데, 구글 뉴스 에디션(gl)은
# 독자의 위치지 기사 내용의 시장이 아니다. 미국판 결과에 유럽·다국적 기사가 섞여 있어
# 틀렸다. 지금은 엔터 게이트 haiku가 내용 기준으로 판정하고(호출 수 불변),
# 그 판정이 없거나 값이 이상할 때만 이 표로 떨어진다.
REGION_BY_GL = {
    "US": "north-america", "KR": "korea", "JP": "japan", "CN": "china",
    "AE": "mena", "NG": "africa-ssa", "MX": "latin", "IN": "india-sa", "BR": "latin",
    "VN": "southeast-asia", "PH": "southeast-asia", "TH": "southeast-asia", "ID": "southeast-asia",
    "DE": "europe", "FR": "europe", "ES": "europe", "GB": "europe",
    "ZA": "africa-ssa", "SA": "mena",
}

# 지역 12종 (2026-09-10 개편). 구 global-en이 살아있는 풀의 80%를 삼키는 잔여 범주였다.
# global-en은 신규 저장하지 않는다.
VALID_REGIONS = {
    "korea", "japan", "china", "southeast-asia",
    "north-america", "europe", "latin", "mena",
    "africa-ssa", "india-sa", "oceania", "multinational",
}
# 프롬프트 공통 문구 - newsletter_ingest·newsroom_ingest·interview_ingest·backfill_region과 같은 문장.
REGION_GUIDE = (
    "region: 이 기사가 주로 다루는 시장·지역을 하나만 고른다.\n"
    "  korea 한국 / japan 일본 / china 중국 / southeast-asia 동남아\n"
    "  north-america 북미(미국·캐나다) / europe 유럽(영국·독일·프랑스·북유럽·동유럽 등)\n"
    "  latin 라틴아메리카(스페인어권·브라질) / mena 중동·북아프리카\n"
    "  africa-ssa 사하라이남 아프리카 / india-sa 인도·남아시아 / oceania 호주·뉴질랜드\n"
    "  multinational 여러 시장에 동시에 걸리는 발표이거나 전 세계 집계·업계 일반론\n"
    "  판정 순서 - (1) 기사에 시장이 드러나면(발매국·규제·행사 장소·소비자) 그 시장. "
    "(2) 안 드러나고 한 기업·인물·작품의 소식이면 그 주체의 본거지를 쓴다. "
    "OpenAI·엔비디아·넷플릭스·워너뮤직의 자체 소식은 north-america, "
    "빌리빌리는 china, 스포티파이는 europe이다. "
    "(3) (1)(2)로 못 정할 때만 multinational.\n"
    "  매체 국적은 근거가 아니다. 한국 뉴스레터가 쓴 일본 기사는 japan이다. "
    "multinational을 모르겠다는 뜻으로 쓰지 않는다. 이 칸이 잔여 범주가 되면 "
    "지역 축이 무의미해진다.\n"
)


# 안 받는 매체 (2026-12-30 우진님). Vietnam.vn은 다른 매체의 기사를 스무 언어로 옮겨 싣는다 - 12-10부터 186건 가운데 베트남어 검색에 걸린 것은 22건이고
# 나머지는 아랍어 · 독일어 · 일본어 · 한국어 검색에 섞여 그 나라 소식처럼 들어왔다. 옮긴 말이 틀리고 나라도 알 수 없어 원래 매체에서 받는다
# 뒤 여덟은 같은 글을 여러 언어로 찍어 내는 곳이다(2026-12-30 · 우진님 「정리하고」) - 재 본 표 = 정본 md 「2026-12-30 번역 매체와 검색어 정리」
DROP_SOURCES = {"vietnam.vn", "karlobag.eu", "pasquale pillitteri", "meteora web", "neoteo", "quasa.io", "indexbox", "remio", "news.lavx.hu"}
# 자기 기사를 쓰지만 여러 언어로 옮겨 내는 곳 - 원래 언어의 검색에서 걸린 것만 받는다
ONE_LANG = {"unite.ai": "en", "mezha.net": "en", "idnfinancials": "id"}


def dropped(x: dict, hl: str = "") -> bool:
    s = (x.get("source") or "").strip().lower()
    return s in DROP_SOURCES or (s in ONE_LANG and hl.split("-")[0] != ONE_LANG[s])


def strip_tags(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def fetch(q, hl, gl, ceid) -> list[dict]:
    url = ("https://news.google.com/rss/search?q=%s&hl=%s&gl=%s&ceid=%s"
           % (urllib.parse.quote(q), hl, gl, ceid))
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    raw = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", "replace")
    out = []
    for it in re.findall(r"<item>(.*?)</item>", raw, re.S):
        g = lambda tag: (re.search(r"<%s[^>]*>(.*?)</%s>" % (tag, tag), it, re.S) or [None, ""])[1]
        out.append({"title": strip_tags(g("title")), "link": strip_tags(g("link")),
                    "source": strip_tags(g("source")), "date": strip_tags(g("pubDate"))})
    return out


def parse_date(s: str):
    for fmt in ("%a, %d %b %Y %H:%M:%S %Z", "%a, %d %b %Y %H:%M:%S %z"):
        try:
            d = datetime.datetime.strptime(s.strip(), fmt)
            return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)
        except Exception:
            continue
    return None


GATE = """엔터·문화 산업 신호로 수집할 가치가 있는지 판정해 JSON으로만 응답.

is_entertainment 판정 질문은 하나다.
**이 사건이 음악·엔터의 생산·유통·소비 중 하나를 바꾸는가.**

  생산 - 누가 무엇을 만드나 (창작·제작·권리·자본)
  유통 - 어떻게 닿나 (플랫폼·포맷·유통망·정책)
  소비 - 어떻게 쓰이나 (팬덤·소비 행태·취향·정체성)

셋 중 하나라도 바꾸면 true.

**소재가 음악이 아니어도 된다.** 굿즈·완구·서브컬처·패션·뷰티 소비가 엔터
소비 행태를 바꾸면 true다. **반대로 소재가 음악이어도 바꾸는 것이 없으면
false다** - 지역 공연 고지, 채용 공고, 행사 등록 안내, 시상식 결과 나열,
단순 주가·실적 숫자, 개인 신변 잡기가 그렇다.

**소재 목록으로 판정하지 않는다.** 목록은 늘 샌다. 위 질문 하나로만 본다.
순수 SaaS·B2B·반도체·엔터프라이즈 IT·핀테크·정치·군사는 셋 중 무엇도
바꾸지 않으므로 false다. 온라인 도박·카지노 광고성 기사도 false다.

is_person: **음악인(아티스트 · 경영자 · 매니저 · 프로듀서)의 결정 · 판단 · 발언이 기사의 중심이면 true.**
돈과 일에 관한 것이어야 한다 - 사업 방식 · 계약 · 권리 · 가격 · 투자 · 리더십 · 성공과 실패의 회고 · 판에 대한 예측.
false = 회사가 주어인 발표(인물이 대변인일 뿐) · 신보 · 컴백 · 열애 · 사건사고 · 주가 · 시상식 결과.
(2026-10-13 - @nvl.seoul 「사람」 칸의 후보 표시다. is_entertainment와 따로 판정한다.)

title_ko: 제목을 자연스러운 한국어로(한국어면 그대로). 제품·서비스·회사·플랫폼 이름은 **원문 표기 그대로** 둔다(Lyria·Suno·Gemini·TuneCore를 음역하지 않는다). 일본어·중국어 고유 개념어는 **음차(원문)** 형태로 쓴다(오시카츠(推し活) · 구쯔경제(谷子经济) · 마이크로 숏드라마(微短剧)). 같은 대상을 매번 같은 표기로 쓴다 - 표기가 흔들리면 같은 사건이 안 묶인다.
**가운데 줄표를 쓰지 않는다** - 쉼표나 하이픈으로.
스페인어 제목의 EU · EE.UU. · EEUU는 미국(Estados Unidos)이고 유럽연합은 UE다. title_ko에 미국으로 옮기고 region과 country도 미국으로 정한다. 영어 등 다른 언어 제목의 EU는 유럽연합이다.
뜻을 바꾸지 않는다 - 중국어 贺岁档은 연말연시 극장가이고 설(春节)이 아니다 · 元旦은 1월 1일이다 · 중국 기사의 元은 위안이고 싱가포르 매체의 元은 싱가포르달러다 ·
일본어 配信은 공개, 음원 공개, 생방송이고 배신이 아니다 · 推し는 최애이고 추천이 아니다 · 영어 affiliate는 제휴다. 하겠다는 일(예정, 추진, 결정)을 한 일로 옮기지 않는다.

{region_guide}  예 - 나이지리아 아프로비츠 레이블 계약 기사는 africa-ssa.
  스웨덴 레이블 인수 기사는 europe. IFPI 세계 음반시장 연간 집계는 multinational.

country: region으로 고른 시장이 **한 나라**면 그 나라의 ISO 3166 두 글자 코드(JP·CN·TH·ID·VN·PH·US·GB·FR·DE·ES·SA·AE·MX·BR 등).
  여러 나라에 걸치거나 알 수 없으면 빈 문자열. 매체 국적이 아니라 기사가 다루는 시장이다.

{extra}제목: {title}
출처: {source}

{names_rule}
{{"is_entertainment": true, "is_person": false, "title_ko": "...", "region": "...", "country": "..", "names": "..."}}"""


# 이 검색어로 들어온 기사에만 붙이는 기준 (2026-12-29 · 우진님 「사우디 펀드」 · 「concert tourism」). 이름 머리로 고른다.
# 왜 GATE 본문을 안 고쳤나 - 본문에 넣고 제목 108개를 읽혀 보니(하이쿠 · 한 번) 국부펀드 스포츠 투자가 8건 중 1 -> 8로 살았지만
# 무관한 기사 60건의 통과도 33 -> 19로 줄었다. 우연인지 못 갈라 다른 질의에는 안 닿게 했다.
QUERY_RULES = {
    "자본·사우디": "**이 기사에 더하는 기준** - 국부펀드 · 투자사 · 기업이 음악 · 영상 · 게임 · 공연 · 스포츠의 회사, 리그, 구단, IP를 사거나 팔거나 합치거나\n"
                   "투자를 끊으면 생산의 자본이 바뀐 것이라 true다. 경기 결과 · 선수 이적 · 감독 소식, 엔터와 무관한 산업의 투자는 false다.\n\n",
    "횡단·공연관광": "**이 기사에 더하는 기준** - 공연을 보러 가는 팬의 이동과 지출이 도시나 나라의 관광 · 소비를 바꾸거나, 정부 · 여행사 · 공연장이 그 수요를 노려\n"
                     "움직이면 소비와 유통이 바뀐 것이라 true다. 공연 일정 · 예매 · 출연진 고지는 false다.\n\n",
    "횡단·감상바": "**이 기사에 더하는 기준** - 음악을 들으러 가는 바나 카페가 새로 생기거나 늘거나 닫으면 음악을 듣는 장소가 바뀐 것이라 가게 하나의 소식도 true다.\n"
                 "음악 감상이 중심이 아닌 식당 · 술집 목록과 부동산 소식은 false다.\n\n",
    "횡단·체험공간": "**이 기사에 더하는 기준** - 영화 · 음악 · 게임 · 캐릭터를 몸으로 겪는 공간을 짓거나 사고팔거나 그 사업이 커지고 줄면 유통이 바뀐 것이라 true다.\n"
                   "이용 요령 · 할인 · 주가 시세는 false다.\n\n",
    "횡단·소규모공연장": "**이 기사에 더하는 기준** - 작은 공연장이 문을 열고 닫거나, 기업 · 정부 · 큰 공연장이 돈과 제도로 돕거나 막으면 공연의 바탕이 바뀐 것이라 true다.\n"
                      "공연 일정 · 출연진 고지는 false다.\n\n",
    "횡단·일본성지순례": "**이 기사에 더하는 기준** - 작품의 배경이 된 곳을 찾는 팬의 이동을 노려 지역 · 철도 · 회사가 행사나 상품을 만들거나 그 소비가 늘면 true다.\n"
                      "배경지를 소개하는 안내 글과 사진 페이지는 false다.\n\n",
    "횡단·중국공연문여": "**이 기사에 더하는 기준** - 콘서트를 보러 가는 이동이 숙박 · 관광 · 소비를 바꾸거나 지방 정부가 그 수요를 노려 움직이면 true다. 공연 일정과 명절 행사 목록은 false다.\n\n",
}


def query_rule(name: str) -> str:
    return next((v for k, v in QUERY_RULES.items() if (name or "").startswith(k)), "")


# 판정 보류 표식 (2026-09-10). classify_failed(판정하려다 실패)와 다르다.
# 이쪽은 「판정을 미뤘다」이고, scripts/regate.py가 나중에 이 값을 찾아 처리한다.
GATE_DEFERRED = "gate_deferred"


def _is_usage_limit(exc) -> bool:
    """Anthropic 지출 한도 오류인가. 한도면 재시도해도 소용없으니 즉시 보류로 돌린다."""
    s = str(exc)
    return "usage limit" in s.lower() or "regain access" in s.lower()


# 통짜 파싱이 깨졌을 때 키별로 건질 필드. 제목에 따옴표가 들어가면 모델이 이스케이프를
# 빠뜨려 통짜 파싱이 무효가 된다(2026-09-10 실측 8%). 쓰는 필드가 셋뿐이라 개별로
# 건지면 판정이 산다. 3층 방어 본체 = scripts/llm_json.py.
# names는 배열이 아니라 **쉼표로 이은 문자열**로 받는다 (2026-10-14). `parse_obj`의
# 3층 방어가 bool·str·enum만 건지고 list를 못 건지는데, `llm_json.py`는
# nvl-vibe-radar와 쌍둥이라 한쪽만 고치면 어긋난다. 문자열이면 기존 기계가 그대로 쓴다.
# 엔터 게이트 동시 호출 수 (2026-12-04). 위 반복문 머리 주석이 경위다.
GATE_WORKERS = 8

# 번역이 뜻을 바꾼 말 - 원제에 그 말이 있을 때만 바로잡는다 (2026-12-30 · 우진님 「문제 있는 부분을 다 찾아서 고쳐봐」).
# 왜 - 贺岁档(11월 말~12월 말)을 설로, 配信(공개)을 배신으로 옮긴 제목이 12월에만 백 건이 넘었고, 바이브와 사례가 그 제목으로 쓰였다.
# 안 보는 것 - 원제에 春节이 같이 있으면 설이 맞을 수 있어 그대로 둔다. 숫자 단위와 나라는 지시문이 맡는다.
def fix_known(title: str, ko: str) -> str:
    if re.search(r"贺岁|賀歲", title) and not re.search(r"春节|春節", title):
        ko = re.sub(r"(?:설날|설 연휴|춘제 연휴|춘절 연휴|춘제|춘절)(?![가-힣]*의상)|(?<![가-힣])설(?= (?:영화|극장|시즌|흥행|대목))", "연말연시", ko)
    if "配信" in title and "裏切" not in title:
        ko = ko.replace("배신을", "공개를").replace("배신 개시", "공개 시작").replace("배신", "공개")
    return ko


GATE_KEYS = {"is_entertainment": "bool", "is_person": "bool", "title_ko": "str",
             "region": "enum", "names": "str", "country": "str"}

def classify(client, title: str, source: str, query: str = "") -> dict:
    msg = client.messages.create(
        model="claude-haiku-5-5", output_config={"effort": "medium"},
        max_tokens=3000,  # thinking도 이 상한에 든다
        # temperature는 2026-09-10에 뺐다. 최신 SDK(anthropic 1.x)가 이 인자를
        # 받지 않아 2026-09-02 신설 이후 수집분 530건이 전건 classify_failed로
        # 떨어졌다. 같은 사고를 09-06에 app.py·classify_tense.py에서 고쳤는데
        # 이 파일만 다른 저장소라 빠져 있었다.
        messages=[{"role": "user", "content": GATE.format(
            title=title, source=source, extra=query_rule(query), region_guide=REGION_GUIDE,
            names_rule=NAMES_RULE)}],
    )
    return parse_obj(answer_text(msg), GATE_KEYS)


def existing_urls(sb_url: str, key: str) -> set:
    """최근 30일 gnews URL - RSS는 매일 같은 기사를 다시 준다."""
    since = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(days=30)).isoformat()
    h = {"apikey": key, "Authorization": "Bearer " + key}
    out, offset = set(), 0
    while True:
        p = {"select": "url", "collector": "eq.gnews", "created_at": "gte." + since,
             "order": "url.asc", "limit": "1000", "offset": str(offset)}
        r = requests.get(sb_url.rstrip("/") + "/rest/v1/radar_items", headers=h, params=p, timeout=30)
        r.raise_for_status()
        page = r.json()
        out |= {x.get("url") for x in page if x.get("url")}
        if len(page) < 1000:
            return out
        offset += len(page)


def store(sb_url: str, sb_key: str, rows: list[dict], post=None) -> tuple[list[dict], int, int]:
    """100건씩 저장한다. 돌려주는 것 = (새로 저장된 행, 이미 있어 건너뛴 수, 저장 못 한 수).

    이미 있는 url은 건너뛰고 나머지를 저장한다 (2026-12-22). 전에는 `on_conflict`가 없어 url 유일 키에
    하나만 걸려도 묶음 100건이 통째로 409로 거부됐다. `existing_urls`가 최근 30일만 봐서 그보다 오래된
    기사가 다시 들어오면 난다(12-19~22 아홉 판 중 여덟 판에서 100~200건씩).
    ignore-duplicates라 이미 있는 행의 상태(보관 · 거름)는 안 바뀐다.
    """
    h = {"apikey": sb_key, "Authorization": "Bearer " + sb_key,
         "Content-Type": "application/json",
         "Prefer": "resolution=ignore-duplicates,return=representation"}
    new, skipped, lost = [], 0, 0
    for i in range(0, len(rows), 100):
        chunk = rows[i:i + 100]
        r = (post or requests.post)(sb_url.rstrip("/") + "/rest/v1/radar_items",
                                    params={"on_conflict": "url", "select": "url,status"},
                                    headers=h, json=chunk, timeout=60)
        if r.status_code >= 300:
            log.error("적재 실패 %s :: %s", r.status_code, r.text[:160])
            lost += len(chunk)
            continue
        got = r.json()
        new += got
        skipped += len(chunk) - len(got)
    return new, skipped, lost


def _selftest() -> int:
    """`store` 표본. 가짜 응답이라 네트워크를 안 탄다. 안 보는 축 - DB가 실제로 건너뛰나(실제 실행 로그의 「이미 있어」가 말한다)."""
    from types import SimpleNamespace as N
    rows = [{"url": "u%d" % i, "status": "pending" if i % 2 else "filtered_out"} for i in range(250)]
    asked = []

    def fake(url, params, headers, json, timeout):
        asked.append((params.get("on_conflict"), "ignore-duplicates" in headers["Prefer"]))
        if json[0]["url"] == "u100":
            return N(status_code=500, text="시험용 실패", json=lambda: None)
        return N(status_code=201, text="", json=lambda: [x for x in json if x["url"] != "u7"])

    logging.disable(logging.CRITICAL)
    new, skipped, lost = store("http://x", "k", rows, post=fake)
    cases = [("묶음마다 url 중복을 건너뛰라고 보낸다", asked, [("url", True)] * 3),
             ("이미 있는 한 건만 빠지고 나머지는 저장된다", (len(new), skipped), (149, 1)),
             ("실패한 묶음은 저장 못 한 수로 센다", lost, 100)]
    sent = []

    def create(**k):
        sent.append(k["messages"][0]["content"])
        return N(content=[N(type="text", text='{"is_entertainment": true}')])
    fake_client = N(messages=N(create=create))
    for q in ("자본·사우디스포츠", "횡단·공연관광", "신흥·사우디", ""):
        classify(fake_client, "제목", "매체", q)
    cases += [("더하는 기준은 그 검색어에만 붙는다", ["더하는 기준" in x for x in sent], [True, True, False, False]),
              ("기준이 붙는 검색어가 목록에 있다", [any(q[1].startswith(k) for q in QUERIES) for k in QUERY_RULES], [True] * len(QUERY_RULES))]
    cases += [("贺岁档은 연말연시로 바로잡는다", fix_known("2026年贺岁档票房破15亿", "2026년 설 연휴 흥행 15억 위안 돌파"), "2026년 연말연시 흥행 15억 위안 돌파"),
              ("설 소식은 그대로 둔다", (fix_known("春节档新片", "춘절 신작"), fix_known("贺岁档到春节档", "설날까지")), ("춘절 신작", "설날까지")),
              ("配信은 공개로 바로잡는다", fix_known("BUMPで独占配信開始", "BUMP에서 독점 배신 개시"), "BUMP에서 독점 공개 시작"),
              ("진짜 배신과 소설은 안 건드린다", (fix_known("信頼と裏切り、配信中", "신뢰와 배신"), fix_known("贺岁科幻片", "과학소설 영화")), ("신뢰와 배신", "과학소설 영화"))]
    cases += [("옮겨 싣기만 하는 매체는 안 받는다", [dropped({"source": s}) for s in ("Vietnam.vn", "vietnam.vn ", "Thanh Niên", "VnExpress", None)], [True, True, False, False, False]),
              ("여러 언어로 내는 매체는 원래 언어만 받는다", [dropped({"source": "Unite.AI"}, h) for h in ("en-US", "ja", "zh-CN")] + [dropped({"source": "IDNFinancials"}, h) for h in ("id", "es-419")], [False, True, True, False, True]),
              ("검색어 이름이 안 겹친다", len({q[1] for q in QUERIES}), len(QUERIES))]
    bad = [c for c in cases if c[1] != c[2]]
    for name, got, want in bad:
        print("FAIL %s - 받은 것 %r · 기대 %r" % (name, got, want))
    print("표본 %d/%d" % (len(cases) - len(bad), len(cases)))
    return 1 if bad else 0


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="질의당 상한(시험용)")
    ap.add_argument("--no-gate", action="store_true",
                    help="판정을 건너뛰고 수집만 한다(한도 소진 시)")
    args = ap.parse_args()

    sb_url = os.environ.get("SUPABASE_URL", "")
    sb_key = os.environ.get("SUPABASE_KEY", "")
    if not (sb_url and sb_key):
        log.error("SUPABASE_URL / SUPABASE_KEY 없음")
        return 1

    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=LOOKBACK)
    seen = set() if args.dry_run else existing_urls(sb_url, sb_key)
    log.info("최근 30일 기수집 gnews URL %d건", len(seen))

    picked, per = [], []
    for factor, name, q, hl, gl, ceid in QUERIES:
        try:
            items = fetch(q, hl, gl, ceid)
        except Exception as e:
            per.append((name, q, 0, 0, str(e)[:40]))
            continue
        fresh = []
        for x in items:
            d = parse_date(x.get("date") or "")
            if not d or d < cutoff:
                continue
            u = x.get("link") or ""
            if not u or u in seen or dropped(x, hl):
                continue
            seen.add(u)
            x["factor_hint"] = factor
            # 어느 질의가 데려왔는지 남긴다 (2026-10-08). 이게 없으면 죽은 질의와
            # 조용한 뉴스 주간이 구별되지 않는다. 집계는 scripts/query_yield.py.
            x["query_name"] = name
            x["hl"] = hl
            # 게이트 haiku가 내용 기준으로 판정한 값으로 나중에 덮인다. 여기 값은 폴백.
            x["region_fallback"] = REGION_BY_GL.get(gl, "multinational")
            # 룩백 컷에만 쓰고 버리던 발행일을 여기서 붙잡는다 (2026-09-10).
            # 컷을 통과했으니 d는 항상 유효하다 - 폴백이 필요 없다.
            x["published_at"] = d.astimezone(datetime.timezone.utc).isoformat()
            fresh.append(x)
        if args.limit:
            fresh = fresh[:args.limit]
        picked += fresh
        per.append((name, q, len(items), len(fresh), ""))

    print("%-14s %-30s %6s %6s" % ("질의", "검색어", "전체", "신규"))
    print("-" * 62)
    for name, q, a, f, err in per:
        print("%-14s %-30s %6d %6d %s" % (name, q[:29], a, f, err))
    print("-" * 62)
    print("룩백 %d일 · 신규 %d건" % (LOOKBACK, len(picked)))

    if not picked:
        return 0

    key = os.environ.get("ANTHROPIC_API_KEY", "")
    client = None
    if args.no_gate:
        log.warning("--no-gate - 판정을 건너뛰고 수집만 한다")
    elif key:
        import anthropic
        client = anthropic.Anthropic(api_key=key)
    else:
        log.warning("ANTHROPIC_API_KEY 없음 - 게이트 없이 filtered_out으로 적재")

    rows, kept, gl_fallback = [], 0, 0
    deferred = bool(args.no_gate)
    # 판정을 병렬로 먼저 돌린다 (2026-12-04). 질의를 46개에서 71개로 늘린 12-01부터 하루 신규가
    # 330건에서 968건(사흘 적체 포함)이 됐고, 한 건씩 1.2초 남짓 차례로 돌다 20분 제한에 걸려
    # 12-01~12-03 사흘 연속 취소됐다. 적재가 맨 끝에 한 번이라 사흘 치가 통째로 버려졌다.
    # 동시 8개면 같은 양이 3분 안팎이다(추정 · 실측은 다음 실행 로그의 소요 시간).
    verdicts: dict[int, object] = {}
    if client:
        from concurrent.futures import ThreadPoolExecutor

        def _one(i_x):
            i, x = i_x
            try:
                return i, classify(client, x["title"], x.get("source") or "", x.get("query_name") or "")
            except Exception as e:  # 예외도 결과로 돌려 아래 반복문이 같은 자리에서 처리한다
                return i, e

        with ThreadPoolExecutor(max_workers=GATE_WORKERS) as ex:
            for i, v in ex.map(_one, enumerate(picked)):
                verdicts[i] = v
    for i_row, x in enumerate(picked):
        # **밖에서 초기화한다.** `d`는 try 안에서만 묶여서, 판정이 실패하거나
        # --no-gate면 앞 기사의 값이 그대로 따라붙는다(2026-10-14 - names를 더하며 봤다).
        ie, tko, reg, ip, nm, ctry = None, "", "", False, "", ""
        if client:
            try:
                d = verdicts.get(i_row)
                if isinstance(d, Exception):
                    raise d
                if d is None:
                    raise RuntimeError("판정 결과 없음")
                ie = d.get("is_entertainment")
                ip = d.get("is_person") is True or str(d.get("is_person")).lower() == "true"
                tko = fix_known(x["title"], (d.get("title_ko") or "").strip())
                reg = (d.get("region") or "").strip()
                # 나라 코드 (2026-12-01 · 웹서비스의 도시 탭 재료). 표에 칸을 안 만들고 tags에
                # `c:JP` 꼴로 싣는다 - 칸이 없을 때 적재가 통째로 거부되는 순서 사고를 피한다.
                ctry = (d.get("country") or "").strip().upper()
                if not (len(ctry) == 2 and ctry.isascii() and ctry.isalpha()):
                    ctry = ""
                nm = d.get("names") or ""
            except Exception as e:
                if _is_usage_limit(e):
                    # 한도는 재시도해도 안 풀린다. 보류로 돌리고 수집은 계속한다.
                    if not deferred:
                        log.warning("지출 한도 도달 - 이후 전건 판정 보류로 적재한다")
                    deferred = True
                    # 병렬이라 뒤 기사도 이미 판정을 시도했다 - client를 끄지 않고 기사마다 같은 자리에서 보류로 떨어진다.
                else:
                    log.warning("분류 실패: %s", str(e)[:70])
        if reg not in VALID_REGIONS:
            reg = x["region_fallback"]
            gl_fallback += 1
        is_ent = bool(ie) if ie is not None else False
        if is_ent:
            kept += 1
        rows.append({
            "id": str(uuid.uuid4()),
            "title": (tko or x["title"])[:500],
            "url": x["link"],
            "source": x.get("source") or "Google News",
            "category": "gnews",
            "collector": "gnews",
            "summary": "",
            "published_date": x.get("published_at"),
            "region": reg,
            "topics": [],
            "tags": ([x["factor_hint"], "q:" + (x.get("query_name") or "?")]
                     + (["person"] if (is_ent and ip and person_lang_ok(x.get("hl"))) else [])
                     + (["c:" + ctry] if (is_ent and ctry) else [])
                     + (name_tags(nm) if is_ent else [])),
            "is_entertainment": is_ent,
            "status": "pending" if is_ent else "filtered_out",
            "filter_verdict": ("pass" if is_ent else (GATE_DEFERRED if (deferred and ie is None) else ("non_ent" if ie is not None else "classify_failed"))),
            "total_score": 0,
            "_raw": x["title"],   # 아래 제목 확인이 읽고 걷는다
        })
    # 옮긴 제목과 나라를 원제와 맞춰 본다 (2026-12-30 · title_check.py 머리)
    title_check.apply(None if deferred else client, rows)

    failed = sum(1 for r in rows if r["filter_verdict"] == "classify_failed")
    print("게이트 통과 %d / %d건 (분류 실패 %d · region gl 폴백 %d)"
          % (kept, len(rows), failed, gl_fallback))
    # 게이트가 통째로 죽으면 실패로 끝낸다 (2026-09-10 신설). 전건 실패인데도
    # exit 0이라 워크플로가 매일 success로 찍혔고, 530건이 쌓이는 동안 아무도 몰랐다.
    # 보류(--no-gate·한도)는 의도된 상태라 실패로 치지 않는다.
    gate_dead = (not deferred) and client is not None and rows and failed == len(rows)
    if args.dry_run:
        for r in rows[:20]:
            print("  [%s] %-14s %s" % ("O" if r["is_entertainment"] else "-",
                                       r["region"], r["title"][:52]))
        print("\n--dry-run - 쓰지 않았다")
        return 0

    # 같은 기사가 두 질의에 걸리면 한 묶음에 같은 url이 둘 들어가 묶음 100건이 통째로 거부된다
    # (2026-12-04 복구 실행에서 409 · url 유일 키). 질의를 71개로 늘린 뒤 잦아졌다. 먼저 걸린 쪽만 남긴다.
    seen_url, uniq = set(), []
    for r in rows:
        if r.get("url") in seen_url:
            continue
        seen_url.add(r.get("url"))
        uniq.append(r)
    if len(uniq) < len(rows):
        print("같은 url 중복 %d건을 걷었다" % (len(rows) - len(uniq)))
    rows = uniq
    new, skipped, lost = store(sb_url, sb_key, rows)
    n_pend = sum(1 for r in new if r.get("status") == "pending")
    print("%d건 적재 (pending %d · filtered_out %d) · 이미 있어 건너뜀 %d · 저장 못 함 %d"
          % (len(new), n_pend, len(new) - n_pend, skipped, lost))
    if gate_dead:
        log.error("엔터 게이트 전건 실패 - 분류가 죽었다. 적재는 했으나 전부 filtered_out이다.")
        return 1
    if lost:
        # 저장 실패도 실패로 끝낸다 (2026-12-22). 0으로 끝나 묶음이 버려지는 동안 워크플로가 성공으로 찍혔다.
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
