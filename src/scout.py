"""ScoutAgent — Gamma API에서 활성 시장을 스캔하고 거래 가능한 후보로 필터링.

필터 기준:
  · volume_24h >= MIN_VOLUME (유동성 확보)
  · spread <= MAX_SPREAD (슬리피지 제한)
  · days_to_resolution 범위 (너무 먼 미래는 자본 효율 낮음, 너무 가까우면 정보 부족)
  · yes_price in [EDGE_MIN, EDGE_MAX] (극단 가격은 EV 작음)
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

import httpx

from src.base import Category, PolyMarket

logger = logging.getLogger(__name__)

GAMMA_API = "https://gamma-api.polymarket.com"

DEFAULT_CATEGORIES = [
    "Politics", "Economics", "Crypto", "Tech",
    "Geopolitics", "Culture",
]


class ScoutAgent:
    """시장 스캐너 — 거래 가능한 후보 시장만 추려낸다."""

    def __init__(
        self,
        categories: list[str] | None = None,
        min_volume_24h: float = 5_000,
        max_spread: float = 0.05,
        min_days: float = 0.5,
        max_days: float = 180,
        price_min: float = 0.05,
        price_max: float = 0.95,
        per_category_limit: int = 40,
    ):
        self.categories = categories or DEFAULT_CATEGORIES
        self.min_volume_24h = min_volume_24h
        self.max_spread = max_spread
        self.min_days = min_days
        self.max_days = max_days
        self.price_min = price_min
        self.price_max = price_max
        self.per_category_limit = per_category_limit
        self.rejected: dict[str, int] = {}

    def _reject(self, reason: str):
        self.rejected[reason] = self.rejected.get(reason, 0) + 1

    async def _fetch_category(self, client: httpx.AsyncClient, category: str) -> list[dict]:
        try:
            resp = await client.get(
                f"{GAMMA_API}/markets",
                params={
                    "active": "true",
                    "closed": "false",
                    "category": category,
                    "order": "volume24hr",
                    "ascending": "false",
                    "limit": self.per_category_limit,
                },
                timeout=15,
            )
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            logger.error("Gamma fetch failed for %s: %s", category, e)
            return []

    @staticmethod
    def _parse_price_list(raw) -> list[float]:
        """polymarket의 outcomePrices는 '[\"0.55\",\"0.45\"]' 같은 string일 수 있음."""
        if raw is None:
            return []
        if isinstance(raw, list):
            try:
                return [float(x) for x in raw]
            except Exception:
                return []
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                return [float(x) for x in parsed]
            except Exception:
                try:
                    return [float(x.strip().strip('"')) for x in raw.strip("[]").split(",")]
                except Exception:
                    return []
        return []

    @staticmethod
    def _parse_token_ids(raw) -> list[str]:
        if raw is None:
            return []
        if isinstance(raw, list):
            return [str(x) for x in raw]
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                return [str(x) for x in parsed]
            except Exception:
                return [raw]
        return []

    def _days_to_end(self, end_date: str) -> float:
        if not end_date:
            return 9999.0
        try:
            dt = datetime.fromisoformat(end_date.replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            return max(0.0, (dt - now).total_seconds() / 86400)
        except Exception:
            return 9999.0

    def _raw_to_market(self, raw: dict) -> PolyMarket | None:
        prices = self._parse_price_list(raw.get("outcomePrices"))
        tokens = self._parse_token_ids(raw.get("clobTokenIds"))

        yes_price = prices[0] if len(prices) >= 1 else 0.5
        no_price = prices[1] if len(prices) >= 2 else max(0.0, 1 - yes_price)
        yes_token = tokens[0] if len(tokens) >= 1 else ""
        no_token = tokens[1] if len(tokens) >= 2 else ""

        end_date = raw.get("endDate", "") or raw.get("end_date_iso", "")
        days = self._days_to_end(end_date)

        spread_raw = raw.get("spread")
        try:
            spread = float(spread_raw) if spread_raw is not None else abs(yes_price + no_price - 1.0)
        except Exception:
            spread = abs(yes_price + no_price - 1.0)

        try:
            volume_24h = float(raw.get("volume24hr", 0) or 0)
        except Exception:
            volume_24h = 0.0
        try:
            volume_total = float(raw.get("volume", 0) or 0)
        except Exception:
            volume_total = 0.0
        try:
            liquidity = float(raw.get("liquidity", 0) or 0)
        except Exception:
            liquidity = 0.0

        return PolyMarket(
            market_id=str(raw.get("id", "")),
            question=raw.get("question", "")[:400],
            description=raw.get("description", "") or "",
            category=Category.from_raw(raw.get("category")),
            slug=raw.get("slug", ""),
            yes_token_id=yes_token,
            no_token_id=no_token,
            yes_price=yes_price,
            no_price=no_price,
            volume_24h=volume_24h,
            volume_total=volume_total,
            liquidity=liquidity,
            spread=spread,
            end_date=end_date,
            days_to_resolution=days,
            raw=raw,
        )

    def _pass_filters(self, m: PolyMarket) -> bool:
        if not m.yes_token_id:
            self._reject("no_token_id")
            return False
        if m.volume_24h < self.min_volume_24h:
            self._reject("low_volume")
            return False
        if m.spread > self.max_spread:
            self._reject("high_spread")
            return False
        if m.days_to_resolution < self.min_days:
            self._reject("too_close_to_resolve")
            return False
        if m.days_to_resolution > self.max_days:
            self._reject("too_far_out")
            return False
        if not (self.price_min <= m.yes_price <= self.price_max):
            self._reject("extreme_price")
            return False
        return True

    async def scan(self) -> tuple[list[PolyMarket], int]:
        """모든 카테고리 스캔 → (필터 통과 시장, 전체 스캔 수)."""
        self.rejected = {}
        scanned = 0
        candidates: list[PolyMarket] = []
        seen: set[str] = set()

        async with httpx.AsyncClient() as client:
            for cat in self.categories:
                raws = await self._fetch_category(client, cat)
                scanned += len(raws)
                for r in raws:
                    mid = str(r.get("id", ""))
                    if not mid or mid in seen:
                        continue
                    seen.add(mid)
                    m = self._raw_to_market(r)
                    if m is None:
                        self._reject("parse_fail")
                        continue
                    if self._pass_filters(m):
                        candidates.append(m)

        logger.info(
            "Scout: 스캔 %d건 → 후보 %d건 | 탈락: %s",
            scanned, len(candidates), dict(self.rejected),
        )
        return candidates, scanned
