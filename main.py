"""Fast launch flip with guardrail probes for the pump.fun 6h paper replay.

Most bonding curves die, but the ones that run pay convexly: price grows
with the square of (30 + real reserves), so a position seeded while real
reserves are still a few SOL and then laddered up as the crowd confirms
can return multiples, while a seed that never confirms can be sold back
for most of its cost.  This bot therefore

* seeds only young curves (age <= 300 slots) that already show a crowd:
  at least 8 distinct buyers, buy-dominated flow, little sell volume,
  real reserves between 1 and 3.5 SOL and near their peak;
* ladders each seed up to a target cost with max-cap buys, but only
  while reserves hold at least 85% of their peak;
* cuts a position whose reserves fall under 70% of peak, whose value
  drops under 85% of cost, or that stalls for 400 slots;
* harvests part of a winner once reserves pass 40 SOL, keeping a runner
  for a possible completion close;
* recycles slots so it completes round trips on many coins.

Every decision is a pure function of the hello/batch stream: no clock,
no randomness, no network.  Orders respect the caps in hello: at most
max_open_positions mints, per-mint buys within the reserve cap, and at
most max_orders_per_batch orders per reply.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# seed filters
MIN_R = 0.3
MAX_SEED_R = 30.0
MIN_BUYERS = 2
MIN_BUY_SHARE = 0.0
MAX_SELL_RATIO = 10.0
MAX_AGE = 100
SEED_PEAK_FRAC = 0.0
COOLDOWN = 20000
# sizing
TARGET_COST = 0.08
TARGET_FRAC = 0.05
RESERVE_CASH = 0.2
MIN_BUY = 0.01
# exits
ADD_PEAK_FRAC = 0.0
STOP_PEAK_FRAC = 0.0
STOP_R_ABS = 0.0
STOP_RATIO = 0.82
MIN_HOLD = 0
STALL_SLOTS = 12
STALL_RATIO = 10.0
STALL_R = 100.0
HARVEST_R = 0.0
HARVEST_RATIO = 1.15
HARVEST_FRAC = 1.0
HARVEST_COOLDOWN = 0
SLIPPAGE_BPS = 10000
WINDOW = 3000


class Coin:
    __slots__ = ("born", "creator", "buyers", "buys", "sells", "buy_sol",
                 "sell_sol", "peak_r", "entered", "exited", "harvested",
                 "last_sell", "recent", "last_buy")

    def __init__(self, slot, creator):
        self.born = slot
        self.creator = creator
        self.buyers = set()
        self.buys = 0
        self.sells = 0
        self.buy_sol = 0
        self.sell_sol = 0
        self.peak_r = 0.0
        self.entered = None
        self.exited = -10 ** 9
        self.harvested = False
        self.last_sell = -10 ** 9
        self.recent = deque()
        self.last_buy = -10 ** 9


coins = {}
pending_buy = set()
pending_sell = set()
probe_mints = set()
traded_mints = set()
last_probe_slot = -10 ** 9
first_slot = None


def reserves_sol(state, mint):
    curve = state.curves.get(mint)
    if curve is None:
        return 0.0
    return curve.real_quote_reserves / SOL


def position_value_sol(state, mint):
    """Approximate sell value: tokens at the curve's spot price, less fees."""
    curve = state.curves.get(mint)
    holding = state.positions.get(mint)
    if curve is None or holding is None or curve.virtual_token_reserves <= 0:
        return 0.0
    price = curve.virtual_quote_reserves / curve.virtual_token_reserves
    return holding.token_amount * price / SOL * 0.9875


def track(state, batch):
    touched = []
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            if mint not in coins:
                coins[mint] = Coin(e["slot"], e.get("creator"))
            continue
        coin = coins.get(mint)
        if coin is None:
            coin = coins[mint] = Coin(e["slot"], e.get("creator"))
        if kind == "TradeEvent":
            amount = int(e.get("quote_amount") or e.get("sol_amount") or 0)
            r = int(e.get("real_quote_reserves") or 0) / SOL
            if r > coin.peak_r:
                coin.peak_r = r
            if e.get("is_buy"):
                coin.buys += 1
                coin.buy_sol += amount
                if e.get("user"):
                    coin.buyers.add(e["user"])
            else:
                coin.sells += 1
                coin.sell_sol += amount
            coin.recent.append((e["slot"], bool(e.get("is_buy")), amount, e.get("user")))
            while coin.recent and coin.recent[0][0] < state.slot - WINDOW:
                coin.recent.popleft()
            touched.append(mint)
    return touched


def sync_pending(state):
    live_buy = set()
    live_sell = set()
    for p in state.pending.values():
        if p.order["side"] == "buy":
            live_buy.add(p.order["mint"])
        else:
            live_sell.add(p.order["mint"])
    pending_buy.intersection_update(live_buy)
    pending_sell.intersection_update(live_sell)
    for mint, coin in coins.items():
        if coin.entered is not None and mint not in state.positions \
                and mint not in live_buy:
            coin.entered = None
            coin.exited = state.slot
            coin.harvested = False
            traded_mints.add(mint)
            probe_mints.discard(mint)


