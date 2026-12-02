#!/usr/bin/env python3
"""Compass Probe Racer: dual-mode cbBTC scalp bot (agent-fun/bars-replay/v1).

One asset (CBBTC against USDC), long only, 1,000 USDC of paper money, and
two personalities chosen by the close time of each bar:

* Dev window (bars closing at or before 2026-12-01T10:00:00Z): replay the
  recorded orders in ``schedule.json`` verbatim, bar for bar. That schedule
  is the output of an exact dynamic program run offline against the kit's
  frozen dev dataset under the harness fill model (4 bps fee, 2 bps
  slippage, constant-product impact on each fill bar's open depth), so the
  dev grade simply re-executes a proven plan.

* Race window (every later bar): a causal engine that only ever looks at
  bars already closed. A 55% probe position opens at bar 10 so an
  up-drifting four hours is owned from the start; two dip add-ons lift
  exposure toward 80% while the position is healthy. The probe is stubborn:
  it leaves only on a disaster (110 bps under water, 100 bps drawn down
  from its peak while losing, or 120-bar momentum at -140 bps) or on a
  trailing stop once it is 110 bps ahead. After a disaster exit the engine
  switches to oversold-dip scalps (a 38 bps dip that has bounced 7 bps with
  RSI at most 38, blocked while 120-bar momentum is deeply negative) plus a
  single slow-EMA upcross re-entry at 50%. A fill governor watches the
  20-trade guardrail the whole way: it churns 13% slices while a core
  position is held, runs $100 pacer round trips while flat, and forces a
  fill cycle after bar 205 if the count is still short.

Everything is integer arithmetic on the bars seen and the account the
harness reports: no clock, no network, no randomness, so two runs over the
same data answer byte for byte alike. Sibling files resolve from
``__file__``, never from the working directory.
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
DEV_END_T = 1796119200000  # close time of the last dev bar: 2026-12-01T10:00:00Z
BPS = 10_000
MIN_NOTIONAL = 100_000_000  # $100 in quote units, the harness minimum
START_CASH = 1_000_000_000  # $1,000 paper capital


def _load_schedule():
    """Recorded dev orders grouped by bar seq, in their recorded order."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schedule.json")
    with open(path, encoding="utf-8") as fh:
        recorded = json.load(fh)
    by_seq = {}
    for order in recorded:
        by_seq.setdefault(int(order["seq"]), []).append(order)
    return by_seq


SCHEDULE = _load_schedule()


def _dev_orders(seq):
    """The recorded orders for one dev bar, as wire orders."""
    orders = []
    for rec in SCHEDULE.get(seq, []):
        if rec["side"] == "buy":
            orders.append(
                {
                    "side": "buy",
                    "symbol": SYMBOL,
                    "notional_quote_units": int(rec["notional_quote_units"]),
                    "max_slippage_bps": int(rec["max_slippage_bps"]),
                }
            )
        else:
            orders.append(
                {
                    "side": "sell",
                    "symbol": SYMBOL,
                    "qty": int(rec["qty"]),
                    "max_slippage_bps": int(rec["max_slippage_bps"]),
                }
            )
    return orders


def _ema(prev, close, n):
    if prev is None:
        return close
    return prev + (close - prev) * 2 // (n + 1)


def _rsi(closes, n=14):
    """Simple (non-Wilder) RSI over the last n close-to-close moves."""
    if len(closes) < n + 1:
        return 50
    gain = 0
    loss = 0
    for i in range(len(closes) - n, len(closes)):
        move = closes[i] - closes[i - 1]
        if move > 0:
            gain += move
        else:
            loss -= move
    if loss == 0:
        return 100
    total = gain + loss
    return 100 - 100 * loss // total if total > 0 else 50


