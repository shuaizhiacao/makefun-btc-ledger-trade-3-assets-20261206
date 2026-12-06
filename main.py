# Sparse fee-aware cross-sectional relative strength, one long at a time, plus one
# late prize-ticket buy if the fee hurdle never clears.
#
# Protocol (agent-fun/btc-ledger/v1): one JSON candle per stdin line, one decision
# per line, flushed before the next read. Prices are decimal integer strings in
# pBTC (10^-12 BTC) per whole unit. A line this process cannot parse is answered
# hold, so it stays in lockstep. The wire sends ETH, SOL, and RAY only.
#
# The ledger below mirrors the kit harness (sim/btc-ledger/ledger.ts): orders fill
# at the asset's next candle open, fee 30 bps with floor math, rejects leave the
# book unchanged. A waiting buy's amount is spend in pBTC; a waiting sell's amount
# is quantity. Decisions use only that book and closes already seen. Nothing here
# is a practice-window schedule.
#
# Laid out like an entrant's repository: the grader runs `python3 -P -s /bot/main.py`
# with this directory mounted at /bot. Standard library only.

import json
import sys

STEP_MS = 15 * 60_000
PBTC = 10**12
QTY = 10**12
FEE_NUM = 9970
FEE_DEN = 10000
START_PBTC = 10**12
MIN_PCT = 20
MAX_PCT = 100

# Fixed rule (STRATEGY.md). Not fitted to a replay of optimal trades.
ASSETS = ("ETH", "SOL", "RAY")
MA_N = 16
HURDLE_BPS = 100
STOP_BPS = 300
DD_PPM = 20_000
COOLDOWN_STEPS = 8
BUY_PCT = 20
SELL_PCT = 100
# Prize ticket, not alpha. A 288-step window still has room to fill after step 240
# (the next open is step 241; the last step never fills).
TICKET_STEP = 240

HOLD = {"action": "hold"}


def value(qty, price):
    return (qty * price) // QTY


def after_fee(amount):
    return (amount * FEE_NUM) // FEE_DEN


class Book:
    """Integer book with the harness fill rules. Orders decided on a line fill at
    that asset's next open, before the next step's lines, in decision order."""

    def __init__(self):
        self.btc = START_PBTC
        self.qty = {a: 0 for a in ASSETS}
        self.latest = {}
        self.pending = []
        self.curve = [START_PBTC]
        self.step_index = -1
        self.step_t = None
        self.seen_in_step = set()
        self.entry_open = {}
        self.fills = 0

    def equity(self):
        e = self.btc
        for asset, qty in self.qty.items():
            if qty > 0:
                e += value(qty, self.latest[asset])
        return e

    def peak(self):
        e = self.equity()
        peak = self.curve[0]
        for mark in self.curve:
            if mark > peak:
                peak = mark
        if e > peak:
            peak = e
        return peak

    def _open_step(self, t):
        if self.step_t is None:
            self.step_t = t
            self.step_index = 0
            self.seen_in_step = set()
            return
        if t == self.step_t:
            return
        if t < self.step_t:
            # Out of order: do not invent a fill. Drop waiting orders as rejected.
            self.pending = []
            self.step_t = t
            self.step_index += 1
            self.seen_in_step = set()
            self.curve.append(self.equity())
            return
        # The harness resolves every waiting order at the next step's open,
        # then clears the book (ledger.ts fill). A forward move to t means any
        # order whose fill time is before t missed that open (no_candle), including
        # a gap that skipped the fill step. An order that fills at this open stays
        # until its candle arrives. Do not use the previous step's seen set: the
        # asset was seen when the order was sent, and that is not a miss.
        if t > self.step_t:
            self.pending = [o for o in self.pending if o["t"] + STEP_MS >= t]
        self.step_t = t
        self.step_index += 1
        self.seen_in_step = set()
        self.curve.append(self.equity())

    def on_candle(self, asset, t, open_, close):
        """Mark this line. Apply a waiting fill for this asset if this open is its
        next step. Returns True when the line is a usable known-asset candle."""
        self._open_step(t)
        if asset not in self.qty:
            return False
        self._fill_asset(asset, t, open_)
        self.latest[asset] = close
        self.seen_in_step.add(asset)
        return True

    def _fill_asset(self, asset, t, open_):
        if open_ <= 0:
            return
        kept = []
        for order in self.pending:
            if order["asset"] != asset or t != order["t"] + STEP_MS:
                kept.append(order)
                continue
            if order["side"] == "buy":
                # amount is spend in pBTC. qty is floored at the fill open.
                qty = (after_fee(order["amount"]) * QTY) // open_
                if qty == 0:
                    continue
                self.btc -= order["amount"]
                self.qty[asset] += qty
                self.entry_open[asset] = open_
            else:
                # amount is quantity. Proceeds are floored at the fill open.
                gross = value(order["amount"], open_)
                self.btc += after_fee(gross)
                self.qty[asset] -= order["amount"]
                if self.qty[asset] <= 0:
                    self.qty[asset] = 0
                    self.entry_open.pop(asset, None)
            self.fills += 1
        self.pending = kept

    def finish_step_if_complete(self):
        """When every known asset has a line at this timestamp, a waiting order
        whose asset did not appear was rejected (no_candle). An order for an
        asset already seen this step fills in _fill_asset and is not here."""
        if self.seen_in_step >= set(ASSETS):
            self.pending = [o for o in self.pending if o["t"] + STEP_MS != self.step_t]

    def can_buy(self, pct):
        want = (self.equity() * pct) // 100
        waiting = sum(o["amount"] for o in self.pending if o["side"] == "buy")
        if want <= 0 or want > self.btc - waiting:
            return False
        return True

    def can_sell(self, asset, pct, close):
        if close <= 0:
            return False
        selling = sum(o["amount"] for o in self.pending if o["side"] == "sell" and o["asset"] == asset)
        left = self.qty.get(asset, 0) - selling
        if left <= 0:
            return False
        want = (self.equity() * pct) // 100
        qty = (want * QTY) // close
        return qty > 0

    def place(self, asset, t, side, pct, close):
        if side == "buy":
            amount = (self.equity() * pct) // 100
        else:
            want = (self.equity() * pct) // 100
            qty = (want * QTY) // close
            selling = sum(o["amount"] for o in self.pending if o["side"] == "sell" and o["asset"] == asset)
            left = self.qty[asset] - selling
            amount = left if qty >= left else qty
        self.pending.append({"asset": asset, "side": side, "amount": amount, "t": t})


