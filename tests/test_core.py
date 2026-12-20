"""Rules of the ledger, checked without any network."""

import json
from dataclasses import replace

import pytest

from secure_blockchain import crypto
from secure_blockchain.block import Block, mine, new_block
from secure_blockchain.errors import ValidationError
from secure_blockchain.ledger import Genesis, Ledger
from secure_blockchain.node import Node, create_app
from secure_blockchain.scenarios import catch_up_probability
from secure_blockchain.transaction import Transaction, Wallet, now_ms

ALICE, BOB, MINER = Wallet(), Wallet(), Wallet()
GENESIS = Genesis("test-chain", now_ms(), {ALICE.address: 10_000}, difficulty=6)


@pytest.fixture
def ledger():
    return Ledger(GENESIS)


def pay(amount=100, fee=1, nonce=0, sender=ALICE, to=BOB, chain_id="test-chain"):
    return sender.pay(to.address, amount, fee, nonce, chain_id)


def mine_next(ledger, transactions=None):
    template = ledger.block_template(MINER.address)
    if transactions is not None:
        template = new_block(ledger.tip, transactions, MINER.address, GENESIS.difficulty)
    return mine(template)


def rejects(code, action, *args):
    with pytest.raises(ValidationError) as error:
        action(*args)
    assert error.value.code == code


# --- crypto ---


def test_address_checksum_catches_typos():
    address = ALICE.address
    typo = address[:5] + ("0" if address[5] != "0" else "1") + address[6:]
    assert crypto.is_address(address)
    assert not crypto.is_address(typo)
    assert not crypto.is_address(address + "\n")


def test_wallet_survives_saving():
    assert Wallet.from_hex(ALICE.to_hex()).address == ALICE.address


@pytest.mark.parametrize("count", range(1, 10))
def test_merkle_proofs(count):
    items = [bytes([i]) for i in range(count)]
    root = crypto.merkle_root(items)
    for i, item in enumerate(items):
        proof = crypto.merkle_proof(items, i)
        assert crypto.verify_merkle_proof(item, proof, root)
        assert not crypto.verify_merkle_proof(b"other", proof, root)


def test_merkle_root_is_not_fooled_by_duplicated_items():
    assert crypto.merkle_root([b"a", b"b", b"c"]) != crypto.merkle_root([b"a", b"b", b"c", b"c"])


# --- transactions ---


@pytest.mark.parametrize(
    "change",
    [{"amount": 9_999}, {"fee": 0}, {"nonce": 1}, {"recipient": MINER.address}, {"timestamp": 1}],
)
def test_any_edit_breaks_the_signature(ledger, change):
    rejects("bad_signature", ledger.add_transaction, replace(pay(), **change))


@pytest.mark.parametrize(
    ("tx", "code"),
    [
        (pay(amount=0), "bad_amount"),
        (pay(amount=-5), "bad_amount"),
        (pay(fee=-5), "bad_amount"),
        (pay(amount=10_000, fee=1), "insufficient_funds"),
        (pay(to=ALICE), "self_payment"),
        (pay(chain_id="other-chain"), "wrong_chain"),
        (pay(nonce=3), "nonce_gap"),
        (replace(pay(), recipient="SLnope"), "bad_address"),
        (replace(pay(), public_key="zz"), "malformed"),
    ],
)
def test_invalid_payments(ledger, tx, code):
    rejects(code, ledger.add_transaction, tx)


@pytest.mark.parametrize("value", [True, 1.5, "100", None])
def test_amount_must_be_a_whole_number(value):
    rejects("malformed", Transaction.from_dict, pay().to_dict() | {"amount": value})


def test_pending_payments_cannot_overspend_together(ledger):
    ledger.add_transaction(pay(6_000))
    rejects("insufficient_funds", ledger.add_transaction, pay(6_000, nonce=1))
    rejects("double_spend", ledger.add_transaction, pay(50))


# --- blocks and money ---


def test_payment_moves_money_and_supply_is_exact(ledger):
    ledger.add_transaction(pay(2_500, fee=10))
    ledger.add_transaction(pay(100, fee=99, nonce=1))
    ledger.add_block(mine_next(ledger))
    assert ledger.state.balance(ALICE.address) == 10_000 - 2_510 - 199
    assert ledger.state.balance(BOB.address) == 2_600
    assert ledger.state.balance(MINER.address) == GENESIS.block_reward + 109
    assert sum(ledger.state.balances.values()) == 10_000 + GENESIS.block_reward
    assert not ledger.pending


def test_replay_is_rejected_after_confirmation(ledger):
    tx = pay()
    ledger.add_transaction(tx)
    ledger.add_block(mine_next(ledger))
    rejects("nonce_used", ledger.add_transaction, tx)
    rejects("nonce_used", ledger.add_block, mine_next(ledger, [tx]))


def test_rejected_block_changes_nothing(ledger):
    before = ledger.state.copy()
    rejects("nonce_used", ledger.add_block, mine_next(ledger, [pay(), pay(200)]))
    assert ledger.state == before and len(ledger.blocks) == 1


