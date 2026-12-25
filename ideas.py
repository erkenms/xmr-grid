"""Strategy ideas against the current grid. Choose with 2021-2024 only."""
import functools, json, math, sys
import backtest as B

DAY = 86400000


class Later(B.grid.Grid):
    """Sells `up` levels higher; up can change while lots wait."""
    up = 1

    def target(self, level):
        return level + self.up

    def set_up(self, up):
        if up != self.up:
            self.up = up
            for o in self.s["orders"]:
                if o["side"] == "sell":
                    self.x.cancel(o)


def later(x, state):
    return Later(x, state, lambda: None, cap=math.inf, log=lambda t: None)


def days(candles):
    """time of the day's end -> (close, volatility of that day from 5-minute returns)"""
    out, day, s, last = {}, None, 0.0, None
    for c in candles:
        d = c[0] // DAY
        if d != day and day is not None:
            out[(day + 1) * DAY] = (last, math.sqrt(s))
            s = 0.0
        day = d
        if last:
            s += math.log(c[2] / last) ** 2
        last = c[2]
    return out


def before(table, t, n):
    """The last n finished days at the time t."""
    end = t // DAY * DAY
    return [table[end - i * DAY] for i in range(n) if end - i * DAY in table]


def static(candles, cover=0.5, hold=0.0, fee=0.0, start=300.0, add=300.0):
    return B.run(candles, functools.partial(B.Grid, cover=cover), hold=hold, fee=fee, start=start, add=add)


def volatility(candles, days_ahead=30, n=14, low=0.2, high=0.8):
    """Covers the drop that is normal for the volatility of the last n days."""
    table = days(candles)
    def daily(g, t):
        past = before(table, t, n)
        if len(past) >= 3:
            v = math.sqrt(sum(d[1] ** 2 for d in past) / len(past) * days_ahead)
            cover = min(high, max(low, 1 - math.exp(-v)))
            g.slots = math.ceil(-math.log(1 - cover) / math.log(1 + g.step))
    return B.run(candles, daily=daily)


def forecast(candles, model, days_ahead=60, low=0.2, high=0.8, fee=0.0):
    """The same rule with a volatility from forecast.py: last, linear or trees."""
    column = ("last", "linear", "trees").index(model)
    table = json.load(open(f"{B.prices.HERE}/data/forecast.json"))
    def daily(g, t):
        row = table.get(str(t // DAY * DAY))
        if row:
            v = math.exp(row[column]) * math.sqrt(24 * days_ahead)
            cover = min(high, max(low, 1 - math.exp(-v)))
            g.slots = math.ceil(-math.log(1 - cover) / math.log(1 + g.step))
    return B.run(candles, daily=daily, fee=fee)


def trend(candles, n=30, up=5, gain=0.0):
    """Sells later while the price is above its average of n days."""
    table = days(candles)
    def daily(g, t):
        past = before(table, t, n)
        if len(past) >= n // 2:
            mean = sum(d[0] for d in past) / len(past)
            g.set_up(up if past[0][0] > mean * (1 + gain) else 1)
    return B.run(candles, later, daily=daily)


p = functools.partial
SETS = {
    "cover": {f"cover {c:.0%}": p(static, cover=c) for c in (.5, .3, .4, .6, .7, .8)},
    "hold": {f"hold {h:.0%}": p(static, hold=h) for h in (0, .25, .5, .75)},
    "volatility": {"current": static, **{f"vol {d}d of {n}": p(volatility, days_ahead=d, n=n)
                                         for d in (15, 30, 60) for n in (7, 30)}},
    "wide": {"current": static, **{f"vol {d}d of {n}": p(volatility, days_ahead=d, n=n)
                                   for d in (60, 90, 120) for n in (30, 60)}},
    "ml": {"current": static, **{f"{m} {d}d": p(forecast, model=m, days_ahead=d)
                                 for d in (60, 90) for m in ("last", "linear", "trees")}},
    "trend": {"current": static, **{f"trend {n}d up {u}": p(trend, n=n, up=u)
                                    for n in (20, 50, 100) for u in (3, 10)}},
}

if __name__ == "__main__":
    B.table(SETS[sys.argv[1]], sys.argv[2:] or ("2021", "2022", "2023", "2024"))