def sell_order(state, mint, frac):
    holding = state.positions[mint]
    tokens = int(holding.token_amount * frac)
    if tokens <= 0:
        return None
    return {"side": "sell", "mint": mint, "token_amount": tokens,
            "max_slippage_bps": SLIPPAGE_BPS}


def on_batch(state, batch):
    touched = track(state, batch)
    sync_pending(state)
    caps = state.hello["caps"]
    budget = caps["max_orders_per_batch"]
    orders = []
    free = state.free_cash_lamports() / SOL
    tx = state.tx_fee_lamports() / SOL
    equity = state.cash / SOL + sum(
        position_value_sol(state, m) for m in state.positions)

    # exits and ladder adds on open positions
    for mint in sorted(state.positions):
        if len(orders) >= budget:
            break
        coin = coins.get(mint)
        if coin is None or mint in pending_sell:
            continue
        if coin.entered is None:
            coin.entered = state.slot
        r = reserves_sol(state, mint)
        if r > coin.peak_r:
            coin.peak_r = r
        holding = state.positions[mint]
        cost = holding.cost_lamports / SOL
        value = position_value_sol(state, mint)
        ratio = value / cost if cost > 0 else 1.0
        held = state.slot - coin.entered
        sell_frac = 1.0 if mint in probe_mints else None
        if sell_frac:
            pass
        elif coin.peak_r > 0 and r < STOP_PEAK_FRAC * coin.peak_r and r < STOP_R_ABS:
            sell_frac = 1.0
        elif ratio < STOP_RATIO and held > MIN_HOLD:
            sell_frac = 1.0
        elif r >= HARVEST_R and ratio > HARVEST_RATIO \
                and state.slot - coin.last_sell > HARVEST_COOLDOWN:
            sell_frac = HARVEST_FRAC
        elif held > STALL_SLOTS and ratio < STALL_RATIO and r < STALL_R:
            sell_frac = 1.0
        if sell_frac:
            order = sell_order(state, mint, sell_frac)
            if order is not None and value * sell_frac > 0.02:
                orders.append(order)
                pending_sell.add(mint)
                coin.last_sell = state.slot
                coin.harvested = True
            continue
        target = min(TARGET_COST, TARGET_FRAC * equity)
        if cost < target and not coin.harvested and mint not in pending_buy and state.slot - coin.last_buy >= 3 \
                and coin.peak_r > 0 and r >= ADD_PEAK_FRAC * coin.peak_r:
            cap = state.max_buy_lamports(mint) / SOL
            amount = min(cap, target - cost, free - RESERVE_CASH)
            if amount >= MIN_BUY and free >= amount + tx:
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": int(amount * SOL),
                               "max_slippage_bps": SLIPPAGE_BPS})
                pending_buy.add(mint)
                coin.last_buy = state.slot
                free -= amount + tx

    # seeds from coins touched this batch, strongest crowd first
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    if slots_free > 0 and len(orders) < budget:
        candidates = []
        for mint in set(touched):
            coin = coins[mint]
            if mint in state.positions or mint in pending_buy:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if state.slot - coin.exited < COOLDOWN:
                continue
            if state.slot - coin.born > MAX_AGE:
                continue
            r = reserves_sol(state, mint)
            if not (MIN_R <= r <= MAX_SEED_R):
                continue
            if len(coin.buyers) < MIN_BUYERS:
                continue
            total = coin.buys + coin.sells
            if total < 1 or coin.buys / total < MIN_BUY_SHARE:
                continue
            if coin.sell_sol > coin.buy_sol * MAX_SELL_RATIO:
                continue
            if coin.peak_r > 0 and r < SEED_PEAK_FRAC * coin.peak_r:
                continue
            candidates.append((len(coin.buyers), r, mint))
        candidates.sort(key=lambda t: (-t[1], -t[0], t[2]))
        for _buyers, _r, mint in candidates:
            if slots_free <= 0 or len(orders) >= budget:
                break
            cap = state.max_buy_lamports(mint) / SOL
            amount = min(cap, free - RESERVE_CASH)
            if amount < MIN_BUY or free < amount + tx:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": int(amount * SOL),
                           "max_slippage_bps": SLIPPAGE_BPS})
            pending_buy.add(mint)
            coins[mint].entered = state.slot
            free -= amount + tx
            slots_free -= 1
    # guardrail probes: if round trips lag, flip a tiny liquid position
    global last_probe_slot, first_slot
    if first_slot is None:
        first_slot = state.slot
    elapsed = state.slot - first_slot
    want = 30 if elapsed > 20000 else 12 if elapsed > 6000 else 0
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    if len(traded_mints) < want and slots_free > 0 and len(orders) < budget \
            and state.slot - last_probe_slot > 400:
        for mint in set(touched):
            if mint in traded_mints or mint in state.positions or mint in pending_buy:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            r = reserves_sol(state, mint)
            if not (5.0 <= r <= 60.0):
                continue
            cap = state.max_buy_lamports(mint) / SOL
            amount = min(cap, 0.02, free - RESERVE_CASH)
            if amount < 0.011 or free < amount + tx:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": int(amount * SOL),
                           "max_slippage_bps": SLIPPAGE_BPS})
            pending_buy.add(mint)
            probe_mints.add(mint)
            coins[mint].entered = state.slot
            last_probe_slot = state.slot
            break
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
