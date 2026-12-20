"""Signed transactions and the wallets that create them."""

import json
import time
from dataclasses import asdict, dataclass, fields, replace

from . import crypto
from .errors import ValidationError

MAX_AMOUNT = 10**15  # in cents; keeps every sum far away from silly sizes
MAX_DATA = 4000
ACTIONS = ("pay", "deploy", "call")


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def parse_fields(cls, data, what: str) -> dict:
    """Check that untrusted JSON has exactly the fields of a dataclass, well typed."""
    expected = {f.name: f.type for f in fields(cls) if f.type in (int, str)}
    if not isinstance(data, dict) or not expected.keys() <= data.keys():
        raise ValidationError("malformed", f"{what} is missing fields")
    for name, kind in expected.items():
        if type(data[name]) is not kind:  # `is`, because bool is a subclass of int
            raise ValidationError("malformed", f"{what} field '{name}' must be {kind.__name__}")
    return {name: data[name] for name in expected}


@dataclass(frozen=True)
class Transaction:
    chain_id: str  # stops a payment from being replayed on another blockchain
    sender: str
    recipient: str
    amount: int  # whole cents: floats would lose money to rounding
    fee: int
    nonce: int  # the sender's transaction counter: stops replays and double spends
    timestamp: int
    public_key: str
    action: str = "pay"  # or "deploy" (publish a contract) or "call" (run one)
    data: str = ""  # contract source, or the function to call as JSON
    signature: str = ""

    def signed_bytes(self) -> bytes:
        """Everything the signature covers, i.e. every field but the signature."""
        data = asdict(self)
        del data["signature"]
        return crypto.canonical(data)

    @property
    def txid(self) -> str:
        return crypto.sha256_hex(self.signed_bytes())

    def to_dict(self) -> dict:
        return asdict(self) | {"txid": self.txid}

    def leaf(self) -> bytes:
        """The bytes that go into the block's Merkle tree (signature included)."""
        return crypto.canonical(asdict(self))

    @classmethod
    def from_dict(cls, data) -> "Transaction":
        return cls(**parse_fields(cls, data, "Transaction"))

    def verify(self, chain_id: str) -> None:
        """Every check that needs no knowledge of balances."""
        if self.chain_id != chain_id:
            raise ValidationError("wrong_chain", "Transaction was signed for a different blockchain")
        if not crypto.is_address(self.sender) or not crypto.is_address(self.recipient):
            raise ValidationError("bad_address", "Sender or recipient address is not valid")
        if self.sender == self.recipient:
            raise ValidationError("self_payment", "Sender and recipient are the same account")
        self._check_action()
        smallest = 1 if self.action == "pay" else 0
        if not smallest <= self.amount <= MAX_AMOUNT or not 0 <= self.fee <= MAX_AMOUNT:
            raise ValidationError("bad_amount", "Amount must be positive and the fee cannot be negative")
        if self.nonce < 0:
            raise ValidationError("bad_nonce", "Nonce cannot be negative")
        try:
            owner = crypto.address_of(self.public_key)
        except ValueError:
            raise ValidationError("malformed", "Public key is not valid hex") from None
        if owner != self.sender:
            raise ValidationError("wrong_key", "Public key does not belong to the sender's address")
        if not crypto.verify(self.public_key, self.signature, self.signed_bytes()):
            raise ValidationError("bad_signature", "Signature does not match the transaction contents")

    def _check_action(self) -> None:
        if self.action not in ACTIONS or len(self.data) > MAX_DATA or (self.action == "pay" and self.data):
            raise ValidationError("malformed", "Unknown action, or too much data")
        if self.action == "deploy" and self.recipient != crypto.contract_address(self.sender, self.nonce):
            raise ValidationError("bad_address", "A new contract must use the address derived from its creator")
        if self.action == "call":
            try:
                request = json.loads(self.data)
                well_formed = (
                    request.keys() == {"function", "args"}
                    and type(request["function"]) is str
                    and type(request["args"]) is list
                    and all(type(arg) in (int, str) for arg in request["args"])
                )
            except (ValueError, AttributeError, RecursionError):
                well_formed = False
            if not well_formed:
                raise ValidationError("malformed", "A contract call needs a function name and a list of arguments")


class Wallet:
    """A key pair. The private key never leaves this object except to be saved."""

    def __init__(self, private_key=None):
        self._key = private_key or crypto.generate_private_key()
        self.public_key = crypto.public_key_hex(self._key)
        self.address = crypto.address_of(self.public_key)

    @classmethod
    def from_hex(cls, value: str) -> "Wallet":
        return cls(crypto.private_key_from_hex(value))

    def to_hex(self) -> str:
        return crypto.private_key_to_hex(self._key)

    def sign(self, tx: Transaction) -> Transaction:
        return replace(tx, signature=crypto.sign(self._key, tx.signed_bytes()))

    def pay(
        self, recipient: str, amount: int, fee: int, nonce: int, chain_id: str, action: str = "pay", data: str = ""
    ) -> Transaction:
        return self.sign(
            Transaction(
                chain_id=chain_id,
                sender=self.address,
                recipient=recipient,
                amount=amount,
                fee=fee,
                nonce=nonce,
                timestamp=now_ms(),
                public_key=self.public_key,
                action=action,
                data=data,
            )
        )

    def deploy(self, source: str, fee: int, nonce: int, chain_id: str) -> Transaction:
        address = crypto.contract_address(self.address, nonce)
        return self.pay(address, 0, fee, nonce, chain_id, "deploy", source)

    def call(
        self, contract: str, function: str, amount: int, fee: int, nonce: int, chain_id: str, args=()
    ) -> Transaction:
        data = json.dumps({"function": function, "args": list(args)})
        return self.pay(contract, amount, fee, nonce, chain_id, "call", data)
