"""Cross-chain tokenized equity consensus pricing & single-chain manipulation detector.

Core security principles:
1. Canonical ticker normalization rejects spam concatenated meme tokens.
2. Chain-deduplicated weighted median consensus prevents a single cornered or broken
   high-TVL pool (e.g. a $5M one-sided stale WETH pool) from corrupting fair value.
3. Never emits naked short-selling signals; instead produces:
   - Signal 1 (Buyer/Seller AI Agent Guard): BLOCK & REROUTE to deepest fair-priced venue.
   - Signal 2 (Pool & Lending Defense): VolumeFeeHook dynamic fee surge + lending LTV freeze.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Sequence

TRACKED_EQUITIES: tuple[str, ...] = (
    "NVDA",
    "TSLA",
    "AAPL",
    "GOOGL",
    "AMZN",
    "META",
    "MSFT",
    "AMD",
    "AVGO",
    "COIN",
    "MSTR",
    "HOOD",
    "HIMS",
    "SPY",
    "QQQ",
)

# Known legitimate multi-chain wrapped-equity naming conventions:
# - Native ticker on Robinhood Chain / Solana: NVDA, TSLA, HIMS
# - Backed / xStocks on Solana & EVM: NVDAx, TSLAx, AAPLx, bNVDA
# - Base wrapped equities: NVDAc, TSLAc, AAPLc, GOOGLc, wtMSTR
# - Ondo Global Markets on Ethereum & BNB: NVDAon, TSLAon, AAPLon, METAon, AMZNon, GOOGLon
# - BNB Chain wrapped equities: TSLAB, NVDAB
# - Dinari dShares on Arbitrum / Base: NVDA.d, TSLA.d, dNVDA
# - Hyperliquid 24/7 equity perps: xyz:NVDA, xyz:TSLA
KNOWN_PREFIXES: tuple[str, ...] = ("xyz:", "XYZ:", "wt", "WT", "b", "d")
KNOWN_SUFFIXES: tuple[str, ...] = ("on", "ON", "x", "X", "c", "C", ".d", ".D", "B")


@dataclass(frozen=True)
class VenueQuote:
    symbol: str          # Canonical stock symbol, e.g. "NVDA"
    raw_symbol: str      # On-chain token symbol, e.g. "NVDAc", "NVDAx", "NVDAon", "xyz:NVDA"
    chain: str           # e.g. "robinhood", "base", "solana", "ethereum", "arbitrum", "bsc", "hyperliquid"
    venue: str           # e.g. "uniswap", "aerodrome", "raydium", "orca", "hyperliquid-perp"
    pair_label: str      # e.g. "NVDAc/USDC"
    pool_address: str
    price_usd: float
    liquidity_usd: float
    volume_24h_usd: float | None = None
    is_24_7_reference: bool = False


@dataclass(frozen=True)
class VenueDiagnosis:
    quote: VenueQuote
    consensus_price_usd: float
    dislocation_pct: float
    status: str
    agent_buy_action: str
    agent_sell_action: str
    lending_oracle_action: str
    recommended_hook_fee_bps: float
    reason: str


@dataclass(frozen=True)
class CrossChainConsensus:
    symbol: str
    consensus_price_usd: float
    perp_reference_usd: float | None
    friday_close_usd: float | None
    independent_chain_count: int
    healthy_chain_count: int
    global_regime: str
    best_buy_venue: VenueQuote | None
    best_sell_venue: VenueQuote | None
    diagnoses: list[VenueDiagnosis]


def normalize_equity_symbol(raw_symbol: str, allowed: Sequence[str] = TRACKED_EQUITIES) -> str | None:
    """Map an on-chain wrapped equity token symbol strictly to a canonical stock ticker.

    Returns None for spam tokens (e.g. 500-char concatenated ticker strings) or unrelated coins.
    """
    s = (raw_symbol or "").strip()
    if not s or len(s) > 14:
        return None

    allowed_set = {t.upper() for t in allowed}
    up = s.upper()
    if up in allowed_set:
        return up

    # Check prefix forms (xyz:NVDA, wtMSTR, bNVDA, dNVDA)
    for pref in KNOWN_PREFIXES:
        if s.startswith(pref):
            cand = s[len(pref):].upper()
            if cand in allowed_set:
                return cand

    # Check suffix forms (NVDAon, NVDAx, NVDAc, NVDA.d, TSLAB)
    for suf in KNOWN_SUFFIXES:
        if s.endswith(suf):
            cand = s[: -len(suf)].upper()
            if cand in allowed_set:
                return cand

    return None


def is_plausible_equity_price(price_usd: float, anchor_price_usd: float | None) -> bool:
    """Reject counterfeit dust tokens ($0.00003) while keeping real 3x-10x corner squeezes ($28 -> $132)."""
    if price_usd <= 0.50 or price_usd > 50_000:
        return False
    if anchor_price_usd and anchor_price_usd > 0:
        ratio = price_usd / anchor_price_usd
        # Keep up to 15x pumps (e.g., HIMS 4.71x weekend squeeze) and down to 0.15x broken pools,
        # while filtering out 0.00001x fake meme coins reusing the ticker string.
        return 0.15 <= ratio <= 15.0
    return True


def _weighted_median(values_and_weights: list[tuple[float, float]]) -> float:
    """Compute weighted median — robust against single-chain outliers even with huge fake TVL."""
    if not values_and_weights:
        raise ValueError("Cannot compute weighted median of empty sequence")
    sorted_vw = sorted(values_and_weights, key=lambda x: x[0])
    total_w = sum(max(w, 1e-6) for _, w in sorted_vw)
    acc = 0.0
    for val, w in sorted_vw:
        acc += max(w, 1e-6)
        if acc >= total_w / 2.0:
            return val
    return sorted_vw[-1][0]


def analyze_cross_chain_quotes(
    symbol: str,
    quotes: Sequence[VenueQuote],
    friday_close_usd: float | None = None,
    min_fair_tvl_usd: float = 25_000.0,
    warn_dislocation_pct: float = 1.5,
    critical_dislocation_pct: float = 5.0,
) -> CrossChainConsensus:
    """Diagnose multi-chain tokenized equity quotes for single-chain squeezes vs global repricing."""
    sym = symbol.upper()
    valid = [q for q in quotes if q.symbol.upper() == sym and q.price_usd > 0 and q.liquidity_usd >= 500]
    if not valid:
        raise ValueError(f"No valid multi-chain quotes available for {sym}")

    # 1. Separate live tradeable venues from zero-volume fake-TVL honeypot / frozen pools
    def _is_suspect_honeypot_or_frozen(q: VenueQuote) -> bool:
        if q.is_24_7_reference or q.volume_24h_usd is None:
            return False
        return q.liquidity_usd >= 50_000.0 and q.volume_24h_usd < 25.0

    consensus_eligible = [q for q in valid if not _is_suspect_honeypot_or_frozen(q)]
    if not consensus_eligible:
        consensus_eligible = list(valid)

    by_chain: dict[str, list[VenueQuote]] = {}
    perp_ref: float | None = None
    for q in consensus_eligible:
        by_chain.setdefault(q.chain.lower(), []).append(q)
        if q.is_24_7_reference or q.chain.lower() == "hyperliquid":
            perp_ref = q.price_usd

    chain_reps: list[tuple[float, float]] = []
    for ch, pool_list in by_chain.items():
        # Within a single chain, if multiple pools exist, take TVL-weighted median of that chain
        ch_price = _weighted_median([(p.price_usd, min(p.liquidity_usd, 2_500_000.0)) for p in pool_list])
        ch_tvl = sum(p.liquidity_usd for p in pool_list)
        # Cap each chain's voting power at $1.5M so one chain with $10M fake/broken TVL cannot dominate
        weight = min(max(ch_tvl, 5_000.0), 1_500_000.0)
        if ch == "hyperliquid":
            weight = 1_500_000.0  # Deep 24/7 orderbook anchor gets one full chain vote
        chain_reps.append((ch_price, weight))

    consensus_px = _weighted_median(chain_reps)

    # 2. Check whether the entire multi-chain market moved together from Friday close (legitimate macro news)
    chain_medians = [px for px, _ in chain_reps]
    cross_chain_dispersion_pct = (
        (statistics.pstdev(chain_medians) / consensus_px * 100.0) if len(chain_medians) >= 2 else 0.0
    )

    if friday_close_usd and friday_close_usd > 0:
        macro_shift_pct = (consensus_px - friday_close_usd) / friday_close_usd * 100.0
    else:
        macro_shift_pct = 0.0

    # Count how many independent chains sit near the consensus price (within +-2.5%)
    healthy_chains = {
        ch
        for ch, pool_list in by_chain.items()
        if any(abs(p.price_usd - consensus_px) / consensus_px * 100.0 <= 2.5 for p in pool_list)
    }

    diagnoses: list[VenueDiagnosis] = []
    has_single_chain_pump = False
    has_single_chain_dump = False

    for q in sorted(valid, key=lambda x: (-x.liquidity_usd, x.chain)):
        disloc = (q.price_usd - consensus_px) / consensus_px * 100.0
        peer_healthy_count = len(healthy_chains - {q.chain.lower()})

        if _is_suspect_honeypot_or_frozen(q):
            has_single_chain_dump = True
            status = "RED_FAKE_TVL_OR_FROZEN_ZERO_VOL_POOL"
            buy_act = "BLOCK_HONEYPOT_OR_FROZEN_POOL"
            sell_act = "BLOCK_HONEYPOT_OR_FROZEN_POOL"
            lending_act = "BLACKLIST_POOL_FROM_ORACLE_TWAP"
            hook_bps = 1000.0
            reason = (
                f"Fake-TVL honeypot or frozen pool trap: {q.chain}:{q.venue} ({q.pair_label}) reports "
                f"${q.liquidity_usd:,.0f} nominal TVL at ${q.price_usd:,.2f} ({disloc:+.2f}% vs consensus) "
                f"but only ${(q.volume_24h_usd or 0.0):,.2f} 24h volume. Excluded from consensus & AI routing."
            )
        elif disloc >= critical_dislocation_pct and peer_healthy_count >= 1:
            has_single_chain_pump = True
            status = "RED_SINGLE_CHAIN_PUMP_SQUEEZE"
            buy_act = "BLOCK_BUY_AND_REROUTE"
            sell_act = "CAUTION_THIN_MANIPULATED_POOL"
            lending_act = "FREEZE_NEW_BORROWS_CLAMP_ORACLE_TO_CONSENSUS"
            # Dynamic fee surge: scale up to 500-1000 bps (5%-10%) depending on dislocation severity
            hook_bps = min(1000.0, max(500.0, round(disloc * 25.0, 1)))
            reason = (
                f"Single-chain pump detected: {q.chain}:{q.venue} ({q.pair_label}) trades at "
                f"${q.price_usd:,.2f} ({disloc:+.2f}% vs ${consensus_px:,.2f} multi-chain consensus while "
                f"{peer_healthy_count} peer chain(s) trade normally). Block AI buys, raise dynamic swap fee "
                f"to {hook_bps:.0f} bps ({hook_bps/100:.2f}%) to tax wash/squeeze flow, and clamp lending "
                f"collateral valuation to ${consensus_px:,.2f}."
            )
        elif disloc <= -critical_dislocation_pct and peer_healthy_count >= 1:
            has_single_chain_dump = True
            status = "RED_SINGLE_CHAIN_BROKEN_OR_DEPLETED"
            buy_act = "VERIFY_CONTRACT_AND_POOL_RANGE_BEFORE_ARB"
            sell_act = "BLOCK_SELL_AND_REROUTE"
            lending_act = "PAUSE_DEX_LIQUIDATION_DUMP_ON_THIS_POOL"
            hook_bps = 300.0
            reason = (
                f"Severe single-chain discount/stale pool: {q.chain}:{q.venue} ({q.pair_label}) is at "
                f"${q.price_usd:,.2f} ({disloc:+.2f}% below ${consensus_px:,.2f} consensus). Likely depleted "
                f"concentrated-liquidity range or wrapper depeg; block AI market sells and liquidator dumps."
            )
        elif abs(disloc) >= warn_dislocation_pct or q.liquidity_usd < min_fair_tvl_usd:
            status = "AMBER_ELEVATED_BASIS_OR_THIN_DEPTH"
            buy_act = "LIMIT_SIZE_OR_PREFER_DEEPER_CHAIN" if disloc > 0 else "ALLOW_SMALL_CAP_WITH_SLIPPAGE_GUARD"
            sell_act = "LIMIT_SIZE_OR_PREFER_DEEPER_CHAIN"
            lending_act = "APPLY_CONSERVATIVE_HAIRCUT"
            hook_bps = 60.0 if abs(disloc) < 3.0 else 150.0
            reason = (
                f"Moderate off-hours spread or shallow liquidity (${q.liquidity_usd:,.0f} TVL, "
                f"{disloc:+.2f}% vs consensus). Apply off-hours fee multiplier and strict slippage limit."
            )
        else:
            status = "GREEN_FAIR_CONSENSUS"
            buy_act = "ALLOW_EXECUTION"
            sell_act = "ALLOW_EXECUTION"
            lending_act = "NORMAL_ORACLE_HEALTHY"
            hook_bps = 30.0
            reason = (
                f"Aligned with multi-chain consensus (${consensus_px:,.2f}, {disloc:+.2f}% spread, "
                f"${q.liquidity_usd:,.0f} depth)."
            )

        diagnoses.append(
            VenueDiagnosis(
                quote=q,
                consensus_price_usd=round(consensus_px, 4),
                dislocation_pct=round(disloc, 3),
                status=status,
                agent_buy_action=buy_act,
                agent_sell_action=sell_act,
                lending_oracle_action=lending_act,
                recommended_hook_fee_bps=hook_bps,
                reason=reason,
            )
        )

    # Pick deepest GREEN_FAIR on-chain DEX pool (or 24/7 venue) for safe rerouting
    fair_Candidates = [
        d.quote
        for d in diagnoses
        if d.status == "GREEN_FAIR_CONSENSUS" and d.quote.liquidity_usd >= min_fair_tvl_usd
    ]
    if not fair_Candidates:
        fair_Candidates = [d.quote for d in diagnoses if "RED_" not in d.status]

    best_buy = min(fair_Candidates, key=lambda q: q.price_usd * (1.0 + 5_000.0 / max(q.liquidity_usd, 10_000.0))) if fair_Candidates else None
    best_sell = max(fair_Candidates, key=lambda q: q.price_usd * (1.0 - 5_000.0 / max(q.liquidity_usd, 10_000.0))) if fair_Candidates else None

    if has_single_chain_pump and has_single_chain_dump:
        regime = "ALERT_MULTI_VENUE_FRAGMENTATION_AND_SQUEEZE"
    elif has_single_chain_pump:
        regime = "ALERT_SINGLE_CHAIN_PUMP_MANIPULATION"
    elif has_single_chain_dump:
        regime = "ALERT_SINGLE_CHAIN_STALE_OR_BROKEN_POOL"
    elif abs(macro_shift_pct) >= 2.5 and cross_chain_dispersion_pct < 2.0:
        regime = "GLOBAL_FUNDAMENTAL_REPRICING_ALL_CHAINS_ALIGNED"
    else:
        regime = "HEALTHY_CROSS_CHAIN_PARITY"

    return CrossChainConsensus(
        symbol=sym,
        consensus_price_usd=round(consensus_px, 4),
        perp_reference_usd=round(perp_ref, 4) if perp_ref is not None else None,
        friday_close_usd=round(friday_close_usd, 4) if friday_close_usd is not None else None,
        independent_chain_count=len(by_chain),
        healthy_chain_count=len(healthy_chains),
        global_regime=regime,
        best_buy_venue=best_buy,
        best_sell_venue=best_sell,
        diagnoses=diagnoses,
    )
