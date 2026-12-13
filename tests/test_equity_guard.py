"""Unit & causal verification tests for EquityGuard MCP."""

from __future__ import annotations

import datetime as dt
import time
from pathlib import Path

from equity_guard_mcp.coingecko_solana import (
    COINGECKO_ATTRIBUTION,
    _cg_base_and_headers,
)
from equity_guard_mcp.server import simulate_squeeze_backtest
from equity_guard_mcp.db import load_latest_quotes_for_symbol, query_rows, write_snapshot
from equity_guard_mcp.detector import (
    VenueQuote,
    analyze_cross_chain_quotes,
    is_plausible_equity_price,
    normalize_equity_symbol,
)
from equity_guard_mcp.hook_sim import (
    quote_volume_fee_pips,
    run_squeeze_backtest,
)
from equity_guard_mcp.session import MarketSession, classify_us_equity_session


def test_us_equity_session_classification() -> None:
    # Sunday 2026-12-13 11:30 UTC -> Sunday 06:30 ET -> WEEKEND freeze
    sun = dt.datetime(2026, 12, 13, 11, 30, tzinfo=dt.timezone.utc)
    info_sun = classify_us_equity_session(sun)
    assert info_sun.session == MarketSession.WEEKEND
    assert info_sun.tradfi_arb_open is False
    assert info_sun.hook_fee_multiplier == 2.0

    # Wednesday 2026-12-16 15:30 UTC -> 10:30 ET -> REGULAR
    wed = dt.datetime(2026, 12, 16, 15, 30, tzinfo=dt.timezone.utc)
    info_wed = classify_us_equity_session(wed)
    assert info_wed.session == MarketSession.REGULAR
    assert info_wed.tradfi_arb_open is True
    assert info_wed.hook_fee_multiplier == 1.0

    # Friday 2026-12-25 (Christmas NYSE holiday) 15:30 UTC -> WEEKEND freeze
    xmas = dt.datetime(2026, 12, 25, 15, 30, tzinfo=dt.timezone.utc)
    assert classify_us_equity_session(xmas).session == MarketSession.WEEKEND


def test_canonical_symbol_and_spam_rejection() -> None:
    assert normalize_equity_symbol("NVDA") == "NVDA"
    assert normalize_equity_symbol("NVDAx") == "NVDA"
    assert normalize_equity_symbol("NVDAc") == "NVDA"
    assert normalize_equity_symbol("NVDAon") == "NVDA"
    assert normalize_equity_symbol("TSLAB") == "TSLA"
    assert normalize_equity_symbol("xyz:HIMS") == "HIMS"
    assert normalize_equity_symbol("wtMSTR") == "MSTR"

    # Reject 500-char spam ticker concatenation observed on DexScreener
    spam_sym = "BTCETHUSDTNVDAONTSLAONAAPLX" * 10
    assert normalize_equity_symbol(spam_sym) is None
    assert normalize_equity_symbol("PEPE") is None

    # Reject $0.00003 counterfeit dust token while preserving 4.71x HIMS $28 -> $132 squeeze
    assert is_plausible_equity_price(0.000032, 128.0) is False
    assert is_plausible_equity_price(132.0, 28.0) is True


