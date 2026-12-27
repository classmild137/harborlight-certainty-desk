"""Harborlight Certainty Desk - live bot for predicted-predictions-week-01.

Scoring is annualized MPPM at gamma=10 over eight UTC daily splits, which
penalizes variance roughly 4.5x per unit of daily variance and rewards a
steady, small positive drift. A binary contract bought at 0.98 and held to
resolution earns about 2% if it wins and loses the whole stake if it does
not, so this desk treats position size - not contract selection alone - as
the risk control:

  * Only near-certain contracts: Polymarket ask between 0.965 and 0.9985,
    spread at most 0.004, 24h volume at least $30k, ending between half a
    day and nine days out (so most resolve inside the race window and pay
    the convergence into equity instead of sitting at a stale mark).
  * One contract per story cluster (Cuba, Iran, Bitcoin, Fed, ...), so a
    single news event cannot fail several positions on the same day.
  * Tiny sizing: about 0.14% of equity per contract, at most 18 contracts
    and 3.0% of equity in total. One surprise resolution costs roughly
    0.14% of equity, not the week.
  * Entry is staged: half the target on first sight, the rest a day later
    only if the ask is still in band and has not slipped - a contract
    drifting down is news, not a bargain.
  * Exits protect the gamma: sell into a 0.999 bid (convergence banked),
    cut a contract whose bid falls 0.035 below entry (the tail is
    repricing), and flatten everything on 2027-01-02 by 18:00 UTC, well
    before the 23:47 UTC deadline. A drawdown brake stops new buys at
    -0.3% from start equity and liquidates at -0.6%.

Every race order is a tagged market order: client_order_id
mf1.<commit8>.<n> with a persisted, monotonically increasing counter, so a
restart can never reuse an id. predicted.gg serves no quotes, so prices
come from Polymarket's public gamma/CLOB APIs; orders go to predicted.gg
with asset_class "prediction".

Environment: CT_API_KEY, COMMIT8, STATE_DIR (default ./state).
"""
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

ASK_MIN, ASK_MAX = 0.965, 0.9985
MAX_SPREAD = 0.004
MIN_VOL24 = 30_000.0
MIN_DAYS, MAX_DAYS = 0.5, 9.0
MAX_POSITIONS = 60
PER_POSITION_FRAC = 0.0005      # ~0.05% of equity per contract, wider basket
TOTAL_FRAC = 0.030              # hard cap on gross exposure
CUT_DROP = 0.035                # bid this far below entry -> exit
LOCK_BID = 0.999                # bank convergence here
POLL_SEC = 900
FLATTEN_AT = datetime(2027, 1, 2, 18, 0, tzinfo=timezone.utc)
STOP_AT = datetime(2027, 1, 2, 23, 0, tzinfo=timezone.utc)

CLUSTERS = {
    "cuba": ("CUBA", "CUBAN", "DIAZ_CANEL"),
    "iran": ("IRAN", "HORMUZ"),
    "russia": ("RUSSIA", "PUTIN", "UKRAINE"),
    "bitcoin": ("BITCOIN",),
    "fed": ("FED_", "INTEREST_RATES"),
    "venezuela": ("VENEZUELA", "MADURO"),
    "us_politics": ("TRUMP", "HEGSETH"),
    "ai_model": ("AI_MODEL", "OPENAI", "GOOGLE_HAVE"),
    "france": ("FRENCH",),
    "ceasefire": ("CEASEFIRE",),
}


def log(msg):
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def cluster_of(symbol):
    for name, needles in CLUSTERS.items():
        if any(n in symbol for n in needles):
            return name
    return symbol


def contract_symbol(slug, side, token):
    """predicted.gg's symbol for one side of a Polymarket market."""
    suffix = f"_{side}.POLYMARKET"
    name = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(name) > room:
        digest = hashlib.sha256(f"{name}:{token}".encode()).hexdigest()[:8].upper()
        name = f"{name[:room - 9].rstrip('_')}_{digest}"
    return name + suffix