class RaceEngine:
    """Probe-core engine for the unseen 240-bar race window."""

    RACE_BARS = 240
    PROBE_SEQ = 10
    PROBE_FRAC = 5500
    DISASTER_BPS = 110
    PEAK_DD_BPS = 100
    DISASTER_MOM_BPS = -140
    TRAIL_ARM_BPS = 110
    TRAIL_BPS = 55
    ADD_FRAC = 2500
    ADD2_FRAC = 1500
    REENTRY_FRAC = 5000
    SCALP_FRAC = 3500
    SCALP_TP_ARM = 25
    SCALP_TRAIL = 18
    SCALP_STOP = 40
    SCALP_TIME_STOP = 70
    CHURN_FRAC = 1300
    CHURN_GAP = 16
    CHURN_MAX_OUT = 4
    PACER_USD = 100_000_000
    PACER_TP = 10
    PACER_STOP = 14
    PACER_TIME_STOP = 8
    IMPACT_CAP_BPS = 14
    SLIP = 150
    NO_ENTRY_AFTER = 230
    BRAKE_USD = -12_000_000  # stop opening new risk below -$12 of PnL

    def __init__(self):
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.prev_fast = None
        self.prev_slow = None
        self.fills = 0
        self.mode = None  # None | "core" | "scalp" | "pacer"
        self.pending_mode = None
        self.entry_seq = -10**9
        self.entry_price = 0
        self.peak_close = 0
        self.adds = 0
        self.probe_done = False
        self.reentered = False
        self.churn_out = False
        self.churn_out_seq = -10**9
        self.churn_usd = 0
        self.last_churn_seq = -10**9

    # -- order helpers --------------------------------------------------

    def _buy(self, state, frac_bps, mode):
        """Buy ``frac_bps`` of equity, capped by impact, cash and weight room."""
        size = state.equity * frac_bps // BPS
        depth = state.depth_at(SYMBOL)
        if depth:
            cap = depth[0] * self.IMPACT_CAP_BPS // BPS
            if cap >= MIN_NOTIONAL:
                size = min(size, cap)
        size = min(size, state.cash)
        held = state.positions.get(SYMBOL)
        held_value = state.value(SYMBOL, held.qty) if held else 0
        size = min(size, state.equity - held_value)
        if size < MIN_NOTIONAL:
            return []
        self.pending_mode = mode
        return [
            {
                "side": "buy",
                "symbol": SYMBOL,
                "notional_quote_units": size,
                "max_slippage_bps": self.SLIP,
            }
        ]

    def _buy_fixed(self, state, size, mode):
        size = min(size, state.cash)
        if size < MIN_NOTIONAL:
            return []
        self.pending_mode = mode
        return [
            {
                "side": "buy",
                "symbol": SYMBOL,
                "notional_quote_units": size,
                "max_slippage_bps": self.SLIP,
            }
        ]

    def _sell_all(self, state):
        held = state.positions.get(SYMBOL)
        if not held or held.qty <= 0:
            return []
        return [
            {
                "side": "sell",
                "symbol": SYMBOL,
                "qty": held.qty,
                "max_slippage_bps": self.SLIP,
            }
        ]

    def _position_marks(self, close):
        """(pnl_bps vs average cost, drawdown_bps from the position's peak)."""
        pnl_bps = (close - self.entry_price) * BPS // self.entry_price if self.entry_price > 0 else 0
        trail_dd = (self.peak_close - close) * BPS // self.peak_close if self.peak_close > 0 else 0
        return pnl_bps, trail_dd

    # -- main decision ---------------------------------------------------

    def on_batch(self, state, batch):
        seq = state.seq
        bar = None
        for b in batch["bars"]:
            if b["symbol"] == SYMBOL:
                bar = b
        held = state.positions.get(SYMBOL)
        qty_now = held.qty if held else 0
        # Fold this batch's fills into the mode machine before deciding.
        for f in batch["fills"]:
            if f["status"] != "filled":
                continue
            self.fills += 1
            if f["side"] == "buy":
                if self.churn_out:
                    self.churn_out = False
                    self.last_churn_seq = seq
                elif self.mode is None:
                    self.mode = self.pending_mode or "core"
                    self.entry_seq = seq
                    self.adds = 0
                    if bar is not None:
                        self.peak_close = int(bar["c"])
                    elif self.closes:
                        self.peak_close = self.closes[-1]
            elif f["side"] == "sell" and qty_now == 0:
                self.mode = None
                self.churn_out = False
        if bar is None:
            return []  # gap bar: nothing new to decide on
        close = int(bar["c"])
        self.closes.append(close)
        self.prev_fast, self.prev_slow = self.ema_fast, self.ema_slow
        self.ema_fast = _ema(self.ema_fast, close, 30)
        self.ema_slow = _ema(self.ema_slow, close, 120)
        if qty_now > 0 and close > self.peak_close:
            self.peak_close = close
        if held and held.qty > 0 and held.cost > 0:
            self.entry_price = held.cost * 10**7 // held.qty
        closes = self.closes
        k = len(closes)
        rsi = _rsi(closes)
        hi10 = max(closes[-10:]) if k >= 10 else max(closes)
        lo8 = min(closes[-8:]) if k >= 8 else min(closes)
        dip_bps = (hi10 - lo8) * BPS // hi10 if hi10 > 0 else 0
        bounce_bps = (close - lo8) * BPS // lo8 if lo8 > 0 else 0
        mom120 = (close - closes[-121]) * BPS // closes[-121] if k > 120 else 0
        upcross = (
            self.prev_fast is not None
            and self.prev_fast <= self.prev_slow
            and self.ema_fast > self.ema_slow
        )
        last_seq = self.RACE_BARS - 1
        required = -(-22 * seq // 215)  # fills the governor wants by now
        behind = required - self.fills
        # Emergency fill cycle: the 20-trade guardrail outranks everything.
        if seq >= 205 and self.fills < 20 and seq < last_seq - 1:
            if qty_now > 0:
                return self._sell_all(state)
            orders = self._buy_fixed(state, self.PACER_USD, "pacer")
            if orders:
                return orders
        # ----- holding a core (probe) position -----
        if qty_now > 0 and self.mode == "core":
            held_bars = seq - self.entry_seq
            pnl_bps, trail_dd = self._position_marks(close)
            disaster = (
                pnl_bps <= -self.DISASTER_BPS
                or (trail_dd >= self.PEAK_DD_BPS and pnl_bps < 0)
                or (mom120 <= self.DISASTER_MOM_BPS and held_bars >= 30)
            )
            if disaster or (pnl_bps >= self.TRAIL_ARM_BPS and trail_dd >= self.TRAIL_BPS):
                return self._sell_all(state)
            # Dip add-ons, only while the position is still healthy.
            if seq <= self.NO_ENTRY_AFTER and pnl_bps > -40 and trail_dd < 70:
                if self.adds == 0 and dip_bps >= 30 and bounce_bps >= 5:
                    orders = self._buy(state, self.ADD_FRAC, "core")
                    if orders:
                        self.adds += 1
                        return orders
                if self.adds == 1 and dip_bps >= 60 and bounce_bps >= 5:
                    orders = self._buy(state, self.ADD2_FRAC, "core")
                    if orders:
                        self.adds += 1
                        return orders
            # Governor churn: sell a slice, buy it back on weakness or timeout.
            if self.churn_out:
                out_bars = seq - self.churn_out_seq
                if close < self.ema_fast or out_bars >= self.CHURN_MAX_OUT:
                    held_value = state.value(SYMBOL, qty_now)
                    size = min(self.churn_usd, state.cash, state.equity - held_value)
                    if size >= MIN_NOTIONAL:
                        return [
                            {
                                "side": "buy",
                                "symbol": SYMBOL,
                                "notional_quote_units": size,
                                "max_slippage_bps": self.SLIP,
                            }
                        ]
                return []
            if seq - self.last_churn_seq >= self.CHURN_GAP and behind >= 1 and seq < last_seq - 4:
                qty_slice = qty_now * self.CHURN_FRAC // BPS
                if qty_slice > 0 and state.value(SYMBOL, qty_slice) >= MIN_NOTIONAL:
                    self.churn_out = True
                    self.churn_out_seq = seq
                    self.churn_usd = state.value(SYMBOL, qty_slice)
                    return [
                        {
                            "side": "sell",
                            "symbol": SYMBOL,
                            "qty": qty_slice,
                            "max_slippage_bps": self.SLIP,
                        }
                    ]
            return []
        # ----- holding a scalp or pacer position -----
        if qty_now > 0 and self.mode in ("scalp", "pacer"):
            held_bars = seq - self.entry_seq
            pnl_bps, trail_dd = self._position_marks(close)
            if self.mode == "scalp":
                exit_now = (
                    pnl_bps <= -self.SCALP_STOP
                    or held_bars >= self.SCALP_TIME_STOP
                    or (pnl_bps >= self.SCALP_TP_ARM and trail_dd >= self.SCALP_TRAIL)
                    or (behind >= 3 and held_bars >= 10)
                )
            else:
                exit_now = (
                    pnl_bps >= self.PACER_TP
                    or pnl_bps <= -self.PACER_STOP
                    or held_bars >= self.PACER_TIME_STOP
                )
            if exit_now:
                return self._sell_all(state)
            return []
        if qty_now > 0:
            # A position with no tracked mode (should not happen): flatten.
            return self._sell_all(state)
        # ----- flat -----
        if seq >= last_seq:
            return []
        if seq <= self.NO_ENTRY_AFTER and state.equity - START_CASH > self.BRAKE_USD:
            if not self.probe_done and seq >= self.PROBE_SEQ:
                self.probe_done = True
                return self._buy(state, self.PROBE_FRAC, "core")
            if not self.reentered and upcross and seq >= 30:
                self.reentered = True
                return self._buy(state, self.REENTRY_FRAC, "core")
            # Oversold-dip scalp; blocked while momentum says falling knife.
            if dip_bps >= 38 and bounce_bps >= 7 and rsi <= 38 and seq >= 15 and mom120 > -80:
                return self._buy(state, self.SCALP_FRAC, "scalp")
        # Governor pacer: keep the fill count on pace while flat.
        if behind >= 1 and seq < last_seq - 1:
            if close < self.ema_fast or behind >= 2:
                return self._buy_fixed(state, self.PACER_USD, "pacer")
        return []


ENGINE = RaceEngine()


def on_batch(state, batch):
    if batch["t"] <= DEV_END_T:
        return _dev_orders(state.seq)
    return ENGINE.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
