"""Momentum rotation bot for hourly Solana paper bars.

Protocol agent-fun/bars-replay/v1: read a hello line, then one batch
line per bar; answer every batch with one reply line of orders.
Strategy: rank every symbol by its 8-bar return, keep the three
strongest that are still rising, drop anything that falls out of
that leading group, and top leaders up toward 23 percent of equity
each. Rebalancing every fourth bar keeps turnover (and fees) low
while the 72-hour final window still sees plenty of trades.
Paper trading only; no real funds ever move.
"""

import json
import sys

LOOKBACK = 8
REBALANCE_EVERY = 4
LEADERS_KEPT = 3
TARGET_BPS = 2300
SLIPPAGE_CAP_BPS = 300
CASH_BUFFER_BPS = 9600  # keep a small cash cushion for fees


class WaveTwoBot:
    """State for one bars-replay run: hello terms plus bar history."""

    def __init__(self):
        self.hello = None
        self.history = {}
        self.scales = {}
        self.warmup = 0
        self.counter = 0

    def client_id(self):
        self.counter += 1
        return "w%d" % self.counter

    def on_hello(self, msg):
        self.hello = msg
        self.warmup = int(msg.get("warmup_bars", 0))
        for entry in msg["symbols"]:
            self.scales[entry["symbol"]] = entry
            self.history[entry["symbol"]] = []

    def momentum_ranking(self):
        scored = []
        for symbol, closes in self.history.items():
            if len(closes) <= LOOKBACK:
                continue
            then = closes[-1 - LOOKBACK]
            now = closes[-1]
            if then > 0 and now > then:
                scored.append((now / then, symbol))
        scored.sort(reverse=True)
        return [symbol for _, symbol in scored[:LEADERS_KEPT]]

    def held_value(self, symbol, qty):
        closes = self.history[symbol]
        if not qty or not closes:
            return 0
        info = self.scales[symbol]
        quote_scale = self.hello["capital"]["quote_scale"]
        raw = qty * closes[-1] * 10 ** quote_scale
        return raw // 10 ** (info["qty_scale"] + info["price_scale"])

    def decide(self, msg):
        for bar in msg["bars"]:
            self.history[bar["symbol"]].append(int(bar["c"]))
        seq = msg["seq"]
        if seq < self.warmup or seq % REBALANCE_EVERY != 0:
            return []
        account = msg["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        positions = {p["symbol"]: int(p["qty"])
                     for p in account["positions"]}
        leaders = self.momentum_ranking()
        orders = []
        for symbol in sorted(positions):
            if positions[symbol] > 0 and symbol not in leaders:
                orders.append({
                    "side": "sell",
                    "client_id": self.client_id(),
                    "symbol": symbol,
                    "qty": str(positions[symbol]),
                    "max_slippage_bps": SLIPPAGE_CAP_BPS,
                })
        floor = int(self.hello["fees"]["min_notional_quote_units"])
        budget = cash * CASH_BUFFER_BPS // 10000
        for symbol in leaders:
            target = equity * TARGET_BPS // 10000
            missing = target - self.held_value(
                symbol, positions.get(symbol, 0))
            spend = min(missing, budget)
            if spend >= floor:
                orders.append({
                    "side": "buy",
                    "client_id": self.client_id(),
                    "symbol": symbol,
                    "notional_quote_units": str(spend),
                    "max_slippage_bps": SLIPPAGE_CAP_BPS,
                })
                budget -= spend
        return orders[:self.hello["caps"]["max_orders_per_bar"]]


def main():
    bot = WaveTwoBot()
    for raw in sys.stdin:
        if not raw.strip():
            continue
        msg = json.loads(raw)
        kind = msg.get("type")
        if kind == "hello":
            bot.on_hello(msg)
        elif kind == "done":
            break
        elif kind == "batch" and bot.hello is not None:
            reply = {"type": "reply", "seq": msg["seq"],
                     "orders": bot.decide(msg)}
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