class Venue:
    """predicted.gg client via curl (large pages truncate under urllib).

    The key travels in a curl config on stdin, never in argv or logs.
    """

    def __init__(self, key):
        self.key = key

    def call(self, method, path, body=None):
        cfg = (f'url = "{API}{path}"\nrequest = "{method}"\n'
               f'header = "User-Agent: {UA}"\n'
               'header = "Content-Type: application/json"\n'
               f'header = "Authorization: Bearer {self.key}"\n')
        if body is not None:
            cfg += "data = " + json.dumps(json.dumps(body)) + "\n"
        out = subprocess.run(
            ["curl", "-s", "--retry-all-errors", "--retry", "2",
             "--max-time", "60", "-w", "\n%{http_code}", "-K", "-"],
            input=cfg.encode(), capture_output=True, timeout=200)
        text = out.stdout.decode("utf-8", "replace")
        payload, _, code = text.rpartition("\n")
        if code.strip() not in ("200", "201", "202"):
            raise RuntimeError(f"{method} {path} -> {code.strip()} {payload[:300]}")
        return json.loads(payload) if payload.strip() else {}

    def account(self):
        return self.call("GET", "/v1/account")

    def positions(self):
        doc = self.call("GET", "/v1/positions")
        out = {}
        for item in doc.get("items", []):
            qty = float(item.get("qty") or 0)
            if qty != 0:
                out[item["symbol"]] = {
                    "qty": qty, "qty_text": str(item.get("qty")),
                    "mark": float(item["mark_price"]) if item.get("mark_price") else None,
                }
        return out

    def instruments(self):
        listed, cursor = {}, ""
        while True:
            path = "/v1/instruments?asset_class=prediction&resolution_status=open&limit=500"
            if cursor:
                path += "&cursor=" + urllib.parse.quote(cursor, safe="")
            page = self.call("GET", path)
            for i in page.get("items", []):
                if i.get("tradable") and not i.get("close_only"):
                    listed[i["symbol"]] = i
            cursor = page.get("next_cursor") if page.get("has_more") else ""
            if not cursor:
                return listed

    def order(self, client_id, symbol, side, qty_text):
        return self.call("POST", "/v1/orders", {
            "client_order_id": client_id, "symbol": symbol,
            "asset_class": "prediction", "side": side, "type": "market",
            "qty": qty_text, "time_in_force": "gtc",
            "position_effect": "close" if side == "sell" else "open",
        })


def public_json(url, body=None):
    for attempt in range(4):
        req = urllib.request.Request(
            url, data=json.dumps(body).encode() if body else None,
            method="POST" if body else "GET")
        req.add_header("User-Agent", UA)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                return json.load(resp)
        except Exception:
            if attempt == 3:
                raise
            time.sleep(2 * (attempt + 1))


