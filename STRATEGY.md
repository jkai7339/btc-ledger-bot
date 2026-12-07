# STRATEGY.md — how this bot decides

## The setup

The bot starts with 1 BTC of paper money and trades ETH, SOL and RAY
against BTC on 15-minute candles, one decision per candle line
(`{"action":"hold"}` or `{"action":"buy"/"sell","pct":N}`, N a whole
number 20–100). Every trade fills at the next candle's open with a 0.3%
fee, and the score is final BTC × (1 − worst drawdown). The bot is a
single Python 3.13 file, standard library only, exact integer math on
pBTC prices: no floats, no randomness, no wall clock, no network, no
environment reads. Running it twice on the same candles gives byte
identical decisions (verified: the kit's local grader replays it twice
and the regrade reproduces byte for byte).

## The strategy: buy, hold, and guard

**1. Buy at the open and hold.** On the first lines the bot buys ETH to
50% of total holdings, SOL to 25% and RAY to 25%, then holds those
positions for the rest of the window. It does not trade on candle
momentum, moving-average crosses, or any short-term signal, because on
this market those signals lose money:

- The house momentum baseline (buy 20% on an up candle, sell 100% on
  a down candle) scores **0.621 BTC** on the practice window: 440
  trades, 0.232 BTC of fees, 21.2% worst drawdown.
- Every moving-average-cross variant we tested (fast/slow 2/8 through
  16/64, with and without stop-loss, trailing stop and drawdown guard)
  scored 0.87–0.99. Fifteen-minute returns here are slightly
  negatively autocorrelated (lag-1 ≈ −0.13 for ETH, −0.16 for SOL),
  so trend-following buys high and sells low, and each round trip
  costs 0.6% in fees.
- Mean-reversion dip-buying on top of a core holding also scored
  below buy-and-hold (best variant 1.042): the tactical sleeve is
  underinvested during the rallies that produce most of the return.

The assets drift up against BTC over the window (practice window:
ETH +9.4%, SOL +7.0%, RAY +9.6% from first open to last close), so
being invested is what earns the return, and the cheapest way to be
invested is to buy once and hold: 3 trades, 0.0062 BTC of fees.

**2. Weight tilt: ETH 50 / SOL 25 / RAY 25.** ETH is the deepest,
least volatile of the three (15-minute step volatility 0.31% vs 0.37%
for SOL and 0.46% for RAY) and had the shallowest drawdown on the
practice window (1.8% alone vs 3.6% for SOL and 4.7% for RAY), so it
gets half the book. The tilt is mild and deliberate: an equal-thirds
buy-and-hold scores 1.054 on practice with a 2.45% drawdown; the
50/25/25 tilt scores 1.062 with a 1.91% drawdown.

**3. One risk control: a portfolio drawdown guard.** If total holdings
fall 2.5% below their peak while the bot holds exposure, it sells
everything to BTC, re-arms the guard from the exit level, and blocks
re-entry for 24 steps (6 hours). It re-enters an asset only when that
asset's 48-step (12-hour) return turns positive again. The guard is
designed to be dormant in chop and to fire only in a real decline:

- It never fired on the practice window (worst chop drawdown 1.9%),
  so the practice score is the plain buy-and-hold score.
- A tighter guard (2.0%) fires repeatedly in normal chop and destroys
  the score (0.88 on practice); 2.5% sits just above the worst chop
  drawdown observed.
- In a stress test where the practice window's returns are sign-flipped
  (alts fall ~9% against BTC instead of rising), plain buy-and-hold
  scores 0.82; with the guard it scores 0.94.
- The guard only trips while the bot holds exposure. A flat bot in BTC
  cannot lose more, so a pure level trigger would re-trip forever and
  lock the bot out of every later rally; the exposure condition and
  the re-arm from the exit level prevent that (an earlier version had
  exactly this lockout bug and missed the whole day-3 rally).

## What the bot tracks

The bot keeps its own exact ledger so it can size trades against total
holdings E (BTC balance + positions at latest closes), the same way the
replay does:

- A pending buy's spend is still BTC until it fills; a pending sell's
  quantity is still held until it fills. Buys are capped at the BTC
  actually available (balance minus pending buy spends, less a 1%
  safety margin) so the replay never rejects for insufficient BTC.
- An order fills at the next candle's open only when the asset's next
  line arrives exactly one step later; otherwise it was rejected (the
  asset had no candle) and changes nothing. The bot applies fills
  per-asset as lines arrive and drops stale pending orders.
- A sell of 100% always closes the whole remaining position, even if
  it has shrunk under 20% of holdings.

## What it does not do

- No new buys after step 283: an order decided on the last steps would
  barely fill and would pay a round trip of fees for at most one candle
  of exposure.
- No stop-loss or trailing stop per position: both sold into dips that
  mean-reverted and cost more than they saved in every test.
- No leverage, no shorting, no trading on high/low (they are widened
  ratios, information only), no volume (always 0).

## Measured results (kit grade-local, process driver, practice window)

| | score (BTC) | final BTC | worst drawdown | trades |
|---|---|---|---|---|
| This bot | **1.0618** | 1.0825 | 1.91% | 3 |
| Buy-and-hold, equal thirds | 1.0544 | 1.0809 | 2.45% | 3 |
| Buy-and-hold, ETH only | 1.0682 | 1.0877 | 1.79% | 1 |
| House momentum baseline | 0.6209 | 0.7880 | 21.20% | 440 |
| Hold (no trades) | 1.0000 | 1.0000 | 0.00% | 0 |

Fold robustness (fresh 1-BTC start on each slice of the practice
window): day 1: 0.9745, day 2: 0.9773, day 3: 1.0725, first half:
0.9785, second half: 1.0608. No fold collapses; the first two days
were flat-to-down for alts against BTC and the third was the rally,
and the bot rides both without trading. Stress windows (same
volatility, transformed returns): sign-flipped (down) 0.9375,
return-shuffled 1.0656 / 1.0708, drift-flattened 1.0059.

The ETH-only line scores slightly higher on practice, but it is a
single-asset bet; the 50/25/25 tilt keeps two thirds of that edge
while staying diversified, and the guard is what protects the
downside the practice window never shows.
