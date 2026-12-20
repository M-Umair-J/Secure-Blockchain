"""The control room behind the dashboard.

Watches all nodes, keeps one snapshot of the whole network for every viewer,
mines waiting payments, runs scenarios, and looks after the phone wallets.
"""

import hashlib
import json
import secrets
import threading
import time
import traceback
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor

from .client import NodeClient, NodeOffline
from .errors import ValidationError
from .ledger import Genesis
from .network import BANKS, EXCHANGE, MULES, SECOND_WALLET, SHELLS, TREASURY, Keystore
from .scenarios import FEE, SCENARIOS, Job, Lab, ScenarioError, money
from .transaction import Wallet

BLOCKS_SHOWN = 40
MAX_PARTICIPANTS = 300
WELCOME_GIFT = 10_000
VAULT_DEPOSIT = 5_000  # what a phone puts in the vault
WATCHING_SECONDS = 10  # a phone that asked for its wallet this recently is in use
ALERT_TEXT = {  # rejection code: (severity, title)
    "wrong_key": ("high", "Forged payment"),
    "bad_signature": ("high", "Forged or altered payment"),
    "nonce_used": ("high", "Replayed or double payment"),
    "double_spend": ("high", "Double spend attempt"),
    "bad_merkle_root": ("critical", "Edited ledger submitted"),
    "bad_work": ("critical", "Edited ledger submitted"),
    "broken_link": ("critical", "Edited ledger submitted"),
    "finality": ("critical", "Attempt to rewrite final history"),
    "edited_file": ("critical", "Saved ledger file was edited"),
    "wrong_genesis": ("critical", "Foreign ledger submitted"),
    "insufficient_funds": ("low", "Payment without enough money"),
}


