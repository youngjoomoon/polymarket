"""ResolutionAgent — 시장의 resolution criteria(해상도 조건)를 파싱해
애매성/함정을 점수화한다.

폴리마켓 돈 날리는 주요 원인:
  1. 제목만 보고 베팅 → 실제 설명에 독소조항 (e.g. "공식 소스로 확인"만 인정)
  2. 기한 엄격 (날짜 경계 hour/UTC 문제)
  3. "누가 결정하는지" 불명확 (UMA optimistic oracle 분쟁 가능성)

이 에이전트는 LLM 없이 키워드 기반 heuristic으로 risk score(0~1)를 낸다.
"""

from __future__ import annotations

import re

from src.base import PolyMarket

# 위험 키워드 — 각 패턴이 매칭되면 risk에 가중치를 더함
AMBIGUITY_PATTERNS: list[tuple[str, float, str]] = [
    (r"\bany\s+credible\s+source\b", 0.15, "어떤 credible source든 인정 → 출처 신뢰성 분쟁 여지"),
    (r"\bofficial(ly)?\b.*\b(announce|confirm|source)\b", 0.08, "공식 출처 한정 — 루머/리크는 불인정"),
    (r"\bresolve[sd]?\s+no\b.*\b(otherwise|if not)\b", 0.10, "default NO 조건 — 침묵=NO"),
    (r"\btweet\b|\btwitter\b|\bx\.com\b", 0.08, "트윗/X 기반 해상도 — 삭제/조작 리스크"),
    (r"\bdiscretion\b|\bdiscretionary\b", 0.15, "UMA/어드민 재량 — 주관적 판단"),
    (r"\bor similar\b|\bor equivalent\b", 0.10, "유사 조건 인정 → 애매"),
    (r"\bmidnight\b|\bET\b|\bUTC\b|\bEST\b", 0.05, "타임존 명시 — 경계 시점 주의"),
    (r"\bprior to\b|\bby end of\b|\bbefore\b", 0.05, "시간 경계 조건"),
    (r"\bstate[sd]?\s+publicly\b|\bpublic statement\b", 0.08, "공개 발언 요건 — 사석/유출은 불인정"),
    (r"\bsigned\s+into\s+law\b", 0.05, "법안 통과와 서명은 다름"),
    (r"\bconfirmed\s+by\s+(multiple|two|three)\b", 0.08, "복수 소스 확인 요구"),
    (r"\baffiliate[sd]?\b|\bsubsidiar(y|ies)\b", 0.10, "자회사/계열사 포함 여부 애매"),
    (r"\brebrand\b|\brenam(e|ed|ing)\b", 0.10, "리브랜딩 판단 경계"),
    (r"\bpartial(ly)?\b", 0.10, "부분 달성 처리 규칙 필요"),
    (r"\bdeadline\b", 0.05, "데드라인 엄격"),
]

# 반대로 명확성을 높이는 패턴 (risk 감점)
CLARITY_PATTERNS: list[tuple[str, float, str]] = [
    (r"\bcoingecko\b|\bcoinmarketcap\b", -0.10, "가격 소스 명시 — 객관적"),
    (r"\bbloomberg\b|\breuters\b", -0.05, "공신력 있는 단일 출처"),
    (r"\bapi\b", -0.05, "API 기반 자동 해상도"),
    (r"\bofficial\s+(electoral|fed|fomc|sec)\b", -0.05, "공식 기관 발표"),
]


class ResolutionAgent:
    """resolution 리스크 평가."""

    def __init__(self, max_desc_len: int = 2500):
        self.max_desc_len = max_desc_len

    def analyze(self, market: PolyMarket) -> tuple[float, list[str]]:
        """→ (risk_score 0~1, notes)."""
        desc = (market.description or "")[: self.max_desc_len].lower()
        notes: list[str] = []

        if not desc or len(desc) < 40:
            notes.append("설명이 너무 짧음 → 규칙 불명확 가능성")
            return 0.25, notes

        risk = 0.0
        for pattern, weight, note in AMBIGUITY_PATTERNS:
            if re.search(pattern, desc, re.IGNORECASE):
                risk += weight
                notes.append(note)

        for pattern, weight, note in CLARITY_PATTERNS:
            if re.search(pattern, desc, re.IGNORECASE):
                risk += weight  # weight는 음수
                notes.append(note)

        # 만기 임박한 시장은 해상도 분쟁 영향이 더 큼 (수정 여유 없음)
        if market.days_to_resolution < 3:
            risk += 0.05
            notes.append("만기 임박 → 분쟁 시 조정 여지 적음")

        risk = max(0.0, min(1.0, risk))
        return risk, notes
