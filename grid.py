#!/usr/bin/env python3
"""XMR/USDT grid for Bitfinex. It keeps the profit in Monero.

  grid.py            paper mode: real prices, no real orders
  grid.py --live     real orders
  grid.py --status   show the state (add --live for the live one)
  grid.py --cancel   cancel the open live buy orders; the sell orders stay
"""
import fcntl, hashlib, hmac, http.client, json, math, os, subprocess, sys, time
import urllib.error, urllib.request

SYMBOL = "tXMRUST"
STEP = 0.015        # distance between levels; each lot is sold one level higher
COVER = 0.50        # the USDT is spread over a price drop of this size
MAX_USDT = 1000.0   # the bot never has more than this in orders and unsold lots
MIN_XMR = 0.02      # Bitfinex minimum order
POLL = 10           # seconds
PAUSE = 0.8         # before each private call: the limit is 90 in a minute
PAPER_USDT = 1000.0
HERE = os.path.dirname(os.path.abspath(__file__))


def round5(p):
    """Bitfinex accepts five significant digits in a price."""
    return float(f"{p:.5g}")


class Rejected(Exception):
    pass


class Bitfinex:
    def __init__(self):
        self.key, self.secret = secret("BITFINEX_KEY"), secret("BITFINEX_SECRET")
        self.nonce = 0

    def post(self, path, **body):
        time.sleep(PAUSE)
        self.nonce = max(self.nonce + 1, int(time.time() * 1e6))
        raw, nonce = json.dumps(body), str(self.nonce)
        sig = hmac.new(self.secret.encode(), f"/api/v2/{path}{nonce}{raw}".encode(), hashlib.sha384)
        return fetch("https://api.bitfinex.com/v2/" + path, raw.encode(), {
            "Content-Type": "application/json", "bfx-nonce": nonce,
            "bfx-apikey": self.key, "bfx-signature": sig.hexdigest()})

    def bid(self):
        return public_bid()

    def usdt(self):
        """Balance that no open order holds."""
        for w in self.post("auth/r/wallets"):
            if w[0] == "exchange" and w[1] == "UST":
                if w[4] is None:
                    raise OSError("Bitfinex has not calculated the free balance yet")
                return w[4]
        return 0.0

    def active(self):
        return {o[2]: (o[0], abs(o[6])) for o in self.post(f"auth/r/orders/{SYMBOL}")}

    def closed(self, orders):
        """cid -> (filled XMR, average price), for orders that are finished."""
        ids = [o["id"] for o in orders if o["id"]]
        rows = self.post(f"auth/r/orders/{SYMBOL}/hist", id=ids, limit=len(ids)) if ids else []
        if len(ids) < len(orders):
            first = min(o["cid"] for o in orders if not o["id"])
            rows += self.post(f"auth/r/orders/{SYMBOL}/hist", start=first - 60000, limit=2500)
        return {o[2]: (abs(o[7]) - abs(o[6]), o[17]) for o in rows}

    def submit(self, cid, amount, price):
        r = self.post("auth/w/order/submit", type="EXCHANGE LIMIT", symbol=SYMBOL, cid=cid,
                      amount=f"{amount:.8f}", price=str(price))
        if r[6] != "SUCCESS":
            raise Rejected(r[7])
        return r[4][0][0]

    def cancel(self, order):
        self.post("auth/w/order/cancel", id=order["id"])


class Paper:
    """Fills an order only when the price goes through it."""
    def __init__(self, state, bid=None):
        self.s = state.setdefault("paper", {"usdt": PAPER_USDT, "orders": {}, "done": {}})
        self.bid = bid or self.live_bid

    def live_bid(self):
        p = public_bid()
        self.move(p, p)
        return p

    def move(self, low, high):
        for cid, (amount, price) in list(self.s["orders"].items()):
            if low < price if amount > 0 else high > price:
                del self.s["orders"][cid]
                self.s["done"][cid] = (abs(amount), price)
                if amount < 0:
                    self.s["usdt"] -= amount * price

    def usdt(self):
        return self.s["usdt"]

    def active(self):
        return {int(c): (int(c), abs(o[0])) for c, o in self.s["orders"].items()}

    def closed(self, orders):
        done = self.s["done"]
        return {o["cid"]: done.pop(str(o["cid"])) for o in orders if str(o["cid"]) in done}

    def submit(self, cid, amount, price):
        if amount > 0:
            if amount * price > self.s["usdt"] + 1e-6:
                raise Rejected("not enough USDT")
            self.s["usdt"] -= amount * price
        self.s["orders"][str(cid)] = (amount, price)
        return cid

    def cancel(self, order):
        amount, price = self.s["orders"].pop(str(order["cid"]))
        if amount > 0:
            self.s["usdt"] += amount * price
        self.s["done"][str(order["cid"])] = (0, 0)


