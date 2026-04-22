"""BaseRateAgent — 카테고리·질문 패턴별 historical base rate 추정.

폴리마켓 대중은 최근 뉴스에 과민반응(recency bias). 이 에이전트는
"장기적으로 이런 질문은 평균적으로 몇 %에서 Yes로 해소되는가?"를 사전 확률로 제공.

수치는 공개 연구·역사적 데이터·상식 기반 rough prior. 실제 거래 시
자신만의 DB로 refine하는 것이 이상적.
"""

from __future__ import annotations

import re

from src.base import Category, PolyMarket

# 질문 패턴 → base rate (Yes 확률)
# 각 엔트리: (regex, base_rate, rationale)
PATTERN_PRIORS: list[tuple[str, float, str]] = [
    # === 입법/정책 ===
    (r"\bpass(ed)?\b.*\b(bill|act|legislation)\b", 0.20,
     "특정 법안이 기한 내 통과할 base rate ≈20% (대부분 법안은 폐기)"),
    (r"\bexecutive\s+order\b", 0.40, "집행명령은 상대적으로 빈번"),
    (r"\bsigned\s+into\s+law\b", 0.25, "법제화 완료 조건은 엄격"),
    (r"\bimpeach(ment|ed)?\b", 0.05, "탄핵은 극히 드묾"),
    (r"\bresign(ed|ation)?\b", 0.08, "고위직 자발적 사임 base rate 낮음"),
    (r"\bfire[sd]?\b.*\b(cabinet|cfo|ceo|secretary)\b", 0.15, "고위직 해임"),

    # === 선거/정치 ===
    (r"\bwin\s+(the\s+)?(election|primary|nomination)\b", 0.30, "선거 승리 후보 평균"),
    (r"\bcabinet\s+member\b|\bnominee\b", 0.50, "인준 후보자 통과율"),

    # === 경제/Fed ===
    (r"\bfed\b.*\b(cut|hike|raise)\b.*\b(rate|interest)\b", 0.45,
     "FOMC 의사결정 전환은 50% 근처"),
    (r"\brecession\b", 0.25, "특정 기간 내 recession 공식 선언 base rate"),
    (r"\b(cpi|inflation)\b.*\babove\b.*\d", 0.40, "CPI 상회 조건 — 시점 의존"),
    (r"\bgdp\b.*\b(growth|contract)\b", 0.45, "GDP 성장/수축"),

    # === 크립토 ===
    (r"\bbitcoin\b.*\b(reach|hit|exceed|above)\b.*\$?\d+k?\b", 0.35,
     "BTC 특정 가격 도달 — 기간에 따라 변동"),
    (r"\bethereum\b.*\b(reach|hit|above)\b", 0.30, "ETH 특정 가격"),
    (r"\betf\b.*\b(approv|launch)\b", 0.40, "크립토 ETF 승인"),
    (r"\bhalving\b", 0.95, "비트코인 반감기는 scheduled"),

    # === 테크/AI ===
    (r"\b(gpt|claude|gemini)\b.*\b(release|launch|announce)\b", 0.35,
     "신규 AI 모델 출시 — 기간 의존"),
    (r"\b(release|launch)\b.*\b(iphone|product)\b", 0.45, "제품 출시"),
    (r"\bacquir(e|ed|ing)\b|\bacquisition\b", 0.20, "M&A 성사"),
    (r"\bipo\b", 0.30, "IPO 실행"),
    (r"\bbankrupt(cy)?\b|\bchapter\s+11\b", 0.10, "기업 파산"),
    (r"\bceo\b.*\b(step|leave|resign|fired)\b", 0.15, "CEO 교체"),

    # === 지정학 ===
    (r"\bceasefire\b|\btruce\b", 0.25, "휴전 성사"),
    (r"\bpeace\s+(deal|agreement|treaty)\b", 0.15, "평화협정 체결"),
    (r"\bwar\b.*\bstart\b|\binvad(e|ing)\b", 0.10, "새 전쟁 발발"),
    (r"\bsanctions?\b.*\b(impose|lift)\b", 0.35, "제재 조치"),

    # === 스포츠: 단일 경기 (vs/matchup) ===
    (r"\bvs\.?\s", 0.45, "단일 경기 matchup — 대략 50:50에서 시장가로 조정"),

    # === 스포츠: 리그별 우승 (팀 수 기반 1/N) ===
    (r"\b(nba|nba\s+finals)\b.*\bwin\b|\bwin\b.*\b(nba|nba\s+finals)\b", 0.033,
     "NBA 30팀 → 개별 팀 우승 ~3.3%"),
    (r"\b(nfl|super\s+bowl)\b.*\bwin\b|\bwin\b.*\b(nfl|super\s+bowl)\b", 0.031,
     "NFL 32팀 → ~3.1%"),
    (r"\b(world\s+cup|fifa)\b.*\bwin\b|\bwin\b.*\b(world\s+cup|fifa)\b", 0.031,
     "FIFA WC 32팀 → ~3.1%"),
    (r"\b(champions\s+league|ucl)\b.*\bwin\b|\bwin\b.*\b(champions\s+league|ucl)\b", 0.031,
     "UCL 32팀(GS) → ~3.1%"),
    (r"\b(world\s+series|mlb)\b.*\bwin\b|\bwin\b.*\b(world\s+series|mlb)\b", 0.033,
     "MLB 30팀 → ~3.3%"),
    (r"\b(premier\s+league|epl)\b.*\bwin\b|\bwin\b.*\b(premier\s+league|epl)\b", 0.05,
     "EPL 20팀 → 5%"),
    (r"\bipl\b.*\bwin\b|\bwin\b.*\bipl\b", 0.10,
     "IPL 10팀 → 10%"),

    # === 스포츠: 플레이오프/진출 ===
    (r"\b(make|reach|qualify)\b.*\b(playoff|final|semifinal)", 0.35,
     "플레이오프 진출 — 리그 상위 절반"),

    # === 스포츠: generic fallback (위 리그 미매칭 시) ===
    (r"\bwin\s+(the\s+)?(championship|title|cup)\b", 0.05,
     "비특정 리그 우승 fallback — 보수적 5%"),

    # === 문화 ===
    (r"\boscar\b|\bacademy\s+award\b", 0.15, "오스카 수상 — 후보 중"),

    # === 공통 negation ===
    (r"\bwill\s+not\b|\bwon'?t\b", 0.60, "부정형 질문 — Yes가 기본"),
]

