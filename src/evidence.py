"""EvidenceAgent — 시장 설명·제목에서 추출 가능한 직접 증거 + 시장 가격 모멘텀을
likelihood ratio로 변환해 prior를 posterior로 업데이트한다.

이 시스템은 오프라인이므로 뉴스/Twitter 실시간 fetch는 제외.
실제 운영 시에는 NewsAgent를 붙여 LLM으로 최신 뉴스 요약/방향성을 뽑으면 된다.

베이지안 업데이트:
    posterior_odds = prior_odds × Π LR_i
    여기서 LR_i = P(evidence_i | YES) / P(evidence_i | NO)
"""

from __future__ import annotations

import re

from src.base import BetIdea, Evidence, PolyMarket, Side

# 설명/질문 내 직접 단서 → LR
# LR>1: YES 쪽 증거, LR<1: NO 쪽 증거
TEXT_EVIDENCE_PATTERNS: list[tuple[str, float, str]] = [
    # === 이미 부분 달성 ===
    (r"\bas of\b.*\balready\b", 1.8, "이미 부분 달성 언급"),
    (r"\bconfirmed\b|\bannounced\b.*\bsigned\b", 1.6, "관련 사실 confirmed 표현"),
    (r"\breportedly\b|\brumored\b", 1.2, "리포트/루머 존재"),

    # === 반대 신호 ===
    (r"\bdenied\b|\brejected\b|\bvetoed\b", 0.5, "명시적 부인/거부 존재"),
    (r"\bdelayed\b|\bpostponed\b", 0.7, "연기/지연"),
    (r"\bunlikely\b|\bfaces?\s+obstacles\b", 0.8, "난관/불확실성 언급"),
]


