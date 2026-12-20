"""A bank's node: one ledger, an HTTP API, and gossip with the other banks."""

import hmac
import json
import os
import secrets
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from flask import Flask, g, jsonify, request

from .block import Block, mine
from .client import NodeClient, NodeOffline
from .errors import ValidationError
from .ledger import Genesis, Ledger, total_work
from .monitor import analyse
from .transaction import Transaction

MAX_REQUEST_BYTES = 16 * 1024 * 1024


def describe_block(block: Block) -> dict:
    return {
        "index": block.index,
        "hash": block.hash,
        "previous_hash": block.previous_hash,
        "miner": block.miner,
        "payments": len(block.transactions),
    }


class Node:
    def __init__(self, name: str, miner: str, genesis: Genesis, peers=(), store: Path | None = None, token=None):
        self.name = name
        self.miner = miner
        self.token = token or secrets.token_hex(16)
        self.ledger = Ledger(genesis)
        self.peers = [NodeClient(url, self.token, name) for url in peers]
        self.store = store
        self.connected = True  # False simulates a cut network cable
        self.lock = threading.RLock()
        self.gossip = ThreadPoolExecutor(max_workers=8)
        # What happened here, for the live map and the security team.
        self.boot = secrets.token_hex(4)
        self.events = deque(maxlen=400)
        self.event_count = 0
        self._analysis = (None, None)
        self._load()

    def log(self, kind: str, **details) -> None:
        with self.lock:
            self.event_count += 1
            self.events.append({"seq": self.event_count, "kind": kind, "time": int(time.time() * 1000), **details})

    # --- storage -----------------------------------------------------------

    def _load(self) -> None:
        """Load the saved chain. The file is not trusted: it is validated in full."""
        if not self.store or not self.store.exists():
            return
        try:
            blocks = [Block.from_dict(b) for b in json.loads(self.store.read_text())]
            if len(blocks) > 1:
                self.ledger.replace_chain(blocks)
        except (ValidationError, ValueError) as error:
            self.log("rejected", code="edited_file", message=str(error), what="saved ledger", id="file")
            print(f"{self.name}: saved chain rejected ({error}). Starting over from peers.", flush=True)

    def _save(self) -> None:
        if self.store:
            temporary = self.store.with_suffix(".tmp")
            temporary.write_text(json.dumps([b.to_dict() for b in self.ledger.blocks]))
            os.replace(temporary, self.store)

    # --- gossip ------------------------------------------------------------

    def _broadcast(self, path: str, data: dict) -> None:
        if self.connected:
            for peer in self.peers:
                self.gossip.submit(self._send, peer, path, data)

    @staticmethod
    def _send(peer: NodeClient, path: str, data: dict) -> None:
        try:
            peer.post(path, data)
        except (NodeOffline, ValidationError):
            pass  # offline, or the peer already knows it

    def sync(self) -> None:
        """Ask every peer for its chain and keep the valid one with the most work."""
        if not self.connected:
            return
        for peer in self.peers:
            try:
                if peer.get("/status")["work"] > total_work(self.ledger.blocks):
                    self.receive_chain(peer.get("/chain"), "peer")
            except (NodeOffline, ValidationError):
                continue

    def set_connected(self, connected: bool) -> None:
        if connected == self.connected:
            return
        self.connected = connected
        self.log("link", connected=connected)
        if connected:
            self.sync()
            self._broadcast("/blocks", self.ledger.tip.to_dict())
            for tx in list(self.ledger.pending.values()):
                self._broadcast("/transactions", tx.to_dict())

    # --- actions -----------------------------------------------------------

    def receive_transaction(self, data: dict, source: str) -> Transaction:
        tx = Transaction.from_dict(data)
        with self.lock:
            self.ledger.add_transaction(tx)
        self.log("transaction", source=source, txid=tx.txid, amount=tx.amount, action=tx.action)
        self._broadcast("/transactions", tx.to_dict())
        return tx

    def receive_block(self, data: dict, source: str) -> Block:
        block = Block.from_dict(data)
        with self.lock:
            if any(block.hash == known.hash for known in self.ledger.blocks[-20:]):
                raise ValidationError("duplicate", "Block is already in the chain")
            ahead = block.index > self.ledger.tip.index and block.previous_hash != self.ledger.tip.hash
            if not ahead:
                self.ledger.add_block(block)
                self._save()
                self.log("block", source=source, **describe_block(block))
        if ahead:
            # Built on blocks we have not seen. Fetch them from our own peers.
            self.sync()
            if self.ledger.tip.index < block.index:
                raise ValidationError("broken_link", "Block does not connect to any chain our peers know")
        else:
            self._broadcast("/blocks", block.to_dict())
        return block

    def receive_chain(self, data: list, source: str) -> int:
        if not isinstance(data, list):
            raise ValidationError("malformed", "A chain must be a list of blocks")
        blocks = [Block.from_dict(b) for b in data]
        with self.lock:
            old = self.ledger.blocks
            removed = self.ledger.replace_chain(blocks)
            self._save()
            if removed:
                self.log("reorg", source=source, removed=[describe_block(b) for b in old[-removed:]])
            self.log("block", source=source, **describe_block(blocks[-1]))
        self._broadcast("/blocks", blocks[-1].to_dict())
        return removed

    def mine_block(self) -> Block:
        with self.lock:
            template = self.ledger.block_template(self.miner)
        # Mine without the lock, so the node keeps answering its peers.
        block = mine(template, is_stale=lambda: self.ledger.tip.hash != template.previous_hash)
        with self.lock:
            if block is None or self.ledger.tip.hash != template.previous_hash:
                raise ValidationError("stale", "Another node mined this block first")
            self.ledger.add_block(block)
            self._save()
            self.log("block", source="mined", **describe_block(block))
        self._broadcast("/blocks", block.to_dict())
        return block

    def analysis(self) -> dict:
        with self.lock:
            tip = self.ledger.tip.hash
            if self._analysis[0] != tip:
                self._analysis = (tip, analyse(self.ledger))
            return self._analysis[1]


