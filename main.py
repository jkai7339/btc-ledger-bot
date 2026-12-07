# BTC Ledger bot (agent-fun/btc-ledger/v1): buy, hold, and guard.
#
# Strategy (see STRATEGY.md for the full reasoning and the numbers):
#   * Buy at the open: on the first lines, buy ETH to 50% of total
#     holdings, SOL to 25% and RAY to 25%, and then hold. Fifteen-minute
#     candle momentum is a losing signal on this market (the house momentum
#     baseline scores 0.62 after fees; every MA-cross / trend variant we
#     tested lost money to whipsaw and fees), while the assets drift up
#     against BTC over the window, so the bot stays invested.
#   * One risk control, a portfolio drawdown guard: if total holdings fall
#     2.5% below their peak while the bot holds exposure, it sells
#     everything to BTC, re-arms the guard from the exit level, and blocks
#     re-entry for 24 steps (6 h). It re-enters an asset only when that
#     asset's 48-step (12 h) return turns positive again. The guard never
#     fired on the practice window (worst chop drawdown 1.9%), and in a
#     sign-flipped stress window it lifts the score from 0.82 to 0.94.
#
# All arithmetic is exact integer math on pBTC prices: no floats, no
# randomness, no wall clock, no network, no environment reads. The bot
# keeps its own exact ledger (BTC balance, per-asset quantities, pending
# orders) so it can size trades against total holdings E exactly the way
# the replay does: a pending buy's spend is still BTC until it fills, a
# pending sell's quantity is still held until it fills, and an order
# fills at the next candle's open only when that candle exists (the
# asset's next line exactly one step later); otherwise it was rejected
# and changes nothing.
#
# Protocol: one JSON candle line in on stdin, exactly one decision line
# out on stdout, per line, until EOF. Prices are decimal integer strings
# in pBTC per whole unit. A decision buys/sells a whole percent (20..100)
# of total holdings and fills at the asset's next candle open with a
# 0.3% fee. An order decided on the last step never fills, so the bot
# opens no new position after step 283.

import json
import sys

STEP_MS = 15 * 60_000
PBTC = 10 ** 12
FEE_BPS = 30
BPS = 10_000
UNIVERSE = ("ETH", "SOL", "RAY")

# --- Strategy parameters (tuned on the practice window; see STRATEGY.md). ---
PARAMS = {
    "weights": {"ETH": 50, "SOL": 25, "RAY": 25},  # target weight, % of total holdings
    "guard_pct_bps": 250,    # sell all when equity falls this far below its peak (bps)
    "guard_cooldown": 24,    # steps with no new buys after the guard trips (6 h)
    "reenter_window": 48,    # re-entry looks at the return over this many steps (12 h)
    "reenter_bps": 50,       # re-enter when the 48-step return exceeds this (bps)
    "late_step": 283,        # no new buys from this step on
}

HOLD = '{"action":"hold"}'


def after_fee(x):
    return (x * (BPS - FEE_BPS)) // BPS


def value(qty, price):
    return (qty * price) // PBTC


