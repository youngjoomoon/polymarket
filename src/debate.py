"""DebateCoordinator — 5개 관점(panelist)이 각자 fair_yes 추정 + 서로 critique.

5 panelists (규칙 기반 — LLM 없이도 동작):
  1. MacroPanelist    — 장기 추세·카테고리 기본 확률 중시
  2. LiquidityPanelist— 시장가(유동성 가중) 신뢰
  3. ResolutionPanelist— 해상도 리스크 크면 0.5로 당김
  4. BaseRatePanelist — BaseRateAgent의 prior 그대로
  5. ContraPanelist   — RedTeam과 반대 방향. "시장이 틀렸을 가능성" 강조

단계:
  R1: 각 panelist가 fair_yes 독립 추정
  R2 (critique): 모든 panelist의 median/spread 계산 → outlier 누구인지 태깅
  Synthesis: median 기반 합성. Spread가 크면 (disagreement↑) confidence↓
             (이후 EdgeAgent에서 edge/EV 필터 때 confidence가 Kelly에 곱해짐)

LLM 있으면:
  R3 (judge): Claude가 5명 의견 + 근거 받아서 최종 fair_yes + confidence 재산정.
             단, 의견간 median에서 벗어나는 경우는 정당화 요구.
"""

from __future__ import annotations

import logging
import statistics
from dataclasses import dataclass, field

from src.base import BetIdea, PolyMarket
from src.llm_client import JUDGE_MODEL, LLMClient

logger = logging.getLogger(__name__)


@dataclass
class DebateOpinion:
    """한 panelist의 의견."""
    panelist: str
    fair_yes: float
    confidence: float  # 0~1
    rationale: str


@dataclass
class DebateResult:
    """토론 결과."""
    opinions: list[DebateOpinion]
    consensus_fair_yes: float     # 최종 합의 fair_yes
    agreement: float              # 0~1 (1=완전합의, 0=극도 disagreement)
    spread: float                 # opinions의 표준편차
    notes: list[str] = field(default_factory=list)
    judge_used: bool = False      # LLM 심판 호출 여부

    def to_text(self) -> str:
        lines = ["  [DEBATE]"]
        for o in self.opinions:
            lines.append(
                f"    · {o.panelist:15} fair={o.fair_yes:.3f} "
                f"conf={o.confidence:.0%}  {o.rationale}"
            )
        lines.append(
            f"    -> consensus fair={self.consensus_fair_yes:.3f} "
            f"| agreement={self.agreement:.0%} | spread={self.spread:.3f}"
            + (" [judge:LLM]" if self.judge_used else "")
        )
        for n in self.notes:
            lines.append(f"    ! {n}")
        return "\n".join(lines)


# =========================================
# Panelists
# =========================================
def _macro_panel(idea: BetIdea) -> DebateOpinion:
    """베이스 prior 순수 버전 — 시장가 영향 없음."""
    # prior는 이미 시장 anchor 25%가 들어있음. 그걸 빼고 순수 model만 추정.
    anchor = 0.25
    mkt = idea.market.yes_price
    if 1 - anchor > 0:
        pure_model = (idea.prior_yes - anchor * mkt) / (1 - anchor)
        pure_model = max(0.02, min(0.98, pure_model))
    else:
        pure_model = idea.prior_yes
    return DebateOpinion(
        panelist="Macro",
        fair_yes=pure_model,
        confidence=0.35,
        rationale=f"패턴·카테고리 순수 prior={pure_model:.3f}",
    )


def _liquidity_panel(idea: BetIdea) -> DebateOpinion:
    """유동성 크면 시장가를 거의 그대로 신뢰."""
    vol = idea.market.volume_24h
    trust_factor = vol / (vol + 100_000)  # saturating
    # 유동성 높으면 시장가 쪽으로 강하게, 낮으면 0.5 쪽
    fair = trust_factor * idea.market.yes_price + (1 - trust_factor) * 0.5
    return DebateOpinion(
        panelist="Liquidity",
        fair_yes=fair,
        confidence=0.40 + 0.30 * trust_factor,
        rationale=f"vol24h ${vol:,.0f} -> market 신뢰 {trust_factor:.0%}",
    )


def _resolution_panel(idea: BetIdea) -> DebateOpinion:
    """해상도 리스크 크면 확실성 하락 → 0.5로 수축."""
    risk = idea.resolution_risk
    start = idea.posterior_yes
    shrunk = start + (0.5 - start) * min(0.9, risk * 2)
    return DebateOpinion(
        panelist="Resolution",
        fair_yes=shrunk,
        confidence=max(0.15, 0.5 - risk),
        rationale=(
            f"해상도 리스크 {risk:.2f} -> 확실성 {1-risk:.0%}"
            if risk > 0.1 else "해상도 깨끗"
        ),
    )


def _baserate_panel(idea: BetIdea) -> DebateOpinion:
    """prior 그대로 주장."""
    return DebateOpinion(
        panelist="BaseRate",
        fair_yes=idea.prior_yes,
        confidence=0.40,
        rationale=f"역사적 base rate prior={idea.prior_yes:.3f}",
    )


