"""
app/database/models.py

SQLAlchemy async ORM models for the ETH Signal Bot.

Tables:
  - signals        : Generated signal records
  - candidates     : Option candidates evaluated per scan
  - trades         : Paper/live trade records
  - performance    : Aggregated performance snapshots
  - portfolio_state: Portfolio state snapshots
"""
from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


class SignalRecord(Base):
    __tablename__ = "signals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    signal_id = Column(String(50), unique=True, nullable=False, index=True)
    instrument_name = Column(String(100), nullable=False, index=True)
    option_type = Column(String(10), nullable=False)
    strike = Column(Float, nullable=False)
    expiry_str = Column(String(20), nullable=False)
    dte = Column(Float, nullable=False)
    dte_int = Column(Integer, nullable=False)

    strategy = Column(String(50), nullable=False)
    grade = Column(String(5), nullable=False, index=True)
    score = Column(Float, nullable=False)
    components_json = Column(Text, nullable=True)   # JSON blob

    entry_price = Column(Float, nullable=False)
    adjusted_entry_price = Column(Float, nullable=True)
    slippage_estimate = Column(Float, nullable=True)
    unit_size_usd = Column(Float, nullable=True)

    target_1_price = Column(Float, nullable=False)
    target_2_price = Column(Float, nullable=False)
    stop_loss_price = Column(Float, nullable=False)
    time_stop_dt = Column(DateTime(timezone=True), nullable=True)
    invalidation_spot_price = Column(Float, nullable=True)

    bias = Column(String(20), nullable=True)
    regime = Column(String(50), nullable=True)
    vol_regime = Column(String(30), nullable=True)
    iv_rv_ratio = Column(Float, nullable=True)
    dvol_rank_30d = Column(Float, nullable=True)
    mark_iv = Column(Float, nullable=True)
    realized_vol = Column(Float, nullable=True)
    put_call_skew = Column(Float, nullable=True)
    eth_spot = Column(Float, nullable=True)
    moneyness = Column(Float, nullable=True)

    status = Column(String(30), nullable=False, default="PENDING_ENTRY", index=True)
    generated_at = Column(DateTime(timezone=True), nullable=False, default=func.now())
    valid_until = Column(DateTime(timezone=True), nullable=True)
    notes_json = Column(Text, nullable=True)

    __table_args__ = (
        Index("ix_signals_status_grade", "status", "grade"),
        Index("ix_signals_generated_at", "generated_at"),
    )

    def set_components(self, components: dict) -> None:
        self.components_json = json.dumps(components)

    def get_components(self) -> dict:
        if not self.components_json:
            return {}
        return json.loads(self.components_json)

    def set_notes(self, notes: list) -> None:
        self.notes_json = json.dumps(notes)

    def get_notes(self) -> list:
        if not self.notes_json:
            return []
        return json.loads(self.notes_json)


class CandidateRecord(Base):
    __tablename__ = "candidates"

    id = Column(Integer, primary_key=True, autoincrement=True)
    scan_id = Column(String(50), nullable=False, index=True)
    instrument_name = Column(String(100), nullable=False)
    option_type = Column(String(10), nullable=False)
    strike = Column(Float, nullable=False)
    expiry_str = Column(String(20), nullable=False)
    dte_int = Column(Integer, nullable=False)
    mark_iv = Column(Float, nullable=True)
    open_interest = Column(Float, nullable=True)
    volume_24h = Column(Float, nullable=True)
    spread_pct = Column(Float, nullable=True)
    moneyness = Column(Float, nullable=True)
    passed_filter = Column(Boolean, nullable=False, default=False)
    filter_reject_reason = Column(String(200), nullable=True)
    score = Column(Float, nullable=True)
    grade = Column(String(5), nullable=True)
    evaluated_at = Column(DateTime(timezone=True), nullable=False, default=func.now())

    # `scan_id` already declares `index=True` above, which auto-creates
    # `ix_candidates_scan_id`. No additional Index() needed; defining one with
    # the same name causes "index already exists" on fresh DB initialization.


class TradeRecord(Base):
    __tablename__ = "trades"

    id = Column(Integer, primary_key=True, autoincrement=True)
    signal_id = Column(String(50), nullable=False, index=True)
    instrument_name = Column(String(100), nullable=False)
    strategy = Column(String(50), nullable=True)
    grade = Column(String(5), nullable=True)
    score = Column(Float, nullable=True)

    entry_price = Column(Float, nullable=False)
    entry_qty = Column(Float, nullable=True)
    entry_value_usd = Column(Float, nullable=True)
    entry_slippage_usd = Column(Float, nullable=True)
    entry_dt = Column(DateTime(timezone=True), nullable=False)

    partial_exit_price = Column(Float, nullable=True)
    partial_exit_qty = Column(Float, nullable=True)
    partial_exit_dt = Column(DateTime(timezone=True), nullable=True)
    partial_pnl_usd = Column(Float, nullable=True)

    exit_price = Column(Float, nullable=True)
    exit_qty = Column(Float, nullable=True)
    exit_value_usd = Column(Float, nullable=True)
    exit_slippage_usd = Column(Float, nullable=True)
    exit_dt = Column(DateTime(timezone=True), nullable=True)
    exit_reason = Column(String(50), nullable=True)

    pnl_usd = Column(Float, nullable=True)
    pnl_pct = Column(Float, nullable=True)
    total_pnl_usd = Column(Float, nullable=True)
    outcome = Column(String(20), nullable=True, index=True)
    hold_hours = Column(Float, nullable=True)
    status = Column(String(30), nullable=False, default="OPEN", index=True)

    eth_spot_entry = Column(Float, nullable=True)
    dvol_rank_entry = Column(Float, nullable=True)
    regime_entry = Column(String(50), nullable=True)

    __table_args__ = (
        Index("ix_trades_outcome_grade", "outcome", "grade"),
        Index("ix_trades_entry_dt", "entry_dt"),
    )


class PerformanceRecord(Base):
    __tablename__ = "performance"

    id = Column(Integer, primary_key=True, autoincrement=True)
    window_label = Column(String(20), nullable=False)
    total_trades = Column(Integer, nullable=False)
    wins = Column(Integer, nullable=False)
    losses = Column(Integer, nullable=False)
    win_rate = Column(Float, nullable=False)
    total_pnl_usd = Column(Float, nullable=False)
    avg_win_usd = Column(Float, nullable=True)
    avg_loss_usd = Column(Float, nullable=True)
    profit_factor = Column(Float, nullable=True)
    max_drawdown_usd = Column(Float, nullable=True)
    expectancy_usd = Column(Float, nullable=True)
    score_accuracy = Column(Float, nullable=True)
    computed_at = Column(DateTime(timezone=True), nullable=False, default=func.now())


class PortfolioStateRecord(Base):
    __tablename__ = "portfolio_state"

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_dt = Column(DateTime(timezone=True), nullable=False, default=func.now(), index=True)
    open_trades = Column(Integer, nullable=False, default=0)
    open_calls = Column(Integer, nullable=False, default=0)
    open_puts = Column(Integer, nullable=False, default=0)
    daily_premium_spent_usd = Column(Float, nullable=False, default=0.0)
    loss_streak = Column(Integer, nullable=False, default=0)
    stress_blocked = Column(Boolean, nullable=False, default=False)
    stress_block_reason = Column(String(200), nullable=True)
    total_pnl_usd = Column(Float, nullable=True)
    daily_signals_sent = Column(Integer, nullable=False, default=0)
