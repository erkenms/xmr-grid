"""Can a small model forecast XMR? Run it with .venv/bin/python.

Each month it trains again on the past only, then forecasts that month. A
training row is used only if its result was already known on that day."""
import json, sys
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.linear_model import LinearRegression
from sklearn.metrics import roc_auc_score
import prices

HOUR = 3600000


def hourly(symbol, first, last):
    """Close and volume of each hour; an hour without trades repeats the close."""
    c = np.array(prices.load(symbol))
    h = (c[:, 0] // HOUR).astype(int) - first
    close, volume = np.full(last - first, np.nan), np.zeros(last - first)
    ok = (h >= 0) & (h < last - first)
    close[h[ok]] = c[ok, 2]  # the last candle of the hour wins
    np.add.at(volume, h[ok], c[ok, 5])
    seen = np.maximum.accumulate(np.where(np.isnan(close), 0, np.arange(len(close))))
    return close[seen], volume


def past_sum(x, n):
    s = np.concatenate([[0], np.cumsum(x)])
    out = np.full(len(x), np.nan)
    out[n - 1:] = s[n:] - s[:-n]
    return out


def dataset(ahead):
    x, b = prices.load("tXMRUST"), prices.load("tBTCUSD")
    first = int(max(x[0][0], b[0][0]) // HOUR) + 1
    last = int(min(x[-1][0], b[-1][0]) // HOUR)
    data, vols = {}, {}
    for name, symbol in (("xmr", "tXMRUST"), ("btc", "tBTCUSD")):
        close, volume = hourly(symbol, first, last)
        r = np.diff(np.log(close), prepend=np.log(close[0]))
        for n in (6, 24, 72, 168, 720):
            vols[name, n] = data[f"{name} vol {n}"] = np.log(np.sqrt(past_sum(r * r, n) / n) + 1e-5)
        for n in (1, 6, 24, 168, 720):
            data[f"{name} return {n}"] = past_sum(r, n)
        data[f"{name} volume"] = np.log((past_sum(volume, 24) + 1) / (past_sum(volume, 720) / 30 + 1))
        if name == "xmr":
            xr, price = r, close
    data["ratio"] = data["xmr return 168"] - data["btc return 168"]
    hours = np.arange(first, last) + 1  # a row is known at the end of its hour
    data["hour"], data["weekday"] = hours % 24, hours // 24 % 7
    vol = np.full(len(xr), np.nan)
    vol[:-ahead] = np.log(np.sqrt(past_sum(xr * xr, ahead)[ahead:] / ahead) + 1e-5)
    ret = np.full(len(xr), np.nan)
    ret[:-ahead] = np.log(price[ahead:] / price[:-ahead])
    har = np.column_stack([vols["xmr", n] for n in (24, 168, 720)])
    return hours, np.column_stack(list(data.values())), har, vol, ret


def walk(ahead, half_life, btc=True):
    hours, X, har, vol, ret = dataset(ahead)
    if not btc:
        X = np.delete(X, np.s_[11:22], axis=1)
        X = np.delete(X, 11, axis=1)
    keep = np.isfinite(X).all(1) & np.isfinite(har).all(1)
    out = {k: np.full(len(hours), np.nan) for k in ("last", "linear", "trees", "up")}
    month = 24 * 30
    for start in range(24 * 365, len(hours), month):
        now = np.arange(start, min(start + month, len(hours)))
        now = now[keep[now]]
        old = np.arange(0, start - ahead, 3)
        old = old[keep[old]]
        w = 0.5 ** ((start - old) / 24 / half_life)
        out["last"][now] = har[now, 1]
        out["linear"][now] = LinearRegression().fit(har[old], vol[old], w).predict(har[now])
        small = dict(max_iter=120, learning_rate=0.04, max_leaf_nodes=8, min_samples_leaf=200,
                     l2_regularization=10, random_state=0, early_stopping=False)
        out["trees"][now] = HistGradientBoostingRegressor(**small).fit(X[old], vol[old], w).predict(X[now])
        out["up"][now] = HistGradientBoostingClassifier(**small).fit(X[old], ret[old] > 0, w).predict_proba(X[now])[:, 1]
    return hours, vol, ret, out


def report(ahead, half_life, btc=True):
    hours, vol, ret, out = walk(ahead, half_life, btc)
    year = np.array([np.datetime64(int(h) * 3600, "s").astype("datetime64[Y]").astype(int) + 1970 for h in hours])
    print(f"\n{ahead // 24} days ahead, half-life {half_life} days{'' if btc else ', without BTC'}")
    for name, sel in (("2022-2024", year < 2025), ("2025-2026", year >= 2025)):
        ok = sel & np.isfinite(out["trees"]) & np.isfinite(vol)
        err = {k: np.sqrt(np.mean((out[k][ok] - vol[ok]) ** 2)) for k in ("last", "linear", "trees")}
        print(f"  {name}: volatility error " + ", ".join(f"{k} {e:.3f}" for k, e in err.items()) +
              f" | direction AUC {roc_auc_score(ret[ok] > 0, out['up'][ok]):.3f} (0.5 is a coin toss)", flush=True)
    return hours, out


if __name__ == "__main__":
    for a in sys.argv[1:] or ["168,180"]:
        ahead, half, *no = a.split(",")
        hours, out = report(int(ahead), float(half), not no)
        if a == "168,180":
            rows = {int(h) * HOUR: [float(out[k][i]) for k in ("last", "linear", "trees", "up")]
                    for i, h in enumerate(hours) if h % 24 == 0 and np.isfinite(out["trees"][i])}
            json.dump(rows, open(f"{prices.HERE}/data/forecast.json", "w"))