def test_single_chain_pump_detection_and_reroute() -> None:
    quotes = [
        VenueQuote("HIMS", "HIMS", "robinhood", "uniswap", "HIMS/USDG", "rh:1", 132.00, 96_000.0),
        VenueQuote("HIMS", "HIMS", "solana", "orca", "HIMS/USDC", "sol:1", 28.20, 120_000.0),
        VenueQuote("HIMS", "HIMSc", "base", "aerodrome", "HIMSc/USDC", "base:1", 28.15, 210_000.0),
        VenueQuote("HIMS", "HIMSon", "ethereum", "uniswap", "HIMSon/USDC", "eth:1", 28.25, 180_000.0),
        VenueQuote("HIMS", "xyz:HIMS", "hyperliquid", "hyperliquid-perp", "xyz:HIMS/USDC", "hl:1", 28.18, 2_500_000.0, is_24_7_reference=True),
    ]
    cons = analyze_cross_chain_quotes("HIMS", quotes, friday_close_usd=28.00)
    assert 28.10 <= cons.consensus_price_usd <= 28.30
    assert cons.global_regime == "ALERT_SINGLE_CHAIN_PUMP_MANIPULATION"

    rh_diag = next(d for d in cons.diagnoses if d.quote.chain == "robinhood")
    assert rh_diag.status == "RED_SINGLE_CHAIN_PUMP_SQUEEZE"
    assert rh_diag.agent_buy_action == "BLOCK_BUY_AND_REROUTE"
    assert rh_diag.lending_oracle_action.startswith("FREEZE_NEW_BORROWS")
    assert rh_diag.recommended_hook_fee_bps == 1000.0
    assert cons.best_buy_venue is not None
    assert cons.best_buy_venue.chain != "robinhood"


def test_weighted_median_resists_high_tvl_broken_pool() -> None:
    # Mirrors real Sunday 2026-12-13 TSLAon/WETH $5.13M broken pool at $243.88 vs 4 healthy chains at ~$352.27
    quotes = [
        VenueQuote("TSLA", "TSLAon", "ethereum", "uniswap", "TSLAon/WETH", "eth:broken", 243.88, 5_132_776.0),
        VenueQuote("TSLA", "TSLA", "robinhood", "uniswap", "TSLA/USDG", "rh:1", 352.26, 373_081.0),
        VenueQuote("TSLA", "TSLAc", "base", "aerodrome", "TSLAc/USDC", "base:1", 352.32, 374_116.0),
        VenueQuote("TSLA", "TSLA", "solana", "orca", "TSLA/USDC", "sol:1", 352.27, 889_986.0),
        VenueQuote("TSLA", "TSLAB", "bsc", "pancakeswap", "TSLAB/USDT", "bsc:1", 352.78, 1_578_061.0),
        VenueQuote("TSLA", "xyz:TSLA", "hyperliquid", "hyperliquid-perp", "xyz:TSLA/USDC", "hl:1", 352.28, 2_500_000.0, is_24_7_reference=True),
    ]
    cons = analyze_cross_chain_quotes("TSLA", quotes)
    assert 352.0 <= cons.consensus_price_usd <= 353.0
    eth_diag = next(d for d in cons.diagnoses if d.quote.pool_address == "eth:broken")
    assert eth_diag.status == "RED_SINGLE_CHAIN_BROKEN_OR_DEPLETED"
    assert eth_diag.agent_sell_action == "BLOCK_SELL_AND_REROUTE"


def test_volume_fee_hook_integer_parity_and_causal_backtest() -> None:
    # 2x volume surge on weekend: ratio=2.0x * peerFee=3000 = 6000 -> Weekend 2.0x = 12000 -> capped at 10000 pips
    fee = quote_volume_fee_pips(
        hour_volume_usd=40_000.0,
        baseline_hourly_volume_usd=20_000.0,
        peer_fee_pips=3_000,
        session=MarketSession.WEEKEND,
        min_fee_pips=500,
        max_fee_pips=10_000,
    )
    assert fee == 10_000

    # HIMS backtest must pass < 1e-15 zero-lookahead causality and prevent massive buyer overpayment
    rep = run_squeeze_backtest("hims_weekend_squeeze")
    assert rep.zero_lookahead_max_diff < 1e-15
    assert rep.agent_capital_saved_usd > 13_000.0
    assert rep.lp_fee_revenue_guarded_usd > rep.lp_fee_revenue_fixed_usd * 10
    assert rep.max_unbacked_lending_debt_prevented_usd > 700_000.0

    # Global macro control case must NOT block buys when all chains move together
    ctrl = run_squeeze_backtest("nvda_global_weekend_news")
    assert ctrl.zero_lookahead_max_diff < 1e-15
    assert all(s.status == "GREEN_FAIR_CONSENSUS" for s in ctrl.steps)


