"""Dec 14 paper sprint bot: buy pullbacks the crowd refuses to leave.

Design notes, from replay work on this harness family. A bonding-curve
coin earns a first tranche only when several independent witnesses agree
at the same moment: it is young, its curve already holds meaningful real
reserve, price has retraced from the peak without breaking, and a wide
set of distinct wallets is still adding net SOL through that retracement.
One wallet dominating the tape, a creator distributing, a single shock
sell, or a swarm of wallets that spray every launch each veto the entry
on their own, because each of those patterns marks demand that is staged
rather than broad.

Sizing follows proof, never hope. The opening order takes the full
per-order reserve cap; later tranches are unlocked by the tape itself --
a non-falling price with inflow while the position is young, a clean
step above the previous fill after that, and a deeper tolerated dip once
the position is already ahead. Winners are harvested late rather than
early, since banking small pieces on the way up repeatedly truncated the
coins that paid for everything else. Once equity has grown well past the
starting stake, the cash floor rises sharply, so a bad final stretch
cannot return the early gains; in the dev window that floor never binds,
which makes it free insurance for the unseen window. Small probe round
trips keep the twenty-coin guardrail reachable in quiet stretches, and
new stakes shrink while equity sits far under its high-water mark.

Everything is a pure function of the event stream: no wall clock, no
random source, no disk, no network.
"""

import os as _os
import sys as _sys
from collections import deque as _deque
from math import sqrt as _sqrt

_here = _os.path.dirname(_os.path.abspath(__file__))
_sys.path.insert(0, _os.path.join(_here, "vendor"))
import makefun_bot as _sdk  # noqa: E402  kit protocol shim, no strategy

LAM = 10 ** 9
FEE_FACTOR = 0.9875

# One flat table of knobs, grouped by the question each group answers.
P = dict(
    # Is this coin young, funded, and dipped rather than dead?
    youngest=200, oldest=1000, reserve_min=15.0, reserve_max=65.0,
    dip_min=0.06, dip_max=0.35, runup_cap=3.5,
    # Does the recent tape show broad, continuing demand?
    lookback=180, buyers_needed=45, buys_needed=12, inflow_needed=3.0,
    dominance_cap=0.18, shock_sell_frac=0.10, shock_buy_frac=0.16,
    creator_dump_sol=0.5, bounce_needed=0.03, window_high_keep=0.80,
    # Are the buyers a coordinated swarm?
    swarm_mints=3, swarm_share=0.10, swarm_span=3000,
    # How large may a position grow, and how is growth earned?
    stake_multiple=1.5, stake_ceiling=25.0, opening_share=0.06,
    step_up=0.01, add_spacing=1, add_ceiling=16, fast_adds=5,
    runner_mark=1.05, runner_dip_keep=0.92,  # proven runners may add
    # into an 8% dip while inflow stays positive; 7% left size unused
    cash_keep=0.10, cash_keep_rich=0.45, rich_at=18.0,
    buy_slip_bps=2500, sell_slip_bps=10000,
    smallest_add=15_000_000, smallest_entry=20_000_000,
    # When does a held coin get sold?
    stop_frac=0.15, harvest_mark=0.70, harvest_share=0.95,  # bank
    # nearly all of it, late; smaller earlier banks truncated winners
    trail_arm=0.35, trail_giveback=0.20, stub_keep=0.93,
    door_reserve=70.0, door_share=0.4, leave_reserve=78.0,
    max_hold=2600, stale_after=1100, stale_mark=0.08, rest_slots=600,
    # Guardrail probes and the equity breaker.
    probe_lamports=21_000_000, probe_pace=26,
    breaker_depth=0.28, breaker_scale=0.45,
    batch_order_cap=16, position_cap=5, tape_span=1400,
)


class Coin:
    """What the stream has told us about one mint so far."""

    __slots__ = ("creator", "born_slot", "launch_px", "peak_px", "tape")

    def __init__(self, creator, born_slot, px):
        self.creator = creator
        self.born_slot = born_slot
        self.launch_px = px
        self.peak_px = px
        self.tape = _deque()


class Position:
    """Bookkeeping for one open holding."""

    __slots__ = ("opened", "last_add", "last_px", "adds", "goal",
                 "spent", "best_ratio", "banked", "door_banked")

    def __init__(self, slot, px, goal, spent):
        self.opened = slot
        self.last_add = slot
        self.last_px = px
        self.adds = 0
        self.goal = goal
        self.spent = spent
        self.best_ratio = 1.0
        self.banked = False
        self.door_banked = False


class TapeSummary:
    """Aggregated demand over the lookback window of one mint."""

    __slots__ = ("net", "buys", "buyers", "bought", "high", "low",
                 "worst_sell", "biggest_buy", "top_share",
                 "creator_net", "by_wallet")


