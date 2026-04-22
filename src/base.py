"""Polymarket 멀티에이전트 시스템의 핵심 데이터 구조.

- PolyMarket: Gamma API에서 가져온 raw 시장 정보
- BetIdea: 한 시장에 대한 fair probability 추정 + 베팅 근거
- Evidence: 베이지안 업데이트에 쓰일 증거 조각
- EdgeCalc: edge/EV/Kelly fraction 계산 결과
- KellyBet: 최종 포지션 (USD 크기 포함)
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum


class Category(Enum):
    """시장 카테고리 — 베이스레이트/엣지 추정 로직이 카테고리마다 다르다."""
    POLITICS = "Politics"
    ECONOMICS = "Economics"
    CRYPTO = "Crypto"
    TECH = "Tech"
    SPORTS = "Sports"
    GEOPOLITICS = "Geopolitics"
    CULTURE = "Culture"
    OTHER = "Other"

    @classmethod
    def from_raw(cls, raw: str | None) -> "Category":
        if not raw:
            return cls.OTHER
        r = raw.strip().lower()
        mapping = {
            "politics": cls.POLITICS,
            "us-politics": cls.POLITICS,
            "elections": cls.POLITICS,
            "economics": cls.ECONOMICS,
            "finance": cls.ECONOMICS,
            "business": cls.ECONOMICS,
            "crypto": cls.CRYPTO,
            "cryptocurrency": cls.CRYPTO,
            "tech": cls.TECH,
            "technology": cls.TECH,
            "ai": cls.TECH,
            "sports": cls.SPORTS,
            "nba": cls.SPORTS,
            "nfl": cls.SPORTS,
            "geopolitics": cls.GEOPOLITICS,
            "world": cls.GEOPOLITICS,
            "culture": cls.CULTURE,
            "entertainment": cls.CULTURE,
        }
        return mapping.get(r, cls.OTHER)


class Side(Enum):
    """베팅 방향 — YES 매수, NO 매수."""
    YES = "YES"
    NO = "NO"


@dataclass
class PolyMarket:
    """Gamma API에서 가져온 원시 시장 데이터."""
    market_id: str
    question: str
    description: str
    category: Category
    slug: str = ""
    yes_token_id: str = ""
    no_token_id: str = ""
    yes_price: float = 0.5          # YES 토큰 현재가 (0~1 확률)
    no_price: float = 0.5
    volume_24h: float = 0.0          # USD
    volume_total: float = 0.0
    liquidity: float = 0.0           # order book 유동성
    spread: float = 0.0              # best bid-ask 스프레드
    end_date: str = ""               # ISO
    days_to_resolution: float = 0.0  # 현재~마감까지
    raw: dict = field(default_factory=dict)

    @property
    def mid_price(self) -> float:
        if self.yes_price and self.no_price:
            return (self.yes_price + (1 - self.no_price)) / 2
        return self.yes_price or 0.5


@dataclass
class Evidence:
    """베이지안 업데이트용 증거 조각.

    각 증거는 방향성(support_yes: 더 높게 / support_no: 더 낮게)과
    강도(weight 0~1)를 갖는다. 강도는 신뢰성·관련성을 반영.
    """
    source: str             # "news" / "base_rate" / "sentiment" / "model"
    description: str
    direction: Side         # 어느 방향을 지지하는지
    weight: float           # 0~1, 확신 강도
    likelihood_ratio: float = 1.0  # P(E|H)/P(E|~H) — 1=중립, >1=YES 지지

    def to_text(self) -> str:
        arrow = "↑YES" if self.direction == Side.YES else "↓NO"
        return f"[{self.source}] {self.description} {arrow} (w={self.weight:.2f}, LR={self.likelihood_ratio:.2f})"


@dataclass
class BetIdea:
    """한 시장에 대한 투자 아이디어 — fair prob 추정 포함."""
    market: PolyMarket
    prior_yes: float        # 베이스레이트 (사전 확률)
    posterior_yes: float    # 증거 반영 후 (사후 확률) — 이것이 fair prob
    evidences: list[Evidence] = field(default_factory=list)

    # Resolution agent 결과
    resolution_risk: float = 0.0  # 0~1, 해상도 애매성 리스크
    resolution_notes: list[str] = field(default_factory=list)

    # Red team 결과
    red_team_haircut: float = 0.0  # posterior에서 깎아낸 절댓값 확률
    red_team_notes: list[str] = field(default_factory=list)

    # Debate 결과 (optional — --debate 옵션 시 채워짐)
    debate_agreement: float = 1.0   # 0~1, 낮을수록 의견 분산
    debate_spread: float = 0.0
    debate_text: str = ""           # DebateResult.to_text()

    # 최종 조정된 fair prob
    fair_yes: float = 0.5

    def to_text(self) -> str:
        lines = [
            f"Q: {self.market.question}",
            f"   카테고리: {self.market.category.value} | 마감: {self.market.end_date} ({self.market.days_to_resolution:.0f}일)",
            f"   시장가: YES={self.market.yes_price:.3f} / NO={self.market.no_price:.3f} | 볼륨24h=${self.market.volume_24h:,.0f}",
            f"   prior={self.prior_yes:.3f} -> posterior={self.posterior_yes:.3f} -> fair={self.fair_yes:.3f}",
        ]
        if self.evidences:
            lines.append("   증거:")
            for e in self.evidences[:5]:
                lines.append(f"     - {e.to_text()}")
        if self.resolution_risk > 0.15:
            lines.append(f"   [!] 해상도 리스크: {self.resolution_risk:.2f}")
            for n in self.resolution_notes:
                lines.append(f"     - {n}")
        if self.red_team_haircut > 0.01:
            lines.append(f"   [hc] Red team haircut: {self.red_team_haircut:+.3f}")
            for n in self.red_team_notes:
                lines.append(f"     - {n}")
        if self.debate_text:
            lines.append(self.debate_text)
        return "\n".join(lines)


@dataclass
class EdgeCalc:
    """edge/EV/Kelly 계산 결과."""
    idea: BetIdea
    side: Side              # 베팅 방향
    buy_price: float        # 매수 가격 (YES 선택 시 yes_price, NO 선택 시 no_price)
    fair_prob: float        # 해당 side가 맞을 확률 (YES 선택 시 fair_yes, NO 선택 시 1-fair_yes)
    edge: float             # fair - price (기대 엣지, 1달러당)
    ev_per_dollar: float    # (fair - price) / price (수익률 기대)
    kelly_fraction: float   # 최적 자본 비중 (조정 전)
    kelly_adj: float        # 조정된 Kelly (fractional + correlation penalty)

    def to_text(self) -> str:
        return (
            f"  → {self.side.value} @ {self.buy_price:.3f} | fair={self.fair_prob:.3f} | "
            f"edge={self.edge:+.3f} | EV/$={self.ev_per_dollar:+.1%} | "
            f"kelly_adj={self.kelly_adj:.1%}"
        )


@dataclass
class KellyBet:
    """최종 실행 베팅 — USD 금액 포함."""
    edge: EdgeCalc
    stake_usd: float
    expected_pnl: float     # stake * EV/$
    rank: int = 0
    rationale: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def market(self) -> PolyMarket:
        return self.edge.idea.market

    def to_text(self) -> str:
        e = self.edge
        lines = [
            f"#{self.rank}  [${self.stake_usd:,.0f}] {e.side.value} -- {e.idea.market.question[:70]}",
            f"      buy@{e.buy_price:.3f} fair={e.fair_prob:.3f} EV/$={e.ev_per_dollar:+.1%} 기대PnL=${self.expected_pnl:+,.0f}",
            f"      {self.rationale}",
        ]
        if e.idea.debate_text:
            # debate가 돌아갔으면 agreement 요약 한 줄
            lines.append(
                f"      [DEBATE] agreement={e.idea.debate_agreement:.0%} "
                f"spread={e.idea.debate_spread:.3f}"
            )
        for w in self.warnings:
            lines.append(f"      [!] {w}")
        return "\n".join(lines)


@dataclass
class MaximizerReport:
    """PaperclipMaximizer 최종 리포트."""
    total_capital: float
    deployed_capital: float
    cash_reserve: float
    expected_portfolio_pnl: float
    expected_roi: float
    bets: list[KellyBet] = field(default_factory=list)
    scanned_markets: int = 0
    candidate_markets: int = 0
    rejected_reasons: dict[str, int] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def to_text(self) -> str:
        lines = [
            "=" * 72,
            "  [PAPERCLIP] POLYMARKET MAXIMIZER — 이윤 최대화 리포트",
            "=" * 72,
            f"스캔: {self.scanned_markets} 마켓 -> 후보: {self.candidate_markets} -> 최종 베팅: {len(self.bets)}",
            f"자본: ${self.total_capital:,.0f} | 배분: ${self.deployed_capital:,.0f} ({self.deployed_capital/max(self.total_capital,1):.1%}) | 현금: ${self.cash_reserve:,.0f}",
            f"기대 PnL: ${self.expected_portfolio_pnl:+,.0f} | 기대 ROI: {self.expected_roi:+.2%}",
            "",
        ]
        if self.rejected_reasons:
            lines.append("탈락 사유:")
            for k, v in sorted(self.rejected_reasons.items(), key=lambda x: -x[1]):
                lines.append(f"  - {k}: {v}")
            lines.append("")
        lines.append("-- 최종 포트폴리오 --")
        for b in self.bets:
            lines.append(b.to_text())
            lines.append("")
        return "\n".join(lines)
