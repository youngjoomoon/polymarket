"""KellyAgent — 여러 EdgeCalc을 받아 자본을 배분하고 KellyBet 리스트를 만든다.

핵심 조정:
  1. 카테고리 상관 페널티 — 같은 카테고리 여러 건이면 총 노출 상한
  2. 전체 자본 deployment 상한 (예: 80%)
  3. 최소 베팅 크기 (수수료·gas fee 대비 유의)
  4. EV 내림차순으로 자본 소진 시까지 배분
"""

from __future__ import annotations

from src.base import Category, EdgeCalc, KellyBet


class KellyAgent:
    """EdgeCalc → KellyBet 포트폴리오."""

    def __init__(
        self,
        total_capital: float = 10_000,
        max_deployment: float = 0.80,          # 총 자본의 최대 80%까지
        max_per_category: float = 0.35,        # 한 카테고리에 최대 35%
        min_bet_usd: float = 25.0,             # 최소 베팅 금액
        max_bets: int = 12,
        correlation_haircut: float = 0.6,      # 같은 카테고리 2번째부터 0.6 곱
    ):
        self.total_capital = total_capital
        self.max_deployment = max_deployment
        self.max_per_category = max_per_category
        self.min_bet_usd = min_bet_usd
        self.max_bets = max_bets
        self.correlation_haircut = correlation_haircut

    def _rationale(self, edge: EdgeCalc) -> str:
        idea = edge.idea
        parts = [
            f"prior {idea.prior_yes:.2f} → posterior {idea.posterior_yes:.2f} → fair {idea.fair_yes:.2f}",
            f"market {edge.side.value} @{edge.buy_price:.3f}",
            f"edge {edge.edge:+.3f} / EV ${edge.ev_per_dollar*100:+.1f}%",
        ]
        return " | ".join(parts)

    def _warnings(self, edge: EdgeCalc, adj_kelly: float, cat_exposure: float) -> list[str]:
        w: list[str] = []
        idea = edge.idea
        if idea.resolution_risk > 0.20:
            w.append(f"해상도 리스크 높음 ({idea.resolution_risk:.2f}) — 분쟁 가능")
        if idea.market.days_to_resolution < 2:
            w.append(f"만기 {idea.market.days_to_resolution:.1f}일 — 신규 정보 반영 여지 적음")
        if idea.market.volume_24h < 20_000:
            w.append(f"유동성 보통 (24h vol ${idea.market.volume_24h:,.0f}) — 큰 포지션 슬리피지 주의")
        if adj_kelly < edge.kelly_adj - 0.001:
            w.append(f"카테고리 집중 페널티 적용 (exposure {cat_exposure:.0%})")
        return w

    def allocate(self, edges: list[EdgeCalc]) -> list[KellyBet]:
        # EV 내림차순
        edges_sorted = sorted(edges, key=lambda e: e.ev_per_dollar, reverse=True)

        deployable = self.total_capital * self.max_deployment
        spent = 0.0
        cat_exposure: dict[Category, float] = {}
        bets: list[KellyBet] = []

        for edge in edges_sorted:
            if len(bets) >= self.max_bets:
                break
            cat = edge.idea.market.category

            # 카테고리별 노출 상한
            current_cat = cat_exposure.get(cat, 0.0)
            cat_cap = self.total_capital * self.max_per_category
            remaining_cat = cat_cap - current_cat
            if remaining_cat <= self.min_bet_usd:
                continue

            # 상관 haircut — 같은 카테고리 n번째 포지션은 haircut^n 곱
            same_cat_count = sum(1 for b in bets if b.market.category == cat)
            haircut_mult = self.correlation_haircut ** same_cat_count
            adj_kelly = edge.kelly_adj * haircut_mult

            desired = self.total_capital * adj_kelly

            # 잔여 자본
            remaining_global = deployable - spent
            stake = min(desired, remaining_cat, remaining_global)

            if stake < self.min_bet_usd:
                continue

            expected_pnl = stake * edge.ev_per_dollar
            warns = self._warnings(edge, adj_kelly, current_cat / max(self.total_capital, 1))
            bets.append(KellyBet(
                edge=edge,
                stake_usd=round(stake, 2),
                expected_pnl=round(expected_pnl, 2),
                rank=len(bets) + 1,
                rationale=self._rationale(edge),
                warnings=warns,
            ))
            spent += stake
            cat_exposure[cat] = current_cat + stake

            if spent >= deployable - self.min_bet_usd:
                break

        return bets