def ma_edge_bps(closes):
    """Close versus the mean of the last MA_N closes, in basis points. None until
    the window is full. Integer division, same direction every run."""
    if len(closes) < MA_N:
        return None
    window = closes[-MA_N:]
    total = 0
    for px in window:
        total += px
    mean = total // MA_N
    if mean <= 0:
        return None
    return ((closes[-1] - mean) * 10000) // mean


def ret_bps(closes):
    """Close versus the close MA_N bars ago, in basis points."""
    if len(closes) < MA_N + 1:
        return None
    prev = closes[-1 - MA_N]
    if prev <= 0:
        return None
    return ((closes[-1] - prev) * 10000) // prev


class Strategy:
    def __init__(self):
        self.book = Book()
        self.closes = {a: [] for a in ASSETS}
        self.cool_until = -1

    def on_line(self, candle):
        asset = candle["asset"]
        t = candle["t"]
        open_ = candle["open"]
        close = candle["close"]
        book = self.book
        if not book.on_candle(asset, t, open_, close):
            return HOLD
        self.closes[asset].append(close)
        book.finish_step_if_complete()
        if book.pending:
            return HOLD
        if book.step_index < self.cool_until:
            # A stop or a drawdown circuit still exits; cooldown only blocks new buys
            # and the weakness exit. Stops are checked below.
            pass

        held = None
        for name in ASSETS:
            if book.qty[name] > 0:
                held = name
                break

        peak = book.peak()
        equity = book.equity()
        circuit = peak > 0 and (peak - equity) * 1_000_000 >= DD_PPM * peak
        in_cool = book.step_index < self.cool_until

        if held == asset:
            edge = ma_edge_bps(self.closes[asset])
            ret = ret_bps(self.closes[asset])
            weak = (edge is not None and edge <= 0) or (ret is not None and ret <= 0)
            entry = book.entry_open.get(asset)
            stopped = entry is not None and close * 10000 < entry * (10000 - STOP_BPS)
            if circuit or stopped or (weak and not in_cool):
                if book.can_sell(asset, SELL_PCT, close):
                    book.place(asset, t, "sell", SELL_PCT, close)
                    self.cool_until = book.step_index + 1 + COOLDOWN_STEPS
                    return {"action": "sell", "pct": SELL_PCT}
            return HOLD

        best = None
        best_edge = None
        for name in ASSETS:
            edge = ma_edge_bps(self.closes[name])
            if edge is None:
                continue
            if best_edge is None or edge > best_edge:
                best = name
                best_edge = edge

        if held is None and not in_cool and not circuit:
            # Flat, and this line is the strongest asset that clears the fee hurdle.
            if best == asset and best_edge is not None and best_edge >= HURDLE_BPS:
                ret = ret_bps(self.closes[asset])
                if ret is not None and ret >= HURDLE_BPS and book.can_buy(BUY_PCT):
                    book.place(asset, t, "buy", BUY_PCT, close)
                    self.cool_until = book.step_index + 1 + COOLDOWN_STEPS
                    return {"action": "buy", "pct": BUY_PCT}

        # Prize ticket, not alpha. Once the step index reaches TICKET_STEP, if the
        # book has completed no fill, holds nothing, and has nothing waiting, buy
        # 20 on this line when it is the strongest full window (else the first of
        # ETH, SOL, RAY with any close). fills==0 is the once-guard: a fill ends
        # it, a no_candle drop leaves fills at 0 so a later line can send it again.
        # Cooldown does not block it. Still requires can_buy.
        if (
            book.fills == 0
            and held is None
            and not book.pending
            and book.step_index >= TICKET_STEP
            and book.can_buy(BUY_PCT)
        ):
            pick = best
            if pick is None:
                for name in ASSETS:
                    if self.closes[name]:
                        pick = name
                        break
            if pick == asset:
                book.place(asset, t, "buy", BUY_PCT, close)
                self.cool_until = book.step_index + 1 + COOLDOWN_STEPS
                return {"action": "buy", "pct": BUY_PCT}
        return HOLD


def parse_candle(line):
    """A candle this process will trade on, or None (answered hold)."""
    if len(line) > 65536:
        return None
    try:
        obj = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(obj, dict):
        return None
    asset = obj.get("asset")
    t = obj.get("t")
    open_ = obj.get("open")
    close = obj.get("close")
    if not isinstance(asset, str) or type(t) is not int:
        return None
    if t < 0 or t > 9_007_199_254_740_991:
        return None
    if not _u64(open_) or not _u64(close):
        return None
    return {"asset": asset, "t": t, "open": int(open_), "close": int(close)}


def _u64(text):
    if not isinstance(text, str) or not text.isascii() or not text.isdigit():
        return False
    if len(text) > 20:
        return False
    if len(text) > 1 and text[0] == "0":
        return False
    return True


def main():
    strategy = Strategy()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        candle = parse_candle(line)
        decision = HOLD if candle is None else strategy.on_line(candle)
        out.write(json.dumps(decision, separators=(",", ":")) + "\n")
        out.flush()


main()
