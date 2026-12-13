# EquityGuard MCP (`equity-guard-mcp`)

> **Sub-50ms Local DuckDB Cross-Chain Tokenized-Equity Manipulation, Fake-TVL & Weekend Oracle-Freeze Guardrail MCP Server for DeFi AI Agents, Uniswap v4 Hooks, and Lending Curators.**

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![MCP Compatible](https://img.shields.io/badge/MCP-FastMCP%203.0-8A2BE2)](https://modelcontextprotocol.io)
[![Zero Lookahead](https://img.shields.io/badge/Causal%20Audit-%3C1e--15-brightgreen)](#adversarial-weekend-squeeze-benchmark)

## Why EquityGuard Exists

Tokenized US equities (`NVDA`, `TSLA`, `AAPL`, `GOOGL`, `AMZN`, `META`, `COIN`, `MSTR`, `HIMS`) now trade 24/7 across **Robinhood Chain, Base (`*c`), Solana (`*x`), Ethereum (`*on`), BNB Chain (`*B`), and Hyperliquid (`xyz:*` perps)** — while the underlying NYSE/Nasdaq cash market closes every weekend and standard equity price feeds freeze for **~37.7 hours**.

During off-hours, single-chain AI trading agents and lending vaults face two acute structural hazards:
1. **Weekend Single-Chain Corner Squeezes**: In the Robinhood Chain `HIMS` weekend episode (Uniswap Gov `#26297`), ~42% of thin single-chain float was cornered while NYSE was closed, pushing spot from **`$28.00` to `$132.00` (+371%)** while peer chains and 24/7 venues remained near `$28.15`. Naive momentum/DCA agents overpay catastrophically, and lending vaults accepting raw single-chain spot risk unbacked bad debt.
2. **Fake-TVL / Frozen Concentrated-Liquidity Traps**: In our live Sunday (`2026-12-13`, NYSE closed) scan of **154 pools across 6 venues**, 7 Ethereum `*/WETH` pools reported **`$1.06M – $136.6M` in nominal TVL** at **`-32.2%` to `+27.2%` price dislocations** with **`$0.00 – $0.02` 24h volume** — a lethal trap for naive TVL-ranked routers.

**EquityGuard never emits risky naked short-selling advice.** Instead, it enforces two deterministic, non-custodial defensive guardrails:
- **Signal 1 (AI Agent Pre-Trade Guard & Reroute)**: Cross-checks target chain spot against a **chain-deduplicated weighted-median consensus** across 6 independent ecosystems, blocks execution on cornered or zero-volume pools, and reroutes orders to the deepest verified fair-priced venue.
- **Signal 2 (Uniswap v4 `VolumeFeeHook` + Lending Circuit Breaker)**: Computes bit-exact dynamic swap fee surge parameters (`500 -> 10,000 -> 100,000` pips / up to `10%` toxic-flow fee) for `VolumeFeeHook.sol` without polluting weekday volume baselines, paired with lending collateral mark clamps for Morpho/modular vaults.

---

## Live Weekend Telemetry (`2026-12-13` Sunday Freeze Snapshot)

Captured live with zero paid API keys (`equity-guard-mcp --demo`, snapshot `live_20261213T114200Z`, `154` pools across `6` chains):

| Stock | Chain | Venue | Pair | Spot | Multi-Chain Consensus | Dislocation | Nominal TVL | 24h Vol | Guard Verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `GOOGL` | `ethereum` | `uniswap` | `GOOGLB/WETH` | $280.99 | $270.84 | `+3.75%` | $136,599,355 | `$0.01` | `RED_FAKE_TVL_OR_FROZEN_ZERO_VOL_POOL` |
| `MSTR` | `ethereum` | `uniswap` | `MSTR/WETH` | $79.27 | $62.30 | `+27.23%` | $9,513,521 | `$0.02` | `RED_FAKE_TVL_OR_FROZEN_ZERO_VOL_POOL` |
| `TSLA` | `ethereum` | `uniswap` | `TSLAon/WETH` | $243.88 | $352.26 | `-30.77%` | $5,132,777 | `$0.00` | `RED_FAKE_TVL_OR_FROZEN_ZERO_VOL_POOL` |
| `NVDA` | `base` | `aerodrome` | `NVDAc/USDC` | $127.98 | $127.98 | `+0.00%` | $4,482,028 | Active | `GREEN_FAIR_CONSENSUS` |
| `NVDA` | `solana` | `raydium` | `NVDAx/USDC` | $128.23 | $127.98 | `+0.20%` | $2,360,491 | Active | `GREEN_FAIR_CONSENSUS` |
| `NVDA` | `robinhood` | `uniswap` | `NVDA/USDG` | $128.09 | $127.98 | `+0.08%` | $1,572,831 | Active | `GREEN_FAIR_CONSENSUS` |

---

## Adversarial Weekend Squeeze Benchmark (`HIMS` `$28 -> $132`)

Replaying a `$50,000` scheduled AI buyer batch (`5 x $10,000` slices) + `10,000` cornered collateral shares (`75%` LLTV) across the 37.7h weekend freeze:

| Metric | Unprotected (`0.30%` Static Pool) | EquityGuard (`VolumeFeeHook` + Cross-Chain Reroute) |
| --- | --- | --- |
| **AI Buyer Dislocation Overpayment** | `$14,292.13` lost | **`$17.74`** (`$14,274.39` saved via cross-chain reroute) |
| **LP Fee Revenue Taxed from Squeeze Flow** | `$1,080.00` | **`$28,382.35`** (`10.0%` emergency weekend surge fee) |
| **Unbacked Lending Borrow Exposure** | `$990,000.00` (at `$132` spot) | **`$211,875.00`** (`$778,125.00` bad-debt capacity prevented) |
| **Prefix-Truncation Causal Invariance** | — | **`max_abs_diff = 0.00e+00` (`< 1e-15` zero lookahead)** |

---

## Quick Start

### 1. Install & Run Automated Verification

```bash
git clone https://github.com/wuhuplus-svg/equity-guard-mcp.git
cd equity-guard-mcp
pip install -e ".[dev]"

# Run 7 unit, honeypot-resistance & <1e-15 zero-lookahead causal tests
pytest -v

# Pull live multi-chain quotes into local DuckDB and run full terminal demo
equity-guard-mcp --demo
```

### 2. Connect to Claude Desktop / Cursor / AI Agent Frameworks

```json
{
  "mcpServers": {
    "equity-guard": {
      "command": "equity-guard-mcp"
    }
  }
}
```

Or run over Streamable HTTP for multi-agent gateways:

```bash
equity-guard-mcp --streamable-http --host 127.0.0.1 --port 8088
```

---

## MCP Tool Reference (6 Non-Custodial Tools)

| Tool | Purpose |
| --- | --- |
| `check_equity_trade_safety(symbol, target_chain, side, amount_usd)` | Pre-trade red/green gate for AI agents; blocks cornered or zero-volume pools and outputs deepest fair-chain reroute. |
| `get_cross_chain_book(symbol)` | Full multi-chain price, TVL, consensus fair value, and dislocation matrix across Base, Robinhood Chain, Solana, Ethereum, BNB, and Hyperliquid. |
| `scan_weekend_dislocations(min_dislocation_pct)` | Sub-50ms DuckDB scan surfacing all cross-chain tokenized equity anomalies above threshold. |
| `recommend_pool_and_lending_defense(symbol, target_chain, ...)` | Outputs bit-exact `VolumeFeeHook.sol` (`setFeeBounds`, `setMarketContext`) calldata values and lending collateral LTV circuit-breaker marks. |
| `simulate_squeeze_backtest(scenario)` | Reproducible `hims_weekend_squeeze` and `nvda_global_weekend_news` control simulations with `< 1e-15` causal audit. |
| `get_us_market_session()` | Real-time NYSE/Nasdaq session state (`REGULAR`, `PRE_POST`, `OVERNIGHT`, `WEEKEND`) and 37.7h oracle-freeze indicator. |

## Security & Non-Custodial Guarantee

- **Zero Private Keys**: Read-only analytical MCP server and local DuckDB store; never requests, accepts, or transmits wallet keys or seed phrases.
- **Open Public Good**: MIT-licensed infrastructure designed for open ecosystem integration across Uniswap v4, Base, Arbitrum, and Morpho curators.
