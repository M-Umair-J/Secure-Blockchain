"""Security monitoring: finds contract hacks in the ledger and follows the money.

Works only from public ledger data, as real blockchain investigators do.

Tracing uses the proportional ("haircut") method. If 80% of an account's balance
is stolen, then 80% of every payment it makes counts as stolen too.
"""

from collections import defaultdict

from .ledger import Ledger


def _net_flows(trace: list[dict]) -> dict[str, int]:
    net = defaultdict(int)
    for step in trace:
        if step["type"] == "transfer":
            net[step["from"]] -= step["amount"]
            net[step["to"]] += step["amount"]
    return net


def find_reentrancy(result: dict) -> dict | None:
    """Was a contract entered again before it had finished?"""
    reentered = defaultdict(int)
    for step in result["trace"]:
        if step["type"] == "call" and step["reentrant"]:
            reentered[step["contract"]] += 1
    if not reentered:
        return None
    net = _net_flows(result["trace"])
    victim = min(reentered, key=lambda address: net[address])
    thief = max(net, key=lambda address: net[address], default=None)
    stolen = max(0, -net[victim]) if result["ok"] else 0
    if result["ok"] and not stolen:
        return None  # re-entered, but nobody lost anything
    return {"victim": victim, "thief": thief, "stolen": stolen, "times": reentered[victim]}


class Trail:
    """Where the money from one theft has gone."""

    def __init__(self, txid: str, block: int, finding: dict):
        self.txid = txid
        self.block = block
        self.finding = finding
        self.held = defaultdict(int, {finding["thief"]: finding["stolen"]})
        self.hop = {finding["thief"]: 0}
        self.edges: dict[tuple[str, str], dict] = {}

    def follow(self, sender: str, recipient: str, amount: int, balance_before: int, block: int) -> None:
        held = self.held[sender]
        if not held or not balance_before:
            return
        share = min(held, held * amount // balance_before)
        if not share:
            return
        self.held[sender] -= share
        self.held[recipient] += share
        self.hop.setdefault(recipient, self.hop[sender] + 1)
        edge = self.edges.setdefault((sender, recipient), {"amount": 0, "block": block})
        edge["amount"] += share

    def to_dict(self) -> dict:
        return {
            "txid": self.txid,
            "block": self.block,
            **self.finding,
            "accounts": [{"address": a, "hop": hop, "held": self.held[a]} for a, hop in self.hop.items()],
            "flows": [{"from": s, "to": r, **edge} for (s, r), edge in self.edges.items()],
        }


def analyse(ledger: Ledger) -> dict:
    """Replay the chain and report hacks, attempted hacks and money trails."""
    balances = defaultdict(int, ledger.genesis.allocations)
    trails: list[Trail] = []
    blocked = []
    for block in ledger.blocks[1:]:
        for tx in block.transactions:
            result = ledger.state.results[tx.txid]
            balances[tx.sender] -= tx.fee
            for trail in trails:  # a fee can use up the last stolen cents
                trail.held[tx.sender] = min(trail.held[tx.sender], balances[tx.sender])
            if result["ok"]:
                for step in result["trace"]:
                    if step["type"] != "transfer":
                        continue
                    for trail in trails:
                        trail.follow(step["from"], step["to"], step["amount"], balances[step["from"]], block.index)
                    balances[step["from"]] -= step["amount"]
                    balances[step["to"]] += step["amount"]
            finding = find_reentrancy(result)
            if finding and result["ok"]:
                trails.append(Trail(tx.txid, block.index, finding))
            elif finding:
                blocked.append({"txid": tx.txid, "block": block.index, "error": result["error"], **finding})
        balances[block.miner] += ledger.genesis.block_reward + sum(tx.fee for tx in block.transactions)
    return {"trails": [trail.to_dict() for trail in trails], "blocked": blocked}
