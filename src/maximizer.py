"""PaperclipMaximizer — 단일 terminal goal: 폴리마켓 기대수익(EV) 극대화.

7개 도구 에이전트를 오케스트레이션한다:
    Scout → ResolutionAgent → BaseRateAgent → EvidenceAgent
         → RedTeamAgent → EdgeAgent → KellyAgent

설계 철학 (paperclip-maximizer):
  - 중간 단계의 어떤 agent도 독자적인 목표를 갖지 않음
  - 모든 판단은 "기대 PnL" 단일 지표로 수렴
  - 불확실한 건 red team이 0.5로 당겨 저위험 저엣지로 만듦
  - 엣지 없는 건 edge agent가 자동 탈락
  - 자본 효율은 Kelly agent가 담당
"""

from __future__ import annotations

import logging

from src.base import (
    BetIdea, EdgeCalc, KellyBet, MaximizerReport, PolyMarket,
)
from src.base_rate import BaseRateAgent
from src.debate import DebateCoordinator
from src.edge import EdgeAgent
from src.evidence import EvidenceAgent
from src.kelly import KellyAgent
from src.llm_client import LLMClient
from src.red_team import RedTeamAgent
from src.resolution import ResolutionAgent
from src.scout import ScoutAgent

logger = logging.getLogger(__name__)