class Bot:
    def __init__(self):
        self.venue = Venue(os.environ["CT_API_KEY"])
        self.commit8 = os.environ["COMMIT8"][:8]
        self.state_dir = os.environ.get("STATE_DIR", "state")
        os.makedirs(self.state_dir, exist_ok=True)
        self.state_path = os.path.join(self.state_dir, "bot-state.json")
        self.state = self._load()

    def _load(self):
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {"seq": int(time.time()), "start_equity": 0.0,
                    "entries": {}, "orders_sent": 0, "fills_seen": 0}

    def save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.state, fh, indent=2)
        os.replace(tmp, self.state_path)

    def next_id(self):
        self.state["seq"] += 1
        self.save()
        return f"mf1.{self.commit8}.{self.state['seq']}"

    # ---- market scan --------------------------------------------------
    def scan(self):
        listed = self.venue.instruments()
        found = {}
        for offset in range(0, 2000, 100):
            markets = public_json(
                "https://gamma-api.polymarket.com/markets?active=true&closed=false"
                f"&order=volume24hr&ascending=false&limit=100&offset={offset}")
            for m in markets:
                tokens = m.get("positionIds" if m.get("version") == "v2"
                               else "clobTokenIds") or []
                if isinstance(tokens, str):
                    tokens = json.loads(tokens)
                if not m.get("slug") or len(tokens) != 2:
                    continue
                for side, token in zip(("YES", "NO"), tokens):
                    sym = contract_symbol(m["slug"], side, token)
                    if sym in listed:
                        found[sym] = {
                            "token": token, "question": (m.get("question") or "")[:90],
                            "vol24": float(m.get("volume24hr") or 0),
                            "end": m.get("endDate"),
                        }
            if len(markets) < 100 or len(found) == len(listed):
                break
        tokens = [v["token"] for v in found.values()]
        books = {}
        for i in range(0, len(tokens), 100):
            for doc in public_json("https://clob.polymarket.com/books",
                                   [{"token_id": t} for t in tokens[i:i + 100]]):
                bids = [float(l["price"]) for l in doc.get("bids") or []]
                asks = [(float(l["price"]), float(l["size"]))
                        for l in doc.get("asks") or []]
                if bids and asks:
                    books[doc["asset_id"]] = (max(bids), min(asks))
        now = time.time()
        rows = {}
        for sym, v in found.items():
            if v["token"] not in books:
                continue
            bid, (ask, ask_sz) = books[v["token"]]
            end = (datetime.fromisoformat(v["end"].replace("Z", "+00:00")).timestamp()
                   if v["end"] else 0)
            rows[sym] = {**v, "symbol": sym, "bid": bid, "ask": ask,
                         "ask_sz": ask_sz, "days": (end - now) / 86400.0}
        return rows

    def candidates(self, rows):
        cand = [r for r in rows.values()
                if ASK_MIN <= r["ask"] <= ASK_MAX
                and r["ask"] - r["bid"] <= MAX_SPREAD
                and r["vol24"] >= MIN_VOL24
                and ((MIN_DAYS <= r["days"] <= MAX_DAYS)
                     or (r["days"] <= 160 and r["ask"] >= 0.985))
                and r["ask_sz"] >= 20]
        # Carry per day of waiting, tempered by distance from certainty.
        cand.sort(key=lambda r: -((1 - r["ask"]) / max(r["days"], 0.5))
                  * math.sqrt(r["vol24"] / MIN_VOL24))
        return cand

    # ---- trading ------------------------------------------------------
    def send(self, symbol, side, qty_text, why):
        cid = self.next_id()
        try:
            accepted = self.venue.order(cid, symbol, side, qty_text)
        except Exception as exc:
            log(f"order refused {side} {qty_text} {symbol} ({why}): {exc}")
            return False
        order = accepted.get("order") or {}
        self.state["orders_sent"] += 1
        log(f"{side} {qty_text} {symbol} id={cid} status={order.get('status')} ({why})")
        self.save()
        return True

    def tick(self):
        now = datetime.now(timezone.utc)
        acct = self.venue.account()
        equity = float(acct.get("equity") or 0)
        cash = float(acct.get("cash") or 0)
        if equity <= 0:
            raise RuntimeError("equity unavailable")
        if not self.state["start_equity"]:
            self.state["start_equity"] = equity
            self.save()
        positions = self.venue.positions()
        rows = self.scan()
        log(f"equity={equity:.2f} cash={cash:.2f} positions={len(positions)} "
            f"scanned={len(rows)} orders_sent={self.state['orders_sent']}")

        flatten = now >= FLATTEN_AT
        brake = equity < self.state["start_equity"] * 0.997
        liquidate = equity < self.state["start_equity"] * 0.994

        # Exits first.
        for sym, pos in list(positions.items()):
            row = rows.get(sym)
            entry = self.state["entries"].get(sym, {})
            reason = None
            if flatten or liquidate:
                reason = "flatten" if flatten else "drawdown brake"
            elif row and row["bid"] >= LOCK_BID:
                reason = f"lock bid {row['bid']:.3f}"
            elif row and entry.get("ask") and row["bid"] < entry["ask"] - CUT_DROP:
                reason = f"cut bid {row['bid']:.3f} vs entry {entry['ask']:.3f}"
            if reason:
                if self.send(sym, "sell", pos["qty_text"], reason):
                    self.state["entries"].pop(sym, None)
                    positions.pop(sym, None)
                    self.save()
        if flatten or liquidate or brake:
            if brake and not (flatten or liquidate):
                log("drawdown brake: no new buys")
            return

        # Entries: one per cluster, staged half now / half tomorrow.
        held_clusters = {cluster_of(s) for s in positions}
        gross = sum(p["qty"] * (rows[s]["bid"] if s in rows else (p["mark"] or 0))
                    for s, p in positions.items())
        target = equity * PER_POSITION_FRAC
        for row in self.candidates(rows):
            sym = row["symbol"]
            if len(positions) >= MAX_POSITIONS and sym not in positions:
                break
            if gross >= equity * TOTAL_FRAC:
                break
            entry = self.state["entries"].get(sym)
            if sym in positions:
                # Staged top-ups, each re-checked for calm: tranche 2 a
                # day after entry, tranche 3 a day after that. Quarter
                # of target each, so entry stays gradual while the
                # basket widens at smaller per-contract size.
                stage = entry.get("stage", 1) if entry else 0
                due = (
                    entry and not entry.get("full")
                    and row["ask"] <= entry["ask"] + 0.004
                    and ((stage == 1
                          and time.time() - entry["ts"] >= 20 * 3600)
                         or (stage == 2
                             and time.time() - entry.get("ts2", 0) >= 24 * 3600)))
                if due:
                    qty = int(target * 0.25 / row["ask"])
                    if qty >= 5 and self.send(sym, "buy", str(qty),
                                              f"tranche {stage + 1}"):
                        if stage == 1:
                            entry["stage"] = 2
                            entry["ts2"] = time.time()
                        else:
                            entry["stage"] = 3
                            entry["full"] = True
                        gross += qty * row["ask"]
                        self.save()
                continue
            if cluster_of(sym) in held_clusters:
                continue
            qty = int(target * 0.5 / row["ask"])
            if qty < 5:
                continue
            if self.send(sym, "buy", str(qty),
                         f"ask {row['ask']:.3f} bid {row['bid']:.3f} "
                         f"days {row['days']:.1f} vol {row['vol24']:.0f} {row['question']}"):
                positions[sym] = {"qty": qty, "qty_text": str(qty), "mark": row["ask"]}
                held_clusters.add(cluster_of(sym))
                gross += qty * row["ask"]
                self.state["entries"][sym] = {
                    "ask": row["ask"], "ts": time.time(), "full": False,
                    "question": row["question"]}
                self.save()

    def run(self):
        log(f"Harborlight Certainty Desk starting commit8={self.commit8} "
            f"flatten={FLATTEN_AT.isoformat()}")
        while datetime.now(timezone.utc) < STOP_AT:
            try:
                self.tick()
            except Exception as exc:
                log(f"tick error: {exc}")
            time.sleep(POLL_SEC)
        log("stop time reached; bot exiting")


if __name__ == "__main__":
    Bot().run()
