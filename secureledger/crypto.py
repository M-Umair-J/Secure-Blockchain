"""Cryptographic building blocks: hashing, signatures, addresses, Merkle trees.

The primitives (SHA-256, ECDSA) come from audited libraries. Everything built
on top of them is written here.
"""

import hashlib
import json
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

CURVE = ec.SECP256K1()  # the curve Bitcoin and Ethereum use
_ADDRESS = re.compile(r"SL([0-9a-f]{40})([0-9a-f]{6})")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(obj) -> bytes:
    """One exact byte encoding per object, so every node hashes the same bytes."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


# --- keys, signatures, addresses -------------------------------------------


def generate_private_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(CURVE)


def private_key_to_hex(key: ec.EllipticCurvePrivateKey) -> str:
    return f"{key.private_numbers().private_value:064x}"


def private_key_from_hex(value: str) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int(value, 16), CURVE)


def public_key_hex(key: ec.EllipticCurvePrivateKey) -> str:
    return key.public_key().public_bytes(Encoding.X962, PublicFormat.CompressedPoint).hex()


def sign(key: ec.EllipticCurvePrivateKey, message: bytes) -> str:
    return key.sign(message, ec.ECDSA(hashes.SHA256())).hex()


def verify(public_key: str, signature: str, message: bytes) -> bool:
    try:
        key = ec.EllipticCurvePublicKey.from_encoded_point(CURVE, bytes.fromhex(public_key))
        key.verify(bytes.fromhex(signature), message, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError):
        return False


def _address(data: bytes) -> str:
    """A hash plus a checksum, so a mistyped address is caught."""
    body = sha256_hex(data)[:40]
    return f"SL{body}{sha256_hex(body.encode())[:6]}"


def address_of(public_key: str) -> str:
    return _address(bytes.fromhex(public_key))


def contract_address(creator: str, nonce: int) -> str:
    return _address(f"contract|{creator}|{nonce}".encode())


def is_address(value) -> bool:
    match = _ADDRESS.fullmatch(value) if isinstance(value, str) else None
    return bool(match) and sha256_hex(match[1].encode())[:6] == match[2]


# --- Merkle tree -----------------------------------------------------------
# Leaves and inner nodes get different prefixes so one can never pass as the
# other. A node without a partner moves up unchanged. (Bitcoin duplicates it,
# which allowed two transaction lists with the same root: CVE-2012-2459.)

EMPTY_ROOT = sha256_hex(b"")


def _leaf(item: bytes) -> str:
    return sha256_hex(b"\x00" + item)


def _parent(left: str, right: str) -> str:
    return sha256_hex(b"\x01" + bytes.fromhex(left) + bytes.fromhex(right))


def _next_level(level: list[str]) -> list[str]:
    paired = [_parent(level[i], level[i + 1]) for i in range(0, len(level) - 1, 2)]
    return paired + ([level[-1]] if len(level) % 2 else [])


def merkle_root(items: list[bytes]) -> str:
    if not items:
        return EMPTY_ROOT
    level = [_leaf(item) for item in items]
    while len(level) > 1:
        level = _next_level(level)
    return level[0]


def merkle_proof(items: list[bytes], index: int) -> list[dict]:
    """The sibling hashes needed to rebuild the root from one item."""
    level = [_leaf(item) for item in items]
    proof = []
    while len(level) > 1:
        sibling = index ^ 1
        if sibling < len(level):
            proof.append({"side": "left" if sibling < index else "right", "hash": level[sibling]})
        level = _next_level(level)
        index //= 2
    return proof


def verify_merkle_proof(item: bytes, proof: list[dict], root: str) -> bool:
    current = _leaf(item)
    for step in proof:
        if step["side"] == "left":
            current = _parent(step["hash"], current)
        else:
            current = _parent(current, step["hash"])
    return current == root