class Service:
    def __init__(self, urls: list[str], token: str, genesis: Genesis, keystore: Keystore, pace: float = 1.5):
        self.genesis = genesis
        self.keystore = keystore
        self.public = [NodeClient(url) for url in urls]
        self.staff = [NodeClient(url, token) for url in urls]
        self.lab = Lab(urls, token, keystore.wallets, genesis, pace)
        self.job: Job | None = None
        self.auto_mine = True
        self.joining_open = True

        self.lock = threading.RLock()
        self.lab.lock, self.lab.phones_missing = self.lock, self._phones_missing
        self.last_visit = float("-inf")  # when any page last asked for news
        self._last_seen: dict[str, float] = {}  # when each phone last asked for its wallet
        self.watchers = ThreadPoolExecutor(max_workers=len(urls))
        self._seen = [{"boot": None, "seq": 0} for _ in urls]
        self._feed = deque(maxlen=80)
        self._feed_count = 0
        self._alerts: OrderedDict[str, dict] = OrderedDict()
        self._orphans = deque(maxlen=12)
        self._cached = {}  # data that only changes with the tip
        self._next_miner = 0
        self._last_block = time.monotonic()
        self._published = ""
        self.snapshot = {"version": 0}

    def start(self) -> None:
        self.refresh()
        for loop, pause in ((self.refresh, 0.4), (self._mine_waiting, 0.5)):
            threading.Thread(target=self._forever, args=(loop, pause), daemon=True).start()

    @staticmethod
    def _forever(action, pause: float) -> None:
        while True:
            try:
                action()
            except (NodeOffline, ValidationError):
                pass  # a node restarted or another bank was faster; try again
            except Exception:
                traceback.print_exc()
            time.sleep(pause)

    # --- mining ------------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self.job is not None and self.job.running

    def _mine_waiting(self) -> None:
        """The banks take turns mining while payments are waiting."""
        if not self.auto_mine or self.busy or time.monotonic() - self._last_block < 4:
            return
        nodes = self.snapshot.get("nodes", [])
        if not any(node["pending"] for node in nodes if node["online"]):
            return
        for _ in nodes:
            index = self._next_miner
            self._next_miner = (index + 1) % len(nodes)
            if nodes[index]["online"] and nodes[index]["pending"]:
                self._last_block = time.monotonic()
                self.staff[index].post("/mine")
                return

    # --- watching ----------------------------------------------------------

    def _watch(self, index: int) -> dict:
        """One node's status and everything it logged since we last asked."""
        client, seen = self.staff[index], self._seen[index]
        try:
            status = client.get("/status")
            log = client.get(f"/events?after={seen['seq']}")
            if log["boot"] != seen["boot"]:  # the node restarted and counts from 1 again
                log = client.get("/events?after=0")
                seen |= {"boot": log["boot"], "seq": 0}
            if log["events"]:
                seen["seq"] = log["events"][-1]["seq"]
            return {"online": True, **status, "events": log["events"], "waiting": client.get("/pending")}
        except NodeOffline:
            return {"online": False, "name": BANKS[index], "connected": False, "pending": 0, "events": [], "waiting": []}

    def refresh(self) -> None:
        nodes = list(self.watchers.map(self._watch, range(len(self.staff))))
        with self.lock:
            for index, node in enumerate(nodes):
                for event in node.pop("events"):
                    self._record(index, event)
            online = [i for i, node in enumerate(nodes) if node["online"]]
            waiting = {tx["txid"]: tx for node in nodes for tx in node.pop("waiting")}
            content = {
                "nodes": nodes,
                "pending": list(waiting.values()),
                "feed": list(self._feed),
                "job": self._job_view(),
                "auto_mine": self.auto_mine,
                "joining_open": self.joining_open,
                "participants": len(self.keystore.participants),
                "finality": self.genesis.finality_depth,
                "difficulty": self.genesis.difficulty,
            }
            if online:
                best = max(online, key=lambda i: nodes[i]["work"])
                content |= self._ledger_view(best, nodes)
            self._publish(content)

    def _publish(self, content: dict) -> None:
        """Viewers only download the snapshot again when its version changes."""
        text = json.dumps(content)
        if text != self._published:
            self._published = text
            self.snapshot = {"version": self.snapshot["version"] + 1, **content}

    def _job_view(self) -> dict | None:
        if not self.job:
            return None
        view = vars(self.job) | {"steps": list(self.job.steps), "secret_chain": list(self.job.secret_chain)}
        del view["closes_at"]
        return view | {"phones_in": len(self.job.phones_in), "seconds_left": self.job.seconds_left}

    def _record(self, index: int, event: dict) -> None:
        self._feed_count += 1
        self._feed.append({"id": self._feed_count, "node": index, **event})
        if event["kind"] == "reorg":
            self._orphans.extend(event["removed"])
            undone = len(event["removed"])
            self._alert(
                f"reorg-{event['removed'][0]['hash']}",
                "critical" if event["source"] == "client" else "medium",
                "Ledger history was rewritten",
                f"{BANKS[index]} replaced {undone} confirmed block{'s' if undone > 1 else ''} with another version.",
                event["time"],
            )
        elif event["kind"] == "link" and not event["connected"]:
            self._alert(f"link-{index}-{event['time']}", "medium", f"{BANKS[index]} is cut off", "It cannot reach the other banks.", event["time"])
        elif event["kind"] == "rejected" and event["code"] in ALERT_TEXT:
            severity, title = ALERT_TEXT[event["code"]]
            self._alert(
                f"rejected-{index}-{event['time']}-{event['seq']}", severity, title, f"{BANKS[index]}: {event['message']}", event["time"]
            )

    def _alert(self, key: str, severity: str, title: str, text: str, at: int | None = None) -> None:
        if key not in self._alerts:
            self._alerts[key] = {"id": key, "severity": severity, "title": title, "text": text, "time": at or int(time.time() * 1000)}
            while len(self._alerts) > 200:
                self._alerts.popitem(last=False)

    # --- the ledger as the viewers see it ----------------------------------

    def _ledger_view(self, best: int, nodes: list[dict]) -> dict:
        client, tip = self.staff[best], nodes[best]["tip"]
        if self._cached.get("tip") != tip:
            blocks = client.get(f"/recent?count={BLOCKS_SHOWN}")
            state, analysis = client.get("/state"), client.get("/analysis")
            self._cached = {"tip": tip, "blocks": blocks, "state": state, "analysis": analysis, "history": self._histories(blocks)}
            self._last_block = time.monotonic()
        blocks, state, analysis = (self._cached[key] for key in ("blocks", "state", "analysis"))
        names = self._names(state["contracts"])
        self._analysis_alerts(analysis, names)

        branches = []
        known = {block["hash"] for block in blocks}
        for index, node in enumerate(nodes):  # banks that see a different history right now
            if node["online"] and node["tip"] not in known:
                other = [b for b in self.staff[index].get("/recent?count=10") if b["hash"] not in known]
                for block in other:
                    block["payments"] = len(block.pop("transactions"))
                branches.append({"kind": "split", "label": BANKS[index], "blocks": other})
                known |= {block["hash"] for block in other}
        orphans = [block for block in self._orphans if block["hash"] not in known and block["index"] >= blocks[0]["index"]]
        if orphans:
            unique = {block["hash"]: block for block in orphans}
            branches.append({"kind": "undone", "label": "Undone", "blocks": list(unique.values())})
        if self.job and self.job.secret_chain:
            branches.append({"kind": "secret", "label": "In secret", "blocks": list(self.job.secret_chain)})

        contracts = {
            address: {
                "source": c["source"],
                "balance": state["balances"].get(address, 0),
                "owners": [
                    {"name": names[owner], "amount": amount}
                    for owner, amount in self._records(c).items()
                    if amount and owner in names and owner not in state["contracts"]
                ],
            }
            for address, c in list(state["contracts"].items())[-12:]
        }
        return {
            "names": names,
            "accounts": self._accounts(state["balances"]),
            "blocks": blocks[::-1],
            "branches": branches,
            "contracts": contracts,
            "trails": analysis["trails"][-5:],
            "alerts": sorted(self._alerts.values(), key=lambda a: a["time"])[-40:][::-1],
        }

    @staticmethod
    def _histories(blocks: list[dict]) -> dict[str, list]:
        """Each account's transactions, newest first. Hundreds of phones ask for theirs all the time."""
        histories = {}
        for block in reversed(blocks):
            for tx in block["transactions"]:
                for address in {tx["sender"], tx["recipient"]}:
                    histories.setdefault(address, []).append((block["index"], tx))
        return histories

    @staticmethod
    def _records(contract: dict) -> dict:
        """Who owns what, according to the contract itself."""
        records = contract["storage"].get("balances")
        return records if isinstance(records, dict) else {}

    def _names(self, contracts: dict) -> dict[str, str]:
        names = {wallet.address: name for name, wallet in self.keystore.wallets.items()}
        for person in self.keystore.participants.values():
            names[person["address"]] = person["name"]
        for address, contract in contracts.items():
            # A contract picks its own label, so mark it as one.
            first = contract["source"].split("\n", 1)[0]
            label = first[8:-1][:30] if first.startswith('NAME = "') else address[:8]
            names[address] = f"{label} (contract)"
        return names

    def _accounts(self, balances: dict) -> list[dict]:
        crooks = {"Mallory", SECOND_WALLET, *MULES, *SHELLS}
        groups = {TREASURY: "service", EXCHANGE: "service"} | dict.fromkeys(BANKS, "bank") | dict.fromkeys(crooks, "suspect")
        rows = [
            {"name": name, "address": w.address, "group": groups.get(name, "customer"), "balance": balances.get(w.address, 0)}
            for name, w in self.keystore.wallets.items()
        ]
        for person in self.keystore.participants.values():
            rows.append(
                {"name": person["name"], "address": person["address"], "group": "phone", "balance": balances.get(person["address"], 0)}
            )
        return rows

    def _analysis_alerts(self, analysis: dict, names: dict) -> None:
        for trail in analysis["trails"]:
            victim = names.get(trail["victim"], "A contract")
            self._alert(
                f"hack-{trail['txid']}",
                "critical",
                "Contract drained by reentrancy",
                f"{money(trail['stolen'])} left {victim}. It was re-entered {trail['times']} times before updating its records.",
            )
            senders = [flow["from"] for flow in trail["flows"]]
            splitter = next((a for a in senders if senders.count(a) >= 4), None)
            if splitter:
                self._alert(
                    f"split-{trail['txid']}",
                    "high",
                    "Stolen money is being split up",
                    f"{names.get(splitter, 'An account')} spread it over {senders.count(splitter)} accounts.",
                )
            for account in trail["accounts"]:
                if names.get(account["address"]) == EXCHANGE and account["held"]:
                    self._alert(
                        f"exchange-{trail['txid']}",
                        "critical",
                        "Stolen money reached the exchange",
                        f"{money(account['held'])} can still be frozen there.",
                    )
        for attempt in analysis["blocked"]:
            self._alert(
                f"blocked-{attempt['txid']}",
                "medium",
                "Reentrancy attack failed",
                f"{names.get(attempt['victim'], 'A contract')} stopped it. The transaction was undone.",
            )

    # --- scenarios ---------------------------------------------------------

    def run_scenario(self, name: str, wait: bool = False) -> None:
        if name not in SCENARIOS:
            raise ScenarioError("Unknown scenario")
        with self.lock:
            if self.busy:
                raise ScenarioError("Another scenario is still running.")
            self.job = Job(name, SCENARIOS[name].title)
        thread = threading.Thread(target=self._run_job, args=(self.job,), daemon=True)
        thread.start()
        if wait:
            thread.join()

    def _run_job(self, job: Job) -> None:
        try:
            self.lab.run(job)
        except NodeOffline:
            job.outcome, job.headline, job.summary = "error", "A bank did not answer", "Check that all three nodes are running."
        except Exception:
            traceback.print_exc()
            job.outcome, job.headline, job.summary = "error", "Something went wrong", "The details are in the server log."

    # --- payments and phone wallets ----------------------------------------

    def pay(self, wallet: Wallet, recipient: str, amount: int, fee: int = FEE, bank: int = 0) -> dict:
        with self.lock:  # so that two quick payments do not pick the same number
            if self.busy and not self.job.vault_open:
                raise ScenarioError("A scenario is running. Try again in a few seconds.")
            nonce = self.public[bank].get(f"/accounts/{wallet.address}")["next_nonce"]
            tx = wallet.pay(recipient, amount, fee, nonce, self.genesis.chain_id)
            return self.public[bank].post("/transactions", tx.to_dict())

    def connected_bank(self) -> int:
        for index, node in enumerate(self.snapshot.get("nodes", [])):
            if node["online"] and node["connected"]:
                return index
        raise ScenarioError("No bank is available right now.")

    def join(self, name) -> str:
        """Create a wallet for a visitor. Returns the secret that proves it is theirs."""
        name = " ".join(name.split()) if isinstance(name, str) else ""
        if not 2 <= len(name) <= 20 or not name.isprintable():
            raise ValidationError("bad_name", "Use a name with 2 to 20 characters")
        if not self.joining_open:
            raise ScenarioError("Joining is closed at the moment.")
        bank = self.connected_bank()
        token, wallet = secrets.token_urlsafe(24), Wallet()
        with self.lock:
            people = self.keystore.participants
            if len(people) >= MAX_PARTICIPANTS:
                raise ScenarioError("The demo is full.")
            taken = {n.lower() for n in self.keystore.wallets} | {p["name"].lower() for p in people.values()}
            if name.lower() in taken:
                raise ValidationError("bad_name", "That name is taken")
            self.pay(self.keystore.wallets[TREASURY], wallet.address, WELCOME_GIFT, bank=bank)
            people[self._token_id(token)] = {"name": name, "address": wallet.address, "key": wallet.to_hex()}
            self.keystore.save()
        return token

    @staticmethod
    def _token_id(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()  # the token itself is never stored

    def participant(self, token: str) -> dict:
        person = self.keystore.participants.get(self._token_id(token))
        if not person:
            raise ValidationError("unknown_wallet", "This wallet does not exist any more. Join again.")
        return person

    def wallet_view(self, token: str) -> dict:
        person = self.participant(token)
        address, snapshot = person["address"], self.snapshot
        self._last_seen[address] = time.monotonic()
        names = snapshot.get("names", {})

        def line(tx, status):
            sent, amount = tx["sender"] == address, tx["amount"]
            other = tx["recipient"] if sent else tx["sender"]
            if sent and tx["action"] == "call" and not amount and "result" in tx:  # money back from a contract
                steps = tx["result"]["trace"] if tx["result"]["ok"] else []
                amount = sum(s["amount"] for s in steps if s["type"] == "transfer" and s["to"] == address)
                sent = False
            return {"id": tx["txid"], "sent": sent, "other": names.get(other, "Unknown"), "amount": amount, "status": status}

        # Everything comes from the last snapshot, so that a full room does not keep the banks busy.
        cached, pending = self._cached, snapshot.get("pending", [])
        height = cached["blocks"][-1]["index"] if cached else 0
        history = [line(tx, "waiting") for tx in pending if address in (tx["sender"], tx["recipient"])]
        for index, tx in cached.get("history", {}).get(address, [])[:20]:
            history.append(line(tx, "final" if height - index + 1 >= self.genesis.finality_depth else "confirmed"))
        balance = cached["state"]["balances"].get(address, 0) if cached else 0
        available = balance - sum(tx["amount"] + tx["fee"] for tx in pending if tx["sender"] == address)
        people = [a["name"] for a in snapshot.get("accounts", []) if a["group"] in ("phone", "customer") and a["address"] != address]
        return {"name": person["name"], "balance": balance, "available": available, "history": history[:20], "people": people, "vault": self._vault_view(address)}

    def wallet_pay(self, token: str, recipient_name: str, amount: int) -> dict:
        person = self.participant(token)
        recipient = next(
            (a["address"] for a in self.snapshot.get("accounts", []) if a["name"] == recipient_name and a["group"] in ("phone", "customer")),
            None,
        )
        if not recipient:
            raise ValidationError("bad_address", "Choose who to pay")
        return self.pay(Wallet.from_hex(person["key"]), recipient, amount, bank=self.connected_bank())

    # --- phones and the vault ----------------------------------------------

    def _phones_watching(self) -> set[str]:
        now = time.monotonic()
        return {address for address, seen in list(self._last_seen.items()) if now - seen < WATCHING_SECONDS}

    def _phones_missing(self) -> int:
        """Phones in use that have not put coins in the open vault yet."""
        return len(self._phones_watching() - set(self.job.phones_in))

    def status_line(self) -> str | None:
        """One line for the terminal, or None if nobody has a page open."""
        if time.monotonic() - self.last_visit > 60:
            return None
        stats = self.stats()
        return (
            f"{time.strftime('%H:%M')}  {stats['banks']} banks online, {len(self._phones_watching())} phones connected, "
            f"{stats['people']} wallets, block {stats['blocks']}"
        )

    def _own_vault(self, address: str) -> tuple[str, int, dict] | None:
        """The newest vault this account used, and what the vault owes it."""
        contracts = self._cached.get("state", {}).get("contracts", {})
        for vault, contract in reversed(contracts.items()):
            if address in self._records(contract):
                return vault, self._records(contract)[address], contract
        return None

    def _vault_view(self, address: str) -> dict | None:
        job = self.job
        if job and job.vault_open:
            if address not in job.phones_in:
                return {"status": "open", "seconds": job.seconds_left}
            return {"status": "inside", "phones": len(job.phones_in)}
        if any(tx["sender"] == address and tx["action"] == "call" for tx in self.snapshot.get("pending", [])):
            return {"status": "moving"}
        own = self._own_vault(address)
        if not own or not own[1]:
            return None
        vault, owed, contract = own
        held = self._cached["state"]["balances"].get(vault, 0)
        if held < sum(self._records(contract).values()):
            return {"status": "stolen", "owed": owed, "held": held}
        if self.busy and job.vault == vault:
            return {"status": "inside", "phones": len(job.phones_in)}
        return {"status": "safe", "owed": owed}

    def _call_vault(self, person: dict, vault: str, function: str, amount: int, nonce: int) -> None:
        fee = FEE if amount else 0  # nobody should be too poor to take their own money out
        tx = Wallet.from_hex(person["key"]).call(vault, function, amount, fee, nonce, self.genesis.chain_id)
        self.public[self.connected_bank()].post("/transactions", tx.to_dict())

    def wallet_deposit(self, token: str) -> None:
        person = self.participant(token)
        with self.lock:
            job = self.job
            if not job or not job.vault_open:
                raise ScenarioError("The vault is closed.")
            if person["address"] in job.phones_in:
                raise ScenarioError("Your coins are already in the vault.")
            account = self.public[self.connected_bank()].get(f"/accounts/{person['address']}")
            amount = min(VAULT_DEPOSIT, account["available"] - FEE)
            if amount < 100:
                raise ScenarioError("You have no coins to put in yet. Try again in a few seconds.")
            self._call_vault(person, job.vault, "deposit", amount, account["next_nonce"])
            job.phones_in.append(person["address"])

    def wallet_withdraw(self, token: str) -> None:
        person = self.participant(token)
        with self.lock:
            if self.busy:
                raise ScenarioError("A scenario is running. Try again in a few seconds.")
            own = self._own_vault(person["address"])
            if not own or not own[1]:
                raise ScenarioError("You have nothing in the vault.")
            nonce = self.public[self.connected_bank()].get(f"/accounts/{person['address']}")["next_nonce"]
            self._call_vault(person, own[0], "withdraw", 0, nonce)

    # --- the public home page ----------------------------------------------

    def stats(self) -> dict:
        snapshot = self.snapshot
        online = [node for node in snapshot.get("nodes", []) if node["online"]]
        names = snapshot.get("names", {})
        return {
            "people": len(self.keystore.participants),
            "payments": max((node["payments"] for node in online), default=0),
            "blocks": max((node["height"] for node in online), default=0),
            "banks": len(online),
            "running": self.job.title if self.busy else None,
            "joining_open": self.joining_open,
            "latest": [
                {"index": b["index"], "miner": names.get(b["miner"], "The first block"), "hash": b["hash"], "payments": len(b["transactions"])}
                for b in snapshot.get("blocks", [])[:5]
            ],
        }
