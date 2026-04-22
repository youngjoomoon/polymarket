"""폴리마켓 페이퍼 트레이딩 CLI.

사용:
  python run_paper.py open --capital 10000
      -> maximizer 실행 → 추천 베팅을 paper/book.json 에 기록
  python run_paper.py resolve
      -> 진행중 포지션의 현재가/해상 상태 동기화
  python run_paper.py stats
      -> 승률, PnL, calibration 요약
  python run_paper.py show [--open|--settled]
      -> 진행중/확정 포지션 목록

일일/주간 루틴 예시:
  · 매일 09시: python run_paper.py resolve && python run_paper.py stats
  · 매주 월요일 자본 $10k 기준 open
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

# Windows cp949 콘솔 대응
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from src.base_rate import BaseRateAgent
from src.edge import EdgeAgent
from src.evidence import EvidenceAgent
from src.kelly import KellyAgent
from src.maximizer import PaperclipMaximizer
from src.paper_book import (
    PaperBook, render_open, render_settled, render_stats,
    STATUS_OPEN,
)
from src.red_team import RedTeamAgent
from src.resolution import ResolutionAgent
from src.scout import ScoutAgent


DEFAULT_BOOK = Path("paper/book.json")


def build_maximizer(args) -> PaperclipMaximizer:
    cats = None
    if getattr(args, "categories", None):
        cats = [c.strip() for c in args.categories.split(",") if c.strip()]

    scout = ScoutAgent(
        categories=cats,
        min_volume_24h=args.min_volume,
        max_spread=args.max_spread,
        min_days=args.min_days,
        max_days=args.max_days,
        price_min=args.price_min,
        price_max=args.price_max,
    )
    return PaperclipMaximizer(
        total_capital=args.capital,
        scout=scout,
        resolver=ResolutionAgent(),
        base_rater=BaseRateAgent(market_anchor_weight=args.market_anchor),
        evidencer=EvidenceAgent(price_momentum_weight=args.momentum_weight),
        red_team=RedTeamAgent(base_market_trust=args.market_trust),
        edger=EdgeAgent(
            min_edge=args.min_edge,
            min_ev_per_dollar=args.min_ev,
            kelly_fraction=args.kelly_frac,
            max_single_kelly=args.max_single,
        ),
        kelly=KellyAgent(
            total_capital=args.capital,
            max_deployment=args.max_deploy,
            max_per_category=args.max_cat,
            min_bet_usd=args.min_bet,
            max_bets=args.max_bets,
        ),
        use_debate=getattr(args, "debate", False),
        min_agreement=getattr(args, "min_agreement", 0.30),
    )


# =========================================
# subcommand: open
# =========================================
async def cmd_open(args):
    mx = build_maximizer(args)
    report = await mx.run()

    print()
    print(report.to_text())

    # 페이퍼 북에 append
    book = PaperBook(args.book)
    added = book.append_from_maximizer(mx.to_dict(report))

    print()
    print("=" * 72)
    print(f"  [PAPER BOOK] {len(added)}건 추가됨 -> {args.book}")
    print("=" * 72)
    if added:
        for b in added:
            print(f"  + [{b.side}] ${b.stake_usd:,.0f} @ {b.buy_price:.3f} | {b.question[:65]}")
    else:
        print("  (중복으로 인해 추가된 베팅 없음)")
    print()

    # 전체 상태 요약
    stats = book.stats()
    print(render_stats(stats))


# =========================================
# subcommand: resolve
# =========================================
async def cmd_resolve(args):
    book = PaperBook(args.book)
    print(f"[resolve] {args.book} 에서 진행중 포지션 동기화...")
    result = await book.resolve_all()
    print(f"  확인: {result['checked']} | 결제: {result['settled']} | "
          f"진행중 유지: {result.get('still_open', 0)} | "
          f"not_found: {result.get('not_found', 0)}")
    print()
    stats = book.stats()
    print(render_stats(stats))
    if args.verbose:
        print()
        print(render_open(book.open_bets()))


# =========================================
# subcommand: stats
# =========================================
def cmd_stats(args):
    book = PaperBook(args.book)
    stats = book.stats()
    print(render_stats(stats))


# =========================================
# subcommand: show
# =========================================
def cmd_show(args):
    book = PaperBook(args.book)
    if args.settled:
        print(render_settled(book.settled_bets(), limit=args.limit))
    elif args.open:
        print(render_open(book.open_bets()))
    else:
        print(render_open(book.open_bets()))
        print()
        print(render_settled(book.settled_bets(), limit=args.limit))


# =========================================
# argparse
# =========================================
def add_maximizer_args(p: argparse.ArgumentParser):
    p.add_argument("--capital", type=float, default=10_000)
    p.add_argument("--categories", type=str, default=None)
    p.add_argument("--min-volume", type=float, default=5_000)
    p.add_argument("--max-spread", type=float, default=0.05)
    p.add_argument("--min-days", type=float, default=0.5)
    p.add_argument("--max-days", type=float, default=180)
    p.add_argument("--price-min", type=float, default=0.05)
    p.add_argument("--price-max", type=float, default=0.95)
    p.add_argument("--market-anchor", type=float, default=0.25)
    p.add_argument("--momentum-weight", type=float, default=0.3)
    p.add_argument("--market-trust", type=float, default=0.40)
    p.add_argument("--min-edge", type=float, default=0.04)
    p.add_argument("--min-ev", type=float, default=0.08)
    p.add_argument("--kelly-frac", type=float, default=0.25)
    p.add_argument("--max-single", type=float, default=0.10)
    p.add_argument("--max-deploy", type=float, default=0.80)
    p.add_argument("--max-cat", type=float, default=0.35)
    p.add_argument("--min-bet", type=float, default=25.0)
    p.add_argument("--max-bets", type=int, default=12)
    p.add_argument("--debate", action="store_true",
                   help="5 panelist 토론 활성화 (API 키 있으면 LLM judge)")
    p.add_argument("--min-agreement", type=float, default=0.30)


def parse_args():
    root = argparse.ArgumentParser(description="Polymarket 페이퍼 트레이딩 CLI")
    root.add_argument("--book", type=str, default=str(DEFAULT_BOOK), help="book JSON 경로")
    root.add_argument("--verbose", action="store_true")

    sub = root.add_subparsers(dest="cmd", required=True)

    p_open = sub.add_parser("open", help="maximizer 실행 후 book에 추가")
    add_maximizer_args(p_open)

    sub.add_parser("resolve", help="Gamma API로 현재가/해상도 동기화")

    sub.add_parser("stats", help="승률·PnL·calibration")

    p_show = sub.add_parser("show", help="포지션 목록")
    p_show.add_argument("--open", action="store_true", help="진행중만")
    p_show.add_argument("--settled", action="store_true", help="확정만")
    p_show.add_argument("--limit", type=int, default=20)

    return root.parse_args()


def main():
    args = parse_args()
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s [%(name)s] %(message)s",
    )

    if args.cmd == "open":
        asyncio.run(cmd_open(args))
    elif args.cmd == "resolve":
        asyncio.run(cmd_resolve(args))
    elif args.cmd == "stats":
        cmd_stats(args)
    elif args.cmd == "show":
        cmd_show(args)


if __name__ == "__main__":
    main()