class EvidenceAgent:
    """증거 수집 + 베이지안 업데이트."""

    def __init__(self, price_momentum_weight: float = 0.3):
        # 최근 가격 이동이 fair prob에 반영되는 정도
        self.price_momentum_weight = price_momentum_weight

    @staticmethod
    def _prob_to_odds(p: float) -> float:
        p = max(1e-6, min(1 - 1e-6, p))
        return p / (1 - p)

    @staticmethod
    def _odds_to_prob(o: float) -> float:
        return o / (1 + o)

    def _extract_text_evidence(self, market: PolyMarket) -> list[Evidence]:
        text = f"{market.question}\n{market.description or ''}".lower()
        out: list[Evidence] = []
        for pattern, lr, desc in TEXT_EVIDENCE_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                direction = Side.YES if lr >= 1 else Side.NO
                weight = min(1.0, abs(lr - 1))
                out.append(Evidence(
                    source="text",
                    description=desc,
                    direction=direction,
                    weight=weight,
                    likelihood_ratio=lr,
                ))
        return out

    def _market_momentum_evidence(self, market: PolyMarket) -> Evidence | None:
        """시장가 자체가 prior 대비 정보를 담고 있음.

        유동성이 크고 스프레드가 좁으면 시장가는 강한 증거.
        여기서는 LR = yes_price / (1 - yes_price) / (prior_base)로 근사하는 대신,
        단순히 '유동성 가중 시장가' 신호로 사용.
        """
        if market.volume_24h < 1000:
            return None
        # 시장가가 극단적이면 그 방향으로 weak prior
        p = market.yes_price
        if 0.45 <= p <= 0.55:
            return None
        direction = Side.YES if p > 0.5 else Side.NO
        # 변환: 시장가 p → LR ≈ (p / 0.5) / ((1-p) / 0.5)
        lr = (p / max(0.05, 1 - p))
        # 모멘텀 가중치를 낮추기 위해 LR을 pow
        lr_adj = lr ** self.price_momentum_weight
        return Evidence(
            source="market",
            description=f"시장가 {p:.3f} (vol24h=${market.volume_24h:,.0f}) 정보 반영",
            direction=direction,
            weight=self.price_momentum_weight,
            likelihood_ratio=lr_adj,
        )

    def _volume_intensity_evidence(self, market: PolyMarket) -> Evidence | None:
        """24h 볼륨 / 총 볼륨 비율 — 높으면 최근 새 정보 유입 시그널.

        높은 일일 거래 강도 = 시장이 새 정보를 소화 중 → 시장가 신뢰도↑.
        LR: 1.0(중립) 근처에서 시장가 방향으로 미세 push.
        """
        if market.volume_total <= 0 or market.volume_24h < 1000:
            return None
        intensity = market.volume_24h / market.volume_total
        if intensity < 0.02:
            return None
        p = market.yes_price
        direction = Side.YES if p > 0.5 else Side.NO
        # intensity가 높을수록 시장가 방향 LR (최대 1.3)
        boost = min(0.3, intensity * 3)
        lr = 1 + boost if direction == Side.YES else 1 / (1 + boost)
        return Evidence(
            source="volume",
            description=f"24h 거래 강도 {intensity:.1%} (신규 정보 유입 시그널)",
            direction=direction,
            weight=min(0.5, intensity * 5),
            likelihood_ratio=lr,
        )

    def _spread_quality_evidence(self, market: PolyMarket) -> Evidence | None:
        """스프레드가 좁으면 가격 발견이 효율적 → 시장가 신뢰도↑.

        넓으면 시장가가 부정확할 가능성 → 모델 의견 유지 (neutral).
        """
        if market.spread <= 0:
            return None
        if market.spread < 0.01:
            p = market.yes_price
            direction = Side.YES if p > 0.5 else Side.NO
            return Evidence(
                source="spread",
                description=f"초정밀 스프레드 {market.spread:.3f} — 가격 발견 매우 효율적",
                direction=direction,
                weight=0.2,
                likelihood_ratio=1.1 if direction == Side.YES else 1 / 1.1,
            )
        if market.spread > 0.04:
            return Evidence(
                source="spread",
                description=f"넓은 스프레드 {market.spread:.3f} — 시장 가격 불확실",
                direction=Side.YES,
                weight=0.1,
                likelihood_ratio=1.0,
            )
        return None

    def _time_decay_evidence(self, market: PolyMarket) -> Evidence | None:
        """만기까지 시간이 적을수록 시장이 더 많은 정보를 반영.

        만기 >30일: 시장 불확실 (우리 모델 유지)
        만기 <7일: 시장 정보 충분 (시장가 방향 push)
        만기 <1일: 시장이 거의 확정 (강한 push)
        """
        days = market.days_to_resolution
        if days > 30 or days <= 0:
            return None
        p = market.yes_price
        direction = Side.YES if p > 0.5 else Side.NO
        if days < 1:
            lr_boost = 0.4
            desc = f"만기 {days:.1f}일 — 시장 거의 확정"
        elif days < 7:
            lr_boost = 0.15
            desc = f"만기 {days:.0f}일 — 시장 정보 풍부"
        else:
            lr_boost = 0.05
            desc = f"만기 {days:.0f}일 — 시장 정보 보통"
        lr = 1 + lr_boost if direction == Side.YES else 1 / (1 + lr_boost)
        return Evidence(
            source="time",
            description=desc,
            direction=direction,
            weight=min(0.5, lr_boost * 2),
            likelihood_ratio=lr,
        )

    def update(self, market: PolyMarket, prior_yes: float) -> BetIdea:
        """prior → posterior 베이지안 업데이트."""
        evidences: list[Evidence] = []
        evidences.extend(self._extract_text_evidence(market))
        mom = self._market_momentum_evidence(market)
        if mom:
            evidences.append(mom)
        vol = self._volume_intensity_evidence(market)
        if vol:
            evidences.append(vol)
        spr = self._spread_quality_evidence(market)
        if spr:
            evidences.append(spr)
        td = self._time_decay_evidence(market)
        if td:
            evidences.append(td)

        odds = self._prob_to_odds(prior_yes)
        for e in evidences:
            odds *= e.likelihood_ratio
        posterior = self._odds_to_prob(odds)
        posterior = max(0.02, min(0.98, posterior))

        return BetIdea(
            market=market,
            prior_yes=prior_yes,
            posterior_yes=posterior,
            evidences=evidences,
        )