class Grid:
    """state: `orders` are on the exchange, `lots` are bought and not yet sold,
    both with their level; `kept` is the Monero profit, which is never sold."""

    def __init__(self, exchange, state, save, step=STEP, cover=COVER, cap=MAX_USDT, log=print):
        self.x, self.s, self.save, self.log = exchange, state, save, log
        self.step, self.cap = step, cap
        self.slots = math.ceil(-math.log(1 - cover) / math.log(1 + step))
        for k, v in (("orders", []), ("lots", {}), ("kept", 0.0), ("sales", 0), ("cid", 0), ("step", step)):
            state.setdefault(k, v)
        if state["step"] != step and (state["lots"] or state["orders"]):
            raise SystemExit("STEP changed while lots or orders are open: set it back.")
        state["step"] = step

    def price(self, level):
        return round5((1 + self.step) ** level)

    def level_below(self, price):
        k = math.floor(math.log(price) / math.log(1 + self.step)) + 1
        while self.price(k) >= price:
            k -= 1
        return k

    def tick(self):
        bid = self.x.bid()
        self.settle()
        free = self.x.usdt()
        orders, lots = self.s["orders"], self.s["lots"]

        for key, lot in lots.items():
            if not any(o["side"] == "sell" and o["level"] == int(key) for o in orders):
                price = self.price(int(key) + 1)
                # Sell what returns the cost. The rest is the profit, in Monero.
                amount = min(lot["amount"], max(MIN_XMR, lot["cost"] / price))
                if not self.submit("sell", int(key), amount, price):
                    break

        buys = [o for o in orders if o["side"] == "buy"]
        tied = sum(lot["cost"] for lot in lots.values())
        in_buys = sum(o["amount"] * o["price"] for o in buys)
        spend = max(0.0, min(free + in_buys, self.cap - tied))
        size = max((spend + tied) / self.slots, MIN_XMR * bid * 1.05)

        want, level = [], self.level_below(bid)
        while len(want) < int(spend / size + 1e-9) and self.price(level) > bid * 0.3:
            if str(level) not in lots:
                want.append(level)
            level -= 1

        for o in buys:
            wrong_size = not 0.75 < o["amount"] * o["price"] / size < 1.33
            if (o["level"] not in want or wrong_size) and o["id"] and not o["partial"] and not o.get("cancelled"):
                self.x.cancel(o)
                o["cancelled"] = True
        self.save()

        room = min(free, spend - in_buys)
        for level in want:
            if any(o["level"] == level for o in buys):
                continue
            if room < size:
                break
            if not self.submit("buy", level, size / self.price(level), self.price(level)):
                break
            room -= size

    def submit(self, side, level, amount, price):
        # The order is saved before it is sent: after a crash or a timeout,
        # settle() finds it by its cid and it is never sent twice.
        self.s["cid"] = max(self.s["cid"] + 1, int(time.time() * 1000))
        amount = math.floor(amount * 1e8) / 1e8
        o = {"cid": self.s["cid"], "id": None, "side": side, "level": level,
             "amount": amount, "price": price, "partial": False}
        self.s["orders"].append(o)
        self.save()
        try:
            o["id"] = self.x.submit(o["cid"], amount if side == "buy" else -amount, price)
        except Rejected as e:
            self.s["orders"].remove(o)
            self.log(f"rejected: {side} {amount:.4f} at {price}: {e}")
        self.save()
        return o["id"] is not None

    def settle(self):
        active, gone = self.x.active(), []
        for o in self.s["orders"]:
            if o["cid"] in active:
                o["id"], left = active[o["cid"]]
                o["partial"] = left < o["amount"] - 1e-9
            else:
                gone.append(o)
        if not gone:
            return
        closed = self.x.closed(gone)
        for o in gone:
            if o["cid"] in closed:
                self.finish(o, *closed[o["cid"]])
            elif o["id"] is None and time.time() * 1000 - o["cid"] > 120000:
                self.s["orders"].remove(o)  # it never arrived
            elif o["id"]:
                self.log(f"order {o['id']} is not in the history yet")
        self.save()

    def finish(self, o, filled, price):
        self.s["orders"].remove(o)
        if filled < 1e-9:
            return
        lots, key = self.s["lots"], str(o["level"])
        if o["side"] == "buy":
            self.log(f"bought {filled:.4f} XMR at {price}")
            lots[key] = {"amount": filled, "cost": filled * price}
        else:
            self.log(f"sold {filled:.4f} XMR at {price}")
            lots[key]["amount"] -= filled
            lots[key]["cost"] -= filled * price
            self.s["sales"] += 1
        # What is left is profit, or too small for an order: keep it.
        if lots[key]["amount"] < MIN_XMR or lots[key]["cost"] < MIN_XMR * price * 0.5:
            self.s["kept"] += lots.pop(key)["amount"]


