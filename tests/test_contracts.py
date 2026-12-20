"""The contract language, the vault hack, and following the stolen money."""

import pytest

from secure_blockchain import contracts
from secure_blockchain.block import mine
from secure_blockchain.ledger import Genesis, Ledger, State
from secure_blockchain.monitor import analyse
from secure_blockchain.transaction import Wallet, now_ms
from secure_blockchain.vm import ContractError, compile_source

ALICE, MALLORY, MULE, SHOP = Wallet(), Wallet(), Wallet(), Wallet()


class Bench:
    """Sends transactions straight into a ledger, one block each."""

    def __init__(self):
        money = {ALICE.address: 1_000_000, MALLORY.address: 100_000}
        self.ledger = Ledger(Genesis("test", now_ms(), money, difficulty=1))

    def send(self, make, *args, fee=0, **kwargs):
        wallet = make.__self__
        tx = make(*args, fee=fee, nonce=self.ledger.state.nonce(wallet.address), chain_id="test", **kwargs)
        self.ledger.add_transaction(tx)
        self.ledger.add_block(mine(self.ledger.block_template(SHOP.address)))
        return tx.recipient, self.ledger.state.results[tx.txid]

    def balance(self, address):
        return self.ledger.state.balance(address)


@pytest.fixture
def bench():
    return Bench()


def run(body, value=0, start="n = 0", args=()):
    """Deploy a one-function contract, call it, return (result, storage)."""
    bench = Bench()
    source = f"{start}\ndef f({', '.join('abcdef'[: len(args)])}):\n" + "\n".join("    " + line for line in body.split("\n"))
    address, deployed = bench.send(ALICE.deploy, source)
    assert deployed["ok"], deployed["error"]
    _, result = bench.send(ALICE.call, address, "f", value, args=args)
    return result, bench.ledger.state.contracts[address]["storage"]


# --- language ---


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("n = 7 // 2 + 10 % 4 * 3", 9),
        ("n = -3 + 5", 2),
        ("while n < 5:\n    n += 1", 5),
        ("if 1 < 2 < 3 and not False:\n    n = 1\nelse:\n    n = 2", 1),
        ("x = 4\nn = x\nreturn\nn = 9", 4),
        ("n = value", 50),
    ],
)
def test_language(body, expected):
    result, storage = run(body, value=50)
    assert result["ok"], result["error"]
    assert storage["n"] == expected


def test_mappings_and_arguments():
    result, storage = run('m[a] += b\nm["x"] = m["nothing"] + 1', start="m = {}", args=("key", 5))
    assert result["ok"] and storage == {"m": {"key": 5, "x": 1}}


@pytest.mark.parametrize(
    "source",
    [
        "import os\ndef f():\n    pass",
        "def f():\n    open('x')",
        "def f():\n    x = (1).__class__",
        "def f():\n    x = [1, 2]",
        "def f():\n    x = lambda: 1",
        "def f():\n    x = 2 ** 999999",
        "def f():\n    x = 1.5",
        "def f():\n    x = f'{1}'",
        "def f(a=1):\n    pass",
        "def f(*a):\n    pass",
        "@f\ndef f():\n    pass",
        "def f():\n    def g():\n        pass",
        "def f():\n    try:\n        pass\n    except:\n        pass",
        "caller = 1\ndef f():\n    pass",
        "x = 1",
        "def f(:",
        "def f():\n    x = " + "-" * 3000 + "1",
        "def f():\n    pass\n" + "#" * 5000,
        "def f():\n    x = '\0'",
    ],
)
def test_dangerous_or_broken_code_is_refused(source):
    with pytest.raises(ContractError):
        compile_source(source)


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ("while True:\n    pass", "Out of gas"),
        ("n = 1 // 0", "division by zero"),
        ("n = 1\nwhile True:\n    n = n * 1000000", "too large"),
        ("n = missing", "has no value"),
        ("n = 'a' + 1", "whole number"),
        ("require(1 > 2, 'No way')", "No way"),
        ("call(self, 'f')", "Too many nested calls"),
        ("call(self, 'nope')", "no function"),
        ("send('nobody', 1)", "address"),
        ("send(caller, 999)", "Not enough money"),
        ("send(caller, -5)", "not negative"),
        ("caller = 'me'", "cannot be changed"),
    ],
)
def test_failures_undo_everything_but_the_fee(body, error):
    bench = Bench()
    source = "n = 0\ndef f():\n    n = 123\n" + "\n".join("    " + line for line in body.split("\n"))
    address, _ = bench.send(ALICE.deploy, source)
    before = bench.balance(ALICE.address)
    _, result = bench.send(ALICE.call, address, "f", 40, fee=10)
    assert not result["ok"] and error in result["error"]
    assert bench.ledger.state.contracts[address]["storage"] == {"n": 0}
    assert bench.balance(address) == 0
    assert bench.balance(ALICE.address) == before - 10


