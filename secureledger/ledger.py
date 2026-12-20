"""The ledger: the chain, the account balances it implies, and pending payments.

This file holds the consensus rules. Every node runs the same checks on every
block, so no node has to trust another one.
"""

import copy
from dataclasses import dataclass, field

from . import crypto, vm
from .block import Block, new_block
from .errors import ValidationError
from .transaction import Transaction, now_ms

MAX_BLOCK_TRANSACTIONS = 100
MAX_PENDING = 1000
MAX_CLOCK_DRIFT_MS = 120_000


@dataclass(frozen=True)
class Genesis:
    """Settings every node must agree on. Block 0 commits to all of them."""

    chain_id: str
    timestamp: int
    allocations: dict[str, int]
    difficulty: int = 17
    block_reward: int = 5000
    finality_depth: int = 6

    def block(self) -> Block:
        return Block(
            index=0,
            previous_hash="0" * 64,
            merkle_root=crypto.sha256_hex(crypto.canonical(self.__dict__)),
            timestamp=self.timestamp,
            difficulty=0,
            miner="genesis",
        )


@dataclass
class State:
    """Everything the chain implies after some block.

    `results` says what each transaction did, including every step inside contracts.
    """

    balances: dict[str, int] = field(default_factory=dict)
    nonces: dict[str, int] = field(default_factory=dict)
    contracts: dict[str, dict] = field(default_factory=dict)
    results: dict[str, dict] = field(default_factory=dict)

    def copy(self) -> "State":
        return State(dict(self.balances), dict(self.nonces), copy.deepcopy(self.contracts), dict(self.results))

    def balance(self, address: str) -> int:
        return self.balances.get(address, 0)

    def nonce(self, address: str) -> int:
        return self.nonces.get(address, 0)

    def credit(self, address: str, amount: int) -> None:
        self.balances[address] = self.balance(address) + amount

    def check_transaction(self, tx: Transaction) -> None:
        expected = self.nonce(tx.sender)
        if tx.nonce < expected:
            raise ValidationError("nonce_used", f"Payment number {tx.nonce} from this sender was already used")
        if tx.nonce > expected:
            raise ValidationError("nonce_gap", f"Expected payment number {expected}, got {tx.nonce}")
        if self.balance(tx.sender) < tx.amount + tx.fee:
            raise ValidationError("insufficient_funds", "Sender does not have enough money")

    def apply_transaction(self, tx: Transaction) -> None:
        self.check_transaction(tx)
        self.credit(tx.sender, -tx.fee)
        self.nonces[tx.sender] = tx.nonce + 1
        # A failing contract undoes its own work, but the fee and nonce are spent.
        self.results[tx.txid] = vm.execute(self, tx)


def total_work(blocks: list[Block]) -> int:
    return sum(block.work for block in blocks[1:])


