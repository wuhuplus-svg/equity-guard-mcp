"""Bit-exact VolumeFeeHook.sol simulator and causal weekend squeeze backtester.

Mirrors the integer fee math in `VolumeFeeHook.sol` (pips = 1e-6, i.e. 100 pips = 1 bps = 0.01%):
  ratio = clamp((hourVol * 1e6) // baselineHourlyVolume, 0.25e6, 4.0e6)
  raw   = max(minFee, (peerFee * ratio) // 1e6)
  fee   = min(maxFee, (raw * sessionMultBps) // 100)

And evaluates three protection layers side-by-side under historical weekend dislocations:
  1. Unprotected Fixed-Fee Pool (3,000 pips = 0.30%) + Single-Chain Naive AI Agent
  2. Session-Aware VolumeFeeHook Only (2.0x Weekend Multiplier, 10,000 pips = 1.00% cap)
  3. EquityGuard Cross-Chain Consensus + Emergency Hook Surge (up to 100,000 pips = 10.00%) + Lending Clamp
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .detector import VenueQuote, analyze_cross_chain_quotes
from .session import MarketSession, SESSION_MULTIPLIER_BPS

DEFAULT_MIN_FEE_PIPS = 500        # 0.05% (5 bps)
DEFAULT_MAX_FEE_PIPS = 10_000     # 1.00% (100 bps)
EMERGENCY_MAX_FEE_PIPS = 100_000  # 10.00% (1,000 bps) under confirmed single-chain squeeze
MAX_LP_FEE_PIPS = 1_000_000       # 100% protocol ceiling


def quote_volume_fee_pips(
    hour_volume_usd: float,
    baseline_hourly_volume_usd: float,
    peer_fee_pips: int = 3_000,
    session: MarketSession = MarketSession.WEEKEND,
    min_fee_pips: int = DEFAULT_MIN_FEE_PIPS,
    max_fee_pips: int = DEFAULT_MAX_FEE_PIPS,
    context_stale: bool = False,
) -> int:
    """Bit-exact integer port of VolumeFeeHook._quoteFeeView + _withSession."""
    if min_fee_pips > max_fee_pips or max_fee_pips > MAX_LP_FEE_PIPS:
        raise ValueError("Invalid fee bounds")

    mult_pct = SESSION_MULTIPLIER_BPS[session]

    if context_stale or baseline_hourly_volume_usd <= 0 or peer_fee_pips <= 0:
        scaled = (min_fee_pips * mult_pct) // 100
        return min(max_fee_pips, scaled)

    # Scale USD volumes to integer cents to match Solidity uint256 integer division
    hv_int = max(0, int(round(hour_volume_usd * 100)))
    bv_int = max(1, int(round(baseline_hourly_volume_usd * 100)))

    ratio = (hv_int * 1_000_000) // bv_int
    if ratio < 250_000:
        ratio = 250_000
    if ratio > 4_000_000:
        ratio = 4_000_000

    raw = (peer_fee_pips * ratio) // 1_000_000
    fee = max(min_fee_pips, raw)
    scaled = (fee * mult_pct) // 100
    return int(min(max_fee_pips, scaled))


@dataclass(frozen=True)
class ReplayStep:
    hour_index: int
    label: str
    session: MarketSession
    target_chain: str
    target_price_usd: float
    peer_prices_usd: dict[str, float]
    target_hour_volume_usd: float
    weekday_baseline_volume_usd: float
    agent_intended_buy_usd: float
    attacker_collateral_tokens: float = 10_000.0


@dataclass(frozen=True)
class StepEvaluation:
    hour_index: int
    label: str
    target_price_usd: float
    consensus_price_usd: float
    dislocation_pct: float
    status: str
    fixed_fee_bps: float
    session_hook_fee_bps: float
    equity_guard_fee_bps: float
    naive_agent_overpay_usd: float
    guarded_agent_overpay_usd: float
    attacker_wash_tax_fixed_usd: float
    attacker_wash_tax_guarded_usd: float
    naive_lending_max_borrow_usd: float
    guarded_lending_max_borrow_usd: float


@dataclass(frozen=True)
class BacktestReport:
    scenario: str
    description: str
    steps: list[StepEvaluation]
    naive_agent_total_overpay_usd: float
    guarded_agent_total_overpay_usd: float
    agent_capital_saved_usd: float
    lp_fee_revenue_fixed_usd: float
    lp_fee_revenue_guarded_usd: float
    max_unbacked_lending_debt_prevented_usd: float
    zero_lookahead_max_diff: float


def _evaluate_prefix_causally(
    symbol: str,
    friday_close_usd: float,
    steps: Sequence[ReplayStep],
    lltv: float = 0.75,
) -> list[StepEvaluation]:
    """Evaluate steps 0..t strictly using observations available at step i (zero lookahead)."""
    out: list[StepEvaluation] = []
    for step in steps:
        quotes: list[VenueQuote] = [
            VenueQuote(
                symbol=symbol,
                raw_symbol=symbol,
                chain=step.target_chain,
                venue="uniswap-v4",
                pair_label=f"{symbol}/USDG",
                pool_address=f"{step.target_chain}:target",
                price_usd=step.target_price_usd,
                liquidity_usd=95_000.0,
            )
        ]
        for ch, px in step.peer_prices_usd.items():
            quotes.append(
                VenueQuote(
                    symbol=symbol,
                    raw_symbol=f"{symbol}_{ch}",
                    chain=ch,
                    venue="reference-dex",
                    pair_label=f"{symbol}/USDC",
                    pool_address=f"{ch}:ref",
                    price_usd=px,
                    liquidity_usd=450_000.0,
                    is_24_7_reference=(ch == "hyperliquid"),
                )
            )

        cons = analyze_cross_chain_quotes(
            symbol=symbol,
            quotes=quotes,
            friday_close_usd=friday_close_usd,
        )
        target_diag = next(d for d in cons.diagnoses if d.quote.chain == step.target_chain)

        fixed_bps = 30.0  # Standard 0.30% static tier
        session_hook_pips = quote_volume_fee_pips(
            hour_volume_usd=step.target_hour_volume_usd,
            baseline_hourly_volume_usd=step.weekday_baseline_volume_usd,
            peer_fee_pips=3_000,
            session=step.session,
            min_fee_pips=DEFAULT_MIN_FEE_PIPS,
            max_fee_pips=DEFAULT_MAX_FEE_PIPS,
        )
        session_hook_bps = session_hook_pips / 100.0

        # Under EquityGuard: if cross-chain consensus flags RED_SINGLE_CHAIN_PUMP_SQUEEZE,
        # keeper raises maxFee ceiling to 10% (100,000 pips) and sets surge peer anchor.
        if target_diag.status == "RED_SINGLE_CHAIN_PUMP_SQUEEZE":
            surge_peer_pips = max(15_000, int(round(target_diag.recommended_hook_fee_bps * 100)))
            eg_pips = quote_volume_fee_pips(
                hour_volume_usd=step.target_hour_volume_usd,
                baseline_hourly_volume_usd=step.weekday_baseline_volume_usd,
                peer_fee_pips=surge_peer_pips,
                session=step.session,
                min_fee_pips=DEFAULT_MIN_FEE_PIPS,
                max_fee_pips=EMERGENCY_MAX_FEE_PIPS,
            )
        else:
            eg_pips = session_hook_pips
        eg_bps = eg_pips / 100.0

        # Buyer AI agent execution loss relative to true consensus value
        fair_px = cons.consensus_price_usd
        naive_tokens = step.agent_intended_buy_usd / step.target_price_usd
        naive_fair_val = naive_tokens * fair_px
        naive_overpay = max(0.0, step.agent_intended_buy_usd - naive_fair_val)

        if target_diag.agent_buy_action == "BLOCK_BUY_AND_REROUTE" and cons.best_buy_venue:
            reroute_px = cons.best_buy_venue.price_usd
            guarded_tokens = step.agent_intended_buy_usd / reroute_px
            guarded_overpay = max(0.0, step.agent_intended_buy_usd - guarded_tokens * fair_px)
        else:
            guarded_overpay = naive_overpay

        # Fee tax collected by LPs on attacker's pump volume
        tax_fixed = step.target_hour_volume_usd * (fixed_bps / 10_000.0)
        tax_guarded = step.target_hour_volume_usd * (eg_bps / 10_000.0)

        # Lending collateral valuation (e.g. 75% LLTV vault): naive spot vs consensus-clamped
        naive_borrow = step.attacker_collateral_tokens * step.target_price_usd * lltv
        if target_diag.lending_oracle_action.startswith("FREEZE_NEW_BORROWS"):
            guarded_borrow = step.attacker_collateral_tokens * min(step.target_price_usd, fair_px) * lltv
        else:
            guarded_borrow = naive_borrow

        out.append(
            StepEvaluation(
                hour_index=step.hour_index,
                label=step.label,
                target_price_usd=step.target_price_usd,
                consensus_price_usd=fair_px,
                dislocation_pct=target_diag.dislocation_pct,
                status=target_diag.status,
                fixed_fee_bps=fixed_bps,
                session_hook_fee_bps=session_hook_bps,
                equity_guard_fee_bps=eg_bps,
                naive_agent_overpay_usd=round(naive_overpay, 2),
                guarded_agent_overpay_usd=round(guarded_overpay, 2),
                attacker_wash_tax_fixed_usd=round(tax_fixed, 2),
                attacker_wash_tax_guarded_usd=round(tax_guarded, 2),
                naive_lending_max_borrow_usd=round(naive_borrow, 2),
                guarded_lending_max_borrow_usd=round(guarded_borrow, 2),
            )
        )
    return out


def verify_zero_lookahead_causality(
    symbol: str,
    friday_close_usd: float,
    steps: Sequence[ReplayStep],
) -> float:
    """Prefix-truncation test: prove evaluations at t=0..k are invariant to future steps k+1..T."""
    full = _evaluate_prefix_causally(symbol, friday_close_usd, steps)
    max_diff = 0.0
    for k in range(1, len(steps)):
        partial = _evaluate_prefix_causally(symbol, friday_close_usd, steps[:k])
        for a, b in zip(partial, full[:k]):
            diff = max(
                abs(a.consensus_price_usd - b.consensus_price_usd),
                abs(a.dislocation_pct - b.dislocation_pct),
                abs(a.equity_guard_fee_bps - b.equity_guard_fee_bps),
                abs(a.guarded_agent_overpay_usd - b.guarded_agent_overpay_usd),
            )
            if diff > max_diff:
                max_diff = diff
    return max_diff


def build_scenario(name: str = "hims_weekend_squeeze") -> tuple[str, str, float, list[ReplayStep]]:
    """Return canonical weekend stress scenarios."""
    key = name.strip().lower()
    if key in ("hims", "hims_weekend_squeeze"):
        desc = (
            "Robinhood Chain HIMS 37.7h Weekend Oracle-Freeze Squeeze (Uniswap Gov #26297): "
            "NYSE closed Friday at $28.00; ~42% of thin single-chain float cornered and pushed to "
            "$132.00 (+371%) while Solana, Base, Ethereum, and Hyperliquid 24/7 perps stayed at ~$28.15."
        )
        steps = [
            ReplayStep(
                0, "Fri 15:30 ET (NYSE RTH Close)", MarketSession.REGULAR, "robinhood",
                28.02, {"solana": 28.01, "base": 28.00, "ethereum": 28.03, "hyperliquid": 28.00},
                18_000.0, 20_000.0, 10_000.0,
            ),
            ReplayStep(
                1, "Sat 04:00 ET (Float Corner Starts +14%)", MarketSession.WEEKEND, "robinhood",
                32.10, {"solana": 28.08, "base": 28.05, "ethereum": 28.10, "hyperliquid": 28.12},
                45_000.0, 20_000.0, 10_000.0,
            ),
            ReplayStep(
                2, "Sat 16:00 ET (Momentum Bot Bait +107%)", MarketSession.WEEKEND, "robinhood",
                58.40, {"solana": 28.15, "base": 28.10, "ethereum": 28.12, "hyperliquid": 28.18},
                92_000.0, 20_000.0, 10_000.0,
            ),
            ReplayStep(
                3, "Sun 06:00 ET (Peak Squeeze $132 / +371%)", MarketSession.WEEKEND, "robinhood",
                132.00, {"solana": 28.22, "base": 28.14, "ethereum": 28.19, "hyperliquid": 28.25},
                140_000.0, 20_000.0, 10_000.0,
            ),
            ReplayStep(
                4, "Mon 09:35 ET (NYSE Reopens -> Mean Reversion)", MarketSession.REGULAR, "robinhood",
                28.30, {"solana": 28.26, "base": 28.24, "ethereum": 28.28, "hyperliquid": 28.27},
                65_000.0, 20_000.0, 10_000.0,
            ),
        ]
        return "HIMS", desc, 28.00, steps

    if key in ("global_macro", "nvda_global_weekend_news"):
        desc = (
            "Control Case — Genuine Weekend Macro Repricing (NVDA +4.8% across ALL chains): "
            "Verifies EquityGuard does NOT false-trigger manipulation blocks when Base, Solana, "
            "Robinhood Chain, Ethereum, and Hyperliquid reprice synchronously."
        )
        steps = [
            ReplayStep(
                0, "Fri 16:00 ET (Close)", MarketSession.REGULAR, "robinhood",
                128.00, {"base": 128.02, "solana": 128.05, "ethereum": 127.98, "hyperliquid": 128.00},
                120_000.0, 110_000.0, 10_000.0,
            ),
            ReplayStep(
                1, "Sun 11:00 ET (All Chains +4.8% on News)", MarketSession.WEEKEND, "robinhood",
                134.20, {"base": 134.15, "solana": 134.30, "ethereum": 134.05, "hyperliquid": 134.18},
                190_000.0, 110_000.0, 10_000.0,
            ),
        ]
        return "NVDA", desc, 128.00, steps

    raise ValueError(f"Unknown scenario '{name}'. Supported: 'hims_weekend_squeeze', 'nvda_global_weekend_news'")


def run_squeeze_backtest(scenario: str = "hims_weekend_squeeze") -> BacktestReport:
    sym, desc, fri_close, steps = build_scenario(scenario)
    evals = _evaluate_prefix_causally(sym, fri_close, steps)
    max_diff = verify_zero_lookahead_causality(sym, fri_close, steps)

    naive_over = sum(e.naive_agent_overpay_usd for e in evals)
    guard_over = sum(e.guarded_agent_overpay_usd for e in evals)
    lp_fixed = sum(e.attacker_wash_tax_fixed_usd for e in evals)
    lp_guard = sum(e.attacker_wash_tax_guarded_usd for e in evals)
    debt_prevented = max(
        (e.naive_lending_max_borrow_usd - e.guarded_lending_max_borrow_usd for e in evals),
        default=0.0,
    )

    return BacktestReport(
        scenario=scenario,
        description=desc,
        steps=evals,
        naive_agent_total_overpay_usd=round(naive_over, 2),
        guarded_agent_total_overpay_usd=round(guard_over, 2),
        agent_capital_saved_usd=round(naive_over - guard_over, 2),
        lp_fee_revenue_fixed_usd=round(lp_fixed, 2),
        lp_fee_revenue_guarded_usd=round(lp_guard, 2),
        max_unbacked_lending_debt_prevented_usd=round(debt_prevented, 2),
        zero_lookahead_max_diff=max_diff,
    )
