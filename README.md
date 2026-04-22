# Polymarket Paperclip Maximizer

> **예측시장 EV 최대화 멀티에이전트 시스템**
> Polymarket 공개 API 대상 자율 가격발견 · 베팅사이징 · 페이퍼 트레이딩까지 End-to-End 자동화

확률·기대값·리스크 관리 전 구간을 에이전트화한 "페이퍼클립 맥시마이저" 형태 시스템. 보험 언더라이팅 의사결정 구조를 예측시장 도메인에 이식.

---

## 핵심 설계

### 7단계 오케스트레이터 (`src/maximizer.py`)

```
Scout (시장 스캔)
  → Resolution (판정기준 위험도 0~1)
    → BaseRate (리그별 세분화된 prior)
      → Evidence (베이지안 posterior)
        → RedTeam (시장가 shrinkage)
          → Edge (EV 필터)
            → Kelly (fractional 사이징 + 카테고리 상관 haircut)
```

### 베이지안 posterior 합성 (`src/evidence.py`)

- **텍스트 LR**: 질문 패턴 regex → prior 조정
- **시장 모멘텀 LR**: 가격 추세 기반 업데이트
- **메타 시그널 3종**: volume intensity · spread quality · time decay
- **Prior 세분화**: 스포츠는 리그별 팀 수 반영 (NBA 3.3% / EPL 5% / IPL 10%)
  - 일괄 10% prior의 롱샷 오버프라이싱 해소

### 5인 Debate 레이어 (`src/debate.py`)

- 패널리스트 5인: Macro / Liquidity / Resolution / BaseRate / Contrarian
- 각자 `fair_yes` 추정 → median + weighted mean 합성
- `agreement < 0.30` 후보 탈락, 의견 분산도에 따라 Kelly 비중 자동 축소
- Anthropic SDK 연동 시 Claude Sonnet이 최종 합성 judge

### 설계 의사결정 이력

- **Red team shrinkage를 0.5(중립) → 시장가로 변경**: 효율적 시장 가설 반영
- 초기 버전은 0.5로 수축해서 **전 종목 contrarian** 편향 버그 발생 → 구조적으로 해소

---

## 운영

### 페이퍼 트레이딩

```bash
python run_paper.py open --debate          # 신규 베팅 오픈 (Debate ON)
python run_paper.py resolve                 # 만기/결제 동기화
python run_paper.py stats                   # ROI, Brier, edge capture
```

### Windows 자동화

```bash
python scripts/install_cron.py install      # 매일 09:00 resolve + stats
python scripts/install_cron.py status
python scripts/install_cron.py uninstall
```

### 실전 리얼 베팅

```bash
python run.py --capital 10000 --save
python run.py --categories Crypto,Tech --min-volume 20000 --market-trust 0.3
python run.py --debate                      # Debate 레이어 활성화
```

---

## 스택 / 제약

- Python 3.10+ (stdlib만으로 동작, optional: `anthropic` for LLM judge)
- Polymarket Gamma API (공개) — API 키 불요
- Windows cp949 호환: `run.py` 상단 stdout utf-8 reconfigure
- LLM judge 사용 시 `.env`에 `ANTHROPIC_API_KEY` 설정 (없어도 규칙 기반 median으로 fallback)

---

## 디렉토리

```
polymarket/
├── run.py                   # 리얼 베팅 엔트리포인트
├── run_paper.py             # 페이퍼 트레이딩 subcommands
├── src/
│   ├── base.py              # PolyMarket/BetIdea/Evidence/EdgeCalc/KellyBet/MaximizerReport
│   ├── scout.py             # Gamma API 스캔 + 필터
│   ├── resolution.py        # resolution criteria 위험도
│   ├── base_rate.py         # 질문 패턴 → prior
│   ├── evidence.py          # 베이지안 posterior 업데이트
│   ├── red_team.py          # 시장가 shrinkage
│   ├── edge.py              # EV 필터
│   ├── kelly.py             # fractional Kelly + 카테고리 haircut
│   ├── debate.py            # 5인 패널리스트 합성
│   ├── llm_client.py        # anthropic SDK 래퍼
│   ├── paper_book.py        # 페이퍼 트레이딩 book 관리
│   └── maximizer.py         # 7단계 오케스트레이터
├── scripts/                 # Windows Task Scheduler 설치/관리
└── paper/                   # 페이퍼 트레이딩 상태 (gitignored)
```

---

## 관련

동일 철학의 자매 프로젝트:
- [investment](https://github.com/youngjoomoon/investment) — 주식/ETF 6인 애널리스트 토론 + 백테스트
- [moneystream](https://github.com/youngjoomoon/moneystream) — Legend Council 뉴스레터 발행 멀티에이전트