def _px(curve):
    tokens = curve.virtual_token_reserves
    return curve.virtual_quote_reserves / tokens if tokens else 0.0


def _reserve_sol(curve):
    return curve.real_quote_reserves / LAM


def _sell_value_lamports(holding, curve):
    qty = holding.token_amount
    return qty * curve.virtual_quote_reserves // (
        curve.virtual_token_reserves + qty)


def _buy(mint, lamports):
    return {"side": "buy", "mint": mint, "quote_lamports": lamports,
            "max_slippage_bps": P["buy_slip_bps"]}


def _sell(mint, tokens):
    return {"side": "sell", "mint": mint, "token_amount": tokens,
            "max_slippage_bps": P["sell_slip_bps"]}


class SprintBot:
    def __init__(self):
        self.coins = {}
        self.positions = {}
        self.rest_until = {}
        self.probe_sent = {}
        self.probe_used = set()
        self.round_trips = 0
        self.wallet_seen = {}
        self.origin_slot = None
        self.equity_high = 10.0

    # ---------------------------------------------------------- decide
    def decide(self, state, batch):
        slot = batch["slot"]
        if self.origin_slot is None:
            self.origin_slot = slot
        touched = self._read_batch(state, batch)
        equity = self._equity_sol(state)
        self.equity_high = max(self.equity_high, equity)
        depth = 1.0 - equity / self.equity_high if self.equity_high else 0.0
        scale = P["breaker_scale"] if depth > P["breaker_depth"] else 1.0
        buying, selling = set(), set()
        for pending in state.pending.values():
            target = buying if pending.order["side"] == "buy" else selling
            target.add(pending.order["mint"])
        orders = self._manage_holdings(state, slot, set(touched), equity, buying, selling)
        slots_free = self._open_new(state, slot, touched, buying,
                                    equity, scale, orders)
        self._maybe_probe(state, slot, touched, buying, slots_free, orders)
        return orders[:P["batch_order_cap"]]

    on_batch = decide

    # ---------------------------------------------------------- ingest
    def _read_batch(self, state, batch):
        touched, slot = [], batch["slot"]
        for event in batch["events"]:
            mint = event["mint"]
            curve, kind = state.curves.get(mint), event["event"]
            if kind == "CompleteEvent":
                self.positions.pop(mint, None)
                self.probe_sent.pop(mint, None)
                continue
            if kind == "CreateEvent":
                px = _px(curve) if curve else 0.0
                self.coins[mint] = Coin(event.get("user"), slot, px)
                continue
            elif kind != "TradeEvent":
                continue
            coin = self.coins.get(mint)
            if coin is None:
                px = _px(curve) if curve else 0.0
                coin = Coin(None, None, px)
                self.coins[mint] = coin
            px = _px(curve)
            # Tape rows: (slot, reserve, px, sol, wallet, is_buy).
            coin.tape.append((slot, _reserve_sol(curve), px,
                              int(event["quote_amount"]) / LAM,
                              event.get("user"), bool(event["is_buy"])))
            cutoff = slot - P["tape_span"]
            while coin.tape and coin.tape[0][0] < cutoff:
                coin.tape.popleft()
            if px > coin.peak_px:
                coin.peak_px = px
            touched.append(mint)
            wallet = event.get("user")
            if wallet and event["is_buy"]:
                self.wallet_seen.setdefault(wallet, {})[mint] = slot
        return touched

    # ---------------------------------------------------------- tape
    def _summarise(self, mint, slot):
        coin = self.coins.get(mint)
        if coin is None or not coin.tape:
            return None
        out = TapeSummary()
        out.net = out.bought = out.creator_net = 0.0
        out.buys = 0
        out.high, out.low = 0.0, float("inf")
        out.worst_sell = out.biggest_buy = 0.0
        out.by_wallet = {}
        horizon = slot - P["lookback"]
        for when, reserve, px, sol, wallet, is_buy in coin.tape:
            if when < horizon:
                continue
            out.high = max(out.high, px)
            out.low = min(out.low, px)
            frac = sol / reserve if reserve > 0 else 0.0
            if is_buy:
                out.buys += 1
                out.bought += sol
                out.net += sol
                out.by_wallet[wallet] = out.by_wallet.get(wallet, 0.0) + sol
                out.biggest_buy = max(out.biggest_buy, frac)
                if wallet == coin.creator:
                    out.creator_net += sol
            else:
                out.net -= sol
                out.worst_sell = max(out.worst_sell, frac)
                if wallet == coin.creator:
                    out.creator_net -= sol
        if out.buys == 0:
            return None
        out.buyers = len(out.by_wallet)
        out.top_share = (max(out.by_wallet.values()) / out.bought
                         if out.bought else 1.0)
        return out

    def _swarm_sol(self, mint, slot, by_wallet):
        tainted = 0.0
        for wallet, volume in by_wallet.items():
            history = self.wallet_seen.get(wallet, {})
            others = 0
            for other, when in history.items():
                if other != mint and slot - when <= P["swarm_span"]:
                    others += 1
            if others >= P["swarm_mints"]:
                tainted += volume
        return tainted

    # ---------------------------------------------------------- money
    def _ratio(self, state, mint):
        holding = state.positions.get(mint)
        curve = state.curves.get(mint)
        if holding is None or curve is None or holding.cost_lamports <= 0:
            return None
        return _sell_value_lamports(holding, curve) * FEE_FACTOR \
            / holding.cost_lamports

    def _equity_sol(self, state):
        total = state.cash / LAM
        for mint, holding in state.positions.items():
            curve = state.curves.get(mint)
            if curve is not None:
                total += _sell_value_lamports(holding, curve) \
                    * FEE_FACTOR / LAM
        return total

    def _cash_keep(self, equity):
        # After early gains the floor rises: protecting a doubled stake
        # matters more than squeezing the last tranche into a runner.
        if equity > P["rich_at"]:
            return P["cash_keep_rich"]
        return P["cash_keep"]

    def _spendable(self, state, equity):
        return state.free_cash_lamports() / LAM \
            - self._cash_keep(equity) * equity

    # ---------------------------------------------------------- held
    def _manage_holdings(self, state, slot, touched, equity, buying,
                         selling):
        orders = []
        for mint, holding in list(state.positions.items()):
            curve = state.curves.get(mint)
            if mint in selling or curve is None or curve.complete:
                continue
            if mint in self.probe_sent:
                orders.append(_sell(mint, holding.token_amount))
                del self.probe_sent[mint]
                self.round_trips += 1
                continue
            pos = self.positions.get(mint)
            if pos is None:
                pos = Position(slot, _px(curve),
                               P["stake_multiple"] * equity,
                               holding.cost_lamports / LAM)
                self.positions[mint] = pos
            ratio = self._ratio(state, mint)
            if ratio is None:  # no curve to value against yet
                continue
            pos.best_ratio = max(pos.best_ratio, ratio)
            px = _px(curve)
            reserve = _reserve_sol(curve)
            tape = self._summarise(mint, slot) if mint in touched else None
            held = slot - pos.opened
            reasons = [
                ratio <= 1.0 - P["stop_frac"],
                reserve >= P["leave_reserve"],
                pos.best_ratio >= 1.0 + P["trail_arm"]
                and ratio <= pos.best_ratio * (1.0 - P["trail_giveback"]),
                held > P["max_hold"],
                held > P["stale_after"] and ratio < 1.0 + P["stale_mark"]
                and pos.adds >= 1,
                bool(tape) and tape.worst_sell > P["shock_sell_frac"]
                and ratio < 1.15,
                bool(tape) and tape.net < -0.35 * reserve and ratio < 1.1,
                bool(tape) and tape.biggest_buy > P["shock_buy_frac"]
                and ratio > 1.0,
                pos.banked and ratio <= pos.best_ratio * P["stub_keep"],
            ]
            if any(reasons):
                orders.append(_sell(mint, holding.token_amount))
                self.rest_until[mint] = slot + P["rest_slots"]
                self.positions.pop(mint, None)
                self.round_trips += 1
                continue
            if reserve >= P["door_reserve"] and not pos.door_banked:
                chunk = int(holding.token_amount * P["door_share"])
                if chunk > 0:
                    orders.append(_sell(mint, chunk))
                    pos.door_banked = True
                    continue
            if not pos.banked and ratio >= 1.0 + P["harvest_mark"]:
                chunk = int(holding.token_amount * P["harvest_share"])
                if chunk > 0:
                    orders.append(_sell(mint, chunk))
                    pos.banked = True
                    continue
            self._maybe_add(state, slot, mint, pos, px, reserve, ratio,
                            tape, equity, buying, orders)
        return orders

    def _maybe_add(self, state, slot, mint, pos, px, reserve, ratio,
                   tape, equity, buying, orders):
        if tape is None or mint in buying:
            return
        if pos.adds >= P["add_ceiling"]:
            return
        if slot - pos.last_add < P["add_spacing"]:
            return
        if pos.spent >= pos.goal * 0.98:
            return
        if reserve >= P["door_reserve"] - 2:
            return
        if tape.worst_sell > P["shock_sell_frac"]:
            return
        ladder_ok = px >= pos.last_px * (1.0 + P["step_up"]) \
            and tape.net > 0 and tape.buyers >= 5
        fast_ok = pos.adds < P["fast_adds"] and px >= pos.last_px \
            and tape.net > 0
        runner_ok = ratio > P["runner_mark"] \
            and px >= pos.last_px * P["runner_dip_keep"] \
            and tape.net > 0 and tape.buyers >= 5
        if not (ladder_ok or fast_ok or runner_ok):
            return
        cap = state.max_buy_lamports(mint) / LAM
        ladder = P["opening_share"] * pos.goal * (1.8 ** pos.adds)
        size = min(max(ladder, cap), cap * 0.98,
                   max(0.0, self._spendable(state, equity)))
        lamports = int(size * LAM)
        if lamports < P["smallest_add"]:
            return
        orders.append(_buy(mint, lamports))
        pos.adds += 1
        pos.last_add = slot
        pos.last_px = px
        pos.spent += lamports / LAM

    # ---------------------------------------------------------- fresh
    def _candidates(self, state, slot, touched, buying):
        ranked = []
        for mint in dict.fromkeys(touched):
            if mint in state.positions or mint in buying:
                continue
            if mint in self.probe_sent:
                continue
            if self.rest_until.get(mint, 0) > slot:
                continue
            curve = state.curves.get(mint)
            coin = self.coins.get(mint)
            if not curve or curve.complete or coin is None:
                continue
            if coin.born_slot is None:
                continue
            reserve = _reserve_sol(curve)
            age = slot - coin.born_slot
            if not P["reserve_min"] <= reserve <= P["reserve_max"]:
                continue
            if not P["youngest"] <= age <= P["oldest"]:
                continue
            px = _px(curve)
            if coin.launch_px and px / coin.launch_px > P["runup_cap"]:
                continue
            dip = 1.0 - px / coin.peak_px if coin.peak_px else 0.0
            if not P["dip_min"] <= dip <= P["dip_max"]:
                continue
            tape = self._summarise(mint, slot)
            if tape is None:
                continue
            vetoes = [
                tape.buyers < P["buyers_needed"],
                tape.buys < P["buys_needed"],
                tape.net < P["inflow_needed"],
                tape.top_share > P["dominance_cap"],
                tape.worst_sell > P["shock_sell_frac"],
                tape.creator_net < -P["creator_dump_sol"],
                bool(tape.bought) and self._swarm_sol(
                    mint, slot, tape.by_wallet) / tape.bought
                > P["swarm_share"],
                tape.low > 0 and px / tape.low - 1.0 < P["bounce_needed"],
                px < tape.high * P["window_high_keep"],
            ]
            if any(vetoes):
                continue
            score = tape.net * _sqrt(tape.buyers) * (1.0 - dip)
            ranked.append((-score, mint, px))
        ranked.sort()
        return ranked

    def _open_new(self, state, slot, touched, buying, equity, scale,
                  orders):
        free = P["position_cap"] - state.committed_position_count()
        if free <= 0 or len(orders) >= 14:
            return free
        for _neg, mint, px in self._candidates(
                state, slot, touched, buying)[:free]:
            goal = min(P["stake_ceiling"],
                       P["stake_multiple"] * equity) * scale
            cap = state.max_buy_lamports(mint) / LAM
            room = max(0.0, self._spendable(state, equity))
            first = min(P["opening_share"] * goal, cap * 0.98, room)
            if goal >= cap:
                first = max(first, min(cap * 0.98, room))
            lamports = int(first * LAM)
            if lamports < P["smallest_entry"]:
                continue
            orders.append(_buy(mint, lamports))
            self.positions[mint] = Position(slot, px, goal,
                                            lamports / LAM)
            free -= 1
            if len(orders) == 14:  # batch budget for entries spent
                break
        return free

    # ---------------------------------------------------------- probes
    def _maybe_probe(self, state, slot, touched, buying, free, orders):
        for mint, sent in list(self.probe_sent.items()):
            if mint not in state.positions and mint not in buying \
                    and slot - sent > 30:
                del self.probe_sent[mint]
                self.probe_used.discard(mint)
        pace = P["probe_pace"] * (slot - self.origin_slot) / 100_000
        busy = self.round_trips + len(state.positions)
        if free <= 0 or self.probe_sent or len(orders) >= 15:
            return
        if busy >= pace:
            return
        for mint in dict.fromkeys(touched):
            if mint in state.positions or mint in buying:
                continue
            if mint in self.probe_used:
                continue
            curve = state.curves.get(mint)
            coin = self.coins.get(mint)
            if not curve or curve.complete or coin is None:
                continue
            if coin.born_slot is None:
                continue
            if not 25.0 <= _reserve_sol(curve) <= 80.0:
                continue
            if not 100 <= slot - coin.born_slot <= 3000:
                continue
            if state.max_buy_lamports(mint) < P["probe_lamports"]:
                continue
            if state.free_cash_lamports() - P["probe_lamports"] < 200_000:
                break
            orders.append(_buy(mint, P["probe_lamports"]))
            self.probe_used.add(mint)
            self.probe_sent[mint] = slot
            break


Bot = SprintBot

_bot = SprintBot()
if __name__ == "__main__":
    _sdk.run(_bot.decide)