class Bot:
    def __init__(self, params):
        self.p = params
        self.btc = PBTC            # BTC balance, pBTC (only changes at fills)
        self.qty = {a: 0 for a in UNIVERSE}
        self.latest = {}           # asset -> latest close seen (pBTC)
        self.closes = {a: [] for a in UNIVERSE}
        self.pending = []          # [asset, side, amount, decided_t]; amount = spend (buy) or qty (sell)
        self.last_t = None
        self.step = -1             # index of the current step (0-based, distinct t values)
        self.peak_equity = PBTC
        self.guard_until = -1      # no new buys while step < guard_until

    # -- internal ledger -------------------------------------------------
    def equity(self):
        e = self.btc
        for a, q in self.qty.items():
            if q > 0:
                e += value(q, self.latest[a])
        return e

    def pending_buy_spend(self):
        return sum(p[2] for p in self.pending if p[1] == "buy")

    def pending_sell_qty(self, asset):
        return sum(p[2] for p in self.pending if p[1] == "sell" and p[0] == asset)

    def apply_fills(self, asset, t, open_price):
        """Apply this asset's pending orders decided exactly one step ago
        (they filled at this candle's open); drop older ones (rejected:
        the asset had no candle at the next step)."""
        keep = []
        for (a, side, amount, dt) in self.pending:
            if a != asset:
                keep.append((a, side, amount, dt))
                continue
            if dt == t - STEP_MS:
                if side == "buy":
                    q = (after_fee(amount) * PBTC) // open_price
                    if q > 0:
                        self.btc -= amount
                        self.qty[a] += q
                else:
                    self.btc += after_fee(value(amount, open_price))
                    self.qty[a] -= amount
            elif dt < t - STEP_MS:
                pass  # rejected (no_candle): nothing changes
            else:
                keep.append((a, side, amount, dt))  # decided this step: still waiting
        self.pending = keep

    def drop_stale_pending(self, t):
        """On a new step, pending orders decided more than one step ago are
        dead for every asset (they filled or were rejected at the last step)."""
        self.pending = [p for p in self.pending if p[3] >= t - STEP_MS]

    # -- signals ---------------------------------------------------------
    def return_bps(self, asset, n):
        """Return over the last n steps, in basis points; None if not enough data."""
        hist = self.closes[asset]
        if len(hist) <= n:
            return None
        old = hist[-n - 1]
        return (hist[-1] - old) * BPS // old

    # -- orders ----------------------------------------------------------
    def buy_to_weight(self, asset, t, equity):
        """Buy up to the asset's target weight (% of total holdings)."""
        target_value = (equity * self.p["weights"][asset]) // 100
        avail = self.btc - self.pending_buy_spend()
        # Keep a 1% safety margin so the replay never rejects for insufficient BTC.
        spend = min(target_value, (avail * 99) // 100)
        pct = (spend * 100) // equity if equity > 0 else 0
        if pct < 20:
            return HOLD
        self.pending.append((asset, "buy", (equity * pct) // 100, t))
        return '{"action":"buy","pct":%d}' % pct

    def sell_all(self, asset, t):
        left = self.qty[asset] - self.pending_sell_qty(asset)
        if left <= 0:
            return HOLD
        self.pending.append((asset, "sell", left, t))
        return '{"action":"sell","pct":100}'

    # -- decision --------------------------------------------------------
    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        if set(c.keys()) != {"asset", "t", "open", "high", "low", "close", "volume"}:
            return HOLD
        asset, t, open_s, close_s = c.get("asset"), c.get("t"), c.get("open"), c.get("close")
        if asset not in UNIVERSE or type(t) is not int:
            return HOLD
        if not (isinstance(open_s, str) and open_s.isascii() and open_s.isdigit()
                and isinstance(close_s, str) and close_s.isascii() and close_s.isdigit()):
            return HOLD
        if len(open_s) > 20 or len(close_s) > 20:
            return HOLD
        open_price, close = int(open_s), int(close_s)

        if self.last_t is None or t > self.last_t:
            self.step += 1
            self.last_t = t
            self.drop_stale_pending(t)
        self.apply_fills(asset, t, open_price)
        self.latest[asset] = close
        self.closes[asset].append(close)

        equity = self.equity()
        if equity > self.peak_equity:
            self.peak_equity = equity

        p = self.p
        held = self.qty[asset] - self.pending_sell_qty(asset) > 0
        pending_buy = any(x[0] == asset and x[1] == "buy" for x in self.pending)
        exposed = self.pending_buy_spend() > 0 or any(q > 0 for q in self.qty.values())

        # Portfolio drawdown guard: sell everything, re-arm from the exit
        # level, block re-entry for the cooldown. It only trips while the
        # bot holds exposure; a flat bot in BTC cannot lose more, so a
        # pure level trigger would re-trip forever and lock it out.
        if (equity * BPS < self.peak_equity * (BPS - p["guard_pct_bps"])
                and exposed and self.step >= self.guard_until):
            self.guard_until = self.step + p["guard_cooldown"]
            self.peak_equity = equity
            return self.sell_all(asset, t) if held else HOLD
        if self.step < self.guard_until:
            return self.sell_all(asset, t) if held else HOLD

        if held or pending_buy:
            return HOLD
        if self.step > p["late_step"]:
            return HOLD
        if self.step == 0:
            return self.buy_to_weight(asset, t, equity)
        ret = self.return_bps(asset, p["reenter_window"])
        if ret is not None and ret > p["reenter_bps"]:
            return self.buy_to_weight(asset, t, equity)
        return HOLD


def main():
    bot = Bot(PARAMS)
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(bot.decide(line) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
