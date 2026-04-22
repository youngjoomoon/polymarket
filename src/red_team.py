"""RedTeamAgent — 효율적 시장 가설 기반 보수화.

전제: 폴리마켓은 '어느 정도' 효율적이다. 우리 모델이 시장가와 크게 다른
posterior를 낸다고 해서 그것이 그대로 우리의 fair probability가 될 수 없다.

shrinkage 공식:
    fair = s * market_price + (1-s) * posterior
여기서 s는 "시장 신뢰도" — 유동성·스프레드·마감 근접성에 따라 증가.

이 구조는:
  1. 유동성 큰 시장 → 시장가 신뢰 높음 → s 큼 → 우리 모델이 disagree 해도 edge 적음
  2. 유동성 낮은 시장 → s 작음 → 우리 모델의 견해가 더 반영됨
  3. 해상도 리스크 큼 → s를 추가로 높여 (시장도 모르는 상황은 섣부른 베팅 금지)
"""

from __future__ import annotations

import math

from src.base import BetIdea


class RedTeamAgent:
    """시장가 방향 보수화."""

    def __init__(
        self,
        base_market_trust: float = 0.40,     # 기본 시장 신뢰도
        liquidity_bonus_max: float = 0.15,   # 유동성 높으면 +α (최대 +0.15)
        liquidity_half_saturation: float = 200_000,  # 이 볼륨에서 liquidity_bonus_max/2
        resolution_risk_penalty: float = 0.4, # 해상도 리스크 1당 trust 가산
        short_horizon_bonus: float = 0.1,
        max_trust: float = 0.90,
    ):
        self.base_market_trust = base_market_trust
        self.liquidity_bonus_max = liquidity_bonus_max
        self.liquidity_half_saturation = liquidity_half_saturation
        self.resolution_risk_penalty = resolution_risk_penalty
        self.short_horizon_bonus = short_horizon_bonus
        self.max_trust = max_trust

    def _market_trust(self, idea: BetIdea) -> tuple[float, list[str]]:
        notes = []
        s = self.base_market_trust
        notes.append(f"기본 시장 신뢰 {self.base_market_trust:.2f}")

        # 유동성 — saturating curve
        vol = idea.market.volume_24h
        half = self.liquidity_half_saturation
        liq_bonus = self.liquidity_bonus_max * (vol / (vol + half))
        s += liq_bonus
        notes.append(f"유동성 ${vol:,.0f} -> trust +{liq_bonus:.2f}")

        # 해상도 리스크 — 시장도 해석이 갈림. 더 보수화(시장 쪽으로)
        if idea.resolution_risk > 0:
            add = idea.resolution_risk * self.resolution_risk_penalty
            s += add
            notes.append(f"해상도 리스크 {idea.resolution_risk:.2f} -> trust +{add:.2f}")

        # 만기 임박 → 시장가가 최근 뉴스 반영했을 가능성 높음
        if idea.market.days_to_resolution < 3:
            s += self.short_horizon_bonus
            notes.append("만기 임박 -> trust 추가")

        s = min(self.max_trust, max(0.0, s))
        notes.append(f"최종 trust s = {s:.2f}")
        return s, notes

    def critique(self, idea: BetIdea) -> BetIdea:
        """posterior + 시장가 → fair_yes."""
        s, notes = self._market_trust(idea)
        market_prob = idea.market.yes_price
        posterior = idea.posterior_yes

        fair = s * market_prob + (1 - s) * posterior
        fair = max(0.02, min(0.98, fair))

        # red team haircut: 우리 posterior 대비 얼마나 깎았나 (절댓값)
        idea.red_team_haircut = posterior - fair
        idea.red_team_notes = notes
        idea.fair_yes = fair
        return idea
