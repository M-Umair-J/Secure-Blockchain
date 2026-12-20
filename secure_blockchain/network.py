"""Sets up a network: the public settings, the private keys, and node processes.

`network.json` is public and given to every node. `keystore.json` holds the demo
wallets' private keys and only the dashboard reads it.
"""

import atexit
import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .client import NodeClient, NodeOffline
from .ledger import Genesis
from .transaction import Wallet, now_ms

ROOT = Path(__file__).resolve().parent.parent
BANKS = ["Bank A", "Bank B", "Bank C"]
TREASURY = "Treasury"
SECOND_WALLET = "Mallory (2nd wallet)"
MULES = [f"Mule {i}" for i in range(1, 7)]
SHELLS = ["Shell company 1", "Shell company 2"]
EXCHANGE = "Crypto exchange"
OPENING_BALANCES = {
    TREASURY: 100_000_000,
    "Alice": 1_000_000,
    "Bob": 1_000_000,
    "Carol": 1_000_000,
    "Mallory": 100_000,
}


class KeystoreError(Exception):
    pass


class Keystore:
    """Private keys on disk, encrypted if a password is set (scrypt + AES)."""

    def __init__(self, path: Path, password: str | None = None):
        self.path = path
        self.password = password
        self._salt = self._cipher = None
        self.wallets: dict[str, Wallet] = {}
        self.participants: dict[str, dict] = {}  # people who joined with their phone
        if path.exists():
            self._load()

    def _cipher_for(self, salt: bytes) -> Fernet:
        if salt != self._salt:
            key = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(self.password.encode())
            self._salt, self._cipher = salt, Fernet(base64.urlsafe_b64encode(key))
        return self._cipher

    def _load(self) -> None:
        saved = json.loads(self.path.read_text())
        if "encrypted" in saved:
            if not self.password:
                raise KeystoreError("The keystore is encrypted. Set SECURE_BLOCKCHAIN_KEYSTORE_PASSWORD.")
            try:
                saved = json.loads(self._cipher_for(bytes.fromhex(saved["salt"])).decrypt(saved["encrypted"]))
            except InvalidToken:
                raise KeystoreError("SECURE_BLOCKCHAIN_KEYSTORE_PASSWORD is wrong for this keystore.") from None
        self.wallets = {name: Wallet.from_hex(key) for name, key in saved["wallets"].items()}
        self.participants = saved["participants"]

    def save(self) -> None:
        content = {"wallets": {n: w.to_hex() for n, w in self.wallets.items()}, "participants": self.participants}
        if self.password:
            cipher = self._cipher_for(self._salt or secrets.token_bytes(16))
            encrypted = cipher.encrypt(json.dumps(content).encode()).decode()
            content = {"salt": self._salt.hex(), "encrypted": encrypted}
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(content))
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.path)


def create_network(public: Path, private: Path, password: str | None = None, difficulty: int = 17) -> None:
    """Write network.json and keystore.json, unless they exist already."""
    if public.exists() and private.exists():
        return
    if public.exists() or private.exists():
        raise KeystoreError(f"Found only one of {public} and {private}. Restore the other one or delete both.")
    for path in (public, private):
        path.parent.mkdir(parents=True, exist_ok=True)
    keystore = Keystore(private, password)
    names = [*OPENING_BALANCES, SECOND_WALLET, *MULES, *SHELLS, EXCHANGE, *BANKS]
    keystore.wallets = {name: Wallet() for name in names}
    genesis = Genesis(
        chain_id=f"secure-blockchain-{secrets.token_hex(4)}",
        timestamp=now_ms(),
        allocations={keystore.wallets[name].address: amount for name, amount in OPENING_BALANCES.items()},
        difficulty=difficulty,
    )
    keystore.save()
    banks = {name: keystore.wallets[name].address for name in BANKS}
    public.write_text(json.dumps({"genesis": asdict(genesis), "banks": banks}, indent=2))


def load_network(public: Path) -> tuple[Genesis, dict[str, str]]:
    settings = json.loads(public.read_text())
    return Genesis(**settings["genesis"]), settings["banks"]


def lan_address() -> str:
    """This computer's address on the Wi-Fi or hotspot it is connected to right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))  # sends nothing, only picks the network interface
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def port_in_use(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.3)
        return probe.connect_ex(("127.0.0.1", port)) == 0


class LocalNodes:
    """Runs the three nodes as processes on this computer."""

    def __init__(self, data: Path, public: Path, token: str, first_port: int = 5101):
        self.data = data
        self.public = public
        self.token = token
        self.urls = [f"http://127.0.0.1:{first_port + i}" for i in range(len(BANKS))]
        # The chain id in the file name keeps ledgers of different networks apart.
        chain_id = load_network(public)[0].chain_id
        self.stores = [data / f"{hashlib.sha256(chain_id.encode()).hexdigest()[:8]}-bank-{i}.json" for i in (1, 2, 3)]
        self.processes: list[subprocess.Popen | None] = [None] * len(BANKS)
        atexit.register(self.stop_all)

    def start(self, index: int, timeout: float = 30) -> None:
        url = self.urls[index]
        port = int(url.rsplit(":", 1)[1])
        if port_in_use(port):
            raise RuntimeError(f"Port {port} is already in use. Is the demo already running?")
        command = [sys.executable, "-m", "secure_blockchain", "node", "--exit-with-parent"]
        command += ["--name", BANKS[index], "--port", str(port)]
        command += ["--network", str(self.public), "--store", str(self.stores[index])]
        for other in self.urls:
            if other != url:
                command += ["--peer", other]
        environment = os.environ | {"SECURE_BLOCKCHAIN_NETWORK_TOKEN": self.token}
        process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, env=environment)
        self.processes[index] = process

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"{BANKS[index]} stopped while starting, see the error above")
            try:
                NodeClient(url).get("/health")
                return
            except NodeOffline:
                time.sleep(0.1)
        self.stop(index)
        raise RuntimeError(f"{BANKS[index]} did not start in time")

    def stop(self, index: int) -> None:
        process = self.processes[index]
        if process and process.poll() is None:
            process.stdin.close()  # the node exits when this closes
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        self.processes[index] = None

    def start_all(self) -> None:
        for index in range(len(BANKS)):
            self.start(index)

    def stop_all(self) -> None:
        for index in range(len(BANKS)):
            self.stop(index)
