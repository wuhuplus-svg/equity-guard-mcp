"""Zero-API-key multi-chain live ingestion for tokenized US equities.

Pulls real-time quotes across:
  1. Hyperliquid 24/7 Equity Perps (`xyz:*` orderbook mids) — off-hours reference anchor
  2. Multi-chain DEX pools via DexScreener across:
     - Robinhood Chain (`NVDA`, `TSLA`, `HIMS`, `MSTR`, `AAPL`, ...)
     - Base (`NVDAc`, `TSLAc`, `AAPLc`, `GOOGLc`, `MSTRc`, `wtMSTR`, ...)
     - Solana (`NVDAx`, `TSLAx`, `AAPLx`, `COINx`, `MSTRx`, `NVDA`, `TSLA`, `HIMS`, ...)
     - Ethereum (`NVDAon`, `TSLAon`, `METAon`, `AMZNon`, `GOOGLon`, `AAPLon`, ...)
     - BNB Chain (`TSLAB`, `TSLAon`, `AAPLon`, `AMZNon`, `GOOGLon`, ...)
     - Arbitrum & Polygon (when eligible wrapped equity pools >= min_tvl_usd exist)
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import ssl
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Sequence

from .coingecko_solana import fetch_coingecko_tokenized_stocks
from .db import write_snapshot
from .detector import (
    CrossChainConsensus,
    VenueQuote,
    analyze_cross_chain_quotes,
    is_plausible_equity_price,
    normalize_equity_symbol,
)
from .session import classify_us_equity_session

USER_AGENT = "Mozilla/5.0 (compatible; EquityGuardMCP/0.1; +https://github.com/equity-guard-mcp)"
HL_INFO_URL = "https://api.hyperliquid.xyz/info"
DEXSCREENER_SEARCH_URL = "https://api.dexscreener.com/latest/dex/search?q="

DEFAULT_SYMBOLS: tuple[str, ...] = (
    "NVDA",
    "TSLA",
    "AAPL",
    "GOOGL",
    "AMZN",
    "META",
    "COIN",
    "MSTR",
    "HIMS",
)


def _http_json(url: str, body: dict | None = None, timeout: int = 10) -> dict | list:
    ctx = ssl.create_default_context()
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return json.loads(resp.read().decode("utf-8", "ignore"))


def fetch_hyperliquid_equity_mids(symbols: Sequence[str] = DEFAULT_SYMBOLS) -> dict[str, float]:
    """Fetch 24/7 equity perp mid prices from Hyperliquid `xyz` DEX."""
    wanted = {s.upper() for s in symbols}
    out: dict[str, float] = {}
    try:
        raw = _http_json(HL_INFO_URL, {"type": "allMids", "dex": "xyz"}, timeout=9)
        if isinstance(raw, dict):
            for k, v in raw.items():
                norm = normalize_equity_symbol(str(k), allowed=tuple(wanted))
                if norm and norm in wanted:
                    try:
                        px = float(v)
                        if px > 0.5:
                            out[norm] = px
                    except (TypeError, ValueError):
                        continue
    except Exception:
        return out
    return out


def _fetch_dexscreener_for_query(
    query: str,
    target_symbol: str,
    anchor_price: float | None,
    min_tvl_usd: float,
) -> list[VenueQuote]:
    url = DEXSCREENER_SEARCH_URL + urllib.parse.quote(query)
    try:
        payload = _http_json(url, timeout=9)
    except Exception:
        return []
    pairs = payload.get("pairs") if isinstance(payload, dict) else None
    if not isinstance(pairs, list):
        return []

    target_up = target_symbol.upper()
    found: list[VenueQuote] = []
    for p in pairs:
        if not isinstance(p, dict):
            continue
        base_tok = p.get("baseToken") or {}
        quote_tok = p.get("quoteToken") or {}
        base_sym = str(base_tok.get("symbol") or "").strip()
        quote_sym = str(quote_tok.get("symbol") or "").strip()

        # Only accept pairs where the baseToken itself is the canonical wrapped stock
        norm = normalize_equity_symbol(base_sym, allowed=(target_up,))
        if norm != target_up:
            continue

        try:
            px = float(p.get("priceUsd") or 0.0)
            liq = float((p.get("liquidity") or {}).get("usd") or 0.0)
            vol24 = float((p.get("volume") or {}).get("h24") or 0.0)
        except (TypeError, ValueError):
            continue

        if liq < min_tvl_usd or not is_plausible_equity_price(px, anchor_price):
            continue

        chain = str(p.get("chainId") or "unknown").lower()
        venue = str(p.get("dexId") or "dex").lower()
        addr = str(p.get("pairAddress") or "")
        if not addr:
            continue

        found.append(
            VenueQuote(
                symbol=target_up,
                raw_symbol=base_sym,
                chain=chain,
                venue=venue,
                pair_label=f"{base_sym}/{quote_sym}",
                pool_address=addr,
                price_usd=px,
                liquidity_usd=liq,
                volume_24h_usd=vol24,
                is_24_7_reference=False,
            )
        )
    return found


def fetch_live_quotes_for_symbol(
    symbol: str,
    hl_mids: dict[str, float],
    cg_markets: dict | None = None,
    min_tvl_usd: float = 2_000.0,
) -> list[VenueQuote]:
    """Fetch and deduplicate live CoinGecko, Solana Onchain, multi-chain DEX, and 24/7 perp quotes."""
    sym = symbol.upper()
    cg_items = (cg_markets or {}).get(sym) or []
    cg_anchor = cg_items[0].price_usd if cg_items else None
    anchor = hl_mids.get(sym) or cg_anchor
    queries = (sym, f"{sym}x", f"{sym}c", f"{sym}on", f"{sym}B")

    by_pool: dict[tuple[str, str], VenueQuote] = {}
    if cg_items:
        top_cg = max(cg_items, key=lambda x: x.market_cap_usd)
        by_pool[("coingecko", f"cg:{top_cg.coingecko_id}")] = VenueQuote(
            symbol=sym,
            raw_symbol=top_cg.raw_symbol,
            chain="coingecko",
            venue="coingecko-market-agg",
            pair_label=f"{top_cg.raw_symbol}/USD",
            pool_address=f"cg:{top_cg.coingecko_id}",
            price_usd=top_cg.price_usd,
            liquidity_usd=max(top_cg.market_cap_usd * 0.05, 500_000.0),
            volume_24h_usd=top_cg.volume_24h_usd,
            is_24_7_reference=True,
        )

    if sym in hl_mids:
        by_pool[("hyperliquid", f"xyz:{sym}")] = VenueQuote(
            symbol=sym,
            raw_symbol=f"xyz:{sym}",
            chain="hyperliquid",
            venue="hyperliquid-perp",
            pair_label=f"xyz:{sym}/USDC",
            pool_address=f"hl:xyz:{sym}",
            price_usd=hl_mids[sym],
            liquidity_usd=2_500_000.0,
            volume_24h_usd=None,
            is_24_7_reference=True,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        futs = [
            pool.submit(_fetch_dexscreener_for_query, q, sym, anchor, min_tvl_usd)
            for q in queries
        ]
        for f in concurrent.futures.as_completed(futs):
            for vq in f.result():
                by_pool[(vq.chain, vq.pool_address.lower())] = vq

    # Keep top 4 deepest pools per chain so thin noise duplicates do not bloat output
    per_chain: dict[str, list[VenueQuote]] = {}
    for vq in by_pool.values():
        per_chain.setdefault(vq.chain, []).append(vq)

    trimmed: list[VenueQuote] = []
    for ch, lst in per_chain.items():
        lst_sorted = sorted(lst, key=lambda x: -x.liquidity_usd)
        trimmed.extend(lst_sorted[:4])
    return trimmed


def ingest_live_snapshot(
    symbols: Sequence[str] = DEFAULT_SYMBOLS,
    min_tvl_usd: float = 2_000.0,
    db_path: Path | None = None,
) -> dict:
    """Pull live multi-chain tokenized equity quotes, compute manipulation diagnoses, and persist to DuckDB."""
    now_utc = dt.datetime.now(dt.timezone.utc)
    sess = classify_us_equity_session(now_utc)
    snap_id = now_utc.strftime("live_%Y%m%dT%H%M%SZ")
    captured_ts = now_utc.strftime("%Y-%m-%d %H:%M:%S")

    hl_mids = fetch_hyperliquid_equity_mids(symbols)
    cg_markets = fetch_coingecko_tokenized_stocks(symbols)
    results: list[CrossChainConsensus] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        fut_map = {
            ex.submit(fetch_live_quotes_for_symbol, sym, hl_mids, cg_markets, min_tvl_usd): sym.upper()
            for sym in symbols
        }
        for fut in concurrent.futures.as_completed(fut_map):
            sym = fut_map[fut]
            quotes = fut.result()
            if quotes:
                results.append(
                    analyze_cross_chain_quotes(
                        symbol=sym,
                        quotes=quotes,
                        friday_close_usd=hl_mids.get(sym),
                    )
                )

    results.sort(key=lambda r: r.symbol)
    inserted = write_snapshot(
        snapshot_id=snap_id,
        captured_at_utc=captured_ts,
        us_session=sess.session_name,
        oracle_freeze_risk=sess.oracle_freeze_risk,
        results=results,
        db_path=db_path,
    )
    red_alerts = sum(
        1 for r in results for d in r.diagnoses if d.status.startswith("RED_")
    )
    return {
        "snapshot_id": snap_id,
        "captured_at_utc": sess.utc_iso,
        "us_session": sess.session_name,
        "oracle_freeze_risk": sess.oracle_freeze_risk,
        "symbols_ingested": len(results),
        "venue_rows_written": inserted,
        "red_alert_venues": red_alerts,
    }
