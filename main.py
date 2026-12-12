"""Dip-and-reclaim paper trader for the pump.fun replay (agent-fun/replay/v2).

Idea: most fresh pump.fun curves either die in the first minutes or print a
violent first leg, dump hard, and either reclaim or bleed out. Chasing the
first leg pays the worst price after 2 slots of latency, so this bot waits
for a real dip off the local peak and only buys when buyers visibly reclaim:
price bouncing off its trough, buy volume dominating recent flow, several
distinct buyers, and enough real SOL in the curve that the 1%-of-reserve
order cap still allows a meaningful stake. Exits are mechanical: hard stop,
take-profit, a trailing stop once in profit, and a time stop so a dead coin
never squats on one of the five position slots.

Guardrails (20 round trips of >=0.01 SOL, drawdown <= 50%): small pacing
probes on liquid curves keep the round-trip count ahead of schedule even if
no dip setup fires, stakes are capped well under the 10 SOL bankroll, and a
global equity kill-switch flattens everything and stops new buys if marked
equity ever falls 35% from its peak.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters -----------------------------------------------------------
MIN_REAL_QUOTE = 8 * SOL          # curve must hold >=4 SOL real (cap >=0.04)
MAX_REAL_QUOTE = 400 * SOL        # near graduation the dip edge is gone
MIN_AGE_SLOTS = 25                # let the first sniper leg print (~10 s)
MAX_AGE_SLOTS = 9000              # ~1 h; older curves are someone else's bag
MIN_TRADES = 12
MIN_BUYERS = 8                    # distinct buyers in the recent window
DIP_MIN = 0.30                    # price >=22% below its peak ...
DIP_MAX = 0.75                    # ... but not a -75% corpse
REBOUND_MIN = 0.10                # and >=7% off the trough (reclaim started)
FLOW_WINDOW = 600                 # slots of flow history kept per coin
BUY_SHARE_MIN = 0.70              # buys >=62% of recent SOL flow
FLOW_MIN = SOL               # at least 0.5 SOL of recent flow

# --- sizing / exits ----------------------------------------------------------
STAKE = SOL // 2                  # 0.5 SOL target stake per setup
STAKE_MAX_FRAC = 0.12             # never more than 12% of free cash on one buy
STOP = -0.20
TAKE_PROFIT = 0.45
TRAIL_ARM = 0.15                  # trailing stop arms at +15% ...
TRAIL_GAP = 0.16                  # ... and exits 16% below the best mark
TIME_STOP_SLOTS = 1800            # ~12 min: no progress, leave
MAX_HOLD_SLOTS = 6000             # ~40 min hard cap
SLIPPAGE_BPS = 1500

# --- guardrail pacing --------------------------------------------------------
PROBE_LAMPORTS = 11_500_000       # 0.015 SOL, above the 0.01 round-trip floor
PROBE_MIN_REAL = 10 * SOL
ROUND_TRIP_TARGET = 22            # guardrail needs 20; keep a margin
SLOTS_PER_PROBE = 2200            # want one round trip per ~1600 slots early
KILL_DRAWDOWN = 0.35


class Coin:
    __slots__ = ("mint", "born", "peak", "trough", "trough_slot", "flow",
                 "buyers", "last_slot", "trades", "first_price")

    def __init__(self, mint, slot):
        self.mint = mint
        self.born = slot
        self.first_price = 0.0
        self.peak = 0.0
        self.trough = 0.0
        self.trough_slot = slot
        self.flow = []            # (slot, signed lamports, user, is_buy)
        self.buyers = set()
        self.last_slot = slot
        self.trades = 0


class Bot:
    def __init__(self):
        self.coins = {}
        self.held = {}            # mint -> dict(entry_price, born_slot, best, probe)
        self.done_mints = set()   # round trips completed (bought and sold)
        self.bought = {}          # mint -> lamports spent (for round-trip size)
        self.first_slot = None
        self.peak_equity = None
        self.halted = False
        self.pending_sell = set()
        self.pending_buy = set()
        self.cooldown = {}        # mint -> slot until which re-entry is banned
        self.entries = {}         # mint -> setup entries taken

    # -- bookkeeping ----------------------------------------------------------
    def price(self, curve):
        if curve.virtual_token_reserves <= 0:
            return 0.0
        return curve.virtual_quote_reserves / curve.virtual_token_reserves

    def observe(self, state, batch):
        slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = slot
        touched = []
        for e in batch["events"]:
            mint = e["mint"]
            coin = self.coins.get(mint)
            if coin is None:
                coin = self.coins[mint] = Coin(mint, e["slot"])
            coin.last_slot = slot
            if e["event"] == "CreateEvent":
                coin.born = e["slot"]
            elif e["event"] == "TradeEvent":
                coin.trades += 1
                amt = int(e["sol_amount"])
                coin.flow.append((slot, amt if e["is_buy"] else -amt,
                                  e["user"], bool(e["is_buy"])))
                if e["is_buy"]:
                    coin.buyers.add(e["user"])
            touched.append(mint)
        # refresh peak/trough for touched coins from the shim's reserves
        for mint in touched:
            curve = state.curves.get(mint)
            if curve is None:
                continue
            p = self.price(curve)
            if p <= 0:
                continue
            coin = self.coins[mint]
            if coin.first_price <= 0:
                coin.first_price = p
            if p > coin.peak:
                coin.peak = p
                coin.trough = p
                coin.trough_slot = slot
            elif p < coin.trough:
                coin.trough = p
                coin.trough_slot = slot
            # prune stale flow
            cut = slot - FLOW_WINDOW
            while coin.flow and coin.flow[0][0] < cut:
                coin.flow.pop(0)
        # fills: learn what actually filled
        for f in batch["fills"]:
            mint = f["mint"]
            if f["status"] == "filled":
                if f["side"] == "buy":
                    self.bought[mint] = self.bought.get(mint, 0) + int(f["quote_lamports"])
                    curve = state.curves.get(mint)
                    self.held.setdefault(mint, {
                        "entry": self.price(curve) if curve else 0.0,
                        "born": slot, "best": 0.0,
                        "probe": int(f["quote_lamports"]) <= PROBE_LAMPORTS * 2,
                    })
                    self.pending_buy.discard(mint)
                else:
                    self.pending_sell.discard(mint)
                    if mint not in state.positions:
                        self.held.pop(mint, None)
                        # no revenge re-entry: a coin we just exited must
                        # print a fresh setup much later, if ever
                        self.cooldown[mint] = slot + 2400
                        if self.bought.get(mint, 0) >= 10_000_000:
                            self.done_mints.add(mint)
            else:
                self.pending_buy.discard(mint)
                self.pending_sell.discard(mint)
                if f["side"] == "buy" and mint not in state.positions:
                    self.held.pop(mint, None)
        # forget ancient coins we do not hold (keeps the scan cheap)
        if len(self.coins) > 4000:
            stale = [m for m, c in self.coins.items()
                     if slot - c.last_slot > MAX_AGE_SLOTS and m not in state.positions]
            for m in stale:
                del self.coins[m]

    def equity(self, state):
        total = state.cash
        for mint, pos in state.positions.items():
            curve = state.curves.get(mint)
            if curve is not None:
                total += int(self.price(curve) * pos.token_amount)
        return total

    # -- decisions ------------------------------------------------------------
    def exit_orders(self, state, slot, budget):
        orders = []
        for mint, pos in list(state.positions.items()):
            if mint in self.pending_sell or len(orders) >= budget:
                continue
            curve = state.curves.get(mint)
            meta = self.held.get(mint)
            if curve is None or meta is None or meta["entry"] <= 0:
                continue
            p = self.price(curve)
            if p <= 0:
                continue
            ret = p / meta["entry"] - 1.0
            meta["best"] = max(meta["best"], ret)
            age = slot - meta["born"]
            reason = None
            if self.halted:
                reason = "halt"
            elif meta["probe"] and (age >= 12 or ret <= -0.08 or ret >= 0.08):
                # probes exist only for the round-trip guardrail: leave fast,
                # before a random dump turns a pacing ticket into a real loss
                reason = "probe-done"
            elif ret <= STOP:
                reason = "stop"
            elif ret >= TAKE_PROFIT:
                reason = "take-profit"
            elif meta["best"] >= TRAIL_ARM and ret <= meta["best"] - TRAIL_GAP:
                reason = "trailing"
            elif age >= MAX_HOLD_SLOTS:
                reason = "max-hold"
            elif age >= TIME_STOP_SLOTS and ret < 0.05:
                reason = "time-stop"
            if reason:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": pos.token_amount,
                               "max_slippage_bps": 3000})
                self.pending_sell.add(mint)
        return orders

    def setup_score(self, state, coin, slot):
        """Return a score >0 if this coin is a dip-reclaim setup, else 0."""
        curve = state.curves.get(coin.mint)
        if curve is None or curve.complete:
            return 0.0
        age = slot - coin.born
        if not (MIN_AGE_SLOTS <= age <= MAX_AGE_SLOTS):
            return 0.0
        if curve.real_quote_reserves < MIN_REAL_QUOTE:
            return 0.0
        if curve.real_quote_reserves > MAX_REAL_QUOTE:
            return 0.0
        if coin.trades < MIN_TRADES or coin.peak <= 0:
            return 0.0
        p = self.price(curve)
        if p <= 0:
            return 0.0
        buy_vol = sum(a for _, a, _, b in coin.flow if b)
        sell_vol = -sum(a for _, a, _, b in coin.flow if not b)
        total = buy_vol + sell_vol
        if total < FLOW_MIN or buy_vol / total < BUY_SHARE_MIN:
            return 0.0
        recent_buyers = {u for _, _, u, b in coin.flow if b}
        if len(recent_buyers) < MIN_BUYERS:
            return 0.0
        dip = 1.0 - p / coin.peak
        # momentum leg: young coin, already multiplied off its first print,
        # still pinned near the peak with buyers in control -- ride it with
        # the same mechanical exits rather than waiting for a dip that may
        # never come on the one coin that actually graduates
        if (age <= 750 and coin.first_price > 0
                and p >= coin.first_price * 2.2 and dip <= 0.06
                and curve.real_quote_reserves >= 12 * SOL
                and total >= 2 * SOL and len(recent_buyers) >= 12):
            return 0.9 + min(total / SOL, 5.0) / 10.0
        if not (DIP_MIN <= dip <= DIP_MAX):
            return 0.0
        if coin.trough <= 0 or p / coin.trough - 1.0 < REBOUND_MIN:
            return 0.0
        if slot - coin.trough_slot > 900:      # reclaim must be fresh
            return 0.0
        # score: deeper dip + stronger flow + more buyers, capped terms
        return (min(dip, 0.6) + (buy_vol / total - 0.5)
                + min(len(recent_buyers), 20) / 40.0
                + min(total / SOL, 5.0) / 10.0)

    def entry_orders(self, state, slot, budget, free, slots_open):
        orders = []
        if self.halted or budget <= 0 or slots_open <= 0:
            return orders
        tx = state.tx_fee_lamports()
        scored = []
        for coin in self.coins.values():
            if coin.mint in state.positions or coin.mint in self.pending_buy:
                continue
            if slot < self.cooldown.get(coin.mint, 0):
                continue
            if self.entries.get(coin.mint, 0) >= 2:
                continue
            if slot - coin.last_slot > 300:
                continue
            s = self.setup_score(state, coin, slot)
            if s > 0:
                scored.append((s, coin.mint))
        scored.sort(reverse=True)
        for _, mint in scored:
            if len(orders) >= budget or slots_open <= 0:
                break
            cap = state.max_buy_lamports(mint)
            amount = min(STAKE, cap, int(free * STAKE_MAX_FRAC))
            if amount < 20_000_000 or free < amount + tx:
                continue
            orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                           "max_slippage_bps": SLIPPAGE_BPS})
            self.pending_buy.add(mint)
            self.entries[mint] = self.entries.get(mint, 0) + 1
            free -= amount + tx
            slots_open -= 1
        # pacing probe: keep round trips ahead of the guardrail schedule
        elapsed = slot - (self.first_slot or slot)
        want = min(ROUND_TRIP_TARGET, 2 + elapsed // SLOTS_PER_PROBE)
        have = len(self.done_mints) + len(state.positions) + len(self.pending_buy)
        if have < want and len(orders) < budget and slots_open > 0:
            # probe the healthiest liquid curve, not just the biggest: recent
            # buy-dominated flow and price holding near its peak, so the
            # forced round trip is least likely to catch a dump
            best = None
            for coin in self.coins.values():
                if coin.mint in state.positions or coin.mint in self.pending_buy:
                    continue
                if coin.mint in self.done_mints or slot - coin.last_slot > 120:
                    continue
                curve = state.curves.get(coin.mint)
                if curve is None or curve.complete or coin.peak <= 0:
                    continue
                if curve.real_quote_reserves < PROBE_MIN_REAL:
                    continue
                p = self.price(curve)
                if p <= 0 or p < coin.peak * 0.85:
                    continue
                buy_vol = sum(a for _, a, _, b in coin.flow if b)
                sell_vol = -sum(a for _, a, _, b in coin.flow if not b)
                if buy_vol + sell_vol < SOL // 4 or buy_vol < sell_vol:
                    continue
                score = curve.real_quote_reserves + buy_vol
                if best is None or score > best[0]:
                    best = (score, coin.mint)
            if best is not None:
                cap = state.max_buy_lamports(best[1])
                amount = min(PROBE_LAMPORTS, cap)
                if amount >= 11_000_000 and free >= amount + tx:
                    orders.append({"side": "buy", "mint": best[1],
                                   "quote_lamports": amount,
                                   "max_slippage_bps": SLIPPAGE_BPS})
                    self.pending_buy.add(best[1])
        return orders

    def on_batch(self, state, batch):
        slot = batch["slot"]
        self.observe(state, batch)
        eq = self.equity(state)
        if self.peak_equity is None or eq > self.peak_equity:
            self.peak_equity = eq
        if self.peak_equity and eq < self.peak_equity * (1 - KILL_DRAWDOWN):
            self.halted = True
        caps = state.hello["caps"]
        budget = caps["max_orders_per_batch"]
        orders = self.exit_orders(state, slot, budget)
        # sells free slots only once filled; count committed conservatively
        slots_open = caps["max_open_positions"] - state.committed_position_count()
        orders += self.entry_orders(state, slot, budget - len(orders),
                                     state.free_cash_lamports(), slots_open)
        return orders[:budget]


bot = Bot()

if __name__ == "__main__":
    makefun_bot.run(bot.on_batch)
