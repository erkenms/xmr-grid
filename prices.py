"""Downloads 5-minute candles to data/: time, open, close, high, low, volume.
Run it again to add the newest ones."""
import array, os, sys, time
import grid

START = 1609459200000  # 2021-01-01
HERE = os.path.dirname(os.path.abspath(__file__))


def load(symbol):
    rows = array.array("d")
    with open(f"{HERE}/data/{symbol}.bin", "rb") as f:
        rows.frombytes(f.read())
    return [tuple(rows[i:i + 6]) for i in range(0, len(rows), 6)]


def update(symbol):
    path = f"{HERE}/data/{symbol}.bin"
    # The last candle was perhaps not finished: get it again.
    old = load(symbol)[:-1] if os.path.exists(path) else []
    start = int(old[-1][0]) + 1 if old else START
    while True:
        try:
            new = grid.fetch(f"https://api-pub.bitfinex.com/v2/candles/trade:5m:{symbol}/hist"
                             f"?limit=10000&sort=1&start={start}")
        except OSError as e:
            print(symbol, e, flush=True)
            time.sleep(30)
            continue
        old += [tuple(map(float, c)) for c in new]
        with open(path + ".new", "wb") as f:
            array.array("d", [x for c in old for x in c]).tofile(f)
        os.replace(path + ".new", path)
        print(symbol, len(old), time.strftime("%F", time.gmtime(old[-1][0] / 1000)), flush=True)
        if len(new) < 10000:
            return
        start = int(new[-1][0]) + 1
        time.sleep(2.5)


if __name__ == "__main__":
    os.makedirs(f"{HERE}/data", exist_ok=True)
    for s in sys.argv[1:] or ["tXMRUST", "tBTCUSD"]:
        update(s)
