"""
app/engine/stage0_event_risk.py

Stage 0: Event Risk Gate

Blocks the entire scan cycle if any real-time or scheduled event risk
is detected. This is a hard gate — if blocked, no candidates are processed.

Inputs:  MarketSnapshot
Outputs: EventRiskResult (blocked=True halts pipeline)
"""
from __future__ import annotations

from app.deribit.models import MarketSnapshot
from app.logger import get_stage_logger
from app.market_data.event_calendar import EventCalendar, EventRiskResult

log = get_stage_logger(0, "event_risk")


async def run(
    snapshot: MarketSnapshot,
    calendar: EventCalendar,
) -> EventRiskResult:
    """
    Run Stage 0 event risk check on the current market snapshot.

    Args:
        snapshot: Current market snapshot assembled by the orchestrator.
        calendar: EventCalendar instance (holds scheduled events + real-time checks).

    Returns:
        EventRiskResult. If blocked=True, the caller must halt the pipeline.
    """
    log.info("Stage 0: Running event risk checks", scan_id=snapshot.scan_id)

    # Build OHLCVSeries from snapshot candles for price shock detection
    from app.market_data.price_client import OHLCVSeries
    from app.market_data.dvol_cache import DVOLSnapshot
    from app.utils.time_utils import utcnow

    ohlcv_1h = OHLCVSeries(snapshot.eth_ohlcv_1h)

    dvol_snapshot = DVOLSnapshot(
        current=snapshot.dvol_current,
        rank_30d=snapshot.dvol_rank_30d,
        rank_90d=snapshot.dvol_rank_90d,
        pct_change_1h=0.0,   # computed from dvol_cache separately
        pct_change_24h=0.0,
        history_30d=[],
        history_90d=[],
        fetched_at=snapshot.timestamp,
    )

    result = calendar.run_all_checks(
        ohlcv_1h=ohlcv_1h,
        dvol_snapshot=dvol_snapshot,
        reference=snapshot.timestamp,
    )

    if result.blocked:
        log.warning(
            "Stage 0: Pipeline BLOCKED by event risk",
            reason=result.reason,
            scan_id=snapshot.scan_id,
        )
    else:
        log.info("Stage 0: Event risk checks PASSED", scan_id=snapshot.scan_id)

    return result
