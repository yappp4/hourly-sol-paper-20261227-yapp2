#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Hourly paper trader for the solana-bars-1h replay.

Protocol: ``agent-fun/bars-replay/v1``. The harness sends one ``hello``
message, then a ``batch`` of hourly bars per step; this program answers
every batch with a ``reply`` carrying its orders. A decision made on one
bar is filled by the harness at the following bar's open, after fees,
slippage and pool impact.

How the allocation is decided
------------------------------
1. Read every symbol's tape. A name earns a *trend* score when price sits
   above its slow EMA with positive 12h momentum, scaled by how cleanly
   it travelled (efficiency ratio). A name that has been washed out --
   deep negative z-score against its 24h mean, tape no longer falling,
   not trending down hard -- earns a smaller *mean-reversion* score.
2. Size the whole book from market breadth, i.e. the share of symbols in
   an uptrend. Broad strength puts nearly all capital to work, because
   buy-and-hold is the bar and cash forfeits a rally. Broad weakness
   parks most capital in cash, because not holding a falling tape is
   how buy-and-hold gets beaten there.
3. Spread the budget over a diversified base weight per name, tilted up
   by that name's regime score and capped per name, with capped names
   handing their excess to the rest (water-filling).
4. Pace the trading: allocation changes only every twelfth bar and only
   outside a tolerance band, so the round-trip cost cannot grind the
   edge away. Protective stops are exempt from the pacing and are
   checked on every single bar.
5. Guard the minimum-trades rule: if pacing produced too few orders by
   bar 30, small rotations in the most liquid name top the count up.