def _contra_panel(idea: BetIdea) -> DebateOpinion:
    """RedTeam과 반대 — '시장이 틀릴 가능성'을 더 강조.

    posterior를 그대로 쓰되, 시장가와 크게 다르면 confidence 낮춤 (disagreement 인정).
    """
    gap = abs(idea.posterior_yes - idea.market.yes_price)
    return DebateOpinion(
        panelist="Contrarian",
        fair_yes=idea.posterior_yes,
        confidence=max(0.15, 0.45 - gap),  # 시장과 멀수록 자신감 낮음
        rationale=(
            f"posterior={idea.posterior_yes:.3f}, 시장과 간격 {gap:.3f}"
            + (" (큰 편)" if gap > 0.15 else "")
        ),
    )


PANELISTS = [
    _macro_panel, _liquidity_panel, _resolution_panel,
    _baserate_panel, _contra_panel,
]


# =========================================
# Coordinator
# =========================================
class DebateCoordinator:
    """5 panelist 의견 수집 → 합의 산출. LLM judge 옵션."""

    def __init__(
        self,
        use_llm_judge: bool = False,
        llm: LLMClient | None = None,
        outlier_z: float = 1.5,  # median으로부터 이 이상 떨어지면 outlier
    ):
        self.use_llm_judge = use_llm_judge
        self.llm = llm
        self.outlier_z = outlier_z

    # --- 합성 ---
    def _aggregate(self, opinions: list[DebateOpinion]) -> tuple[float, float, float, list[str]]:
        """→ (consensus, agreement, spread, notes)."""
        probs = [o.fair_yes for o in opinions]
        weights = [max(1e-6, o.confidence) for o in opinions]

        # confidence-weighted mean
        total_w = sum(weights)
        weighted = sum(p * w for p, w in zip(probs, weights)) / total_w

        # median for robustness
        med = statistics.median(probs)

        # 합성: weighted mean과 median 중 median 쪽 70% (outlier 방어)
        consensus = 0.7 * med + 0.3 * weighted
        consensus = max(0.02, min(0.98, consensus))

        # spread = stdev
        spread = statistics.pstdev(probs) if len(probs) > 1 else 0.0
        # agreement: spread가 0이면 1.0, 0.15 이상이면 0.0 근처
        agreement = max(0.0, 1 - spread / 0.15)

        notes: list[str] = []
        # outlier 감지
        if spread > 0.05:
            for o in opinions:
                if abs(o.fair_yes - med) > self.outlier_z * spread:
                    notes.append(
                        f"{o.panelist} outlier (fair={o.fair_yes:.3f}, median={med:.3f})"
                    )
        return consensus, agreement, spread, notes

    # --- LLM judge ---
    def _llm_judge(
        self,
        idea: BetIdea,
        opinions: list[DebateOpinion],
        base_consensus: float,
        agreement: float,
    ) -> tuple[float, str] | None:
        if not (self.use_llm_judge and self.llm and self.llm.enabled):
            return None

        system = (
            "You are a Polymarket prediction-market judge. Given 5 panelists' "
            "fair-probability estimates and their reasoning, synthesize a final "
            "fair probability for YES. Bias toward the median unless a panelist "
            "offers a compelling reason to deviate. Respond ONLY in JSON: "
            '{"fair_yes": <0..1 float>, "rationale": "<one sentence>"}'
        )
        opinions_text = "\n".join(
            f"- {o.panelist}: fair_yes={o.fair_yes:.3f} (conf={o.confidence:.2f}) — {o.rationale}"
            for o in opinions
        )
        user = (
            f"Market: {idea.market.question}\n"
            f"Category: {idea.market.category.value} | Market YES price: {idea.market.yes_price:.3f} "
            f"| Days to resolve: {idea.market.days_to_resolution:.0f}\n\n"
            f"Panelist estimates:\n{opinions_text}\n\n"
            f"Tentative consensus: {base_consensus:.3f} (agreement={agreement:.0%}). "
            f"Produce final fair_yes."
        )
        result = self.llm.reason_json(system, user, model=JUDGE_MODEL, max_tokens=200)
        if not result:
            return None
        try:
            v = float(result.get("fair_yes", base_consensus))
            v = max(0.02, min(0.98, v))
            rat = str(result.get("rationale", ""))[:200]
            return v, rat
        except Exception:
            return None

    # --- main ---
    def debate(self, idea: BetIdea) -> DebateResult:
        opinions = [fn(idea) for fn in PANELISTS]
        consensus, agreement, spread, notes = self._aggregate(opinions)

        judge_used = False
        judge = self._llm_judge(idea, opinions, consensus, agreement)
        if judge is not None:
            consensus, rat = judge
            notes.append(f"LLM judge: {rat}")
            judge_used = True

        return DebateResult(
            opinions=opinions,
            consensus_fair_yes=consensus,
            agreement=agreement,
            spread=spread,
            notes=notes,
            judge_used=judge_used,
        )