def secret(name):
    if os.environ.get(name):
        return os.environ[name]
    r = subprocess.run(["security", "find-generic-password", "-s", name, "-w"], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"{name} is not in the environment or the Keychain.")
    return r.stdout.strip()


def fetch(url, data=None, headers={}):
    try:
        with urllib.request.urlopen(urllib.request.Request(
                url, data, {"User-Agent": "xmr-grid/1.0", **headers}), timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")
        try:
            kind, code, message = json.loads(text)[:3]
        except (ValueError, TypeError):
            raise OSError(f"HTTP {e.code}: {text[:200]}")
        # 10001 is a refused order. Other codes (nonce, rate) are for the whole call.
        if code == 10001:
            raise Rejected(message)
        raise OSError(f"Bitfinex {code}: {message}")


def public_bid():
    return fetch(f"https://api-pub.bitfinex.com/v2/ticker/{SYMBOL}")[0]


def log(text):
    if text != log.last:
        print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True)
    log.last = text
log.last = None


def main():
    args = set(sys.argv[1:])
    if args - {"--live", "--status", "--cancel"}:
        raise SystemExit(__doc__)
    live = bool(args & {"--live", "--cancel"})
    path = os.path.join(HERE, "live.json" if live else "paper.json")
    state = json.load(open(path)) if os.path.exists(path) else {}

    if "--status" in args:
        lots, orders = state.get("lots", {}), state.get("orders", [])
        print(f"Monero kept as profit: {state.get('kept', 0):.4f} XMR from {state.get('sales', 0)} sales")
        print(f"Monero that waits for a sale: {sum(l['amount'] for l in lots.values()):.4f} XMR"
              f" in {len(lots)} lots, cost {sum(l['cost'] for l in lots.values()):.2f} USDT")
        for o in sorted(orders, key=lambda o: -o["price"]):
            print(f"  {o['side']:4} {o['amount']:.4f} at {o['price']}")
        return

    lock = open(path + ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit("The bot runs already. Stop it first.")

    def save():
        with open(path + ".new", "w") as f:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path + ".new", path)

    grid = Grid(Bitfinex() if live else Paper(state), state, save, log=log)
    if "--cancel" in args:
        grid.settle()
        for o in [o for o in state["orders"] if o["side"] == "buy" and o["id"]]:
            grid.x.cancel(o)
            log(f"cancelled: buy at {o['price']}")
        return

    log(f"{'LIVE' if live else 'paper'}: step {STEP:.1%}, {grid.slots} levels, at most {MAX_USDT:.0f} USDT")
    while True:
        try:
            grid.tick()
            save()
        except (OSError, ValueError, http.client.HTTPException, Rejected) as e:
            log(f"problem, will try again: {e}")
            time.sleep(20)
        time.sleep(POLL)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped. The open orders stay on the exchange.")
