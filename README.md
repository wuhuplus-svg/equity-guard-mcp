# EquityGuard MCP (`equity-guard-mcp`)

> **Solana & Cross-Chain Tokenized-Equity Manipulation, Fake-TVL & Weekend Oracle-Freeze Guardrail MCP Server — Powered by CoinGecko API, Solana Mainnet Token-2022 RPC, and Sub-50ms Local DuckDB.**

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Powered by CoinGecko](https://img.shields.io/badge/Data-Powered%20by%20CoinGecko%20API-8DC63F)](https://www.coingecko.com/en/api)
[![Solana Token-2022](https://img.shields.io/badge/Solana-Token--2022%20RPC%20Verified-14F195)](https://solana.com)
[![Zero Lookahead](https://img.shields.io/badge/Causal%20Audit-%3C1e--15-brightgreen)](#adversarial-weekend-squeeze-benchmark)

*Data powered by [CoinGecko API](https://www.coingecko.com/en/api).*

---

## Why EquityGuard Exists

Tokenized US equities (`NVDAx`, `TSLAx`, `AAPLx`, `COINx`, `MSTRx`, `HIMS`, `GOOGL`, `AMZN`, `META`) now trade 24/7 on **Solana (Raydium, Orca, Meteora)** alongside **Base (`*c`), Robinhood Chain, Ethereum (`*on`), BNB Chain (`*B`), and Hyperliquid (`xyz:*` perps)** — while the underlying NYSE/Nasdaq cash market closes every weekend and traditional equity price feeds freeze for **~37.7 hours**.

When autonomous AI trading agents trade tokenized stocks during weekend or overnight closures without cross-market grounding, they get wiped out by three failure modes:
1. **Counterfeit SPL Wrappers on Solana**: Fake tokens spoof popular stock tickers (`NVDA`, `TSLA`) using standard SPL mints instead of regulated **Solana Token-2022 (`TokenzQd...`)** xStock contracts.
2. **Weekend Single-Chain Corner Squeezes**: During a documented 37.7h weekend freeze, ~42% of a single chain's `HIMS` float was cornered and pushed from **`$28.00` to `$132.00` (+371%)**, while Solana DEX pools and CoinGecko's global `tokenized-stock` benchmark stayed near `$28.15`.
3. **Fake-TVL / Frozen Pool Mirages**: In our live Sunday (`2026-12-13`) scan of **154 pools**, 7 `*/WETH` pools reported **`$1.06M – $136.6M` nominal TVL** at **`-32.2%` to `+27.2%` price dislocations** on **`$0.00` 24h volume**.

**EquityGuard MCP** is an agent-first pre-trade safety gate (`stdio` & Streamable HTTP MCP server) that grounds every AI stock-token decision in **CoinGecko API market & on-chain pool data + live Solana Mainnet Token-2022 RPC inspection + sub-50ms local DuckDB consensus**.

---

## Visual Walkthrough & Live Weekend Telemetry

### 1. Solana Token-2022 Mint Security & CoinGecko Parity Audit (`audit_solana_tokenized_stock`)
![Solana Token-2022 and CoinGecko Audit](assets/01_solana_token2022_coingecko_audit.svg)

### 2. Multi-Chain Weekend Dislocation & Zero-Volume Fake-TVL Radar (`scan_weekend_dislocations`)
![Cross-Chain Weekend Dislocations](assets/02_cross_chain_weekend_dislocations.svg)

### 3. Adversarial `HIMS` (`$28 -> $132`) Weekend Squeeze Causal Backtest (`simulate_squeeze_backtest`)
![HIMS Squeeze Backtest](assets/03_hims_squeeze_causal_backtest.svg)

---

## How CoinGecko API is Used

CoinGecko API data drives both the global fair-value anchor and Solana DEX liquidity discovery (`src/equity_guard_mcp/coingecko_solana.py`):

1. **Global Tokenized-Stock Category Benchmark (`/coins/markets?category=tokenized-stock`)**: Fetches real-time CoinGecko USD price, market cap, 24h volume, and 24h change across wrapped equity issuers (`nvidia-xstock`, `nvidia-bstocks`, `microstrategy-xstock`, etc.) to anchor off-hours consensus fair value.
2. **Solana Onchain DEX Pool Discovery (`/onchain/networks/solana/...` & `/search/pools?network=solana`)**: Queries Raydium, Orca, and Meteora pool reserves, spot quotes, 24h turnover, and base SPL mint addresses for Solana tokenized equities.
3. **Pro / Analyst API Key + Zero-Key Fallback**: Supports `COINGECKO_API_KEY` (`x-cg-pro-api-key` on `pro-api.coingecko.com/api/v3` for Analyst/Lite plans, or `x-cg-demo-api-key`) via `.env`, while degrading cleanly to public endpoints so judges can run `equity-guard-mcp --demo` immediately from a fresh clone.
4. **Strict Attribution**: Every MCP tool response, CLI report, and visual chart displays *"Data powered by CoinGecko API (https://www.coingecko.com/en/api)"*.

---

## How Solana is Used

Solana serves as both the primary execution ecosystem audited by `audit_solana_tokenized_stock` and a core high-throughput liquidity leg for weekend tokenized-equity routing:

1. **Direct Solana Mainnet JSON-RPC Inspection (`getAccountInfo` with `jsonParsed`)**: Before an AI agent swaps into a Solana stock pool, EquityGuard queries `https://api.mainnet-beta.solana.com` to verify:
   - Program ownership under **Solana Token-2022 (`TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb`)** vs. unverified legacy SPL mints;
   - Regulated RWA Token-2022 extensions (`metadataPointer`, `permanentDelegate`, `defaultAccountState`, `scaledUiAmount`), decimals (`8`), live share supply, and canonical issuer authority (`5aMNNLQJwAEeoemTEMkv5NVjqKwvvefRYCQ5Z67HFvEq` for Backed `xStocks` such as `NVDAx` `Xsc9qvGR1efVDFGLrVsmkzv3qi45LTBjeUKSPmx9qEh`).
2. **Solana DEX Slippage & Dislocation Guardrail**: Evaluates order impact and price deviation across Solana **Raydium, Orca, and Meteora** pools (`USDC` and `SOL` pairs), blocking manipulated or frozen pools (`BLOCK_DISLOCATION_SQUEEZE` / `BLOCK_FROZEN_POOL`) and routing agents to verified deep Solana liquidity (`ALLOW_SOLANA_SWAP`).

---

## Quick Start (Judges can run in 60 seconds)

### 1. Clone, Configure `.env`, and Install

```bash
git clone https://github.com/wuhuplus-svg/equity-guard-mcp.git
cd equity-guard-mcp
cp .env.example .env
# Optional: add COINGECKO_API_KEY=your_analyst_or_demo_key in .env

pip install -e ".[dev]"
```

### 2. Run Automated Tests & Live Demo

```bash
# Run 8 unit, honeypot, CoinGecko header, and <1e-15 zero-lookahead causal tests
pytest -v

# Pull live CoinGecko + Solana Token-2022 + multi-chain data into DuckDB & run full demo
equity-guard-mcp --demo
```

### 3. Connect to Claude Code, Claude Desktop, or Cursor

```json
{
  "mcpServers": {
    "equity-guard": {
      "command": "equity-guard-mcp",
      "env": {
        "COINGECKO_API_KEY": "optional_analyst_or_demo_key",
        "SOLANA_RPC_URL": "https://api.mainnet-beta.solana.com"
      }
    }
  }
}
```

---

## MCP Tool Reference (7 Non-Custodial Tools)

| Tool | Purpose |
| --- | --- |
| `audit_solana_tokenized_stock(symbol, trade_amount_usd)` | **Flagship Solana + CoinGecko tool**: verifies Solana Token-2022 RWA mint via Mainnet RPC and checks Raydium/Orca/Meteora swap impact against CoinGecko `tokenized-stock` price. |
| `check_equity_trade_safety(symbol, target_chain, side, amount_usd)` | Pre-trade red/green safety gate for AI agents; blocks corner pumps or `$0`-volume fake-TVL traps and outputs deepest fair reroute. |
| `get_cross_chain_book(symbol)` | Unified price, liquidity, and consensus matrix across CoinGecko, Solana, Base, Robinhood Chain, Ethereum, BNB, and Hyperliquid. |
| `scan_weekend_dislocations(min_dislocation_pct)` | Sub-50ms local DuckDB scan surfacing all off-consensus tokenized equity anomalies. |
| `recommend_pool_and_lending_defense(symbol, target_chain, ...)` | Defensive Signal 2 (zero naked shorting): computes dynamic LP surge fee (`VolumeFeeHook`) + lending collateral mark clamps. |
| `simulate_squeeze_backtest(scenario)` | Reproducible `hims_weekend_squeeze` (`$28 -> $132`) & `nvda_global_weekend_news` control backtest with `< 1e-15` causal verification. |
| `get_us_market_session()` | Real-time NYSE/Nasdaq session clock (`REGULAR`, `PRE_POST`, `OVERNIGHT`, `WEEKEND`) and 37.7h oracle-freeze indicator. |

---

## Built During December 2026

Built from scratch in December 2026 (`v0.1`–`v0.2`) as an open-source MIT public good for autonomous Solana & multi-chain RWA agents. Zero private keys are ever requested, accepted, or stored.

*Data powered by [CoinGecko API](https://www.coingecko.com/en/api).*
