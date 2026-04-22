"""PaperBook — 페이퍼 트레이딩 장부.

실제 돈 없이 maximizer의 추천을 가상으로 체결·추적한다.

워크플로우:
  1. `open`  - maximizer 실행 → 추천 베팅을 book에 기록 (중복 마켓+side는 스킵)
  2. `resolve` - Gamma API로 각 포지션의 현재가/해상도 상태 동기화
                 · 시장이 closed면 WON/LOST/VOID로 settle
                 · 아직 open이면 현재가로 mark-to-market (unrealized)
  3. `stats` - 승률, 실현/미실현 PnL, calibration

해상도 규칙 (폴리마켓 결제):
  · YES 이긴 경우 YES 토큰 = $1, NO 토큰 = $0
  · NO 이긴 경우   YES 토큰 = $0, NO 토큰 = $1
  · 무효 시 양쪽 토큰 = $0.5

payout_per_token:
  · WON: 1.0  → payout = stake / buy_price
  · LOST: 0.0 → payout = 0
  · VOID: 0.5 → payout = stake * 0.5 / buy_price
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

GAMMA_API = "https://gamma-api.polymarket.com"

STATUS_OPEN = "OPEN"
STATUS_WON = "WON"
STATUS_LOST = "LOST"
STATUS_VOID = "VOID"


@dataclass
class PaperBet:
    """페이퍼 트레이딩 단일 베팅."""
    # --- 식별 ---
    bet_id: str                      # 고유 ID (market_id + side + opened_at)
    market_id: str
    slug: str
    question: str
    category: str

    # --- 진입 정보 ---
    side: str                        # "YES" / "NO"
    buy_price: float                 # 체결 가격 (0~1)
    stake_usd: float                 # 투입 자본
    opened_at: float                 # unix ts
    opened_date: str                 # ISO date string
    end_date: str                    # 시장 마감 ISO

    # --- 모델 스냅샷 (진입 시점) ---
    model_fair_prob: float           # side의 fair prob
    model_edge: float
    model_ev_per_dollar: float
    prior_yes: float
    posterior_yes: float
    fair_yes: float
    resolution_risk: float

    # --- 현재 상태 ---
    status: str = STATUS_OPEN
    current_price: float = 0.0       # side 방향 최신 가격
    unrealized_pnl: float = 0.0
    last_checked_at: float = 0.0

    # --- 해상도 ---
    settled_at: float | None = None
    settled_date: str = ""
    realized_pnl: float | None = None
    outcome_yes: float | None = None  # 해상 결과의 YES 가격 (1.0/0.0/0.5)
    resolution_note: str = ""

    @staticmethod
    def make_id(market_id: str, side: str, opened_at: float) -> str:
        return f"{market_id}-{side}-{int(opened_at)}"

    def token_payout_per_dollar(self, outcome_yes: float) -> float:
        """side가 맞았을 때의 $1당 수익 (수익=payout-1, 원금 회수 포함이면 payout)."""
        if self.side == "YES":
            token_val = outcome_yes
        else:
            token_val = 1 - outcome_yes
        if self.buy_price <= 0:
            return 0.0
        return token_val / self.buy_price


@dataclass
class BookStats:
    """장부 요약."""
    total_bets: int
    open_bets: int
    settled_bets: int
    won: int
    lost: int
    void: int

    total_staked: float              # 전체 투입 (open+settled)
    open_stake: float
    settled_stake: float

    realized_pnl: float
    unrealized_pnl: float
    total_pnl: float

    win_rate: float                  # WON / (WON+LOST)
    realized_roi: float              # realized_pnl / settled_stake
    avg_edge_captured: float         # 평균 실현 edge (예측 edge 대비)
    brier_score: float | None        # settled만. 낮을수록 좋음.


class PaperBook:
    """페이퍼 트레이딩 장부 관리."""

    def __init__(self, book_path: Path | str = "paper/book.json"):
        self.book_path = Path(book_path)
        self.bets: list[PaperBet] = []
        self._load()

    # --- 영속화 ---
    def _load(self):
        if not self.book_path.exists():
            self.bets = []
            return
        try:
            data = json.loads(self.book_path.read_text(encoding="utf-8"))
            self.bets = [PaperBet(**d) for d in data.get("bets", [])]
        except Exception as e:
            logger.error("book 로드 실패: %s", e)
            self.bets = []

    def save(self):
        self.book_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": time.time(),
            "bets": [asdict(b) for b in self.bets],
        }
        self.book_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    # --- 조회 ---
    def open_bets(self) -> list[PaperBet]:
        return [b for b in self.bets if b.status == STATUS_OPEN]

    def settled_bets(self) -> list[PaperBet]:
        return [b for b in self.bets if b.status != STATUS_OPEN]

    def has_open(self, market_id: str, side: str) -> bool:
        return any(
            b.market_id == market_id and b.side == side and b.status == STATUS_OPEN
            for b in self.bets
        )

    # --- append ---
    def append_from_maximizer(self, report_dict: dict) -> list[PaperBet]:
        """maximizer.to_dict()의 결과에서 베팅 추출 → book에 추가.

        이미 open 상태인 동일 (market_id, side)는 스킵.
        """
        added: list[PaperBet] = []
        now = time.time()
        opened_date = time.strftime("%Y-%m-%d %H:%M:%S")

        for b in report_dict.get("bets", []):
            mid = b["market"]["market_id"]
            side = b["side"]
            if self.has_open(mid, side):
                logger.info("이미 open 포지션 존재 (%s %s) - 스킵", mid, side)
                continue

            bet = PaperBet(
                bet_id=PaperBet.make_id(mid, side, now),
                market_id=mid,
                slug=b["market"].get("slug", ""),
                question=b["market"]["question"],
                category=b["market"].get("category", "Other"),
                side=side,
                buy_price=b["buy_price"],
                stake_usd=b["stake_usd"],
                opened_at=now,
                opened_date=opened_date,
                end_date=b["market"].get("end_date", ""),
                model_fair_prob=b["fair_prob"],
                model_edge=b["edge"],
                model_ev_per_dollar=b["ev_per_dollar"],
                prior_yes=b.get("prior_yes", 0.5),
                posterior_yes=b.get("posterior_yes", 0.5),
                fair_yes=b.get("fair_yes", 0.5),
                resolution_risk=b.get("resolution_risk", 0.0),
                current_price=b["buy_price"],
                last_checked_at=now,
            )
            self.bets.append(bet)
            added.append(bet)

        self.save()
        return added

    # --- resolve (실시간 Gamma API 조회) ---
    @staticmethod
    def _parse_outcome_yes(raw: dict) -> float | None:
        """closed 시장의 결과 해석.

        Gamma API는 해상된 시장에 대해 outcomePrices를 [1, 0] / [0, 1] / [0.5, 0.5]로 세팅.
        """
        if not raw.get("closed"):
            return None
        prices_raw = raw.get("outcomePrices")
        if prices_raw is None:
            return None
        # 파싱
        prices = None
        if isinstance(prices_raw, list):
            try:
                prices = [float(x) for x in prices_raw]
            except Exception:
                prices = None
        elif isinstance(prices_raw, str):
            try:
                parsed = json.loads(prices_raw)
                prices = [float(x) for x in parsed]
            except Exception:
                pass
        if not prices or len(prices) < 2:
            return None

        yes_v = prices[0]
        # 극단값만 확정으로 취급
        if yes_v >= 0.99:
            return 1.0
        if yes_v <= 0.01:
            return 0.0
        if abs(yes_v - 0.5) < 0.02:
            return 0.5
        # 애매 — 아직 최종 해상 아닐 수 있음
        return None

    @staticmethod
    def _current_side_price(raw: dict, side: str) -> float | None:
        prices_raw = raw.get("outcomePrices")
        if prices_raw is None:
            return None
        prices = None
        if isinstance(prices_raw, list):
            try:
                prices = [float(x) for x in prices_raw]
            except Exception:
                return None
        elif isinstance(prices_raw, str):
            try:
                parsed = json.loads(prices_raw)
                prices = [float(x) for x in parsed]
            except Exception:
                return None
        if not prices or len(prices) < 2:
            return None
        return prices[0] if side == "YES" else prices[1]

    async def _fetch_market(self, client: httpx.AsyncClient, market_id: str) -> dict | None:
        try:
            resp = await client.get(
                f"{GAMMA_API}/markets/{market_id}",
                timeout=10,
            )
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            logger.error("market fetch 실패 (%s): %s", market_id, e)
            return None

    def _settle(self, bet: PaperBet, outcome_yes: float):
        payout_per_dollar = bet.token_payout_per_dollar(outcome_yes)
        total_return = bet.stake_usd * payout_per_dollar
        bet.realized_pnl = round(total_return - bet.stake_usd, 4)
        bet.outcome_yes = outcome_yes
        bet.settled_at = time.time()
        bet.settled_date = time.strftime("%Y-%m-%d %H:%M:%S")
        if outcome_yes == 0.5:
            bet.status = STATUS_VOID
            bet.resolution_note = "void (50/50 resolved)"
        else:
            won = (bet.side == "YES" and outcome_yes == 1.0) or \
                  (bet.side == "NO" and outcome_yes == 0.0)
            bet.status = STATUS_WON if won else STATUS_LOST
            bet.resolution_note = f"YES 결과 {outcome_yes:.2f}"

    def _mark_to_market(self, bet: PaperBet, current_price: float):
        bet.current_price = current_price
        bet.last_checked_at = time.time()
        # unrealized = (current - entry) * stake / entry
        if bet.buy_price > 0:
            bet.unrealized_pnl = round(
                bet.stake_usd * (current_price - bet.buy_price) / bet.buy_price, 4
            )

    async def resolve_all(self) -> dict:
        """모든 OPEN 포지션의 현재가/해상도 업데이트."""
        opens = self.open_bets()
        if not opens:
            return {"checked": 0, "settled": 0, "still_open": 0}

        settled_count = 0
        not_found = 0
        async with httpx.AsyncClient() as client:
            for bet in opens:
                raw = await self._fetch_market(client, bet.market_id)
                if raw is None:
                    not_found += 1
                    continue

                outcome = self._parse_outcome_yes(raw)
                if outcome is not None:
                    self._settle(bet, outcome)
                    settled_count += 1
                    continue

                # 아직 open — mark-to-market
                cur = self._current_side_price(raw, bet.side)
                if cur is not None:
                    self._mark_to_market(bet, cur)

        self.save()
        return {
            "checked": len(opens),
            "settled": settled_count,
            "still_open": len(opens) - settled_count - not_found,
            "not_found": not_found,
        }

    # --- stats ---
    def stats(self) -> BookStats:
        won = [b for b in self.bets if b.status == STATUS_WON]
        lost = [b for b in self.bets if b.status == STATUS_LOST]
        void = [b for b in self.bets if b.status == STATUS_VOID]
        opens = self.open_bets()
        settled = self.settled_bets()

        realized = sum((b.realized_pnl or 0.0) for b in settled)
        unrealized = sum(b.unrealized_pnl for b in opens)
        settled_stake = sum(b.stake_usd for b in settled)
        open_stake = sum(b.stake_usd for b in opens)

        win_rate = len(won) / max(1, len(won) + len(lost))
        realized_roi = realized / max(1e-9, settled_stake)

        # edge capture: 실제 실현 edge (realized_pnl / stake) 대비 예측 EV
        if settled:
            actuals = [(b.realized_pnl or 0.0) / max(1e-9, b.stake_usd) for b in settled]
            predicted = [b.model_ev_per_dollar for b in settled]
            if predicted:
                avg_pred = sum(predicted) / len(predicted)
                avg_actual = sum(actuals) / len(actuals)
                avg_edge_cap = avg_actual - avg_pred
            else:
                avg_edge_cap = 0.0
        else:
            avg_edge_cap = 0.0

        # Brier score: (model_prob_win - actual_win)^2 평균
        # side가 YES면 model prob = fair_yes, 실제는 outcome_yes
        # side가 NO면  model prob = 1-fair_yes, 실제는 1-outcome_yes
        valid_brier = []
        for b in won + lost:
            if b.outcome_yes is None:
                continue
            if b.side == "YES":
                mp = b.model_fair_prob  # this is the fair for the side bet
                actual = b.outcome_yes
            else:
                mp = b.model_fair_prob
                actual = 1 - b.outcome_yes
            valid_brier.append((mp - actual) ** 2)
        brier = sum(valid_brier) / len(valid_brier) if valid_brier else None

        return BookStats(
            total_bets=len(self.bets),
            open_bets=len(opens),
            settled_bets=len(settled),
            won=len(won),
            lost=len(lost),
            void=len(void),
            total_staked=settled_stake + open_stake,
            open_stake=open_stake,
            settled_stake=settled_stake,
            realized_pnl=round(realized, 4),
            unrealized_pnl=round(unrealized, 4),
            total_pnl=round(realized + unrealized, 4),
            win_rate=win_rate,
            realized_roi=realized_roi,
            avg_edge_captured=round(avg_edge_cap, 4),
            brier_score=round(brier, 4) if brier is not None else None,
        )


def render_stats(s: BookStats) -> str:
    lines = [
        "=" * 72,
        "  [PAPER BOOK] 페이퍼 트레이딩 성과",
        "=" * 72,
        f"총 베팅: {s.total_bets} (진행 {s.open_bets} / 결과 확정 {s.settled_bets})",
        f"  └ 승 {s.won} / 패 {s.lost} / 무효 {s.void} | 승률 {s.win_rate:.1%}",
        "",
        f"총 투입: ${s.total_staked:,.2f}",
        f"  진행중: ${s.open_stake:,.2f} | 확정: ${s.settled_stake:,.2f}",
        "",
        f"실현 PnL:   ${s.realized_pnl:+,.2f}  (ROI {s.realized_roi:+.2%})",
        f"미실현 PnL: ${s.unrealized_pnl:+,.2f}",
        f"총 PnL:     ${s.total_pnl:+,.2f}",
        "",
    ]
    if s.settled_bets > 0:
        lines.append(f"평균 edge capture (실제 - 예측 EV): {s.avg_edge_captured:+.2%}")
        if s.brier_score is not None:
            lines.append(f"Brier score (낮을수록 정확): {s.brier_score:.4f}")
            lines.append("  └ 참고: 무작정 0.5 예측 Brier = 0.25, 완벽 예측 = 0.0")
    else:
        lines.append("아직 결과 확정된 베팅 없음 — 해상 기다리는 중.")
    return "\n".join(lines)


def render_open(bets: list[PaperBet]) -> str:
    if not bets:
        return "진행중 베팅 없음."
    lines = ["-- 진행중 포지션 --"]
    for b in bets:
        pct = (b.unrealized_pnl / b.stake_usd * 100) if b.stake_usd else 0
        lines.append(
            f"[{b.side}] ${b.stake_usd:>6,.0f} @ {b.buy_price:.3f} -> now {b.current_price:.3f} "
            f"| 미실현 ${b.unrealized_pnl:+.2f} ({pct:+.1f}%) | {b.question[:55]}"
        )
        lines.append(
            f"           fair@entry={b.model_fair_prob:.3f} edge={b.model_edge:+.3f} "
            f"EV={b.model_ev_per_dollar:+.1%} | 마감 {b.end_date[:10]}"
        )
    return "\n".join(lines)


def render_settled(bets: list[PaperBet], limit: int = 20) -> str:
    if not bets:
        return "아직 결제된 베팅 없음."
    bets_sorted = sorted(bets, key=lambda b: b.settled_at or 0, reverse=True)[:limit]
    lines = ["-- 결과 확정 포지션 (최근 %d건) --" % len(bets_sorted)]
    for b in bets_sorted:
        pnl = b.realized_pnl or 0
        pct = (pnl / b.stake_usd * 100) if b.stake_usd else 0
        tag = {"WON": "[승]", "LOST": "[패]", "VOID": "[무효]"}.get(b.status, "[?]")
        lines.append(
            f"{tag} [{b.side}] ${b.stake_usd:>6,.0f} @ {b.buy_price:.3f} "
            f"-> PnL ${pnl:+.2f} ({pct:+.1f}%) | {b.question[:50]}"
        )
    return "\n".join(lines)
