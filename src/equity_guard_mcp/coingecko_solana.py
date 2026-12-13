"""CoinGecko API (v3 + Onchain/GeckoTerminal) & Solana Mainnet SPL Token-2022 Verifier.

Built for the CoinGecko x Solana Long Tail Hackathon & cross-chain RWA guardrails:
1. Queries CoinGecko API (`/coins/markets?category=tokenized-stock`, `/simple/price`,
   and CoinGecko Onchain `/networks/solana/...` with automatic fallback between Pro/Analyst
   `COINGECKO_API_KEY` and public v3 / GeckoTerminal v2 endpoints).
2. Queries Solana Mainnet JSON-RPC (`getAccountInfo` with `jsonParsed`) to inspect live
   SPL / Token-2022 (`TokenzQd...`) mint program ownership, decimals, supply, and regulated
   RWA extensions (`metadataPointer`, `permanentDelegate`, `scaledUiAmount`) to block
   counterfeit Solana stock tokens before an AI agent executes a swap.
3. Appends CoinGecko attribution per official brand guidelines on every tool output.
"""

from __future__ import annotations

import json
import os
import ssl
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Sequence

from .detector import TRACKED_EQUITIES, VenueQuote, normalize_equity_symbol

COINGECKO_ATTRIBUTION = "Data powered by CoinGecko API (https://www.coingecko.com/en/api)"

TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
SPL_TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"

# Canonical Backed xStocks issuer authority & flagship Solana Token-2022 mints
KNOWN_XSTOCKS_AUTHORITIES: set[str] = {
    "5aMNNLQJwAEeoemTEMkv5NVjqKwvvefRYCQ5Z67HFvEq",
}
CANONICAL_SOLANA_XSTOCK_MINTS: dict[str, str] = {
    "NVDA": "Xsc9qvGR1efVDFGLrVsmkzv3qi45LTBjeUKSPmx9qEh",
}

USER_AGENT = "Mozilla/5.0 (compatible; EquityGuardMCP/0.2; +https://github.com/wuhuplus-svg/equity-guard-mcp)"


@dataclass(frozen=True)
class CoinGeckoEquityMarket:
    coingecko_id: str
    symbol: str          # Canonical stock ticker, e.g. "NVDA"
    raw_symbol: str      # CoinGecko symbol, e.g. "NVDAX", "NVDAB"
    name: str
    price_usd: float
    market_cap_usd: float
    volume_24h_usd: float
    change_24h_pct: float


@dataclass(frozen=True)
class SolanaMintAudit:
    mint_address: str
    exists: bool
    owner_program: str
    is_token_2022: bool
    decimals: int
    ui_supply: float
    mint_authority: str | None
    freeze_authority: str | None
    extensions: list[str]
    known_rwa_issuer: bool
    verdict: str
    explanation: str


def _cg_base_and_headers() -> tuple[str, str, dict[str, str]]:
    """Resolve CoinGecko REST base URL, Onchain base URL, and API key headers from environment."""
    api_key = (os.environ.get("COINGECKO_API_KEY") or "").strip()
    key_tier = (os.environ.get("COINGECKO_KEY_TIER") or "pro").strip().lower()
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}

    if api_key:
        if key_tier == "demo":
            headers["x-cg-demo-api-key"] = api_key
            return (
                "https://api.coingecko.com/api/v3",
                "https://api.coingecko.com/api/v3/onchain",
                headers,
            )
        headers["x-cg-pro-api-key"] = api_key
        return (
            "https://pro-api.coingecko.com/api/v3",
            "https://pro-api.coingecko.com/api/v3/onchain",
            headers,
        )

    return (
        "https://api.coingecko.com/api/v3",
        "https://api.geckoterminal.com/api/v2",
        headers,
    )


def _http_get_json(url: str, headers: dict[str, str], timeout: int = 10) -> Any:
    ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return json.loads(resp.read().decode("utf-8", "ignore"))