def test_block_rules(ledger):
    good = mine_next(ledger)
    unworked = next(b for n in range(10_000) if not (b := replace(good, nonce=n)).has_valid_work())
    rejects("bad_work", ledger.add_block, unworked)
    rejects("bad_difficulty", ledger.add_block, replace(good, difficulty=0))
    rejects("broken_link", ledger.add_block, replace(good, previous_hash="0" * 64))
    rejects("bad_merkle_root", ledger.add_block, replace(good, transactions=(pay(),)))
    rejects("bad_timestamp", ledger.add_block, mine(replace(good, timestamp=now_ms() + 10**7)))
    rejects("bad_address", ledger.add_block, mine(replace(good, miner="me")))
    ledger.add_block(good)


def test_block_survives_json(ledger):
    ledger.add_transaction(pay())
    block = mine_next(ledger)
    assert Block.from_dict(json.loads(json.dumps(block.to_dict()))) == block


def test_receipt_proves_payment(ledger):
    txs = [pay(10 + n, nonce=n) for n in range(5)]
    for tx in txs:
        ledger.add_transaction(tx)
    ledger.add_block(mine_next(ledger))
    receipt = ledger.receipt(txs[3].txid)
    assert receipt["confirmations"] == 1
    assert crypto.verify_merkle_proof(txs[3].leaf(), receipt["proof"], receipt["merkle_root"])
    assert ledger.receipt("unknown") is None


# --- competing chains ---


def extend(blocks, count):
    blocks = list(blocks)
    for _ in range(count):
        blocks.append(mine(new_block(blocks[-1], [], BOB.address, GENESIS.difficulty)))
    return blocks


def test_chain_with_more_work_wins_and_payments_return_to_pending(ledger):
    fork = list(ledger.blocks)
    tx = pay()
    ledger.add_transaction(tx)
    ledger.add_block(mine_next(ledger))
    rejects("not_enough_work", ledger.replace_chain, extend(fork, 1))
    assert ledger.replace_chain(extend(fork, 2)) == 1
    assert ledger.state.balance(BOB.address) == 2 * GENESIS.block_reward
    assert tx.txid in ledger.pending


@pytest.mark.parametrize(("depth", "final"), [(5, False), (6, True)])
def test_finality_rule(ledger, depth, final):
    fork = list(ledger.blocks)
    for _ in range(depth):
        ledger.add_block(mine_next(ledger))
    longer = extend(fork, depth + 1)
    if final:
        rejects("finality", ledger.replace_chain, longer)
    else:
        assert ledger.replace_chain(longer) == depth


def test_chain_from_other_genesis_is_rejected(ledger):
    other = Ledger(replace(GENESIS, allocations={BOB.address: 10**9}))
    rejects("wrong_genesis", ledger.replace_chain, extend(other.blocks, 2))


# --- node ---


def test_node_rejects_an_edited_chain_file(tmp_path, capsys):
    store = tmp_path / "chain.json"
    node = Node("n", MINER.address, GENESIS, store=store)
    node.receive_transaction(pay().to_dict(), "client")
    node.mine_block()
    assert Node("n", MINER.address, GENESIS, store=store).ledger.tip.index == 1

    saved = json.loads(store.read_text())
    saved[1]["transactions"][0]["amount"] = 9_000
    store.write_text(json.dumps(saved))
    assert Node("n", MINER.address, GENESIS, store=store).ledger.tip.index == 0
    assert "rejected" in capsys.readouterr().out


@pytest.mark.parametrize(
    "body", ["null", "[]", "{}", "{bad", '{"amount": NaN}', json.dumps(pay().to_dict() | {"signature": "\ud800"})]
)
def test_api_answers_garbage_with_400(body):
    client = create_app(Node("n", MINER.address, GENESIS)).test_client()
    for path in ("/transactions", "/blocks", "/chain"):
        assert client.post(path, data=body, content_type="application/json").status_code == 400
    assert client.post("/mine", data="x=1").status_code == 400


def test_only_staff_can_operate_a_node():
    client = create_app(Node("n", MINER.address, GENESIS, token="secret")).test_client()
    staff = {"Authorization": "Bearer secret"}
    for path, body in (("/mine", {}), ("/connection", {"connected": False})):
        assert client.post(path, json=body).status_code == 403
        assert client.post(path, json=body, headers={"Authorization": "Bearer wrong"}).status_code == 403
        assert client.post(path, json=body, headers=staff).status_code == 200
    # Disconnected from the other banks, but customers can still reach it.
    assert client.get("/status", headers=staff | {"X-Peer": "Bank B"}).status_code == 503
    assert client.get("/status").status_code == 200


def test_node_reports_invalid_requests_from_outside():
    node = Node("n", MINER.address, GENESIS, token="secret")
    client = create_app(node).test_client()
    bad = replace(pay(), amount=9_999).to_dict()
    client.post("/transactions", json=bad, headers={"Authorization": "Bearer secret", "X-Peer": "Bank B"})
    assert not node.events
    client.post("/transactions", json=bad)
    assert node.events[-1]["code"] == "bad_signature"


def test_risk_formula_matches_the_bitcoin_paper():
    assert catch_up_probability(0.1, 5) == pytest.approx(0.0009137, abs=1e-7)
    assert catch_up_probability(0.3, 10) == pytest.approx(0.0416605, abs=1e-7)
    assert catch_up_probability(0.1, 0) == 1
    assert catch_up_probability(0.51, 50) == 1