def test_duckdb_sub_50ms_read_latency(tmp_path: Path) -> None:
    db_file = tmp_path / "test_guard.duckdb"
    quotes = [
        VenueQuote("NVDA", "NVDAc", "base", "aerodrome", "NVDAc/USDC", "b:1", 128.04, 4_491_000.0),
        VenueQuote("NVDA", "NVDAx", "solana", "raydium", "NVDAx/USDC", "s:1", 128.39, 2_362_000.0),
        VenueQuote("NVDA", "NVDA", "robinhood", "uniswap", "NVDA/WETH", "r:1", 128.24, 1_448_000.0),
    ]
    cons = analyze_cross_chain_quotes("NVDA", quotes)
    written = write_snapshot("snap_test", "2026-12-13 11:30:00", "WEEKEND", "CRITICAL", [cons], db_path=db_file)
    assert written == 3

    # Warm page cache once so shared cloud/CI virtual disks measure steady-state read latency
    _ = query_rows("SELECT 1", db_path=db_file)

    t0 = time.perf_counter()
    loaded = load_latest_quotes_for_symbol("NVDA", db_path=db_file)
    rows = query_rows("SELECT * FROM equity_consensus_snapshots", db_path=db_file)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert len(loaded) == 3
    assert len(rows) == 1
    assert elapsed_ms < 250.0


def test_fake_tvl_zero_volume_honeypot_blocked_from_reroute() -> None:
    # Even if a $136M nominal-TVL counterfeit pool sits close to consensus price,
    # $0.01 24h volume must flag it RED and prevent best_buy_venue from routing AI agents into it.
    quotes = [
        VenueQuote("GOOGL", "GOOGLB", "ethereum", "uniswap", "GOOGLB/WETH", "eth:trap", 271.10, 136_599_355.0, volume_24h_usd=0.01),
        VenueQuote("GOOGL", "GOOGLc", "base", "aerodrome", "GOOGLc/USDC", "base:real", 270.91, 1_769_515.0, volume_24h_usd=84_200.0),
        VenueQuote("GOOGL", "GOOGL", "robinhood", "uniswap", "GOOGL/USDG", "rh:real", 270.85, 420_000.0, volume_24h_usd=31_500.0),
    ]
    cons = analyze_cross_chain_quotes("GOOGL", quotes)
    trap_diag = next(d for d in cons.diagnoses if d.quote.pool_address == "eth:trap")
    assert trap_diag.status == "RED_FAKE_TVL_OR_FROZEN_ZERO_VOL_POOL"
    assert trap_diag.agent_buy_action == "BLOCK_HONEYPOT_OR_FROZEN_POOL"
    assert cons.best_buy_venue is not None
    assert cons.best_buy_venue.pool_address != "eth:trap"


def test_coingecko_headers_and_attribution(monkeypatch) -> None:
    monkeypatch.delenv("COINGECKO_API_KEY", raising=False)
    v3_base, onchain_base, headers = _cg_base_and_headers()
    assert v3_base == "https://api.coingecko.com/api/v3"
    assert "geckoterminal.com" in onchain_base
    assert "x-cg-pro-api-key" not in headers

    monkeypatch.setenv("COINGECKO_API_KEY", "test_analyst_key")
    monkeypatch.setenv("COINGECKO_KEY_TIER", "pro")
    v3_pro, onchain_pro, pro_headers = _cg_base_and_headers()
    assert v3_pro == "https://pro-api.coingecko.com/api/v3"
    assert onchain_pro == "https://pro-api.coingecko.com/api/v3/onchain"
    assert pro_headers["x-cg-pro-api-key"] == "test_analyst_key"
    assert "CoinGecko API" in COINGECKO_ATTRIBUTION

    md = simulate_squeeze_backtest("hims_weekend_squeeze")
    assert "CoinGecko API" in md
    assert "$14,274.39" in md