def fetch_coingecko_tokenized_stocks(
    allowed_symbols: Sequence[str] = TRACKED_EQUITIES,
) -> dict[str, list[CoinGeckoEquityMarket]]:
    """Fetch CoinGecko's `tokenized-stock` market benchmarks grouped by canonical stock ticker."""
    v3_base, _, headers = _cg_base_and_headers()
    url = (
        f"{v3_base}/coins/markets?vs_currency=usd"
        f"&category=tokenized-stock&order=market_cap_desc&per_page=100&page=1"
    )
    try:
        rows = _http_get_json(url, headers=headers, timeout=10)
    except Exception:
        # Fallback to public v3 if a misconfigured key failed
        if "pro-api.coingecko.com" in url:
            fallback_url = url.replace("pro-api.coingecko.com", "api.coingecko.com")
            clean_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
            try:
                rows = _http_get_json(fallback_url, headers=clean_headers, timeout=10)
            except Exception:
                return {}
        else:
            return {}

    if not isinstance(rows, list):
        return {}

    grouped: dict[str, list[CoinGeckoEquityMarket]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        raw_sym = str(r.get("symbol") or "").upper()
        canon = normalize_equity_symbol(raw_sym, allowed=allowed_symbols)
        if not canon:
            continue
        try:
            px = float(r.get("current_price") or 0.0)
            mcap = float(r.get("market_cap") or 0.0)
            vol = float(r.get("total_volume") or 0.0)
            chg = float(r.get("price_change_percentage_24h") or 0.0)
        except (TypeError, ValueError):
            continue
        if px <= 0.5:
            continue
        item = CoinGeckoEquityMarket(
            coingecko_id=str(r.get("id") or ""),
            symbol=canon,
            raw_symbol=raw_sym,
            name=str(r.get("name") or raw_sym),
            price_usd=px,
            market_cap_usd=mcap,
            volume_24h_usd=vol,
            change_24h_pct=chg,
        )
        grouped.setdefault(canon, []).append(item)
    return grouped


def fetch_coingecko_solana_pools(
    symbol: str,
    min_tvl_usd: float = 1_000.0,
) -> tuple[list[VenueQuote], dict[str, str]]:
    """Query CoinGecko Onchain (or GeckoTerminal v2) for Solana DEX pools & SPL mint addresses.

    Returns:
      (quotes, pool_to_base_mint_map)
    """
    sym = symbol.strip().upper()
    _, onchain_base, headers = _cg_base_and_headers()

    quotes: list[VenueQuote] = []
    mint_map: dict[str, str] = {}

    for query in (f"{sym}x", sym):
        enc = urllib.parse.quote(query)
        url = f"{onchain_base}/search/pools?query={enc}&network=solana"
        try:
            payload = _http_get_json(url, headers=headers, timeout=10)
        except Exception:
            if "coingecko.com" in onchain_base:
                fallback = f"https://api.geckoterminal.com/api/v2/search/pools?query={enc}&network=solana"
                try:
                    payload = _http_get_json(
                        fallback,
                        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                        timeout=10,
                    )
                except Exception:
                    continue
            else:
                continue

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            continue

        for item in data:
            if not isinstance(item, dict):
                continue
            attr = item.get("attributes") or {}
            rels = item.get("relationships") or {}
            pool_name = str(attr.get("name") or "")
            base_part = pool_name.split("/")[0].strip() if "/" in pool_name else pool_name.strip()
            canon = normalize_equity_symbol(base_part, allowed=(sym,))
            if canon != sym:
                continue

            try:
                px = float(attr.get("base_token_price_usd") or 0.0)
                liq = float(attr.get("reserve_in_usd") or 0.0)
                vol_obj = attr.get("volume_usd") or {}
                vol24 = float(vol_obj.get("h24") or 0.0) if isinstance(vol_obj, dict) else 0.0
            except (TypeError, ValueError):
                continue

            if px <= 0.5 or liq < min_tvl_usd:
                continue

            pool_addr = str(attr.get("address") or "")
            dex_id = str(((rels.get("dex") or {}).get("data") or {}).get("id") or "solana-dex")
            base_tok_id = str(((rels.get("base_token") or {}).get("data") or {}).get("id") or "")
            base_mint = base_tok_id.removeprefix("solana_") if base_tok_id.startswith("solana_") else base_tok_id

            if not pool_addr:
                continue

            pair_clean = "/".join(part.strip() for part in pool_name.split("/")[:2])
            if base_mint:
                mint_map[pool_addr] = base_mint

            quotes.append(
                VenueQuote(
                    symbol=sym,
                    raw_symbol=base_part,
                    chain="solana",
                    venue=dex_id,
                    pair_label=pair_clean,
                    pool_address=pool_addr,
                    price_usd=px,
                    liquidity_usd=liq,
                    volume_24h_usd=vol24,
                    is_24_7_reference=False,
                )
            )

    # Deduplicate by pool address, sorted by reserve depth descending
    dedup: dict[str, VenueQuote] = {}
    for q in sorted(quotes, key=lambda x: -x.liquidity_usd):
        dedup.setdefault(q.pool_address, q)
    return list(dedup.values())[:6], mint_map


def inspect_solana_mint_onchain(
    mint_address: str,
    rpc_url: str | None = None,
) -> SolanaMintAudit:
    """Inspect a Solana SPL / Token-2022 mint directly via Solana Mainnet JSON-RPC."""
    mint = mint_address.strip()
    endpoint = (rpc_url or os.environ.get("SOLANA_RPC_URL") or "https://api.mainnet-beta.solana.com").strip()
    ctx = ssl.create_default_context()
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getAccountInfo",
            "params": [mint, {"encoding": "jsonParsed"}],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
            payload = json.loads(resp.read().decode("utf-8", "ignore"))
    except Exception as exc:
        return SolanaMintAudit(
            mint_address=mint,
            exists=False,
            owner_program="RPC_ERROR",
            is_token_2022=False,
            decimals=0,
            ui_supply=0.0,
            mint_authority=None,
            freeze_authority=None,
            extensions=[],
            known_rwa_issuer=False,
            verdict="WARN_RPC_UNREACHABLE",
            explanation=f"Solana RPC call failed: {exc}",
        )

    val = (payload.get("result") or {}).get("value")
    if not isinstance(val, dict):
        return SolanaMintAudit(
            mint_address=mint,
            exists=False,
            owner_program="NONE",
            is_token_2022=False,
            decimals=0,
            ui_supply=0.0,
            mint_authority=None,
            freeze_authority=None,
            extensions=[],
            known_rwa_issuer=False,
            verdict="RED_INVALID_MINT_ACCOUNT",
            explanation="Mint account does not exist on Solana mainnet.",
        )

    owner = str(val.get("owner") or "")
    is_2022 = owner == TOKEN_2022_PROGRAM
    parsed_info = (((val.get("data") or {}).get("parsed") or {}).get("info")) or {}

    decimals = int(parsed_info.get("decimals") or 0)
    raw_supply = float(parsed_info.get("supply") or 0.0)
    ui_supply = raw_supply / (10 ** decimals) if decimals >= 0 else 0.0
    mint_auth = parsed_info.get("mintAuthority")
    freeze_auth = parsed_info.get("freezeAuthority")

    exts_raw = parsed_info.get("extensions") or []
    ext_names: list[str] = []
    authorities_seen: set[str] = set()
    if mint_auth:
        authorities_seen.add(str(mint_auth))
    if freeze_auth:
        authorities_seen.add(str(freeze_auth))

    for e in exts_raw:
        if isinstance(e, dict):
            ename = str(e.get("extension") or "")
            if ename:
                ext_names.append(ename)
            st = e.get("state") or {}
            if isinstance(st, dict):
                for k in ("authority", "delegate", "pauseAuthority"):
                    if st.get(k):
                        authorities_seen.add(str(st[k]))

    known_issuer = bool(authorities_seen & KNOWN_XSTOCKS_AUTHORITIES)

    if is_2022 and known_issuer:
        verdict = "GREEN_VERIFIED_TOKEN2022_XSTOCK"
        expl = (
            f"Verified Solana Token-2022 regulated xStock mint ({decimals} decimals, "
            f"{ui_supply:,.2f} shares, extensions: {', '.join(ext_names) or 'standard'})."
        )
    elif is_2022 and ext_names:
        verdict = "AMBER_TOKEN2022_UNLISTED_ISSUER"
        expl = (
            f"Token-2022 mint with extensions ({', '.join(ext_names)}), but issuer authority is not in "
            f"canonical xStocks whitelist — cross-check contract address against CoinGecko Token Info."
        )
    elif owner == SPL_TOKEN_PROGRAM:
        verdict = "AMBER_LEGACY_SPL_WRAPPER_VERIFY_ISSUER"
        expl = (
            f"Legacy SPL Token mint ({decimals} decimals, supply {ui_supply:,.2f}). "
            f"Verify mint address matches official bridge/wrapper before swapping large size."
        )
    else:
        verdict = "RED_NON_STANDARD_PROGRAM_OWNER"
        expl = f"Account is owned by unexpected program `{owner}`."

    return SolanaMintAudit(
        mint_address=mint,
        exists=True,
        owner_program=owner,
        is_token_2022=is_2022,
        decimals=decimals,
        ui_supply=round(ui_supply, 4),
        mint_authority=str(mint_auth) if mint_auth else None,
        freeze_authority=str(freeze_auth) if freeze_auth else None,
        extensions=ext_names,
        known_rwa_issuer=known_issuer,
        verdict=verdict,
        explanation=expl,
    )
