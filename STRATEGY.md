# Strategy

Sparse fee-aware cross-sectional relative strength. One long at a time. Deterministic. No practice-window schedule. One late prize-ticket buy if nothing has filled.

## What it trades

The wire sends ETH, SOL, and RAY only, quoted in BTC. The title "14 assets" is outdated: the official rules record BTC, ETH, SOL, and RAY, and BTC is not sent because it is the quote. Each stdin line is one closed 15-minute candle. The process answers that line before reading the next: `hold`, `buy` 20, or `sell` 100. A line it cannot parse is `hold`.

## Ledger

The process keeps an integer book that follows the kit fill rules (`ledger.ts`). Fill math is unchanged.

- BTC is pBTC (`10^-12` BTC). Quantity is `10^-12` of the asset. `value(q, p) = floor(q * p / 10^12)`.
- A buy of N spends `floor(E * N / 100)`. It is not sent when that spend exceeds free BTC (balance minus buys already waiting). On the waiting order, `amount` is that spend in pBTC.
- A sell of N sells `floor(floor(E * N / 100) * 10^12 / latest close)`, or the whole position when that is at least as large. It is not sent when the quantity floors to 0 or nothing is left. On the waiting order, `amount` is that quantity.
- An order fills at that asset's next candle open. Buy quantity is `floor(floor(spend * 9970 / 10000) * 10^12 / open)`. Sell proceeds are `floor(value(qty, open) * 9970 / 10000)`.
- The harness resolves every waiting order at the next step's open, then clears the book. A forward timestamp past an order's fill time drops it (`no_candle`), including a gap that skipped that step. An order that fills at the current open stays until that asset's line arrives. When the step has a line for every wired asset and the order's asset was absent, it is dropped then. An order still waiting at end of input never fills. The harness closes leftovers at the latest close; this process does not try to trade that close.

Equity `E` is the BTC balance plus each position at its latest close, with no fee. The running peak is the highest equity sample: the start, each completed step, and the mark at the line being answered.

## Decision

Fixed constants:

| Name | Value | Meaning |
|---|---|---|
| `MA_N` | 16 | Short window, in that asset's own closes |
| `HURDLE_BPS` | 100 | 1.00%, above a 0.60% round trip plus buffer |
| `STOP_BPS` | 300 | 3% below the fill open |
| `DD_PPM` | 20000 | 2% equity drawdown from the running peak |
| `COOLDOWN_STEPS` | 8 | Steps after an order is sent |
| `TICKET_STEP` | 240 | Late index on a ~288-step window |
| Buy size | 20 | Percent of total holdings |
| Sell size | 100 | Close the position |

An asset's edge is its latest close versus the mean of its last 16 closes, in basis points, integer division. Its return is the close versus the close 16 bars earlier, same units. Ties break in the fixed order ETH, SOL, RAY.

On each usable line, after applying a fill that this open completes:

1. If an order is still waiting, hold.
2. If this asset is the open long:
   - Sell 100 when equity is 2% or more under the running peak, or when the close is 3% or more under the fill open.
   - Otherwise, if the cooldown has elapsed and the edge is no longer positive or the 16-bar return is no longer positive, sell 100.
   - Otherwise hold.
3. If another asset is held, or the cooldown has not elapsed, or the drawdown circuit is on, hold.
4. If this asset is flat, is the strongest asset with a full window, and both its edge and its 16-bar return are at least 100 bps, buy 20.
5. Prize ticket, not alpha. If the local book has completed no fill, holds nothing, has nothing waiting, and `step_index` has reached 240, buy 20 once on the strongest asset that has a full MA window, else the first of ETH, SOL, RAY that has any close. This still requires `can_buy`. It is not a signal. It exists so a window that never clears the fee hurdle still has a filled trade and stays prize-eligible. A fill ends it. A dropped ticket leaves the fill count at 0, so a later line can send it again. Cooldown does not block it.
6. Otherwise hold.

Cooldown starts when an order is sent and lasts through the next 8 steps. A stop or the drawdown circuit can still sell during that cooldown. Strength is computed only from closes already received, so a line never uses a same-timestamp candle that has not arrived.

## What this is not

It does not replay a practice-window dynamic program, a hard-coded trade list, or another entry. Practice-window grade output is a check that the book runs and that the score beats the house momentum baseline. It is not a claim about the final window.

## Known limits

A fill is the next open, so a stop can slip past 3% and a circuit can slip past 2%. The circuit blocks new buys; it does not guarantee a maximum drawdown. The ticket is a buy of 20% near the end of a quiet window, so it can cost the round-trip fee and a small mark-to-market move. It is not a claim that the late buy has an edge. A gap that skips an asset's fill step drops the waiting order, matching `no_candle`. An order decided on the last step never fills, in this book and in the harness.
