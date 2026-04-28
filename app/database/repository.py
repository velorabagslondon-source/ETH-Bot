"""
app/database/repository.py

Repository layer for all database operations.

Implementation note (Android / High Sierra compatibility):
The original implementation used SQLAlchemy's async API (``create_async_engine``
+ ``aiosqlite``), which transitively depends on ``greenlet``. ``greenlet`` has
no prebuilt cp39 wheel for macOS 10.13 and no python-for-android recipe that
works out-of-the-box for ARM64, so installing it requires a working C/C++
toolchain on the target — which is not available on the user's High Sierra Mac
and is awkward to provide via Buildozer.

This module now uses **sync SQLAlchemy + the stdlib ``sqlite3`` driver**, which
is pure-Python from the application's perspective and bundled with CPython on
every supported platform. To keep the public API and all caller code unchanged,
each method is still ``async def`` but offloads the blocking SQLAlchemy work to
a worker thread via ``asyncio.to_thread`` (Python 3.9+).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import create_engine, func as sqlfunc, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_config
from app.database.models import (
    Base,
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


def _normalise_sync_url(url: str) -> str:
    """Strip async driver hints so sync SQLAlchemy can open the same SQLite file."""
    if url.startswith("sqlite+aiosqlite://"):
        return "sqlite://" + url[len("sqlite+aiosqlite://"):]
    if url.startswith("postgresql+asyncpg://"):
        return "postgresql://" + url[len("postgresql+asyncpg://"):]
    return url


class Database:
    """Sync SQLAlchemy database manager exposing an async-shaped interface."""

    def __init__(self, url: Optional[str] = None) -> None:
        cfg = get_config()
        raw_url = url or cfg.database_url
        self._url = _normalise_sync_url(raw_url)
        self._engine: Engine = create_engine(
            self._url,
            echo=False,
            future=True,
            connect_args={"check_same_thread": False} if "sqlite" in self._url else {},
        )
        self._session_factory = sessionmaker(
            self._engine,
            expire_on_commit=False,
            class_=Session,
            future=True,
        )

    # ── Lifecycle ──────────────────────────────────────────────────────────

    async def init_db(self) -> None:
        """Create all tables if they don't exist."""
        await asyncio.to_thread(self._init_db_sync)
        log.info("Database initialized", url=self._url)

    def _init_db_sync(self) -> None:
        Base.metadata.create_all(self._engine)

    async def close(self) -> None:
        await asyncio.to_thread(self._engine.dispose)

    def session(self) -> Session:
        return self._session_factory()

    # ── Signal operations ──────────────────────────────────────────────────

    async def save_signal(self, signal: SignalOutput) -> SignalRecord:
        rec = await asyncio.to_thread(self._save_signal_sync, signal)
        log.debug("Signal saved", signal_id=signal.signal_id)
        return rec

    def _save_signal_sync(self, signal: SignalOutput) -> SignalRecord:
        with self.session() as sess:
            with sess.begin():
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
            sess.refresh(rec)
            sess.expunge(rec)
        return rec

    async def get_signal(self, signal_id: str) -> Optional[SignalRecord]:
        return await asyncio.to_thread(self._get_signal_sync, signal_id)

    def _get_signal_sync(self, signal_id: str) -> Optional[SignalRecord]:
        with self.session() as sess:
            result = sess.execute(
                select(SignalRecord).where(SignalRecord.signal_id == signal_id)
            )
            rec = result.scalar_one_or_none()
            if rec is not None:
                sess.expunge(rec)
            return rec

    async def get_active_signals(self) -> List[SignalRecord]:
        return await asyncio.to_thread(self._get_active_signals_sync)

    def _get_active_signals_sync(self) -> List[SignalRecord]:
        with self.session() as sess:
            result = sess.execute(
                select(SignalRecord).where(
                    SignalRecord.status.in_(["PENDING_ENTRY", "ACTIVE"])
                )
            )
            recs = list(result.scalars().all())
            for rec in recs:
                sess.expunge(rec)
            return recs

    async def update_signal_status(self, signal_id: str, status: str) -> None:
        await asyncio.to_thread(self._update_signal_status_sync, signal_id, status)

    def _update_signal_status_sync(self, signal_id: str, status: str) -> None:
        with self.session() as sess:
            with sess.begin():
                sess.execute(
                    update(SignalRecord)
                    .where(SignalRecord.signal_id == signal_id)
                    .values(status=status)
                )

    async def get_daily_signal_count(self, date: Optional[datetime] = None) -> int:
        return await asyncio.to_thread(self._get_daily_signal_count_sync, date)

    def _get_daily_signal_count_sync(self, date: Optional[datetime]) -> int:
        date = date or datetime.now(tz=UTC)
        day_start = date.replace(hour=0, minute=0, second=0, microsecond=0)
        with self.session() as sess:
            result = sess.execute(
                select(sqlfunc.count(SignalRecord.id)).where(
                    SignalRecord.generated_at >= day_start,
                    SignalRecord.grade.in_(["A+", "A", "B"]),
                )
            )
            return int(result.scalar_one() or 0)

    async def get_recent_signals(self, limit: int = 10) -> List[SignalRecord]:
        return await asyncio.to_thread(self._get_recent_signals_sync, limit)

    def _get_recent_signals_sync(self, limit: int) -> List[SignalRecord]:
        with self.session() as sess:
            result = sess.execute(
                select(SignalRecord)
                .order_by(SignalRecord.generated_at.desc())
                .limit(limit)
            )
            recs = list(result.scalars().all())
            for rec in recs:
                sess.expunge(rec)
            return recs

    # ── Trade operations ───────────────────────────────────────────────────

    async def save_trade(self, trade: PaperTrade, signal: SignalOutput) -> TradeRecord:
        return await asyncio.to_thread(self._save_trade_sync, trade, signal)

    def _save_trade_sync(self, trade: PaperTrade, signal: SignalOutput) -> TradeRecord:
        with self.session() as sess:
            with sess.begin():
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
            sess.refresh(rec)
            sess.expunge(rec)
        return rec

    async def update_trade_outcome(self, outcome: TradeOutcome) -> None:
        await asyncio.to_thread(self._update_trade_outcome_sync, outcome)

    def _update_trade_outcome_sync(self, outcome: TradeOutcome) -> None:
        with self.session() as sess:
            with sess.begin():
                sess.execute(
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
        return await asyncio.to_thread(self._get_closed_trades_sync, limit)

    def _get_closed_trades_sync(self, limit: int) -> List[TradeRecord]:
        with self.session() as sess:
            result = sess.execute(
                select(TradeRecord)
                .where(TradeRecord.status == "CLOSED")
                .order_by(TradeRecord.entry_dt.desc())
                .limit(limit)
            )
            recs = list(result.scalars().all())
            for rec in recs:
                sess.expunge(rec)
            return recs

    async def get_open_trades(self) -> List[TradeRecord]:
        return await asyncio.to_thread(self._get_open_trades_sync)

    def _get_open_trades_sync(self) -> List[TradeRecord]:
        with self.session() as sess:
            result = sess.execute(
                select(TradeRecord).where(TradeRecord.status.in_(["OPEN", "PARTIAL"]))
            )
            recs = list(result.scalars().all())
            for rec in recs:
                sess.expunge(rec)
            return recs

    # ── Performance operations ─────────────────────────────────────────────

    async def save_performance(self, summary: PerformanceSummary) -> None:
        await asyncio.to_thread(self._save_performance_sync, summary)

    def _save_performance_sync(self, summary: PerformanceSummary) -> None:
        with self.session() as sess:
            with sess.begin():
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

    async def get_latest_performance(
        self, window: str = "all_time"
    ) -> Optional[PerformanceRecord]:
        return await asyncio.to_thread(self._get_latest_performance_sync, window)

    def _get_latest_performance_sync(self, window: str) -> Optional[PerformanceRecord]:
        with self.session() as sess:
            result = sess.execute(
                select(PerformanceRecord)
                .where(PerformanceRecord.window_label == window)
                .order_by(PerformanceRecord.computed_at.desc())
                .limit(1)
            )
            rec = result.scalar_one_or_none()
            if rec is not None:
                sess.expunge(rec)
            return rec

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
        await asyncio.to_thread(
            self._save_portfolio_state_sync,
            open_trades,
            open_calls,
            open_puts,
            daily_premium,
            loss_streak,
            stress_blocked,
            stress_reason,
            total_pnl,
            daily_signals,
        )

    def _save_portfolio_state_sync(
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
        with self.session() as sess:
            with sess.begin():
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
        return await asyncio.to_thread(self._get_latest_portfolio_state_sync)

    def _get_latest_portfolio_state_sync(self) -> Optional[PortfolioStateRecord]:
        with self.session() as sess:
            result = sess.execute(
                select(PortfolioStateRecord)
                .order_by(PortfolioStateRecord.snapshot_dt.desc())
                .limit(1)
            )
            rec = result.scalar_one_or_none()
            if rec is not None:
                sess.expunge(rec)
            return rec
