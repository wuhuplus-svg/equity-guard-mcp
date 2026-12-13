"""EquityGuard FastMCP Server & CLI Demo Runner.

Exposes 7 deterministic, non-custodial MCP tools powered by CoinGecko API,
Solana Mainnet SPL Token-2022 RPC inspection, and local sub-50ms DuckDB storage.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from fastmcp import FastMCP

from .coingecko_solana import (
    CANONICAL_SOLANA_XSTOCK_MINTS,
    COINGECKO_ATTRIBUTION,
    fetch_coingecko_solana_pools,
    fetch_coingecko_tokenized_stocks,
    inspect_solana_mint_onchain,
)
from .db import latest_snapshot_id, load_latest_quotes_for_symbol, query_rows
from .detector import analyze_cross_chain_quotes
from .hook_sim import EMERGENCY_MAX_FEE_PIPS, quote_volume_fee_pips, run_squeeze_backtest
from .ingest import (
    DEFAULT_SYMBOLS,
    fetch_hyperliquid_equity_mids,
    fetch_live_quotes_for_symbol,
    ingest_live_snapshot,
)
from .session import classify_us_equity_session

mcp = FastMCP(
    "equity-guard-mcp",
    version="0.2.0",
    instructions=(
        "Solana & cross-chain tokenized US equity manipulation, fake-TVL, and weekend oracle-freeze "
        "guardrail MCP server powered by CoinGecko API + Solana Mainnet Token-2022 RPC + local DuckDB. "
        "Before buying, selling, or lending against any tokenized stock (NVDAx, TSLAx, AAPLx, COINx, "
        "MSTRx, HIMS, GOOGL, AMZN, META), call `audit_solana_tokenized_stock` or `check_equity_trade_safety`."
    ),
)


def _with_attribution(markdown_body: str) -> str:
    return f"{markdown_body}\n\n---\n*{COINGECKO_ATTRIBUTION}*"


def _get_or_fetch_quotes(symbol: str):
    sym = symbol.strip().upper()
    quotes = load_latest_quotes_for_symbol(sym)
    if quotes:
        return quotes
    hl = fetch_hyperliquid_equity_mids((sym,))
    cg = fetch_coingecko_tokenized_stocks((sym,))
    return fetch_live_quotes_for_symbol(sym, hl, cg, min_tvl_usd=2_000.0)


@mcp.tool()
def audit_solana_tokenized_stock(
    symbol: str = "NVDA",
    trade_amount_usd: float = 5_000.0,
) -> str:
    """Solana-first due diligence & trade guardrail: compares Solana DEX pools (Raydium/Orca/Meteora) against CoinGecko tokenized-stock benchmarks and verifies the Solana Token-2022 RWA mint on-chain via Solana Mainnet RPC."""
    sym = symbol.strip().upper()
    sess = classify_us_equity_session()

    cg_map = fetch_coingecko_tokenized_stocks((sym,))
    cg_list = cg_map.get(sym) or []
    sol_pools, mint_map = fetch_coingecko_solana_pools(sym, min_tvl_usd=1_000.0)
    all_quotes = _get_or_fetch_quotes(sym)

    lines = [
        f"## Solana Tokenized-Stock Guardrail & CoinGecko Audit: `{sym}`",
        f"- **US Equity Session**: `{sess.session_name}` (`{sess.oracle_freeze_risk}`)",
    ]

    if cg_list:
        top = max(cg_list, key=lambda x: x.market_cap_usd)
        lines.append(
            f"- **CoinGecko Global Tokenized-Stock Benchmark (`{top.coingecko_id}`)**: "
            f"**${top.price_usd:,.2f}** (Market Cap `${top.market_cap_usd:,.0f}`, "
            f"24h Vol `${top.volume_24h_usd:,.0f}`, 24h Change `{top.change_24h_pct:+.2f}%`)"
        )
    else:
        top = None
        lines.append(f"- **CoinGecko Tokenized-Stock Category Entry**: `Not listed in top-100 category`")

    cons = analyze_cross_chain_quotes(sym, all_quotes) if all_quotes else None
    if cons:
        lines.append(
            f"- **Multi-Chain Consensus Fair Value**: **${cons.consensus_price_usd:,.2f}** "
            f"(across `{cons.independent_chain_count}` independent venues)"
        )

    # On-chain Solana Mainnet RPC Token-2022 Mint Verification
    if not sol_pools and all_quotes:
        sol_pools = [q for q in all_quotes if q.chain.lower() == "solana"]
    primary_mint = next(iter(mint_map.values()), None) or CANONICAL_SOLANA_XSTOCK_MINTS.get(sym)
    if primary_mint:
        audit = inspect_solana_mint_onchain(primary_mint)
        lines.extend(
            [
                "",
                "### 1. Solana Mainnet On-Chain Mint Security (`getAccountInfo` JSON-RPC)",
                f"- **SPL Mint Address**: `{audit.mint_address}`",
                f"- **Owner Program**: `{audit.owner_program}` (`Token-2022 = {audit.is_token_2022}`)",
                f"- **On-Chain Supply & Decimals**: `{audit.ui_supply:,.2f}` shares (`{audit.decimals}` decimals)",
                f"- **Token-2022 Extensions**: `{', '.join(audit.extensions) if audit.extensions else 'None'}`",
                f"- **Mint Security Verdict**: **{audit.verdict}** — {audit.explanation}",
            ]
        )

    if sol_pools:
        ref_px = (
            cons.consensus_price_usd
            if cons
            else (top.price_usd if top else sol_pools[0].price_usd)
        )
        lines.extend(
            [
                "",
                f"### 2. Solana DEX Execution & Slippage Check (`${trade_amount_usd:,.0f}` order)",
                "| Solana DEX | Pair | Pool Price | vs CoinGecko/Consensus | Reserve TVL | 24h Vol | Est. Impact | Guard Verdict |",
                "| --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for p in sol_pools:
            gap_pct = (p.price_usd - ref_px) / ref_px * 100.0
            est_impact_pct = (trade_amount_usd / max(p.liquidity_usd, 1.0)) * 100.0
            if (p.volume_24h_usd or 0.0) < 25.0 and p.liquidity_usd >= 50_000:
                verdict = "BLOCK_FROZEN_POOL"
            elif abs(gap_pct) >= 5.0:
                verdict = "BLOCK_DISLOCATION_SQUEEZE"
            elif abs(gap_pct) >= 1.5 or est_impact_pct >= 2.0:
                verdict = "WARN_WIDE_SPREAD_OR_THIN"
            else:
                verdict = "ALLOW_SOLANA_SWAP"
            lines.append(
                f"| `{p.venue}` | `{p.pair_label}` | ${p.price_usd:,.2f} | `{gap_pct:+.2f}%` | "
                f"${p.liquidity_usd:,.0f} | ${(p.volume_24h_usd or 0.0):,.0f} | "
                f"`~{est_impact_pct:.2f}%` | **{verdict}** |"
            )
    else:
        lines.append("\nNo Solana DEX pools >= $1,000 reserve found via CoinGecko Onchain search.")

    return _with_attribution("\n".join(lines))


@mcp.tool()
def get_us_market_session() -> str:
    """Return current NYSE/Nasdaq trading session, Chainlink 37.7h weekend freeze status, and hook multiplier."""
    info = classify_us_equity_session()
    body = (
        f"## US Equity Market Session Clock\n\n"
        f"- **UTC Timestamp**: `{info.utc_iso}`\n"
        f"- **New York Time**: `{info.et_iso}`\n"
        f"- **Session**: **{info.session_name}** (`VolumeFeeHook.Session.{info.session_name.title()} = {info.hook_session_enum}`)\n"
        f"- **TradFi Redemption Arbitrage Active**: `{info.tradfi_arb_open}`\n"
        f"- **Oracle Freeze Risk**: **{info.oracle_freeze_risk}**\n"
        f"- **Off-Hours Base Fee Multiplier**: `{info.hook_fee_multiplier:.2f}x`\n"
        f"- **Risk Note**: {info.explanation}"
    )
    return _with_attribution(body)


@mcp.tool()
def get_cross_chain_book(symbol: str = "NVDA") -> str:
    """Compare a tokenized stock's price and liquidity across CoinGecko, Solana, Robinhood Chain, Base, Ethereum, BNB, and Hyperliquid to expose single-chain manipulation."""
    sym = symbol.strip().upper()
    quotes = _get_or_fetch_quotes(sym)
    if not quotes:
        return _with_attribution(f"No multi-chain quotes found for `{sym}`. Run `refresh_live_snapshot` first.")

    cons = analyze_cross_chain_quotes(sym, quotes, friday_close_usd=None)
    sess = classify_us_equity_session()

    lines = [
        f"## Cross-Chain Tokenized Equity Radar: `{cons.symbol}`",
        f"- **US Session**: `{sess.session_name}` (`{sess.oracle_freeze_risk}`)",
        f"- **Multi-Chain & CoinGecko Consensus Fair Price**: **${cons.consensus_price_usd:,.2f}** "
        f"(across `{cons.independent_chain_count}` independent sources; `{cons.healthy_chain_count}` aligned)",
        f"- **24/7 Perp Reference (`xyz:{cons.symbol}`)**: "
        + (f"`${cons.perp_reference_usd:,.2f}`" if cons.perp_reference_usd else "`N/A`"),
        f"- **Global Regime**: **{cons.global_regime}**",
    ]
    if cons.best_buy_venue:
        b = cons.best_buy_venue
        lines.append(
            f"- **Safest Deep Buy Venue**: `{b.chain}:{b.venue}` (`{b.pair_label}`) at "
            f"**${b.price_usd:,.2f}** (`${b.liquidity_usd:,.0f}` TVL)"
        )

    lines.extend(
        [
            "",
            "| Source / Chain | Venue | Pair | Price (USD) | vs Consensus | Liquidity (USD) | Status | AI Buy Guard |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for d in cons.diagnoses:
        q = d.quote
        lines.append(
            f"| `{q.chain}` | `{q.venue}` | `{q.pair_label}` | ${q.price_usd:,.2f} | "
            f"`{d.dislocation_pct:+.2f}%` | ${q.liquidity_usd:,.0f} | **{d.status}** | `{d.agent_buy_action}` |"
        )
    return _with_attribution("\n".join(lines))


@mcp.tool()
def check_equity_trade_safety(
    symbol: str,
    target_chain: str = "solana",
    side: str = "BUY",
    amount_usd: float = 10_000.0,
) -> str:
    """Pre-trade guardrail for AI agents: checks if a stock token on `target_chain` (default `solana`) deviates from CoinGecko & cross-chain consensus, blocks toxic execution, and suggests the optimal fair venue."""
    sym = symbol.strip().upper()
    ch = target_chain.strip().lower()
    side_up = side.strip().upper()
    quotes = _get_or_fetch_quotes(sym)
    if not quotes:
        return _with_attribution(f"No quotes available for `{sym}`.")

    cons = analyze_cross_chain_quotes(sym, quotes)
    chain_diags = [d for d in cons.diagnoses if d.quote.chain.lower() == ch]
    if not chain_diags:
        avail = sorted({d.quote.chain for d in cons.diagnoses})
        return _with_attribution(
            f"Chain `{ch}` has no tracked `{sym}` pool >= $2k TVL. "
            f"Available sources: `{', '.join(avail)}`. Consensus price: **${cons.consensus_price_usd:,.2f}**."
        )

    primary = chain_diags[0]
    action = primary.agent_buy_action if side_up == "BUY" else primary.agent_sell_action
    reroute = cons.best_buy_venue if side_up == "BUY" else cons.best_sell_venue

    est_loss_usd = 0.0
    if side_up == "BUY" and primary.quote.price_usd > cons.consensus_price_usd:
        est_loss_usd = amount_usd * (1.0 - cons.consensus_price_usd / primary.quote.price_usd)
    elif side_up == "SELL" and primary.quote.price_usd < cons.consensus_price_usd:
        est_loss_usd = amount_usd * (1.0 - primary.quote.price_usd / cons.consensus_price_usd)

    lines = [
        f"## AI Agent Pre-Trade Safety Gate: `{side_up}` ${amount_usd:,.0f} `{sym}` on `{ch}`",
        f"- **Decision**: **{action}**",
        f"- **Venue Status**: `{primary.status}` (`{primary.quote.venue}` `{primary.quote.pair_label}`)",
        f"- **Target Venue Price**: `${primary.quote.price_usd:,.2f}` vs **Consensus `${cons.consensus_price_usd:,.2f}`** (`{primary.dislocation_pct:+.2f}%`)",
        f"- **Target Pool Liquidity**: `${primary.quote.liquidity_usd:,.0f}`",
        f"- **Estimated Dislocation Overpayment / Haircut Avoided**: **${est_loss_usd:,.2f}**",
    ]
    if reroute and reroute.pool_address != primary.quote.pool_address:
        lines.append(
            f"- **Recommended Fair Reroute**: `{reroute.chain}:{reroute.venue}` (`{reroute.pair_label}`) "
            f"at **${reroute.price_usd:,.2f}** (`${reroute.liquidity_usd:,.0f}` TVL)"
        )
    lines.append(f"- **Explanation**: {primary.reason}")
    return _with_attribution("\n".join(lines))


@mcp.tool()
def recommend_pool_and_lending_defense(
    symbol: str,
    target_chain: str = "solana",
    current_hour_volume_usd: float = 85_000.0,
    weekday_baseline_volume_usd: float = 20_000.0,
) -> str:
    """Signal 2 (Defensive Guardrail — Zero Naked Shorting): computes dynamic-fee surge parameters and lending collateral circuit-breaker actions."""
    sym = symbol.strip().upper()
    ch = target_chain.strip().lower()
    sess = classify_us_equity_session()
    quotes = _get_or_fetch_quotes(sym)
    if not quotes:
        return _with_attribution(f"No quotes available for `{sym}`.")

    cons = analyze_cross_chain_quotes(sym, quotes)
    chain_diags = [d for d in cons.diagnoses if d.quote.chain.lower() == ch]
    diag = chain_diags[0] if chain_diags else cons.diagnoses[0]

    is_pump = diag.status == "RED_SINGLE_CHAIN_PUMP_SQUEEZE"
    max_fee_pips = EMERGENCY_MAX_FEE_PIPS if is_pump else 10_000
    peer_fee_pips = max(15_000, int(round(diag.recommended_hook_fee_bps * 100))) if is_pump else 3_000

    quoted_pips = quote_volume_fee_pips(
        hour_volume_usd=current_hour_volume_usd,
        baseline_hourly_volume_usd=weekday_baseline_volume_usd,
        peer_fee_pips=peer_fee_pips,
        session=sess.session,
        min_fee_pips=500,
        max_fee_pips=max_fee_pips,
    )

    payload: dict[str, Any] = {
        "symbol": sym,
        "target_chain": diag.quote.chain,
        "status": diag.status,
        "consensus_price_usd": cons.consensus_price_usd,
        "spot_price_usd": diag.quote.price_usd,
        "dislocation_pct": diag.dislocation_pct,
        "attribution": COINGECKO_ATTRIBUTION,
        "dynamic_lp_fee_defense": {
            "contract": "VolumeFeeHook.sol",
            "session_enum": int(sess.session),
            "session_name": sess.session_name,
            "setFeeBounds": {"minFee_pips": 500, "maxFee_pips": max_fee_pips},
            "setMarketContext": {
                "baselineHourlyVolume_usd": weekday_baseline_volume_usd,
                "peerAvgFee_pips": peer_fee_pips,
                "session": int(sess.session),
            },
            "resulting_dynamic_fee_pips": quoted_pips,
            "resulting_dynamic_fee_pct": round(quoted_pips / 10_000.0, 4),
        },
        "lending_vault_circuit_breaker": {
            "action": diag.lending_oracle_action,
            "safe_collateral_mark_usd": min(diag.quote.price_usd, cons.consensus_price_usd),
            "rationale": (
                "Prevents corner-pump attacker from borrowing stablecoins against artificially inflated "
                "weekend single-chain spot prints while refusing risky naked shorting."
            ),
        },
    }
    return _with_attribution("```json\n" + json.dumps(payload, indent=2) + "\n```")


@mcp.tool()
def scan_weekend_dislocations(min_dislocation_pct: float = 1.5) -> str:
    """Scan the local DuckDB snapshot for all cross-chain tokenized equity pools exceeding `min_dislocation_pct` vs CoinGecko & multi-chain consensus."""
    snap = latest_snapshot_id()
    if not snap:
        ingest_live_snapshot()
        snap = latest_snapshot_id()

    rows = query_rows(
        """
        SELECT symbol, chain, venue, pair_label, price_usd, consensus_price_usd,
               dislocation_pct, liquidity_usd, status, agent_buy_action, recommended_hook_fee_bps
        FROM equity_venue_quotes
        WHERE snapshot_id = ? AND ABS(dislocation_pct) >= ?
        ORDER BY ABS(dislocation_pct) DESC
        """,
        (snap, float(min_dislocation_pct)),
    )
    if not rows:
        return _with_attribution(
            f"Snapshot `{snap}`: No venues exceed `±{min_dislocation_pct:.2f}%` vs CoinGecko/cross-chain consensus."
        )

    lines = [
        f"## Cross-Chain Dislocation & Manipulation Alerts (Snapshot `{snap}`)",
        "",
        "| Stock | Chain | Venue | Pair | Spot | Consensus | Dislocation | TVL | Alert Status | Hook Fee |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        lines.append(
            f"| `{r['symbol']}` | `{r['chain']}` | `{r['venue']}` | `{r['pair_label']}` | "
            f"${r['price_usd']:,.2f} | ${r['consensus_price_usd']:,.2f} | "
            f"**{r['dislocation_pct']:+.2f}%** | ${r['liquidity_usd']:,.0f} | "
            f"`{r['status']}` | `{r['recommended_hook_fee_bps']:.0f} bps` |"
        )
    return _with_attribution("\n".join(lines))


@mcp.tool()
def simulate_squeeze_backtest(scenario: str = "hims_weekend_squeeze") -> str:
    """Run causal (<1e-15 zero-lookahead) backtest of the HIMS $28->$132 weekend squeeze or global macro control scenario."""
    rep = run_squeeze_backtest(scenario)
    lines = [
        f"## Adversarial Weekend Squeeze Backtest: `{rep.scenario}`",
        f"> {rep.description}",
        "",
        f"- **AI Buyer Overpayment Saved (Reroute vs Naive Single-Chain)**: **${rep.agent_capital_saved_usd:,.2f}** "
        f"(Naive loss `${rep.naive_agent_total_overpay_usd:,.2f}` -> Guarded `${rep.guarded_agent_total_overpay_usd:,.2f}`)",
        f"- **LP Toxic-Flow Fee Tax Collected from Attacker**: **${rep.lp_fee_revenue_guarded_usd:,.2f}** "
        f"(vs `${rep.lp_fee_revenue_fixed_usd:,.2f}` on 0.30% static pool)",
        f"- **Unbacked Lending Bad-Debt Exposure Prevented (75% LLTV, 10k shares)**: **${rep.max_unbacked_lending_debt_prevented_usd:,.2f}**",
        f"- **Causal Prefix-Truncation Verification (`< 1e-15` zero-lookahead)**: `max_abs_diff = {rep.zero_lookahead_max_diff:.2e}` ✅",
        "",
        "| Step | Window | Target Spot | Consensus | Dislocation | Static Fee | Guard Hook Fee | Naive Buy Loss | Guarded Loss |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for s in rep.steps:
        lines.append(
            f"| {s.hour_index} | {s.label} | ${s.target_price_usd:,.2f} | ${s.consensus_price_usd:,.2f} | "
            f"`{s.dislocation_pct:+.1f}%` | `{s.fixed_fee_bps:.0f} bps` | **{s.equity_guard_fee_bps:.0f} bps** | "
            f"${s.naive_agent_overpay_usd:,.2f} | **${s.guarded_agent_overpay_usd:,.2f}** |"
        )
    return _with_attribution("\n".join(lines))


@mcp.tool()
def refresh_live_snapshot() -> str:
    """Pull fresh live quotes across CoinGecko API, Solana DEX pools, Hyperliquid 24/7 perps, and EVM DEX pools into local DuckDB."""
    summary = ingest_live_snapshot(DEFAULT_SYMBOLS)
    summary["attribution"] = COINGECKO_ATTRIBUTION
    return _with_attribution("```json\n" + json.dumps(summary, indent=2) + "\n```")


def run_cli_demo() -> None:
    print("=== [1/5] Pulling Live CoinGecko + Solana + Multi-Chain Snapshot into DuckDB ===")
    summary = ingest_live_snapshot(DEFAULT_SYMBOLS)
    summary["attribution"] = COINGECKO_ATTRIBUTION
    print(json.dumps(summary, indent=2))
    print("\n=== [2/5] Solana Token-2022 On-Chain Mint & CoinGecko Parity Audit (NVDAx) ===")
    print(audit_solana_tokenized_stock("NVDA", 5_000.0))
    print("\n=== [3/5] US Market Session & 37.7h Oracle Freeze Clock ===")
    print(get_us_market_session())
    print("\n=== [4/5] Live Cross-Chain Dislocation & Fake-TVL Traps (>= 1.5%) ===")
    print(scan_weekend_dislocations(1.5))
    print("\n=== [5/5] Historical HIMS ($28 -> $132) Weekend Squeeze Protection Backtest ===")
    print(simulate_squeeze_backtest("hims_weekend_squeeze"))


def main() -> None:
    parser = argparse.ArgumentParser(description="EquityGuard MCP: CoinGecko + Solana tokenized equity guardrail")
    parser.add_argument("--streamable-http", action="store_true", help="Run MCP server over Streamable HTTP")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind host")
    parser.add_argument("--port", type=int, default=8088, help="HTTP bind port")
    parser.add_argument("--ingest", action="store_true", help="Ingest live CoinGecko + multi-chain snapshot and exit")
    parser.add_argument("--demo", action="store_true", help="Run full live CoinGecko + Solana + backtest demo")

    args = parser.parse_args()
    if args.ingest:
        res = ingest_live_snapshot(DEFAULT_SYMBOLS)
        res["attribution"] = COINGECKO_ATTRIBUTION
        print(json.dumps(res, indent=2))
        return
    if args.demo:
        run_cli_demo()
        return
    if args.streamable_http:
        mcp.run(transport="streamable-http", host=args.host, port=args.port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
