"""EdgeAgent — fair_yes vs 시장가 비교해 edge/EV/Kelly fraction 계산.

YES 매수: fair_yes > yes_price일 때 edge
NO  매수: (1 - fair_yes) > no_price일 때 edge
두 방향 중 더 큰 edge를 선택.

Binary 시장 Kelly:
    f* = (p * b - (1 - p)) / b
여기서:
    p = 맞을 확률 (fair)
    b = 맞았을 때 수익률 = (1 - price) / price
    (1-p) = 틀릴 확률 (잃음 = price)
"""

from __future__ import annotations

from src.base import BetIdea, EdgeCalc, Side


class EdgeAgent:
    """edge와 Kelly fraction 계산."""

    def __init__(
        self,
        min_edge: float = 0.04,         # 최소 엣지 4%p (수수료·슬리피지 커버)
        min_ev_per_dollar: float = 0.08,  # $1당 최소 기대수익 8%
        kelly_fraction: float = 0.25,   # fractional Kelly (0.25 = 25%만)
        max_single_kelly: float = 0.10,  # 단일 포지션 자본 비중 상한
    ):
        self.min_edge = min_edge
        self.min_ev_per_dollar = min_ev_per_dollar
        self.kelly_fraction = kelly_fraction
        self.max_single_kelly = max_single_kelly

    def _kelly_binary(self, p: float, price: float) -> float:
        """binary Kelly 최적 비중 (음수면 베팅 안 함)."""
        if price <= 0 or price >= 1:
            return 0.0
        b = (1 - price) / price  # 수익 배수
        q = 1 - p                 # 틀릴 확률
        f = (p * b - q) / b
        return max(0.0, f)

    def evaluate(self, idea: BetIdea) -> EdgeCalc | None:
        """idea → 가장 좋은 방향의 EdgeCalc (없으면 None)."""
        fair_yes = idea.fair_yes
        yes_price = idea.market.yes_price
        no_price = idea.market.no_price

        # 두 방향 계산
        candidates = []

        # YES 매수
        edge_yes = fair_yes - yes_price
        ev_yes = edge_yes / yes_price if yes_price > 0 else 0
        k_yes = self._kelly_binary(fair_yes, yes_price)
        candidates.append((Side.YES, yes_price, fair_yes, edge_yes, ev_yes, k_yes))

        # NO 매수
        fair_no = 1 - fair_yes
        edge_no = fair_no - no_price
        ev_no = edge_no / no_price if no_price > 0 else 0
        k_no = self._kelly_binary(fair_no, no_price)
        candidates.append((Side.NO, no_price, fair_no, edge_no, ev_no, k_no))

        # edge + EV 조건 통과하는 것 중 EV 최대
        viable = [c for c in candidates if c[3] >= self.min_edge and c[4] >= self.min_ev_per_dollar]
        if not viable:
            return None

        side, price, fair, edge, ev, kelly = max(viable, key=lambda c: c[4])

        # fractional + 상한
        kelly_adj = min(self.max_single_kelly, kelly * self.kelly_fraction)

        return EdgeCalc(
            idea=idea,
            side=side,
            buy_price=price,
            fair_prob=fair,
            edge=edge,
            ev_per_dollar=ev,
            kelly_fraction=kelly,
            kelly_adj=kelly_adj,
        )