def create_app(node: Node) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_BYTES
    app.json.sort_keys = False

    @app.before_request
    def identify():
        header = request.headers.get("Authorization", "")
        g.trusted = hmac.compare_digest(header.encode(), f"Bearer {node.token}".encode())
        g.peer = g.trusted and "X-Peer" in request.headers
        if g.peer and not node.connected:
            return jsonify(code="offline", message=f"{node.name} is disconnected"), 503
        # Browsers cannot send JSON across sites without permission, so this
        # stops other websites from submitting forms to a local node.
        if request.method == "POST" and not request.is_json:
            raise ValidationError("malformed", "Requests must be JSON")

    def source() -> str:
        return "peer" if g.peer else "client"

    def operators_only() -> None:
        if not g.trusted:
            raise ValidationError("not_allowed", "Only the bank's own staff can do this")

    @app.errorhandler(ValidationError)
    def rejected(error):
        # Peers resend things we already have, which is normal. Anything invalid
        # from outside is worth a look by the security team.
        if not g.peer and request.method == "POST" and error.code not in ("stale", "duplicate"):
            body = request.get_json(silent=True)
            item = str(body.get("txid") or body.get("hash") or "") if isinstance(body, dict) else ""
            node.log("rejected", code=error.code, message=error.message, what=request.path.strip("/"), id=item[:64])
        return jsonify(code=error.code, message=error.message), 403 if error.code == "not_allowed" else 400

    @app.errorhandler(ValueError)
    def malformed(_error):
        return jsonify(code="malformed", message="Request could not be understood"), 400

    @app.get("/health")
    def health():
        return jsonify(ok=True)

    @app.get("/status")
    def status():
        with node.lock:
            ledger = node.ledger
            return jsonify(
                name=node.name,
                miner=node.miner,
                connected=node.connected,
                height=ledger.tip.index,
                tip=ledger.tip.hash,
                work=total_work(ledger.blocks),
                pending=len(ledger.pending),
                payments=len(ledger.state.results),
            )

    @app.get("/chain")
    def chain():
        with node.lock:
            blocks = list(node.ledger.blocks)
        return jsonify([b.to_dict() for b in blocks])

    @app.get("/recent")
    def recent():
        """The latest blocks, with what every transaction did."""
        count = min(max(request.args.get("count", 30, type=int), 1), 100)
        with node.lock:
            blocks, results = node.ledger.blocks[-count:], node.ledger.state.results
            answer = [b.to_dict() for b in blocks]
            for block in answer:
                for tx in block["transactions"]:
                    tx["result"] = results[tx["txid"]]
        return jsonify(answer)

    @app.get("/pending")
    def pending():
        with node.lock:
            return jsonify([tx.to_dict() for tx in node.ledger.pending.values()])

    @app.get("/state")
    def state():
        with node.lock:
            return jsonify(balances=node.ledger.state.balances, contracts=node.ledger.state.contracts)

    @app.get("/analysis")
    def analysis():
        return jsonify(node.analysis())

    @app.get("/events")
    def events():
        after = request.args.get("after", 0, type=int)
        with node.lock:
            return jsonify(boot=node.boot, events=[e for e in node.events if e["seq"] > after])

    @app.get("/accounts/<address>")
    def account(address):
        with node.lock:
            return jsonify(node.ledger.account(address))

    @app.get("/receipts/<txid>")
    def receipt(txid):
        with node.lock:
            found = node.ledger.receipt(txid)
        if not found:
            raise ValidationError("not_found", "No confirmed payment has this id")
        return jsonify(found)

    @app.post("/transactions")
    def transactions():
        return jsonify(node.receive_transaction(request.get_json(), source()).to_dict())

    @app.post("/blocks")
    def blocks():
        return jsonify(hash=node.receive_block(request.get_json(), source()).hash)

    @app.post("/chain")
    def propose_chain():
        return jsonify(removed_blocks=node.receive_chain(request.get_json(), source()))

    @app.post("/mine")
    def mine_now():
        operators_only()
        return jsonify(node.mine_block().to_dict())

    @app.post("/connection")
    def connection():
        operators_only()
        body = request.get_json()
        if not isinstance(body, dict) or type(body.get("connected")) is not bool:
            raise ValidationError("malformed", "Expected connected: true or false")
        node.set_connected(body["connected"])
        return jsonify(connected=node.connected)

    return app
