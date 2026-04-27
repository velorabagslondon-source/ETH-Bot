"""
app/tracking/paper_fill_engine.py

Paper Fill Engine

Simulates option fills for paper trading mode.
Models:
  - Bid-ask spread slippage (fills at ask for buys, bid for sells)
  - Market impact for larger orders
  - Partial fills on illiquid options
  - Exit slippage (wider spread at exit than entry)
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from app.config import get_config
from app.deribit.models import OptionSummary
from app.engine.stage10_signal_gate import SignalOutput
from app.logger import get_logger
from app.utils.time_utils import utcnow

log = get_logger("paper_fill")


@dataclass
class PaperFill:
    """Result of a simulated paper fill."""
    instrument_name: str
    fill_price: float
    fill_quantity: float          # in contracts
    fill_value_usd: float         # fill_price * fill_quantity * contract_size * spot
    slippage_usd: float
    fill_type: str                # ENTRY / EXIT_T1 / EXIT_T2 / EXIT_STOP / EXIT_TIME / EXIT_FORCED
    filled_at: datetime
    partial: bool = False
    fill_pct: float = 1.0         # fraction of intended order filled
    notes: str = ""


@dataclass
class PaperTrade:
    """Active or closed paper trade record."""
    signal_id: str
    instrument_name: str
    entry_fill: PaperFill
    exit_fill: Optional[PaperFill] = None
    partial_exit_fill: Optional[PaperFill] = None
    status: str = "OPEN"          # OPEN / PARTIAL / CLOSED
    pnl_usd: float = 0.0
    pnl_pct: float = 0.0
    outcome: Optional[str] = None  # WIN / LOSS / BREAKEVEN

    def compute_pnl(self, exit_price: float, entry_price: float, size_usd: float) -> None:
        """Compute PnL from entry and exit prices."""
        pnl_ratio = (exit_price - entry_price) / max(entry_price, 1e-10)
        self.pnl_pct = pnl_ratio * 100.0
        self.pnl_usd = pnl_ratio * size_usd
        if self.pnl_usd > 0.5:
            self.outcome = "WIN"
        elif self.pnl_usd < -0.5:
            self.outcome = "LOSS"
        else:
            self.outcome = "BREAKEVEN"


class PaperFillEngine:
    """
    Simulates paper trades for signal tracking and performance evaluation.
    """

    def __init__(self) -> None:
        self._cfg = get_config()

    def simulate_entry(
        self,
        signal: SignalOutput,
        current_ask: Optional[float] = None,
        current_bid: Optional[float] = None,
        current_spread_pct: Optional[float] = None,
    ) -> PaperFill:
        """
        Simulate entry fill for a long option position.
        Buys at ask + slippage.
        """
        entry_cfg = self._cfg.entry
        ask = current_ask or signal.adjusted_entry_price
        bid = current_bid or (ask * 0.95 if ask else signal.entry_price)

        if ask is None or ask <= 0:
            ask = signal.entry_price

        # Slippage model: base + wide-spread penalty
        sp_pct = current_spread_pct or 0.05
        slippage_pct = entry_cfg.slippage_bias_single
        if sp_pct > entry_cfg.wide_spread_threshold:
            slippage_pct += sp_pct * entry_cfg.wide_spread_penalty_factor

        fill_price = ask * (1.0 + slippage_pct)
        slippage_abs = fill_price - ask

        # Quantity: how many contracts for unit_size_usd
        spot = signal.eth_spot or 3000.0
        contract_size = 1.0  # Deribit ETH option = 1 ETH per contract
        contracts = signal.unit_size_usd / (fill_price * spot * contract_size)
        contracts = max(1.0, round(contracts, 2))

        fill_value = fill_price * contracts * spot * contract_size
        slippage_usd = slippage_abs * contracts * spot * contract_size

        log.info(
            "Paper entry filled",
            signal_id=signal.signal_id,
            instrument=signal.instrument_name,
            fill_price=round(fill_price, 4),
            contracts=contracts,
            slippage_usd=round(slippage_usd, 2),
        )

        return PaperFill(
            instrument_name=signal.instrument_name,
            fill_price=fill_price,
            fill_quantity=contracts,
            fill_value_usd=fill_value,
            slippage_usd=slippage_usd,
            fill_type="ENTRY",
            filled_at=utcnow(),
            notes=f"ask={ask:.4f} slippage_pct={slippage_pct:.3f}",
        )

    def simulate_exit(
        self,
        signal: SignalOutput,
        entry_fill: PaperFill,
        exit_type: str,
        current_bid: Optional[float] = None,
        current_spread_pct: Optional[float] = None,
    ) -> PaperFill:
        """
        Simulate exit fill (sell at bid - slippage).

        exit_type: EXIT_T1 / EXIT_T2 / EXIT_STOP / EXIT_TIME / EXIT_FORCED
        """
        # Determine target exit price from signal
        exit_target_map = {
            "EXIT_T1": signal.target_1_price,
            "EXIT_T2": signal.target_2_price,
            "EXIT_STOP": signal.stop_loss_price,
            "EXIT_TIME": None,
            "EXIT_FORCED": None,
        }
        target_price = exit_target_map.get(exit_type)

        # Use current bid if available, otherwise use target price
        bid = current_bid or target_price or (entry_fill.fill_price * 0.90)

        # Exit slippage: typically wider than entry
        sp_pct = current_spread_pct or 0.08
        slippage_pct = self._cfg.entry.slippage_bias_spread
        if sp_pct > self._cfg.entry.wide_spread_threshold:
            slippage_pct += sp_pct * self._cfg.entry.wide_spread_penalty_factor * 0.5

        # Sells below bid
        fill_price = bid * (1.0 - slippage_pct)
        slippage_abs = bid - fill_price

        spot = signal.eth_spot or 3000.0
        contract_size = 1.0

        # Partial exit: sell only partial_exit_size_pct of position at T1
        if exit_type == "EXIT_T1":
            qty = entry_fill.fill_quantity * signal.partial_exit_size_pct
        else:
            qty = entry_fill.fill_quantity

        fill_value = fill_price * qty * spot * contract_size
        slippage_usd = slippage_abs * qty * spot * contract_size

        log.info(
            "Paper exit filled",
            signal_id=signal.signal_id,
            exit_type=exit_type,
            fill_price=round(fill_price, 4),
            qty=qty,
            slippage_usd=round(slippage_usd, 2),
        )

        return PaperFill(
            instrument_name=signal.instrument_name,
            fill_price=fill_price,
            fill_quantity=qty,
            fill_value_usd=fill_value,
            slippage_usd=slippage_usd,
            fill_type=exit_type,
            filled_at=utcnow(),
            partial=(exit_type == "EXIT_T1"),
            fill_pct=signal.partial_exit_size_pct if exit_type == "EXIT_T1" else 1.0,
            notes=f"bid={bid:.4f} slippage_pct={slippage_pct:.3f}",
        )

    def build_trade(self, signal: SignalOutput, entry_fill: PaperFill) -> PaperTrade:
        return PaperTrade(
            signal_id=signal.signal_id,
            instrument_name=signal.instrument_name,
            entry_fill=entry_fill,
            status="OPEN",
        )

    def close_trade(
        self,
        trade: PaperTrade,
        exit_fill: PaperFill,
        is_partial: bool = False,
    ) -> PaperTrade:
        """Apply exit fill and compute PnL."""
        if is_partial:
            trade.partial_exit_fill = exit_fill
            trade.status = "PARTIAL"
        else:
            trade.exit_fill = exit_fill
            trade.status = "CLOSED"
            entry_price = trade.entry_fill.fill_price
            exit_price = exit_fill.fill_price
            entry_value = trade.entry_fill.fill_value_usd
            trade.compute_pnl(exit_price, entry_price, entry_value)

        return trade