# 카테고리별 fallback prior
CATEGORY_FALLBACK: dict[Category, float] = {
    Category.POLITICS: 0.30,
    Category.ECONOMICS: 0.40,
    Category.CRYPTO: 0.35,
    Category.TECH: 0.35,
    Category.SPORTS: 0.40,
    Category.GEOPOLITICS: 0.25,
    Category.CULTURE: 0.35,
    Category.OTHER: 0.40,
}


class BaseRateAgent:
    """카테고리·키워드 기반 사전 확률 추정.

    시장가도 참고(anchor)로 쓰되, 너무 의존하지 않는다 (시장가를 prior로 그대로 쓰면 엣지 없음).
    """

    def __init__(self, market_anchor_weight: float = 0.25):
        # base rate와 시장가를 얼마나 블렌드할지 (0이면 순수 모델, 1이면 완전 시장가).
        # 0.25 정도가 "시장가를 약한 참고로만" 쓰는 셋팅.
        self.market_anchor_weight = market_anchor_weight

    def analyze(self, market: PolyMarket) -> tuple[float, list[str]]:
        """→ (prior_yes, rationales)."""
        q = market.question.lower()
        desc = (market.description or "").lower()
        text = f"{q}\n{desc}"

        matches: list[tuple[float, str]] = []
        for pattern, rate, rationale in PATTERN_PRIORS:
            if re.search(pattern, text, re.IGNORECASE):
                matches.append((rate, rationale))

        rationales: list[str] = []
        if matches:
            # 여러 패턴 매칭 시 평균 (가장 구체적인 것 가중 가능하지만 단순화)
            model_rate = sum(r for r, _ in matches) / len(matches)
            for _, note in matches:
                rationales.append(note)
        else:
            model_rate = CATEGORY_FALLBACK.get(market.category, 0.4)
            rationales.append(f"카테고리 기본 prior ({market.category.value})")

        # 시장가 anchor — 극단적으로 빗나가지 않도록 완화
        anchored = (
            (1 - self.market_anchor_weight) * model_rate
            + self.market_anchor_weight * market.yes_price
        )
        anchored = max(0.02, min(0.98, anchored))

        rationales.append(
            f"model={model_rate:.2f} + market_anchor={market.yes_price:.2f} "
            f"(w={self.market_anchor_weight:.2f}) → prior={anchored:.3f}"
        )
        return anchored, rationales