The bot is a pure function of the bars it has seen: standard library
only, no clock, no environment lookups, no randomness, and nothing is
resolved relative to the process working directory.
"""

import json
import math
import os
import sys

# Anchor for any future file access: derived from __file__, never from
# the cwd, because the grader launches the bot from an unrelated folder.
BOT_DIR = os.path.dirname(os.path.abspath(__file__))

# --- indicator windows (in hourly bars) -----------------------------------
FAST_SPAN = 6            # fast EMA span
SLOW_SPAN = 18           # slow EMA span; price above it means uptrend side
MOMENTUM_BARS = 12       # lookback for the headline momentum reading
ZSCORE_BARS = 24         # window for the washout z-score

# --- portfolio shaping ------------------------------------------------------
PER_NAME_CAP = 0.22      # target-weight ceiling per symbol (harness: 0.25)
BASE_WEIGHT = 0.45       # every name keeps this much tilt before its score
MIN_TARGET = 0.02        # targets thinner than this are dropped entirely

# --- trading pace and cost control ------------------------------------------
REBALANCE_GAP = 12       # bars between allocation changes (stops exempt)
DRIFT_BAND = 0.04        # ignore target drift under 4% of equity
MIN_ORDER_SHARE = 0.02   # ignore buy orders under 2% of equity
SLIPPAGE_LIMIT_BPS = 250  # worst acceptable fill move vs latest close

# --- minimum-trades safeguard -------------------------------------------------
GUARDRAIL_FROM_BAR = 30  # start topping the trade count up from here
GUARDRAIL_GOAL = 10      # orders to have sent (the guardrail floor is 8)


# ---------------------------------------------------------------------------
# Small numeric helpers
# ---------------------------------------------------------------------------

def ema_last(values, span):
    """Final value of an EMA seeded with the first observation."""
    smoothing = 2.0 / (span + 1.0)
    level = values[0]
    for value in values[1:]:
        level += smoothing * (value - level)
    return level


def pct_change(closes, bars_back):
    """Relative move over the last ``bars_back`` bars (clamped to data)."""
    back = min(bars_back, len(closes) - 1)
    if back <= 0:
        return 0.0
    return closes[-1] / closes[-1 - back] - 1.0


def log_returns(closes):
    """Bar-to-bar log returns, skipping any non-positive prints."""
    out = []
    for i in range(1, len(closes)):
        if closes[i] > 0 and closes[i - 1] > 0:
            out.append(math.log(closes[i] / closes[i - 1]))
    return out


def population_stdev(values):
    """Standard deviation of a sample treated as the whole population."""
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))


def clamp01(x):
    return max(0.0, min(1.0, x))


# ---------------------------------------------------------------------------
# Per-symbol tape reading
# ---------------------------------------------------------------------------

class TapeReading:
    """Everything the allocator needs to know about one symbol right now.

    Built fresh from the symbol's close history on every batch. The two
    regime scores (``trend`` and ``washout``) are combined into a single
    ``score`` by taking whichever reading is stronger, so a name is
    bought either because it is going up cleanly or because it has been
    sold down far enough to bounce -- never for both reasons at once.
    """

    __slots__ = ("symbol", "closes", "price", "ema_fast", "ema_slow",
                 "momentum", "momentum_long", "zscore", "efficiency",
                 "volatility", "trend", "washout", "score")

    def __init__(self, symbol, closes):
        self.symbol = symbol
        self.closes = closes
        self.price = closes[-1]
        self.ema_fast = ema_last(closes, FAST_SPAN)
        self.ema_slow = ema_last(closes, SLOW_SPAN)
        self.momentum = pct_change(closes, MOMENTUM_BARS)
        self.momentum_long = pct_change(closes, 2 * MOMENTUM_BARS)
        self.zscore = self._zscore(closes)
        returns = log_returns(closes[-25:])
        self.volatility = population_stdev(returns[-24:]) if returns else 0.0
        self.efficiency = self._efficiency(returns)
        self.trend = self._trend_score()
        self.washout = self._washout_score()
        self.score = max(self.trend, self.washout)

    @staticmethod
    def _zscore(closes):
        """How many standard deviations price sits from its 24h mean."""
        window = closes[-ZSCORE_BARS:]
        spread = population_stdev(window)
        if spread <= 0:
            return 0.0
        return (closes[-1] - sum(window) / len(window)) / spread

    @staticmethod
    def _efficiency(returns):
        """Net travel divided by gross travel over the last day.

        Near 1 the tape marched in one direction; near 0 it chopped
        sideways and any momentum reading is mostly noise.
        """
        if len(returns) < 6:
            return 0.0
        recent = returns[-24:]
        gross = sum(abs(r) for r in recent)
        if gross <= 0:
            return 0.0
        return abs(sum(recent)) / gross

    def _trend_score(self):
        """Reward clean uptrends; discount bounces inside bigger falls."""
        if self.price <= self.ema_slow or self.momentum <= 0:
            return 0.0
        # Momentum strength saturates at +12% over the lookback.
        strength = min(self.momentum, 0.12) / 0.12
        # A choppy tape (low efficiency) earns only part of the score.
        quality = 0.45 + 0.55 * clamp01(self.efficiency / 0.35)
        score = (0.35 + 0.65 * strength) * quality
        if self.ema_fast > self.ema_slow:
            score *= 1.15        # fast average confirms the direction
        if self.momentum_long < -0.04:
            score *= 0.55        # rally inside a larger downtrend: halve it
        return score

    def _washout_score(self):
        """Reward deep sell-offs that have stopped falling.

        All three gates must pass: the z-score is deeply negative, the
        last few bars are no longer dropping, and the tape is not in a
        hard directional downtrend (which would make this catching a
        falling knife rather than buying a washout).
        """
        if self.zscore >= -1.5 or self.efficiency >= 0.45:
            return 0.0
        recent = log_returns(self.closes[-4:])
        if not recent or sum(recent) <= -0.01:
            return 0.0           # still in free-fall: wait
        depth = clamp01((-self.zscore - 1.5) / 1.5)
        score = 0.25 + 0.45 * depth
        if self.momentum_long < -0.10:
            score *= 0.5         # structural decline, not a dip
        return score

    @property
    def in_uptrend(self):
        """Breadth vote: above the slow EMA with positive momentum."""
        return self.price > self.ema_slow and self.momentum > 0


# ---------------------------------------------------------------------------
# How much of the book to deploy
# ---------------------------------------------------------------------------

def invested_fraction(breadth, any_washout):
    """Total exposure implied by the share of symbols in an uptrend.

    The steps are deliberately coarse: breadth is a noisy gauge, and a
    smooth formula would churn the book on every small wiggle. The
    floor keeps a small stake working when washed-out names offer a
    mean-reversion bounce, and almost nothing otherwise.
    """
    if breadth >= 0.70:
        return 0.98
    if breadth >= 0.55:
        return 0.90
    if breadth >= 0.42:
        return 0.76
    if breadth >= 0.28:
        return 0.56
    if breadth >= 0.14:
        return 0.36
    return 0.20 if any_washout else 0.10


# ---------------------------------------------------------------------------
# The stateful allocator
# ---------------------------------------------------------------------------

class Allocator:
    """Owns the bot's memory across batches.

    State kept between steps: each symbol's close history, the peak
    price seen since each held position was opened (for trailing
    stops), how many orders have been sent so far (for the guardrail),
    and a counter for client order ids.
    """

    def __init__(self, hello):
        self.symbols = [entry["symbol"] for entry in hello["symbols"]]
        self.qty_scale = {e["symbol"]: e["qty_scale"]
                          for e in hello["symbols"]}
        self.price_scale = {e["symbol"]: e["price_scale"]
                            for e in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup_bars = int(hello.get("warmup_bars", 0) or 0)
        self.order_cap = int(hello["caps"]["max_orders_per_bar"])
        self.history = {symbol: [] for symbol in self.symbols}
        self.peaks = {}
        self.orders_sent = 0
        self.seq = -1
        self._order_counter = 0

    # -- plumbing -----------------------------------------------------------

    def _client_id(self):
        self._order_counter += 1
        return "o%d" % self._order_counter

    def _position_value(self, symbol, qty, price):
        """Quote-unit value of ``qty`` units at ``price``, integer math.

        Quantities and prices arrive scaled by per-symbol powers of ten;
        this converts a holding into the same quote units the account
        reports cash and equity in, without floating-point drift.
        """
        numerator = qty * price * 10 ** self.quote_scale
        denominator = 10 ** (self.qty_scale[symbol]
                             + self.price_scale[symbol])
        return numerator // denominator

    def _sell_order(self, symbol, qty):
        return {"side": "sell", "client_id": self._client_id(),
                "symbol": symbol, "qty": str(qty),
                "max_slippage_bps": SLIPPAGE_LIMIT_BPS}

    def _buy_order(self, symbol, notional):
        return {"side": "buy", "client_id": self._client_id(),
                "symbol": symbol,
                "notional_quote_units": str(notional),
                "max_slippage_bps": SLIPPAGE_LIMIT_BPS}

    # -- main step ------------------------------------------------------------

    def on_batch(self, batch):
        """Fold one batch of bars in and return this step's orders."""
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            if bar["symbol"] in self.history:
                self.history[bar["symbol"]].append(int(bar["c"]))
        if self.seq < self.warmup_bars:
            return []

        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        if equity <= 0:
            return []
        held = {p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
                for p in account["positions"]}

        readings = {}
        for symbol in self.symbols:
            closes = self.history[symbol]
            if len(closes) >= 3:
                readings[symbol] = TapeReading(symbol, closes)
        if not readings:
            return []

        self._refresh_peaks(readings, held)

        orders = []
        # Stops run every bar; rebalancing is paced; the guardrail only
        # ever fills a completely quiet step.
        stopped = self._run_stops(readings, held, orders)
        if self.seq % REBALANCE_GAP == 0 or self.seq < 3:
            self._rebalance(readings, held, cash, equity, stopped, orders)
        self._top_up_trade_count(readings, held, cash, equity, orders)

        orders = orders[:self.order_cap]
        self.orders_sent += len(orders)
        return orders

    def _refresh_peaks(self, readings, held):
        """Track each held name's highest close since it was opened."""
        for symbol, reading in readings.items():
            if symbol in held:
                previous = self.peaks.get(symbol, reading.price)
                self.peaks[symbol] = max(previous, reading.price)
            else:
                self.peaks.pop(symbol, None)

    # -- protective stops -----------------------------------------------------

    def _run_stops(self, readings, held, orders):
        """Exit held names that break their trailing or hard stop.

        The trailing distance scales with the name's hourly volatility
        (clamped to 6.5--12%): a quiet name gets a tight leash, a wild
        one enough room that ordinary noise does not shake it out. The
        hard stop is a flat 8% below average cost, whatever the peak
        was. Returns the set of symbols stopped out so the rebalancer
        does not immediately buy them back in the same step.
        """
        stopped = set()
        for symbol in sorted(held):
            qty, cost = held[symbol]
            reading = readings.get(symbol)
            if reading is None or qty <= 0:
                continue
            value = self._position_value(symbol, qty, reading.price)
            peak_price = self.peaks.get(symbol, reading.price)
            peak_value = self._position_value(symbol, qty, peak_price)
            trail = max(0.065, min(0.12, 7.0 * reading.volatility))
            trailing_broken = (peak_value > 0
                               and value < peak_value * (1 - trail))
            hard_broken = cost > 0 and value < cost * 0.92
            if trailing_broken or hard_broken:
                orders.append(self._sell_order(symbol, qty))
                stopped.add(symbol)
        return stopped

    # -- target weights ---------------------------------------------------------

    def _target_weights(self, readings):
        """Turn breadth + regime scores into per-symbol target weights.

        Every name starts from the same base tilt; its regime score is
        added on top, so a strong trend or a deep washout roughly
        doubles a name's share while a signal-less name still holds a
        reduced stake (the diversified base is what keeps the book
        close to buy-and-hold when the tape rallies). Shares are then
        water-filled under the per-name cap: any name whose fair share
        exceeds the cap is pinned at the cap and the excess is
        redistributed among the names still below it.
        """
        breadth = (sum(1 for r in readings.values() if r.in_uptrend)
                   / max(len(readings), 1))
        budget = invested_fraction(
            breadth, any(r.washout > 0 for r in readings.values()))
        tilts = {symbol: BASE_WEIGHT + r.score
                 for symbol, r in readings.items()}
        if budget <= 0 or not tilts:
            return {}

        targets = {}
        remaining = budget
        pool = dict(tilts)
        while pool and remaining > 0.001:
            pool_total = sum(pool.values())
            pinned = [symbol for symbol, tilt in pool.items()
                      if remaining * tilt / pool_total >= PER_NAME_CAP]
            if not pinned:
                for symbol, tilt in pool.items():
                    targets[symbol] = remaining * tilt / pool_total
                break
            for symbol in pinned:
                targets[symbol] = PER_NAME_CAP
                remaining -= PER_NAME_CAP
                del pool[symbol]
        # Dust targets are not worth an order's transaction cost.
        return {s: w for s, w in targets.items() if w >= MIN_TARGET}

    # -- moving toward the targets -------------------------------------------

    def _rebalance(self, readings, held, cash, equity, stopped, orders):
        """Emit the orders that move holdings toward the target weights.

        Only drift outside the tolerance band trades. Buys are sized
        against cash already on hand: sells decided in this same step
        fill at the next open, so their proceeds cannot fund buys yet.
        A buy is additionally capped so the resulting position stays
        under 24% of equity, inside the harness's 25% ceiling even if
        the fill price moves.
        """
        targets = self._target_weights(readings)
        spendable = cash
        for symbol in sorted(set(held) | set(targets)):
            if symbol in stopped:
                continue
            reading = readings.get(symbol)
            if reading is None:
                continue
            qty = held.get(symbol, (0, 0))[0]
            current = (self._position_value(symbol, qty, reading.price)
                       if qty else 0)
            target_value = int(targets.get(symbol, 0.0) * equity)
            drift = target_value - current
            if abs(drift) < DRIFT_BAND * equity:
                continue
            if drift < 0 and qty > 0:
                spendable = self._trim(symbol, qty, current, -drift, orders,
                                       spendable)
            elif drift > 0:
                spendable = self._add(symbol, current, drift, equity,
                                      spendable, orders)

    def _trim(self, symbol, qty, current, excess, orders, spendable):
        """Sell ``excess`` quote units of a holding (all of it if close)."""
        sell_value = min(current, excess)
        if sell_value >= 0.92 * current:
            sell_qty = qty                    # near-total exit: sell it all
        else:
            sell_qty = qty * sell_value // current
        if sell_qty > 0:
            orders.append(self._sell_order(symbol, sell_qty))
        return spendable                      # proceeds land next bar

    def _add(self, symbol, current, drift, equity, spendable, orders):
        """Buy toward target, bounded by headroom and by cash on hand."""
        headroom = int(0.24 * equity) - current
        amount = min(drift, headroom, spendable)
        if amount >= MIN_ORDER_SHARE * equity:
            orders.append(self._buy_order(symbol, amount))
            spendable -= amount
        return spendable

    # -- minimum-trades safeguard ----------------------------------------------

    def _top_up_trade_count(self, readings, held, cash, equity, orders):
        """Guarantee the guardrail's minimum number of trades.

        Pacing plus the drift band can leave a quiet tape with too few
        orders. From bar 30, if the running count is still short and
        this step is otherwise silent, rotate a small slice (2% of
        equity) of the most liquid name -- sell a slice if held, buy
        one if flat and cash allows.
        """
        if self.seq < GUARDRAIL_FROM_BAR:
            return
        if self.orders_sent + len(orders) >= GUARDRAIL_GOAL or orders:
            return
        liquid = "SOL" if "SOL" in readings else sorted(readings)[0]
        slice_value = max(int(0.02 * equity), 2_000_000)
        if liquid in held and held[liquid][0] > 0:
            qty = held[liquid][0]
            value = self._position_value(liquid, qty, readings[liquid].price)
            sell_qty = qty if value <= slice_value else qty * slice_value // value
            if sell_qty > 0:
                orders.append(self._sell_order(liquid, sell_qty))
        elif cash >= slice_value:
            orders.append(self._buy_order(liquid, slice_value))


# Backwards-compatible names for local tooling that imported the
# earlier class names.
Strategy = Allocator
SymbolView = TapeReading


# ---------------------------------------------------------------------------
# Wire protocol
# ---------------------------------------------------------------------------

def main():
    """Speak agent-fun/bars-replay/v1: one JSON object per line.

    ``hello`` builds the allocator, each ``batch`` is answered with a
    ``reply`` echoing the batch's sequence number, and ``done`` ends
    the run. Blank lines are ignored.
    """
    allocator = None
    stdout = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            allocator = Allocator(message)
        elif kind == "batch" and allocator is not None:
            reply = {"type": "reply", "seq": message["seq"],
                      "orders": allocator.on_batch(message)}
            stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            stdout.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
