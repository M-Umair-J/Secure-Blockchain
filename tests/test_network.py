"""Three real node processes: syncing, splits, every scenario, and the website."""

import json
import socket
import time

import pytest

from secure_blockchain.dashboard import create_app
from secure_blockchain.network import Keystore, KeystoreError, LocalNodes, create_network, load_network
from secure_blockchain.scenarios import SCENARIOS
from secure_blockchain.service import Service

TOKEN, PASSWORD = "network-token", "operator-password"


def three_free_ports() -> int:
    for first in range(20_000, 40_000, 10):
        try:
            for port in range(first, first + 3):
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", port))
            return first
        except OSError:
            continue
    raise RuntimeError("no free ports")


@pytest.fixture(scope="module")
def nodes(tmp_path_factory):
    data = tmp_path_factory.mktemp("data")
    create_network(data / "network.json", data / "keystore.json", "pw", difficulty=12)
    nodes = LocalNodes(data, data / "network.json", TOKEN, three_free_ports())
    nodes.start_all()
    yield nodes
    nodes.stop_all()


@pytest.fixture(scope="module")
def service(nodes):
    genesis, _ = load_network(nodes.public)
    service = Service(nodes.urls, TOKEN, genesis, Keystore(nodes.data / "keystore.json", "pw"), pace=0)
    service.auto_mine = False
    service.start()
    return service


@pytest.fixture
def visitor(service):
    return create_app(service, PASSWORD).test_client()


@pytest.fixture
def operator(visitor):
    assert visitor.post("/api/login", json={"password": PASSWORD}).status_code == 200
    return visitor


def wait_for(condition, what):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if value := condition():
            return value
        time.sleep(0.05)
    pytest.fail(f"timed out waiting for {what}")


def agreed_height(service):
    statuses = [node.get("/status") for node in service.staff]
    return statuses[0]["height"] if len({s["tip"] for s in statuses}) == 1 else 0


def test_blocks_reach_every_node(service):
    for node in service.staff:
        height = node.post("/mine")["index"]
        wait_for(lambda: agreed_height(service) == height, "agreement")


def test_restarted_node_catches_up(service, nodes):
    nodes.stop(1)
    for _ in range(3):
        height = service.staff[0].post("/mine")["index"]
    nodes.start(1)
    wait_for(lambda: agreed_height(service) == height, "the node to catch up")


CODES = {
    "tamper": ["bad_merkle_root", "bad_work", "broken_link", "bad_signature"],
    "forge": ["wrong_key", "bad_signature", "bad_signature"],
    "replay": ["nonce_used", "nonce_used", "nonce_used", "bad_signature"],
    "double_spend": ["nonce_used"],
    "majority_final": ["finality"],
}


# Twice, because a demo has to survive a second run.
@pytest.mark.parametrize("name", [*SCENARIOS, *SCENARIOS])
def test_scenarios(service, name):
    service.run_scenario(name, wait=True)
    job = service.job
    assert job.outcome == ("breached" if name in ("heist", "majority") else "safe"), (job.headline, job.summary, job.steps)
    assert [step["code"] for step in job.steps if step["code"]] == CODES.get(name, [])


def test_security_team_saw_it_all(service):
    titles = wait_for(
        lambda: (t := {a["title"] for a in service.snapshot["alerts"]}) and "Stolen money reached the exchange" in t and t,
        "alerts",
    )
    assert {
        "Contract drained by reentrancy",
        "Reentrancy attack failed",
        "Stolen money is being split up",
        "Ledger history was rewritten",
        "Bank C is cut off",
    } <= titles
    trail = service.snapshot["trails"][-1]
    assert sum(account["held"] for account in trail["accounts"]) == trail["stolen"]


# --- website ---


def test_visitors_can_watch_but_not_operate(visitor):
    state = visitor.get("/api/state").json
    assert len(state["nodes"]) == 3
    assert visitor.get(f"/api/state?version={visitor.get('/api/state').json['version']}").status_code in (200, 204)
    for path in ("/api/scenarios/heist", "/api/pay", "/api/banks/0/mine", "/api/banks/0/connection", "/api/settings"):
        assert visitor.post(path, json={}).status_code == 401
    assert visitor.post("/api/login", json={"password": "wrong"}).status_code == 401
    assert visitor.post("/api/login", data="password=x").status_code == 400
    assert visitor.get("/qr.svg").data.startswith(b"<?xml")


def test_join_link_follows_the_network(service, monkeypatch):
    local = create_app(service, PASSWORD).test_client()
    assert not local.get("/api/setup").json["phones_can_join"]
    phones = create_app(service, PASSWORD, lan_port=8100).test_client()
    for address in ("192.168.43.7", "172.20.10.2"):  # the laptop switches to another hotspot
        monkeypatch.setattr("secure_blockchain.dashboard.lan_address", lambda: address)
        setup = phones.get("/api/setup").json
        assert setup["join_url"] == f"http://{address}:8100" and setup["phones_can_join"]
    online = create_app(service, PASSWORD, "https://bank.example").test_client()
    assert online.get("/api/setup").json["join_url"] == "https://bank.example"


def test_login_is_rate_limited(visitor):
    codes = [visitor.post("/api/login", json={"password": "guess"}).status_code for _ in range(12)]
    assert codes == [401] * 10 + [429] * 2


def test_no_secret_leaves_the_server(service, visitor):
    token = visitor.post("/api/wallet/join", json={"name": "Leak test"}).json["token"]
    published = visitor.get("/api/state").data + visitor.get("/api/setup").data
    for wallet in service.keystore.wallets.values():
        assert wallet.to_hex().encode() not in published
    assert token.encode() not in published
    assert service.participant(token)["key"].encode() not in published


