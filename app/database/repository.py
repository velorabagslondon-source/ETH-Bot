"""
app/database/repository.py

Async repository layer for all database operations.
Uses SQLAlchemy async session with aiosqlite.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_config
from app.database.models import (
    Base,
    CandidateRecord,
    PerformanceRecord,
    PortfolioStateRecord,
    SignalRecord,
    TradeRecord,
)
from app.engine.stage10_signal_gate import SignalOutput
from app.logger import get_logger
from app.tracking.outcome_labeler import TradeOutcome
from app.tracking.paper_fill_engine import PaperTrade
from app.tracking.performance_tracker import PerformanceSummary

log = get_logger("database")
UTC = timezone.utc


class Database:
    """Async SQLAlchemy database manager."""

    def __init__(self, url: Optional[str] = None) -> None:
        cfg = get_config()
        self._url = url or cfg.database_url
        self._engine = create_async_engine(
            self._url,
            echo=False,
            connect_args={"check_same_thread": False} if "sqlite" in self._url else {},
        )
        self._session_factory = async_sessionmaker(
            self._engine,
            expire_on_commit=False,
            class_=AsyncSession,
        )

    async def init_db(self) -> None:
        """Create all tables if they don't exist."""
        async with self._engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        log.info("Database initialized", url=self._url)

    async def close(self) -> None:
        await self._engine.dispose()

    def session(self) -> AsyncSession:
        return self._session_factory()

    # ── Signal operations ──────────────────────────────────────────────────

    async def save_signal(self, signal: SignalOutput) -> SignalRecord:
        async with self.session() as sess:
            async with sess.begin():
                rec = SignalRecord(
                    signal_id=signal.signal_id,
                    instrument_name=signal.instrument_name,
                    option_type=signal.option_type,
                    strike=signal.strike,
                    expiry_str=signal.expiry_str,
                    dte=signal.dte,
                    dte_int=signal.dte_int,
                    strategy=signal.strategy,
                    grade=signal.grade,
                    score=signal.score,
                    entry_price=signal.entry_price,
                    adjusted_entry_price=signal.adjusted_entry_price,
                    slippage_estimate=signal.slippage_estimate,
                    unit_size_usd=signal.unit_size_usd,
                    target_1_price=signal.target_1_price,
                    target_2_price=signal.target_2_price,
                    stop_loss_price=signal.stop_loss_price,
                    time_stop_dt=signal.time_stop_dt,
                    invalidation_spot_price=signal.invalidation_spot_price,
                    bias=signal.bias,
                    regime=signal.regime,
                    vol_regime=signal.vol_regime,
                    iv_rv_ratio=signal.iv_rv_ratio,
                    dvol_rank_30d=signal.dvol_rank_30d,
                    mark_iv=signal.mark_iv,
                    realized_vol=signal.realized_vol,
                    put_call_skew=signal.put_call_skew,
                    eth_spot=signal.eth_spot,
                    moneyness=signal.moneyness,
                    status=signal.status,
                    generated_at=signal.generated_at,
                    valid_until=signal.valid_until,
                )
                rec.set_components(signal.components)
                rec.set_notes(signal.notes)
                sess.add(rec)
        log.debug("Signal saved", signal_id=signal.signal_id)
        return rec

    async def get_signal(self, signal_id: str) -> Optional[SignalRecord]:
        async with self.session() as sess:
            result = await sess.execute(
                select(SignalRecord).where(SignalRecord.signal_id == signal_id)
            )
            return result.scalar_one_or_none()

    async def get_active_signals(self) -> List[SignalRecord]:
        async with self.session() as sess:
            result = await sess.execute(
                select(SignalRecord).where(
                    SignalRecord.status.in_(["PENDING_ENTRY", "ACTIVE"])
                )
            )
            return list(result.scalars().all())

    async def update_signal_status(self, signal_id: str, status: str) -> None:
        async with self.session() as sess:
            async with sess.begin():
                await sess.execute(
                    update(SignalRecord)
                    .where(SignalRecord.signal_id == signal_id)
                    .values(status=status)
                )

    async def get_daily_signal_count(self, date: Optional[datetime] = None) -> int:
        from sqlalchemy import func as sqlfunc
        date = date or datetime.now(tz=UTC)
        day_start = date.replace(hour=0, minute=0, second=0, microsecond=0)
        async with self.session() as sess:
            result = await sess.execute(
                select(sqlfunc.count(SignalRecord.id)).where(
                    SignalRecord.generated_at >= day_start,
                    SignalRecord.grade.in_(["A+", "A", "B"]),
                )
            )
            return result.scalar_one() or 0

    async def get_recent_signals(self, limit: int = 10) -> List[SignalRecord]:
        async with self.session() as sess:
            result = await sess.execute(
                select(SignalRecord)
                .order_by(SignalRecord.generated_at.desc())
                .limit(limit)
            )
            return list(result.scalars().all())

    # ── Trade operations ───────────────────────────────────────────────────

    async def save_trade(self, trade: PaperTrade, signal: SignalOutput) -> TradeRecord:
        async with self.session() as sess:
            async with sess.begin():
                rec = TradeRecord(
                    signal_id=trade.signal_id,
                    instrument_name=trade.instrument_name,
                    strategy=signal.strategy,
                    grade=signal.grade,
                    score=signal.score,
                    entry_price=trade.entry_fill.fill_price,
                    entry_qty=trade.entry_fill.fill_quantity,
                    entry_value_usd=trade.entry_fill.fill_value_usd,
                    entry_slippage_usd=trade.entry_fill.slippage_usd,
                    entry_dt=trade.entry_fill.filled_at,
                    status=trade.status,
                    eth_spot_entry=signal.eth_spot,
                    dvol_rank_entry=signal.dvol_rank_30d,
                    regime_entry=signal.regime,
                )
                sess.add(rec)
        return rec

    async def update_trade_outcome(self, outcome: TradeOutcome) -> None:
        async with self.session() as sess:
            async with sess.begin():
                await sess.execute(
                    update(TradeRecord)
                    .where(TradeRecord.signal_id == outcome.signal_id)
                    .values(
                        exit_price=outcome.exit_price,
                        exit_dt=outcome.exit_dt,
                        exit_reason=outcome.exit_reason,
                        pnl_usd=outcome.pnl_usd,
                        pnl_pct=outcome.pnl_pct,
                        total_pnl_usd=outcome.total_pnl_usd,
                        partial_exit_price=outcome.partial_exit_price,
                        partial_pnl_usd=outcome.partial_pnl_usd,
                        outcome=outcome.outcome,
                        hold_hours=outcome.hold_duration_hours,
                        status="CLOSED",
                    )
                )

    async def get_closed_trades(self, limit: int = 200) -> List[TradeRecord]:
        async with self.session() as sess:
            result = await sess.execute(
                select(TradeRecord)
                .where(TradeRecord.status == "CLOSED")
                .order_by(TradeRecord.entry_dt.desc())
                .limit(limit)
            )
            return list(result.scalars().all())

    async def get_open_trades(self) -> List[TradeRecord]:
        async with self.session() as sess:
            result = await sess.execute(
                select(TradeRecord).where(TradeRecord.status.in_(["OPEN", "PARTIAL"]))
            )
            return list(result.scalars().all())

    # ── Performance operations ─────────────────────────────────────────────

    async def save_performance(self, summary: PerformanceSummary) -> None:
        async with self.session() as sess:
            async with sess.begin():
                rec = PerformanceRecord(
                    window_label=summary.window_label,
                    total_trades=summary.total_trades,
                    wins=summary.wins,
                    losses=summary.losses,
                    win_rate=summary.win_rate,
                    total_pnl_usd=summary.total_pnl_usd,
                    avg_win_usd=summary.avg_win_usd,
                    avg_loss_usd=summary.avg_loss_usd,
                    profit_factor=summary.profit_factor,
                    max_drawdown_usd=summary.max_drawdown_usd,
                    expectancy_usd=summary.expectancy_usd,
                    score_accuracy=summary.score_accuracy,
                )
                sess.add(rec)

    async def get_latest_performance(self, window: str = "all_time") -> Optional[PerformanceRecord]:
        async with self.session() as sess:
            result = await sess.execute(
                select(PerformanceRecord)
                .where(PerformanceRecord.window_label == window)
                .order_by(PerformanceRecord.computed_at.desc())
                .limit(1)
            )
            return result.scalar_one_or_none()

    # ── Portfolio state ────────────────────────────────────────────────────

    async def save_portfolio_state(
        self,
        open_trades: int,
        open_calls: int,
        open_puts: int,
        daily_premium: float,
        loss_streak: int,
        stress_blocked: bool,
        stress_reason: Optional[str],
        total_pnl: float,
        daily_signals: int,
    ) -> None:
        async with self.session() as sess:
            async with sess.begin():
                rec = PortfolioStateRecord(
                    open_trades=open_trades,
                    open_calls=open_calls,
                    open_puts=open_puts,
                    daily_premium_spent_usd=daily_premium,
                    loss_streak=loss_streak,
                    stress_blocked=stress_blocked,
                    stress_block_reason=stress_reason,
                    total_pnl_usd=total_pnl,
                    daily_signals_sent=daily_signals,
                )
                sess.add(rec)

    async def get_latest_portfolio_state(self) -> Optional[PortfolioStateRecord]:
        async with self.session() as sess:
            result = await sess.execute(
                select(PortfolioStateRecord)
                .order_by(PortfolioStateRecord.snapshot_dt.desc())
                .limit(1)
            )
            return result.scalar_one_or_none()