class PaperclipMaximizer:
    """폴리마켓 이윤 최대화 오케스트레이터."""

    def __init__(
        self,
        total_capital: float = 10_000,
        scout: ScoutAgent | None = None,
        resolver: ResolutionAgent | None = None,
        base_rater: BaseRateAgent | None = None,
        evidencer: EvidenceAgent | None = None,
        red_team: RedTeamAgent | None = None,
        edger: EdgeAgent | None = None,
        kelly: KellyAgent | None = None,
        debate: DebateCoordinator | None = None,
        use_debate: bool = False,
        min_agreement: float = 0.30,  # 이 이하 agreement는 탈락
    ):
        self.total_capital = total_capital
        self.scout = scout or ScoutAgent()
        self.resolver = resolver or ResolutionAgent()
        self.base_rater = base_rater or BaseRateAgent()
        self.evidencer = evidencer or EvidenceAgent()
        self.red_team = red_team or RedTeamAgent()
        self.edger = edger or EdgeAgent()
        self.kelly = kelly or KellyAgent(total_capital=total_capital)
        self.use_debate = use_debate
        self.min_agreement = min_agreement
        if use_debate:
            self.debate = debate or DebateCoordinator(
                use_llm_judge=True, llm=LLMClient(),
            )
        else:
            self.debate = None

    def _analyze_one(self, market: PolyMarket) -> BetIdea:
        # 1) resolution risk
        risk, risk_notes = self.resolver.analyze(market)

        # 2) base rate prior
        prior, _ = self.base_rater.analyze(market)

        # 3) evidence → posterior
        idea = self.evidencer.update(market, prior)
        idea.resolution_risk = risk
        idea.resolution_notes = risk_notes

        # 4) red team haircut → fair (tentative)
        idea = self.red_team.critique(idea)

        # 5) debate (optional) — panelist 5명이 각자 fair 추정 → 합성으로 fair 재산출
        if self.debate is not None:
            res = self.debate.debate(idea)
            idea.fair_yes = res.consensus_fair_yes
            idea.debate_agreement = res.agreement
            idea.debate_spread = res.spread
            idea.debate_text = res.to_text()
        return idea

    async def run(self) -> MaximizerReport:
        # === Phase 1: 스캔 ===
        logger.info("[Maximizer] Phase 1: Scout 스캔 시작")
        candidates, scanned = await self.scout.scan()
        logger.info("[Maximizer] 후보 %d건", len(candidates))

        # === Phase 2: 후보별 fair prob 분석 ===
        logger.info("[Maximizer] Phase 2: fair prob 분석")
        ideas: list[BetIdea] = [self._analyze_one(m) for m in candidates]

        # === Phase 3: edge 계산 (agreement 필터 포함) ===
        logger.info("[Maximizer] Phase 3: edge 계산")
        edges: list[EdgeCalc] = []
        edge_rejected = 0
        disagreement_rejected = 0
        for idea in ideas:
            if self.use_debate and idea.debate_agreement < self.min_agreement:
                disagreement_rejected += 1
                continue
            ec = self.edger.evaluate(idea)
            if ec is None:
                edge_rejected += 1
                continue
            # debate 사용 시 agreement가 Kelly 비중을 곱함 (의견 분산 시 사이즈 축소)
            if self.use_debate:
                ec.kelly_adj *= idea.debate_agreement
            edges.append(ec)
        logger.info(
            "[Maximizer] edge 통과 %d건 / no_edge %d건 / 합의부족 %d건",
            len(edges), edge_rejected, disagreement_rejected,
        )

        # === Phase 4: Kelly 자본 배분 ===
        logger.info("[Maximizer] Phase 4: Kelly 배분")
        bets: list[KellyBet] = self.kelly.allocate(edges)

        # === Phase 5: 리포트 ===
        deployed = sum(b.stake_usd for b in bets)
        expected_pnl = sum(b.expected_pnl for b in bets)
        reasons = dict(self.scout.rejected)
        if edge_rejected:
            reasons["no_edge"] = edge_rejected
        if self.use_debate and disagreement_rejected:
            reasons["low_agreement"] = disagreement_rejected

        return MaximizerReport(
            total_capital=self.total_capital,
            deployed_capital=deployed,
            cash_reserve=self.total_capital - deployed,
            expected_portfolio_pnl=expected_pnl,
            expected_roi=expected_pnl / max(self.total_capital, 1),
            bets=bets,
            scanned_markets=scanned,
            candidate_markets=len(candidates),
            rejected_reasons=reasons,
        )

    def to_dict(self, report: MaximizerReport) -> dict:
        """JSON 직렬화 가능한 dict로 변환."""
        def market_d(m: PolyMarket) -> dict:
            return {
                "market_id": m.market_id,
                "slug": m.slug,
                "question": m.question,
                "category": m.category.value,
                "yes_price": m.yes_price,
                "no_price": m.no_price,
                "volume_24h": m.volume_24h,
                "liquidity": m.liquidity,
                "spread": m.spread,
                "end_date": m.end_date,
                "days_to_resolution": m.days_to_resolution,
                "yes_token_id": m.yes_token_id,
                "no_token_id": m.no_token_id,
            }

        bets_d = []
        for b in report.bets:
            bets_d.append({
                "rank": b.rank,
                "market": market_d(b.market),
                "side": b.edge.side.value,
                "buy_price": b.edge.buy_price,
                "fair_prob": b.edge.fair_prob,
                "edge": b.edge.edge,
                "ev_per_dollar": b.edge.ev_per_dollar,
                "kelly_adj": b.edge.kelly_adj,
                "stake_usd": b.stake_usd,
                "expected_pnl": b.expected_pnl,
                "rationale": b.rationale,
                "warnings": b.warnings,
                "prior_yes": b.edge.idea.prior_yes,
                "posterior_yes": b.edge.idea.posterior_yes,
                "fair_yes": b.edge.idea.fair_yes,
                "resolution_risk": b.edge.idea.resolution_risk,
                "red_team_haircut": b.edge.idea.red_team_haircut,
                "debate_agreement": b.edge.idea.debate_agreement,
                "debate_spread": b.edge.idea.debate_spread,
                "evidences": [
                    {
                        "source": e.source,
                        "description": e.description,
                        "direction": e.direction.value,
                        "weight": e.weight,
                        "likelihood_ratio": e.likelihood_ratio,
                    } for e in b.edge.idea.evidences
                ],
            })

        return {
            "timestamp": report.timestamp,
            "total_capital": report.total_capital,
            "deployed_capital": report.deployed_capital,
            "cash_reserve": report.cash_reserve,
            "expected_portfolio_pnl": report.expected_portfolio_pnl,
            "expected_roi": report.expected_roi,
            "scanned_markets": report.scanned_markets,
            "candidate_markets": report.candidate_markets,
            "rejected_reasons": report.rejected_reasons,
            "bets": bets_d,
        }
