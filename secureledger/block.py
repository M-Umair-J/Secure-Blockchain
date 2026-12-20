"""Blocks and proof-of-work mining."""

import hashlib
from dataclasses import dataclass, replace

from . import crypto
from .errors import ValidationError
from .transaction import Transaction, now_ms, parse_fields


@dataclass(frozen=True)
class Block:
    index: int
    previous_hash: str  # the link that makes this a chain
    merkle_root: str  # commits to every transaction in the block
    timestamp: int
    difficulty: int  # required number of leading zero bits in the hash
    miner: str  # receives the block reward and the fees
    nonce: int = 0  # the number miners search for
    transactions: tuple[Transaction, ...] = ()

    def _hash_prefix(self) -> bytes:
        header = (self.index, self.previous_hash, self.merkle_root, self.timestamp, self.difficulty, self.miner)
        return ("|".join(map(str, header)) + "|").encode()

    @property
    def hash(self) -> str:
        return crypto.sha256_hex(self._hash_prefix() + str(self.nonce).encode())

    @property
    def work(self) -> int:
        """The average number of hashes needed to find a block like this."""
        return 2**self.difficulty

    def has_valid_work(self) -> bool:
        return int(self.hash, 16) < 2 ** (256 - self.difficulty)

    def compute_merkle_root(self) -> str:
        return crypto.merkle_root([tx.leaf() for tx in self.transactions])

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "hash": self.hash,
            "previous_hash": self.previous_hash,
            "merkle_root": self.merkle_root,
            "timestamp": self.timestamp,
            "difficulty": self.difficulty,
            "miner": self.miner,
            "nonce": self.nonce,
            "transactions": [tx.to_dict() for tx in self.transactions],
        }

    @classmethod
    def from_dict(cls, data) -> "Block":
        header = parse_fields(cls, data, "Block")
        transactions = data.get("transactions")
        if not isinstance(transactions, list):
            raise ValidationError("malformed", "Block has no transaction list")
        if not 0 <= header["difficulty"] <= 256:
            raise ValidationError("malformed", "Block difficulty is out of range")
        return cls(**header, transactions=tuple(map(Transaction.from_dict, transactions)))


def new_block(previous: Block, transactions: list[Transaction], miner: str, difficulty: int) -> Block:
    """An unmined block on top of `previous`."""
    block = Block(
        index=previous.index + 1,
        previous_hash=previous.hash,
        merkle_root="",
        timestamp=max(now_ms(), previous.timestamp),
        difficulty=difficulty,
        miner=miner,
        transactions=tuple(transactions),
    )
    return replace(block, merkle_root=block.compute_merkle_root())


def mine(block: Block, is_stale=lambda: False) -> Block | None:
    """Try nonces until the hash is small enough.

    Returns None if `is_stale()` reports that somebody else won the race.
    """
    target = 2 ** (256 - block.difficulty)
    prefix = hashlib.sha256(block._hash_prefix())
    nonce = 0
    while True:
        attempt = prefix.copy()
        attempt.update(str(nonce).encode())
        if int.from_bytes(attempt.digest()) < target:
            return replace(block, nonce=nonce)
        nonce += 1
        if nonce % 20_000 == 0 and is_stale():
            return None
