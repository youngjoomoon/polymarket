"""Polymarket Paperclip Maximizer CLI.

python run_polymarket.py                          # 기본값 $10,000, 전 카테고리
python run_polymarket.py --capital 5000           # 자본 $5,000
python run_polymarket.py --categories Crypto,Tech # 특정 카테고리만
python run_polymarket.py --save                   # JSON 리포트 저장
python run_polymarket.py --min-volume 20000       # 최소 유동성 상향
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path

# Windows cp949 콘솔에서도 한글/em-dash 출력되도록 UTF-8 강제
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
from src.red_team import RedTeamAgent
from src.resolution import ResolutionAgent
from src.scout import ScoutAgent


def build_maximizer(args) -> PaperclipMaximizer:
    cats = None
    if args.categories:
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
        use_debate=args.debate,
        min_agreement=args.min_agreement,
    )


def save_report(report_dict: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    path = out_dir / f"polymarket_max_{ts}.json"
    path.write_text(json.dumps(report_dict, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


async def _main(args):
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s [%(name)s] %(message)s",
    )
    mx = build_maximizer(args)
    report = await mx.run()

    print()
    print(report.to_text())

    if args.save:
        out = Path(args.out_dir)
        path = save_report(mx.to_dict(report), out)
        print(f"\n💾 리포트 저장: {path}")


def parse_args():
    p = argparse.ArgumentParser(description="Polymarket Paperclip Maximizer")
    p.add_argument("--capital", type=float, default=10_000, help="총 자본 USD (기본 $10,000)")
    p.add_argument("--categories", type=str, default=None, help="콤마 구분 카테고리 (기본: 전부)")

    # Scout 필터
    p.add_argument("--min-volume", type=float, default=5_000, help="최소 24h 볼륨 (기본 $5,000)")
    p.add_argument("--max-spread", type=float, default=0.05, help="최대 스프레드 (기본 5%)")
    p.add_argument("--min-days", type=float, default=0.5, help="최소 잔여 일수")
    p.add_argument("--max-days", type=float, default=180, help="최대 잔여 일수")
    p.add_argument("--price-min", type=float, default=0.05, help="최소 YES 가격")
    p.add_argument("--price-max", type=float, default=0.95, help="최대 YES 가격")

    # 모델 파라미터
    p.add_argument("--market-anchor", type=float, default=0.25,
                   help="prior에서 시장가 가중 (0=모델만, 1=시장가만)")
    p.add_argument("--momentum-weight", type=float, default=0.3,
                   help="가격 모멘텀 LR 가중")
    p.add_argument("--market-trust", type=float, default=0.40,
                   help="red team의 기본 시장 신뢰도 s (기본 0.40)")

    # Edge 필터
    p.add_argument("--min-edge", type=float, default=0.04, help="최소 엣지 (기본 4%p)")
    p.add_argument("--min-ev", type=float, default=0.08, help="최소 EV/$ (기본 8%)")
    p.add_argument("--kelly-frac", type=float, default=0.25, help="fractional Kelly (기본 25%)")
    p.add_argument("--max-single", type=float, default=0.10, help="단일 포지션 상한 (기본 10%)")

    # Kelly 배분
    p.add_argument("--max-deploy", type=float, default=0.80, help="총 배치 상한")
    p.add_argument("--max-cat", type=float, default=0.35, help="카테고리당 상한")
    p.add_argument("--min-bet", type=float, default=25.0, help="최소 베팅 $")
    p.add_argument("--max-bets", type=int, default=12, help="최대 포지션 수")

    # Debate
    p.add_argument("--debate", action="store_true",
                   help="5 panelist 토론 + agreement 기반 사이징 활성화")
    p.add_argument("--min-agreement", type=float, default=0.30,
                   help="이 미만 agreement는 탈락 (기본 0.30)")

    # 출력
    p.add_argument("--save", action="store_true", help="JSON 저장")
    p.add_argument("--out-dir", type=str, default="reports", help="저장 폴더")
    p.add_argument("--verbose", action="store_true")

    return p.parse_args()


if __name__ == "__main__":
    asyncio.run(_main(parse_args()))
