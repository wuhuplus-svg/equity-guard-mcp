"""US equity cash-market session clock and off-hours oracle-freeze detector.

Matches VolumeFeeHook.sol Session enum:
  0 = Regular   (Mon-Fri 09:30-16:00 America/New_York, excluding NYSE holidays)
  1 = PrePost   (Mon-Fri 04:00-09:30 and 16:00-20:00 America/New_York)
  2 = Overnight (Sun 20:00-Mon 04:00 and Mon-Thu 20:00-04:00 America/New_York)
  3 = Weekend   (Fri 20:00-Sun 20:00 America/New_York, or full NYSE holiday)
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from enum import IntEnum
from zoneinfo import ZoneInfo

ET_TZ = ZoneInfo("America/New_York")

# Major NYSE full-day closures for 2026-2027
NYSE_HOLIDAYS: set[dt.date] = {
    dt.date(2026, 1, 1),
    dt.date(2026, 1, 19),
    dt.date(2026, 2, 16),
    dt.date(2026, 4, 3),
    dt.date(2026, 5, 25),
    dt.date(2026, 6, 19),
    dt.date(2026, 7, 3),
    dt.date(2026, 9, 7),
    dt.date(2026, 11, 26),
    dt.date(2026, 12, 25),
    dt.date(2027, 1, 1),
    dt.date(2027, 1, 18),
    dt.date(2027, 2, 15),
    dt.date(2027, 3, 26),
    dt.date(2027, 5, 31),
    dt.date(2027, 6, 18),
    dt.date(2027, 7, 5),
    dt.date(2027, 9, 6),
    dt.date(2027, 11, 25),
    dt.date(2027, 12, 24),
}


class MarketSession(IntEnum):
    REGULAR = 0
    PRE_POST = 1
    OVERNIGHT = 2
    WEEKEND = 3


SESSION_MULTIPLIER_BPS: dict[MarketSession, int] = {
    MarketSession.REGULAR: 100,    # 1.00x
    MarketSession.PRE_POST: 125,   # 1.25x
    MarketSession.OVERNIGHT: 150,  # 1.50x
    MarketSession.WEEKEND: 200,    # 2.00x (matches VolumeFeeHook.sol _withSession)
}


@dataclass(frozen=True)
class SessionInfo:
    utc_iso: str
    et_iso: str
    session: MarketSession
    session_name: str
    tradfi_arb_open: bool
    oracle_freeze_risk: str
    hook_session_enum: int
    hook_fee_multiplier: float
    explanation: str


def classify_us_equity_session(now_utc: dt.datetime | None = None) -> SessionInfo:
    """Classify a UTC timestamp into NYSE session and Chainlink equity oracle freeze state."""
    if now_utc is None:
        now_utc = dt.datetime.now(dt.timezone.utc)
    elif now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=dt.timezone.utc)
    else:
        now_utc = now_utc.astimezone(dt.timezone.utc)

    et = now_utc.astimezone(ET_TZ)
    wd = et.weekday()  # Mon=0 .. Sun=6
    minutes = et.hour * 60 + et.minute

    is_holiday = et.date() in NYSE_HOLIDAYS

    # Weekend freeze: Fri >= 20:00 ET, all Saturday, Sun < 20:00 ET, or NYSE full-day holiday
    if (
        is_holiday
        or wd == 5
        or (wd == 4 and minutes >= 20 * 60)
        or (wd == 6 and minutes < 20 * 60)
    ):
        sess = MarketSession.WEEKEND
        arb_open = False
        freeze_risk = "CRITICAL_37H_ORACLE_FREEZE"
        reason = (
            "US equity cash & extended sessions are closed. Traditional redemption/creation "
            "arbitrage legs are offline and standard equity feeds freeze for ~37.7h, making thin "
            "single-chain pools highly vulnerable to corner squeezes."
        )
    elif wd == 6 and minutes >= 20 * 60:
        sess = MarketSession.OVERNIGHT
        arb_open = False
        freeze_risk = "HIGH_OVERNIGHT_THIN_DEPTH"
        reason = "Sunday 20:00+ ET overnight session: 24/5 ATS/perps reopen, cash equity market closed."
    elif 9 * 60 + 30 <= minutes < 16 * 60:
        sess = MarketSession.REGULAR
        arb_open = True
        freeze_risk = "LOW_RTH_ACTIVE_ARB"
        reason = "NYSE/Nasdaq Regular Trading Hours (09:30-16:00 ET): primary liquidity & arbitrage active."
    elif (4 * 60 <= minutes < 9 * 60 + 30) or (16 * 60 <= minutes < 20 * 60):
        sess = MarketSession.PRE_POST
        arb_open = False
        freeze_risk = "MODERATE_EXTENDED_HOURS"
        reason = "US pre-market / after-hours session: wider spreads, reduced market-maker inventory."
    else:
        sess = MarketSession.OVERNIGHT
        arb_open = False
        freeze_risk = "HIGH_OVERNIGHT_THIN_DEPTH"
        reason = "Weekday overnight window (20:00-04:00 ET): cash market closed, thin on-chain depth."

    mult = SESSION_MULTIPLIER_BPS[sess] / 100.0
    return SessionInfo(
        utc_iso=now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        et_iso=et.strftime("%Y-%m-%d %H:%M:%S %Z"),
        session=sess,
        session_name=sess.name,
        tradfi_arb_open=arb_open,
        oracle_freeze_risk=freeze_risk,
        hook_session_enum=int(sess),
        hook_fee_multiplier=mult,
        explanation=reason,
    )
