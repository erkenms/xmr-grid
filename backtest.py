"""Runs the real Grid on past 5-minute candles (first: prices.py).

An order fills only when the price goes through it, and an order placed after a
candle can fill only in a later one.

  value   everything at the end, for each USDT paid in
  same    the same average share of XMR, bought at once and held: the bot earns
          from the swings only what it has above this
  hold    each deposit is changed to XMR at once
  drop    the largest fall of the value of one unit, without the deposits
  empty   share of the time without USDT for one more buy
"""
import math, sys, time
import concurrent.futures as cf
import grid, prices

MONTH = 30 * 86400000


class Paper(grid.Paper):
    """grid.Paper with a fee, and quick when no order can fill."""
    fee = 0.0

    def __init__(self, state, bid):
        super().__init__(state, bid)
        self.top, self.bottom = 0.0, math.inf

    def move(self, low, high):
        if low >= self.top and high <= self.bottom:
            return False
        before = dict(self.s["orders"])
        super().move(low, high)
        filled = [before[c] for c in before if c not in self.s["orders"]]
        self.s["usdt"] -= sum(abs(a) * p for a, p in filled) * self.fee
        self.edges()
        return bool(filled)

    def edges(self):
        self.top = max((p for a, p in self.s["orders"].values() if a > 0), default=0.0)
        self.bottom = min((p for a, p in self.s["orders"].values() if a < 0), default=math.inf)


def run(candles, make=None, start=300.0, add=300.0, fee=0.0, hold=0.0, daily=None):
    """make(exchange, state) gives the Grid; hold is the share of each deposit
    changed to XMR at once; daily(grid, time) can change the grid once a day."""
    bid, state = [candles[0][1]], {}
    x = Paper(state, lambda: bid[0])
    x.fee = fee
    g = (make or Grid)(x, state)
    paid = coins = held = 0.0
    x.s["usdt"] = 0.0
    month = day = candles[0][0]
    units = peak = drop = share = empty = n = 0.0
    level, again = None, True

    def worth():
        buys = sum(a * p for a, p in x.s["orders"].values() if a > 0)
        xmr = held + state["kept"] + sum(l["amount"] for l in state["lots"].values())
        return x.s["usdt"] + buys, xmr

    for t, o, c, high, low, _ in candles:
        if t >= month:
            pay = add if paid else start
            usdt, xmr = worth()
            now = usdt + xmr * o
            units += pay / (now / units) if units else pay
            paid += pay
            coins += pay * (1 - fee) / o
            held += pay * hold * (1 - fee) / o
            x.s["usdt"] += pay * (1 - hold)
            month += MONTH
            again = True
        if t >= day:
            if daily:
                daily(g, t)
                again = True
            day += 86400000
            usdt, xmr = worth()
            now = (usdt + xmr * o) / units
            peak = max(peak, now)
            drop = max(drop, 1 - now / peak)
            share += xmr * o / (usdt + xmr * o)
            empty += usdt < 1.05 * grid.MIN_XMR * o
            n += 1
        filled = x.move(low, high)
        bid[0] = c
        k = g.level_below(c)
        if filled or again or k != level:
            cid = state["cid"], len(x.s["done"])
            g.tick()
            x.edges()
            again = (state["cid"], len(x.s["done"])) != cid
            level = k
    usdt, xmr = worth()
    share, hodl = share / n, coins * c / paid
    return {"value": (usdt + xmr * c) / paid, "same": share * hodl + 1 - share, "hold": hodl,
            "xmr": xmr, "usdt": usdt, "coins": coins, "drop": drop, "share": share,
            "empty": empty / n, "sales": state["sales"], "paid": paid}


def Grid(x, state, **k):
    k = {"cap": math.inf, **k}
    return grid.Grid(x, state, lambda: None, log=lambda t: None, **k)


def years(candles):
    out = {}
    for c in candles:
        out.setdefault(time.strftime("%Y", time.gmtime(c[0] / 1000)), []).append(c)
    return out


_all = None
def job(a):
    """(period, name, function of candles)"""
    global _all
    if _all is None:
        c = prices.load("tXMRUST")
        _all = {**years(c), "all": c}
    period, name, f = a
    return period, name, f(_all[period])


def table(variants, periods=("2021", "2022", "2023", "2024", "2025", "2026", "all")):
    """variants: name -> picklable function of candles"""
    with cf.ProcessPoolExecutor(6) as pool:
        jobs = [(p, n, f) for p in sorted(periods, reverse=True) for n, f in variants.items()]
        got = {(p, n): r for p, n, r in pool.map(job, jobs)}
    for p in periods:
        first = got[p, next(iter(variants))]
        print(f"\n{p}: hold {first['hold']:.3f}, {first['coins']:.2f} XMR for {first['paid']:.0f} USDT")
        for n in variants:
            r = got[p, n]
            print(f"  {n:22} value {r['value']:.3f}  same {r['same']:.3f}  extra {r['value'] - r['same']:+.3f}"
                  f"  {r['xmr']:6.2f} XMR {r['usdt']:6.0f} USDT  drop {r['drop']:.0%}"
                  f"  in XMR {r['share']:.0%}  empty {r['empty']:.0%}  sales {r['sales']}", flush=True)
    return got


if __name__ == "__main__":
    table({"current": run})
