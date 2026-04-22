"""LLM client wrapper — Anthropic Claude.

ANTHROPIC_API_KEY 환경변수 또는 .env 파일에서 키 로드.
키 없거나 SDK 설치 안 됐으면 `enabled=False`, 모든 호출이 None 반환.

설계:
  · 실패 시 예외 대신 None — 호출부에서 fallback 경로 타기 용이
  · 모든 응답은 **짧은 JSON** 구조로 파싱 (free-form text는 지양)
  · 프롬프트 캐싱 지원 (같은 시장 정보 반복 분석 시 비용 절감)
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-haiku-4-5-20251001"  # 빠르고 저렴 — 대량 시장 분석에 적합
JUDGE_MODEL = "claude-sonnet-4-6"             # 최종 합성엔 Sonnet — Opus는 과비용

_SDK_OK = False
try:
    import anthropic  # noqa: F401
    _SDK_OK = True
except ImportError:
    pass


def _load_dotenv(paths: list[Path]):
    """간단 .env 파서 — KEY=VALUE 한 줄씩."""
    for p in paths:
        if not p.exists():
            continue
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
        except Exception as e:
            logger.warning(".env 로드 실패 (%s): %s", p, e)


def _extract_json(text: str) -> dict | None:
    """Claude 응답에서 JSON 블록 안전 추출."""
    if not text:
        return None
    # ```json ... ``` 또는 { ... } 직접
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidate = fence.group(1) if fence else None
    if candidate is None:
        m = re.search(r"(\{[\s\S]*\})", text)
        candidate = m.group(1) if m else None
    if candidate is None:
        return None
    try:
        return json.loads(candidate)
    except Exception:
        return None


class LLMClient:
    """Anthropic Claude 래퍼 — API 없으면 enabled=False."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        max_tokens: int = 400,
        temperature: float = 0.2,
        env_paths: list[Path] | None = None,
    ):
        # .env 로드 (프로젝트 루트 기준)
        project_root = Path(__file__).resolve().parent.parent
        _load_dotenv(env_paths or [
            project_root / ".env",
            Path.cwd() / ".env",
        ])

        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        self.enabled = _SDK_OK and bool(self.api_key)
        self._client = None

        if self.enabled:
            try:
                import anthropic
                self._client = anthropic.Anthropic(api_key=self.api_key)
            except Exception as e:
                logger.error("Anthropic 클라이언트 초기화 실패: %s", e)
                self.enabled = False

    def reason_json(
        self,
        system: str,
        user: str,
        *,
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> dict | None:
        """system+user 프롬프트 → JSON dict (실패/disabled 시 None)."""
        if not self.enabled:
            return None
        try:
            resp = self._client.messages.create(
                model=model or self.model,
                max_tokens=max_tokens or self.max_tokens,
                temperature=self.temperature,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
            parts = resp.content or []
            text = "\n".join(
                (p.text if hasattr(p, "text") else "") for p in parts
            ).strip()
            return _extract_json(text)
        except Exception as e:
            logger.error("LLM 호출 실패: %s", e)
            return None