def test_paying_a_contract_runs_its_receive_function(bench):
    address, _ = bench.send(ALICE.deploy, "total = 0\ndef receive():\n    total += value")
    bench.send(ALICE.pay, address, 300)
    assert bench.ledger.state.contracts[address]["storage"]["total"] == 300
    closed, _ = bench.send(ALICE.deploy, "def f():\n    pass")
    assert not bench.send(ALICE.pay, closed, 300)[1]["ok"]


def test_copied_state_is_independent(bench):
    address, _ = bench.send(ALICE.deploy, "m = {}\ndef f():\n    m[1] = 1")
    copied: State = bench.ledger.state.copy()
    bench.send(ALICE.call, address, "f", 0)
    assert copied.contracts[address]["storage"] == {"m": {}}


# --- the heist ---


def attack(bench, source):
    vault, _ = bench.send(ALICE.deploy, source)
    bench.send(ALICE.call, vault, "deposit", 450_000)
    exploit, _ = bench.send(MALLORY.deploy, contracts.exploit(vault, MALLORY.address, 50_000))
    _, result = bench.send(MALLORY.call, exploit, "attack", 50_000)
    return vault, exploit, result


def test_vulnerable_vault_is_drained_and_the_money_is_traced(bench):
    vault, exploit, result = attack(bench, contracts.VULNERABLE_VAULT)
    assert result["ok"]
    assert (bench.balance(vault), bench.balance(exploit)) == (0, 500_000)

    assert not bench.send(ALICE.call, exploit, "collect", 0)[1]["ok"]  # not Alice's contract
    bench.send(MALLORY.call, exploit, "collect", 0)
    bench.send(MALLORY.pay, MULE.address, 550_000)  # 450,000 stolen of 550,000
    bench.send(MULE.pay, ALICE.address, 275_000)

    report = analyse(bench.ledger)
    assert not report["blocked"]
    (trail,) = report["trails"]
    assert (trail["victim"], trail["thief"], trail["stolen"], trail["times"]) == (vault, exploit, 450_000, 9)
    held = {account["address"]: account["held"] for account in trail["accounts"]}
    assert held == {exploit: 0, MALLORY.address: 0, MULE.address: 225_000, ALICE.address: 225_000}


def test_patched_vault_survives(bench):
    vault, exploit, result = attack(bench, contracts.PATCHED_VAULT)
    assert not result["ok"] and result["error"] == "Nothing to withdraw"
    assert (bench.balance(vault), bench.balance(exploit), bench.balance(MALLORY.address)) == (450_000, 0, 100_000)
    report = analyse(bench.ledger)
    assert not report["trails"] and report["blocked"][0]["victim"] == vault


def test_honest_customers_can_use_both_vaults(bench):
    for source in (contracts.VULNERABLE_VAULT, contracts.PATCHED_VAULT):
        vault, _ = bench.send(ALICE.deploy, source)
        bench.send(ALICE.call, vault, "deposit", 5_000)
        assert bench.send(ALICE.call, vault, "withdraw", 0)[1]["ok"]
        assert not bench.send(ALICE.call, vault, "withdraw", 0)[1]["ok"]
        assert bench.balance(vault) == 0
    assert analyse(bench.ledger) == {"trails": [], "blocked": []}


def test_money_is_never_created_or_lost(bench):
    attack(bench, contracts.VULNERABLE_VAULT)
    attack(bench, contracts.PATCHED_VAULT)
    blocks = bench.ledger.tip.index
    assert sum(bench.ledger.state.balances.values()) == 1_100_000 + blocks * bench.ledger.genesis.block_reward