def test_operator_payment_and_receipt(service, operator):
    payment = {"from": "Alice", "to": "Bob", "amount": "12.34", "fee": "0.05", "bank": 0}
    sent = operator.post("/api/pay", json=payment)
    assert sent.status_code == 200 and sent.json["amount"] == 1234
    assert operator.post("/api/banks/0/mine", json={}).status_code == 200
    receipt = operator.get(f"/api/receipts/{sent.json['txid']}").json
    assert receipt["in_block"] and not receipt["final"]
    for bad in (
        {"amount": "1.234"}, {"amount": "-1"}, {"amount": "NaN"}, {"amount": "1e999999"}, {"amount": "x"},
        {"to": "Nobody"}, {"to": ["Bob"]}, {"bank": 7}, {"amount": "99999999"},
    ):  # fmt: skip
        assert operator.post("/api/pay", json=payment | bad).status_code == 400, bad


def test_phone_wallets(service, visitor):
    def join(name):
        return visitor.post("/api/wallet/join", json={"name": name})

    sara, omar = join("Sara").json["token"], join("Omar").json["token"]
    for bad in ("Sara", "alice", "x", "y" * 21, "a\u202eb", None, ["x"] * 50):
        assert join(bad).status_code == 400, bad
    service.staff[0].post("/mine")

    def wallet(token):
        return visitor.get("/api/wallet", headers={"X-Wallet": token}).json

    wait_for(lambda: wallet(sara)["balance"] == 10_000 and "Omar" in wallet(sara)["people"], "the welcome gift")
    pay = {"to": "Omar", "amount": "40"}
    assert visitor.post("/api/wallet/pay", json=pay, headers={"X-Wallet": sara}).status_code == 200
    assert visitor.post("/api/wallet/pay", json=pay | {"amount": "90"}, headers={"X-Wallet": sara}).status_code == 400
    assert visitor.post("/api/wallet/pay", json=pay, headers={"X-Wallet": "guess"}).status_code == 400
    assert visitor.post("/api/wallet/pay", json=pay | {"to": "Treasury"}, headers={"X-Wallet": sara}).status_code == 400
    service.staff[1].post("/mine")
    wait_for(lambda: wallet(omar)["balance"] == 14_000, "the payment")
    # Wallets survive a restart of the dashboard.
    assert Keystore(service.keystore.path, "pw").participants.keys() == service.keystore.participants.keys()


def test_audience_puts_coins_in_the_vault(service, visitor):
    def wallet(token):
        return visitor.get("/api/wallet", headers={"X-Wallet": token}).json

    def vault(token):
        return (wallet(token)["vault"] or {}).get("status")

    def move(action, token):
        return visitor.post(f"/api/wallet/vault/{action}", json={}, headers={"X-Wallet": token}).status_code

    phones = [visitor.post("/api/wallet/join", json={"name": f"Student {i}"}).json["token"] for i in range(40)]
    for _ in range(2):
        service.staff[0].post("/mine")
    wait_for(lambda: wallet(phones[-1])["balance"] == 10_000, "the welcome gifts")
    assert move("deposit", phones[0]) == 409  # there is no vault yet
    assert move("deposit", "guess") == 400 and move("steal", phones[0]) == 400

    def run(name):
        for phone in phones:
            wallet(phone)
        service.run_scenario(name)
        wait_for(lambda: vault(phones[0]) == "open", "the vault to open")
        assert [move("deposit", phone) for phone in phones] == [200] * 40
        assert move("deposit", phones[0]) == 409
        wait_for(lambda: not service.busy, f"{name} to finish")
        return service.job

    job = run("heist")  # with a fuller vault, the stake has to grow or the calls nest too deeply
    assert job.outcome == "breached" and "43 people" in job.headline, job.headline
    wait_for(lambda: {vault(phone) for phone in phones} == {"stolen"}, "the phones to notice")
    assert wallet(phones[0])["vault"]["held"] < 100
    job = run("patched")
    assert job.outcome == "safe", job.headline
    wait_for(lambda: {vault(phone) for phone in phones} == {"safe"}, "the phones to notice")
    assert move("withdraw", phones[0]) == 200
    service.staff[0].post("/mine")
    wait_for(lambda: vault(phones[0]) is None and wallet(phones[0])["history"][0]["amount"] > 4_900, "the withdrawal")
    assert move("withdraw", phones[0]) == 409
    owners = list(service.snapshot["contracts"].values())[-2]["owners"]
    assert len(owners) == 42 and {"Alice", "Student 1"} <= {owner["name"] for owner in owners}


def test_public_pages(service, visitor, monkeypatch):
    for path in ("/", "/join", "/room"):
        assert visitor.get(path).status_code == 200
    stats = visitor.get("/api/stats").json
    assert stats["banks"] == 3 and stats["people"] >= 40 and len(stats["latest"]) == 5
    assert "3 banks online" in service.status_line()
    monkeypatch.setattr(service, "last_visit", float("-inf"))
    assert service.status_line() is None


def test_waiting_payments_are_mined_automatically(service, operator):
    operator.post("/api/settings", json={"auto_mine": True})
    sent = operator.post("/api/pay", json={"from": "Bob", "to": "Carol", "amount": "1", "fee": "0", "bank": 2}).json
    try:
        wait_for(lambda: operator.get(f"/api/receipts/{sent['txid']}").status_code == 200, "a block")
    finally:
        operator.post("/api/settings", json={"auto_mine": False})


def test_keystore_is_encrypted(service):
    text = service.keystore.path.read_text()
    assert set(json.loads(text)) == {"salt", "encrypted"}
    assert service.keystore.wallets["Alice"].to_hex() not in text
    with pytest.raises(KeystoreError):
        Keystore(service.keystore.path, "wrong")
    with pytest.raises(KeystoreError):
        Keystore(service.keystore.path)