class Ledger:
    """Not thread safe: `Node` guards it with a lock."""

    def __init__(self, genesis: Genesis):
        self.genesis = genesis
        self.blocks = [genesis.block()]
        self.state = State(dict(genesis.allocations))
        self.pending: dict[str, Transaction] = {}

    @property
    def tip(self) -> Block:
        return self.blocks[-1]

    # --- block rules -------------------------------------------------------

    def _check_header(self, block: Block, previous: Block) -> None:
        where = f"Block {block.index}"
        if block.index != previous.index + 1 or block.previous_hash != previous.hash:
            raise ValidationError("broken_link", f"{where} does not point to the hash of the block before it")
        if block.difficulty != self.genesis.difficulty:
            raise ValidationError("bad_difficulty", f"{where} does not use the network's difficulty")
        if not block.has_valid_work():
            raise ValidationError("bad_work", f"{where} has no valid proof of work")
        if not previous.timestamp <= block.timestamp <= now_ms() + MAX_CLOCK_DRIFT_MS:
            raise ValidationError("bad_timestamp", f"{where} has an impossible timestamp")
        if not crypto.is_address(block.miner):
            raise ValidationError("bad_address", f"{where} has an invalid miner address")

    def _check_merkle_root(self, block: Block) -> None:
        if block.compute_merkle_root() != block.merkle_root:
            raise ValidationError(
                "bad_merkle_root", f"The transactions in block {block.index} do not match its Merkle root"
            )

    def _apply_block(self, state: State, block: Block) -> None:
        if len(block.transactions) > MAX_BLOCK_TRANSACTIONS:
            raise ValidationError("block_too_big", f"Block {block.index} has too many transactions")
        for tx in block.transactions:
            tx.verify(self.genesis.chain_id)
            state.apply_transaction(tx)
        # The reward is computed here, not claimed by the miner, so nobody can
        # print extra money.
        state.credit(block.miner, self.genesis.block_reward + sum(tx.fee for tx in block.transactions))

    def validate_chain(self, blocks: list[Block]) -> State:
        """Check a whole chain from block 0 and return the balances it implies."""
        if not blocks or blocks[0] != self.genesis.block():
            raise ValidationError("wrong_genesis", "Chain starts from a different genesis block")
        # Cheap checks first: contents, then links and work, then signatures.
        for block in blocks[1:]:
            self._check_merkle_root(block)
        for previous, block in zip(blocks, blocks[1:]):
            self._check_header(block, previous)
        state = State(dict(self.genesis.allocations))
        for block in blocks[1:]:
            self._apply_block(state, block)
        return state

    # --- changing the chain ------------------------------------------------

    def add_block(self, block: Block) -> None:
        """Append one block to the tip."""
        self._check_merkle_root(block)
        self._check_header(block, self.tip)
        state = self.state.copy()
        self._apply_block(state, block)
        self.blocks.append(block)
        self.state = state
        self._refresh_pending([])

    def replace_chain(self, blocks: list[Block]) -> int:
        """Switch to a competing chain if it is valid and has more work.

        Returns how many of our own blocks were thrown away.
        """
        state = self.validate_chain(blocks)
        if total_work(blocks) <= total_work(self.blocks):
            raise ValidationError("not_enough_work", "Chain does not have more work than the current one")
        shared = sum(1 for _ in self._shared_prefix(blocks))
        removed = self.blocks[shared:]
        if len(removed) >= self.genesis.finality_depth:
            raise ValidationError(
                "finality",
                f"Chain would undo {len(removed)} blocks; "
                f"blocks with {self.genesis.finality_depth} confirmations are final",
            )
        self.blocks = list(blocks)
        self.state = state
        self._refresh_pending([tx for block in removed for tx in block.transactions])
        return len(removed)

    def _shared_prefix(self, blocks: list[Block]):
        for ours, theirs in zip(self.blocks, blocks):
            if ours.hash != theirs.hash:
                return
            yield ours

    # --- pending payments --------------------------------------------------

    def add_transaction(self, tx: Transaction) -> None:
        if tx.txid in self.pending:
            raise ValidationError("duplicate", "Transaction is already waiting to be mined")
        if len(self.pending) >= MAX_PENDING:
            raise ValidationError("pool_full", "Too many pending transactions")
        tx.verify(self.genesis.chain_id)
        if any(p.sender == tx.sender and p.nonce == tx.nonce for p in self.pending.values()):
            raise ValidationError(
                "double_spend", f"Another pending transaction already uses payment number {tx.nonce} of this sender"
            )
        self._state_after_pending(tx.sender).check_transaction(tx)
        self.pending[tx.txid] = tx

    def _state_after_pending(self, address: str) -> State:
        """One sender's account after their own pending payments.

        Incoming pending money does not count: it might never be confirmed.
        """
        own = [tx for tx in self.pending.values() if tx.sender == address]
        spent = sum(tx.amount + tx.fee for tx in own)
        return State({address: self.state.balance(address) - spent}, {address: self.state.nonce(address) + len(own)})

    def account(self, address: str) -> dict:
        after = self._state_after_pending(address)
        return {
            "balance": self.state.balance(address),
            "available": after.balance(address),
            "next_nonce": after.nonce(address),
        }

    def _refresh_pending(self, returned: list[Transaction]) -> None:
        """Re-check waiting payments (and those from undone blocks) on the new tip."""
        candidates = sorted([*returned, *self.pending.values()], key=lambda tx: tx.nonce)
        self.pending = {}
        for tx in candidates:
            try:
                self.add_transaction(tx)
            except ValidationError:
                pass  # confirmed already, or it conflicts with the chain now

    def block_template(self, miner: str) -> Block:
        """An unmined block with the best-paying payments, in valid nonce order."""
        queues: dict[str, list[Transaction]] = {}
        for tx in sorted(self.pending.values(), key=lambda tx: tx.nonce):
            queues.setdefault(tx.sender, []).append(tx)
        chosen = []
        while queues and len(chosen) < MAX_BLOCK_TRANSACTIONS:
            sender = max(queues, key=lambda s: queues[s][0].fee)
            chosen.append(queues[sender].pop(0))
            if not queues[sender]:
                del queues[sender]
        return new_block(self.tip, chosen, miner, self.genesis.difficulty)

    # --- receipts ----------------------------------------------------------

    def receipt(self, txid: str) -> dict | None:
        """Proof that a payment is in a block, checkable without the other payments."""
        for block in reversed(self.blocks):
            for position, tx in enumerate(block.transactions):
                if tx.txid == txid:
                    return {
                        "transaction": tx.to_dict(),
                        "block_index": block.index,
                        "block_hash": block.hash,
                        "merkle_root": block.merkle_root,
                        "confirmations": self.tip.index - block.index + 1,
                        "proof": crypto.merkle_proof([t.leaf() for t in block.transactions], position),
                    }
        return None
