"""The live code against a simulated Bitfinex that fails at random."""
import json, random, unittest
import grid as G


class FakeApi:
    def __init__(self, seed):
        self.r = random.Random(seed)
        self.price, self.usdt, self.xmr = 370.0, 1000.0, 0.0
        self.open, self.hist, self.next, self.cids = {}, {}, 1, set()

    def fetch(self, url, data=None, headers={}):
        if "/ticker/" in url:
            return [self.price]
        path, b = url.split("/v2/")[1], json.loads(data)
        if self.r.random() < 0.03:
            raise OSError("timeout before")
        out = self.call(path, b)
        if self.r.random() < 0.05:
            raise OSError("timeout after")
        return out

    def held(self):
        return sum(o[6] * o[16] for o in self.open.values() if o[6] > 0)

    def call(self, path, b):
        if path == "auth/r/wallets":
            return [["exchange", "UST", self.usdt, 0, self.usdt - self.held(), None, None]]
        if path == "auth/r/orders/tXMRUST":
            return [o[:] for o in self.open.values()]
        if path == "auth/r/orders/tXMRUST/hist":
            return [o[:] for o in self.hist.values()
                    if o[0] in b.get("id", [o[0]]) and o[4] >= b.get("start", 0)]
        if path == "auth/w/order/submit":
            amount, price = float(b["amount"]), float(b["price"])
            assert b["cid"] not in self.cids, "sent twice"
            assert abs(amount) >= G.MIN_XMR
            if self.r.random() < 0.02 or amount > 0 and amount * price > self.usdt - self.held() + 1e-6:
                raise G.Rejected("Invalid order: not enough balance")
            self.cids.add(b["cid"])
            o = [None] * 32
            o[0], o[2], o[4], o[6], o[7], o[16], o[17] = self.next, b["cid"], b["cid"], amount, amount, price, 0
            self.next += 1
            self.open[o[0]] = o
            return [0, "on-req", None, None, [o[:]], None, "SUCCESS", ""]
        if path == "auth/w/order/cancel":
            if b["id"] not in self.open:
                raise G.Rejected("Order not found.")
            self.hist[b["id"]] = self.open.pop(b["id"])
            return [0, "oc-req", None, None, None, None, "SUCCESS", ""]
        raise AssertionError(path)

    def move(self):
        self.price *= 1 + self.r.gauss(0, 0.012)
        for i, o in list(self.open.items()):
            if (o[6] > 0 and self.price < o[16]) or (o[6] < 0 and self.price > o[16]):
                part = o[6] * (self.r.random() if self.r.random() < 0.2 else 1)
                self.usdt -= part * o[16]
                self.xmr += part
                o[6] -= part
                o[17] = o[16]
                if abs(o[6]) < 1e-9:
                    o[6] = 0
                    self.hist[i] = self.open.pop(i)


class Test(unittest.TestCase):
    def test_books_agree_with_the_exchange(self):
        for seed in range(25):
            api, state = FakeApi(seed), {}
            G.fetch, G.PAUSE, G.secret = api.fetch, 0, lambda n: "x"
            clock = [1.8e9]
            G.time.time = lambda: clock[0]
            disk = ["{}"]
            for n in range(700):
                if n % 40 == 0:  # restart from the disk
                    state = json.loads(disk[0])
                    def save(): disk[0] = json.dumps(state)
                    grid = G.Grid(G.Bitfinex(), state, save, cap=900, log=lambda t: None)
                if n < 690:
                    api.move()
                else:
                    api.r.random = lambda: 0.99  # no more failures: settle
                clock[0] += 40
                try:
                    grid.tick()
                except (OSError, G.Rejected):
                    pass
                self.assertLessEqual(api.held() + sum(l["cost"] for l in state["lots"].values()), 940)
            self.assertEqual({o["id"] for o in state["orders"]}, set(api.open))
            sold = {}
            for o in api.open.values():
                sold[o[2]] = o[7] - o[6]
            booked = state["kept"] + sum(l["amount"] for l in state["lots"].values()) + sum(sold.values())
            self.assertAlmostEqual(booked, api.xmr, places=6)
            self.assertGreater(state["sales"], 20)
            self.assertGreater(state["kept"], 0)


if __name__ == "__main__":
    unittest.main()
