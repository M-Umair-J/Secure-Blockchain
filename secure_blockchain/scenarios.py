"""Live scenarios: well-known attacks on payments and on the network, and a contract bug.

Nothing here is scripted to fail or succeed. Attackers use the same public API as
everyone else, and each verdict is worked out from what the nodes answered and from
the balances afterwards.
"""

import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

from . import contracts
from .block import Block, mine, new_block
from .client import NodeClient
from .errors import ValidationError
from .ledger import Genesis
from .network import BANKS, EXCHANGE, MULES, SECOND_WALLET, SHELLS, TREASURY
from .node import describe_block
from .transaction import Transaction, Wallet

FEE = 10
STAKE = 50_000
DEPOSITS = {"Alice": 200_000, "Bob": 150_000, "Carol": 100_000}
DEPOSIT_SECONDS = 25  # how long phones can put coins in the vault


class ScenarioError(Exception):
    """The scenario could not run (for example, a bank is disconnected)."""


def money(cents: int) -> str:
    return f"{cents / 100:,.2f} SLC"


@dataclass
class Job:
    """Progress of a running scenario. The dashboard shows it live."""

    id: str
    title: str
    running: bool = True
    outcome: str | None = None  # "breached", "safe" or "error"
    headline: str = ""
    summary: str = ""
    steps: list = None
    secret_chain: list = None  # blocks an attacker mines in private
    txid: str | None = None  # the contract run to show on screen
    trail: str | None = None  # the theft to trace on screen
    vault: str | None = None
    vault_open: bool = False  # phones can put coins in right now
    closes_at: float = 0
    phones_in: list = None  # addresses of the phones that did

    def __post_init__(self):
        self.steps, self.secret_chain, self.phones_in = [], [], []

    @property
    def seconds_left(self) -> int:
        return max(0, math.ceil(self.closes_at - time.monotonic())) if self.vault_open else 0


class Lab:
    def __init__(self, urls: list[str], token: str, wallets: dict[str, Wallet], genesis: Genesis, pace: float = 1.5):
        self.public = [NodeClient(url) for url in urls]  # customers and attackers
        self.staff = [NodeClient(url, token) for url in urls]  # the banks' operators
        self.wallets = wallets
        self.genesis = genesis
        self.pace = pace
        self.job: Job | None = None
        self.lock = threading.RLock()  # shared with the service
        self.phones_missing = lambda: 0  # phones that are watching but have not deposited
        self.deposit_seconds = DEPOSIT_SECONDS

    def run(self, job: Job) -> Job:
        self.job = job
        try:
            if not all(node.get("/status")["connected"] for node in self.staff):
                raise ScenarioError("Reconnect all three banks before starting a scenario.")
            self._settle()
            job.outcome, job.headline, job.summary = SCENARIOS[job.id].action(self)
        except (ScenarioError, ValidationError) as error:
            job.outcome, job.headline, job.summary = "error", "The scenario could not finish", str(error)
        finally:
            job.running = False
        return job

    # --- helpers -----------------------------------------------------------

    def _say(self, title: str, detail: str, kind: str = "info", code: str | None = None) -> None:
        self.job.steps.append({"title": title, "detail": detail, "kind": kind, "code": code})
        time.sleep(self.pace)

    def _attempt(self, title: str, action) -> bool:
        """Try something against a node and record its answer. True if accepted."""
        try:
            action()
        except ValidationError as error:
            self._say(title, error.message, "blocked", error.code)
            return False
        self._say(title, "The bank accepted it.", "breached")
        return True

    def _wait_until(self, condition, what: str, timeout: float = 20) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.05)
        raise ScenarioError(f"Timed out waiting for {what}.")

    def _in_agreement(self, nodes=None) -> bool:
        return len({node.get("/status")["tip"] for node in nodes or self.staff}) == 1

    def _mine(self, blocks: int = 1) -> None:
        for number in range(blocks):
            self.staff[number % len(self.staff)].post("/mine")
            self._wait_until(self._in_agreement, "the banks to agree")
            time.sleep(min(self.pace, 0.5) if blocks > 1 else 0)

    def _settle(self) -> None:
        """Start from a clean position: banks agree and nothing is pending."""
        for _ in range(30):
            statuses = [node.get("/status") for node in self.staff]
            if not any(s["pending"] for s in statuses) and len({s["tip"] for s in statuses}) == 1:
                return
            busiest = max(range(len(statuses)), key=lambda i: (statuses[i]["work"], statuses[i]["pending"]))
            try:
                self.staff[busiest].post("/mine")
            except ValidationError:
                pass  # another bank was faster
            time.sleep(0.2)
        raise ScenarioError("The network is busy. Try again in a moment.")

    def _address(self, name: str) -> str:
        return self.wallets[name].address

    def _account(self, name: str) -> dict:
        return self.public[0].get(f"/accounts/{self._address(name)}")

    def _balance(self, name_or_address: str, node=None) -> int:
        address = self._address(name_or_address) if name_or_address in self.wallets else name_or_address
        return (node or self.public[0]).get(f"/accounts/{address}")["balance"]

    def _send(self, tx: Transaction, node=None) -> Transaction:
        (node or self.public[0]).post("/transactions", tx.to_dict())
        return tx

    def _fund(self, name: str, amount: int) -> None:
        """Top up a demo customer from the treasury if earlier runs emptied the account."""
        if self._account(name)["available"] < amount:
            self._send(self._payment(TREASURY, name, amount))
            self._mine()

    def _payment(self, sender: str, recipient: str, amount: int, nonce: int | None = None) -> Transaction:
        if nonce is None:
            nonce = self._account(sender)["next_nonce"]
        return self.wallets[sender].pay(self._address(recipient), amount, FEE, nonce, self.genesis.chain_id)

    def _deploy(self, owner: str, source: str) -> str:
        nonce = self._account(owner)["next_nonce"]
        return self._send(self.wallets[owner].deploy(source, FEE, nonce, self.genesis.chain_id)).recipient

    def _call(self, name: str, contract: str, function: str, amount: int = 0) -> Transaction:
        nonce = self._account(name)["next_nonce"]
        return self._send(self.wallets[name].call(contract, function, amount, FEE, nonce, self.genesis.chain_id))

    def _result(self, tx: Transaction) -> dict:
        for block in self.public[0].get("/recent?count=20"):
            for found in block["transactions"]:
                if found["txid"] == tx.txid:
                    return found["result"]
        raise ScenarioError("The transaction was not confirmed.")

    def _chain(self) -> list[Block]:
        return [Block.from_dict(b) for b in self.public[0].get("/chain")]

    def _submit_chain(self, blocks: list[Block]):
        return self.public[0].post("/chain", [b.to_dict() for b in blocks])

    def _secret_block(self, previous: Block, transactions=()) -> Block:
        """A block the attacker mines alone, without telling the network."""
        return mine(new_block(previous, list(transactions), self._address("Mallory"), self.genesis.difficulty))

    # --- the heist ---------------------------------------------------------

    def _open_vault(self, source: str) -> str:
        for name, amount in DEPOSITS.items():
            self._fund(name, amount + 10 * FEE)
        vault = self._deploy(TREASURY, source)
        self._mine()
        self._say("A shared savings vault opens", "It is a smart contract. Anyone can deposit, and withdraw their own money.")
        for name, amount in DEPOSITS.items():
            self._call(name, vault, "deposit", amount)
        self._mine()
        deposits = ", ".join(f"{name} {money(amount)}" for name, amount in DEPOSITS.items())
        self._say("Customers deposit their savings", f"{deposits}. The vault now holds {money(self._balance(vault))}.")
        self._invite_phones(vault)
        return vault

    def _invite_phones(self, vault: str) -> None:
        """Let everyone who is watching on a phone put coins in too."""
        self.job.vault = vault
        if not self.phones_missing():
            return
        with self.lock:
            self.job.closes_at = time.monotonic() + self.deposit_seconds
            self.job.vault_open = True
        self._say("Now the vault is open to you", "Take your phone and put your coins in the vault.")
        while self.job.seconds_left and self.phones_missing():
            if any(node.get("/status")["pending"] for node in self.staff):
                try:
                    self._mine()
                except ValidationError:
                    pass  # another bank was faster
            time.sleep(0.4)
        with self.lock:
            self.job.vault_open = False
        self._settle()
        if count := len(self.job.phones_in):
            self._say(
                f"{count} phone{'s' if count > 1 else ''} put coins in the vault",
                f"It now holds {money(self._balance(vault))}.",
            )

    def _attack_vault(self, vault: str) -> tuple[str, dict, int]:
        # Big enough to empty the vault in about ten withdrawals. Calls can only nest 32 levels deep.
        stake = max(STAKE, self._balance(vault) // 9)
        self._fund("Mallory", stake + 10 * FEE)
        exploit = self._deploy("Mallory", contracts.exploit(vault, self._address("Mallory"), stake))
        self._mine()
        self._say(
            "Mallory publishes a contract too",
            "Whenever it receives money, it immediately asks the vault for another withdrawal.",
        )
        attack = self._call("Mallory", exploit, "attack", stake)
        self._mine()
        self.job.txid = attack.txid
        return exploit, self._result(attack), stake

    def heist(self):
        vault = self._open_vault(contracts.VULNERABLE_VAULT)
        before = self._balance(vault)
        exploit, result, stake = self._attack_vault(vault)
        left = self._balance(vault)
        withdrawals = sum(s["type"] == "call" and s["contract"] == vault and s["function"] == "withdraw" for s in result["trace"])
        breached = left < before
        self._say(
            f"Mallory deposits {money(stake)} and withdraws once",
            f"The vault paid out {withdrawals} times inside that single withdrawal, because it only "
            f"sets the balance to zero after paying. It now holds {money(left)}."
            if breached
            else f"The vault refused: {result['error']}.",
            "breached" if breached else "blocked",
        )
        if not breached:
            return "safe", "The vault held", "The customers' money is still there."
        self._call("Mallory", exploit, "collect")
        self._mine()
        self._say("Mallory collects the loot", f"{money(self._balance('Mallory'))} is now in Mallory's own wallet.", "breached")
        victims = len(DEPOSITS) + len(self.job.phones_in)
        return (
            "breached",
            f"{money(before - left)} stolen from {victims} people in one transaction",
            "Every signature was valid and every rule was followed. The bug was in the contract's own code.",
        )

    def launder(self):
        trails = self.public[0].get("/analysis")["trails"]
        mallory = self._address("Mallory")
        trail = next(
            (t for t in reversed(trails) if any(a["address"] == mallory and a["held"] > 100_000 for a in t["accounts"])),
            None,
        )
        if not trail:
            raise ScenarioError("There is no stolen money to follow. Run the vault heist first.")
        self.job.trail = trail["txid"]
        loot = next(a["held"] for a in trail["accounts"] if a["address"] == mallory)
        self._say("The stolen money is in Mallory's wallet", f"{money(loot)}. Mallory tries to hide where it came from.")

        parts = [22, 19, 17, 16, 14, 12]  # uneven amounts look less suspicious
        for mule, part in zip(MULES, parts):
            self._send(self._payment("Mallory", mule, loot * part // 100))
        self._mine()
        self._say("Split across six mule accounts", "Uneven amounts, so that no payment matches the stolen sum.")

        for number, mule in enumerate(MULES):
            self._send(self._payment(mule, SHELLS[number % 2], self._balance(mule) * 95 // 100))
        self._mine()
        self._say("Merged into two shell companies", "Now it looks like ordinary business income.")

        for shell in SHELLS:
            self._send(self._payment(shell, EXCHANGE, self._balance(shell) * 9 // 10))
        self._mine()
        self._say("Sent to a crypto exchange to cash out", "From here it would be turned into real money.")

        traced = next(t for t in self.public[0].get("/analysis")["trails"] if t["txid"] == trail["txid"])
        at_exchange = next((a["held"] for a in traced["accounts"] if a["address"] == self._address(EXCHANGE)), 0)
        self._say(
            "The security team follows the ledger",
            f"{len(traced['accounts'])} accounts and {len(traced['flows'])} money flows linked to the theft. "
            f"{money(at_exchange)} of it has reached the exchange.",
            "blocked" if at_exchange else "breached",
        )
        if not at_exchange:
            return "breached", "The trail was lost", "The stolen money could not be followed to the exchange."
        return (
            "safe",
            f"{money(at_exchange)} of the loot found at the exchange",
            "The ledger is public and permanent, so hiding money on it is hard. The exchange can be asked to freeze it.",
        )

    def patched(self):
        vault = self._open_vault(contracts.PATCHED_VAULT)
        self._say(
            "This vault has one fix",
            "It sets the balance to zero before it pays. Two lines of code changed places.",
        )
        before = self._balance(vault)
        _, result, _ = self._attack_vault(vault)
        left = self._balance(vault)
        held = not result["ok"] and left == before
        self._say(
            "Mallory runs the same attack",
            f"The second withdrawal fails with \"{result['error']}\", so the whole transaction is undone. "
            f"The vault still holds {money(left)}."
            if held
            else f"The vault now holds {money(left)}.",
            "blocked" if held else "breached",
        )
        if held:
            return "safe", "The same attack fails", "Mallory lost only the transaction fee. No customer lost anything."
        return "breached", "The vault was robbed again", "The fix did not work."

    # --- attacks on the ledger ---------------------------------------------

    def tamper(self):
        self._fund("Alice", 1_000)
        payment = self._send(self._payment("Alice", "Mallory", 100))
        self._mine(2)
        before = self._balance("Mallory")
        blocks = self._chain()
        position = next(i for i, b in enumerate(blocks) if payment in b.transactions)
        self._say(
            "Alice pays Mallory 1.00 SLC",
            f"It is confirmed in block {position}. Mallory copies the ledger and changes the amount to 5,000.00 SLC.",
        )

        # 1. Just change the amount.
        target = blocks[position]
        edited = tuple(replace(tx, amount=500_000) if tx == payment else tx for tx in target.transactions)
        blocks[position] = replace(target, transactions=edited)
        accepted = self._attempt("Submit the edited ledger", lambda: self._submit_chain(blocks))

        # 2. Also fix the Merkle root, which changes the block's hash.
        blocks[position] = replace(blocks[position], merkle_root=blocks[position].compute_merkle_root())
        accepted |= self._attempt("Recalculate the Merkle root too", lambda: self._submit_chain(blocks))

        # 3. Also redo the proof of work for that block.
        blocks[position] = mine(blocks[position])
        accepted |= self._attempt("Mine the edited block again", lambda: self._submit_chain(blocks))

        # 4. Also redo every later block, plus one more to have the most work.
        for i in range(position + 1, len(blocks)):
            blocks[i] = mine(replace(blocks[i], previous_hash=blocks[i - 1].hash))
        blocks.append(self._secret_block(blocks[-1]))
        accepted |= self._attempt("Mine every later block again as well", lambda: self._submit_chain(blocks))

        after = self._balance("Mallory")
        self._say("Check Mallory's balance", f"Before: {money(before)}. After: {money(after)}.")
        if accepted or after != before:
            return "breached", "History was changed", "A bank accepted an edited payment."
        return "safe", "History cannot be edited", "Each layer caught what the one before it could not."

    def forge(self):
        self._fund("Alice", 20_100)
        before = self._balance("Alice")
        genuine = self._payment("Alice", "Bob", 100)  # signed, but not sent yet
        mallory = self.wallets["Mallory"]
        stolen = replace(genuine, recipient=mallory.address, amount=20_000)

        self._say("Mallory wants Alice's money", "Mallory knows Alice's address and public key, but not the private key.")
        own_key = mallory.sign(replace(stolen, public_key=mallory.public_key))
        accepted = self._attempt("Sign with Mallory's own key", lambda: self._send(own_key))
        alices_key = mallory.sign(stolen)
        accepted |= self._attempt("Claim Alice's public key, sign with Mallory's", lambda: self._send(alices_key))
        accepted |= self._attempt("Intercept a real payment and change the recipient", lambda: self._send(stolen))

        self._settle()
        after = self._balance("Alice")
        self._say("Check Alice's balance", f"Before: {money(before)}. After: {money(after)}.")
        if accepted or after != before:
            return "breached", "Alice was robbed", "A bank accepted a forged payment."
        return "safe", "Signatures cannot be forged", "Only the private key can move Alice's money."

    def replay(self):
        self._fund("Alice", 2_000)
        payment = self._send(self._payment("Alice", "Mallory", 1_000))
        self._mine()
        paid_once = self._balance("Mallory")
        self._say("Alice pays Mallory 10.00 SLC", "Mallory recorded the signed message and sends it again.")
        accepted = False
        for bank, node in zip(BANKS, self.public):
            accepted |= self._attempt(f"Resend the same payment to {bank}", lambda: self._send(payment, node))
        renumbered = replace(payment, nonce=payment.nonce + 1)
        accepted |= self._attempt("Change the payment number and resend", lambda: self._send(renumbered))
        self._settle()
        after = self._balance("Mallory")
        self._say("Check Mallory's balance", f"After one payment: {money(paid_once)}. After the replays: {money(after)}.")
        if accepted or after != paid_once:
            return "breached", "Alice paid twice", "A bank accepted the same payment again."
        return "safe", "Every payment works once", "Each one carries a number that the banks accept only one time."

    def double_spend(self):
        self._fund("Mallory", 2_000 + FEE)
        to_bob = self._payment("Mallory", "Bob", 2_000)
        to_carol = self._payment("Mallory", "Carol", 2_000)
        self._say(
            "Mallory signs the same 20.00 SLC twice",
            f"One payment goes to Bob, the other to Carol. Both use payment number {to_bob.nonce}.",
        )

        # A dishonest miner puts both payments in one block.
        crooked = self._secret_block(self._chain()[-1], [to_bob, to_carol])
        both = self._attempt("Mine a block with both payments", lambda: self.public[0].post("/blocks", crooked.to_dict()))

        # Race: give the payments to different banks at the same moment.
        def post(node, tx):
            try:
                self._send(tx, node)
                return "accepted"
            except ValidationError:
                return "refused"

        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(post, self.public[0], to_bob)
            second = pool.submit(post, self.public[1], to_carol)
        self._say(
            "Send them to two banks at the same moment",
            f"Bank A, payment to Bob: {first.result()}. Bank B, payment to Carol: {second.result()}.",
        )

        self._settle()
        chain = self._chain()
        confirmed = [n for n, tx in (("Bob", to_bob), ("Carol", to_carol)) if any(tx in b.transactions for b in chain)]
        safe = len(confirmed) == 1 and self._in_agreement() and not both
        self._say(
            "Mine, then compare all banks",
            f"Confirmed: {len(confirmed)} (to {' and '.join(confirmed) or 'nobody'}). "
            f"All banks agree: {'yes' if self._in_agreement() else 'no'}.",
            "blocked" if safe else "breached",
        )
        if safe:
            return "safe", "The money was spent once", "Once one payment was confirmed, every bank dropped the other."
        return "breached", "The money was spent twice", "Both payments were accepted."

    # --- attacks on consensus ----------------------------------------------

    def _rewrite_history(self, confirmations: int):
        """Pay Bob, wait, then publish a longer secret chain without the payment."""
        self._fund("Mallory", 5_000 + FEE)
        fork = self._chain()
        to_bob = self._payment("Mallory", "Bob", 5_000)
        refund = self._payment("Mallory", SECOND_WALLET, 5_000, nonce=to_bob.nonce)
        bob_before = self._balance("Bob")

        self._send(to_bob)
        self._mine(confirmations)
        bob_paid = self._balance("Bob")
        self._say(
            "Mallory buys something from Bob for 50.00 SLC",
            f"Bob waits for {confirmations} confirmation{'s' if confirmations > 1 else ''}, sees the money, "
            "and hands over the goods.",
        )

        secret = [*fork]
        while len(secret) < len(fork) + confirmations + 1:
            secret.append(self._secret_block(secret[-1], [refund] if len(secret) == len(fork) else []))
            self.job.secret_chain = [describe_block(b) for b in secret[len(fork) :]]
            time.sleep(min(self.pace, 0.6))
        self._say(
            "Mallory has been mining another history in secret",
            f"{confirmations + 1} blocks that start before the purchase. In them, the 50.00 SLC went to Mallory's "
            "second wallet. Out-mining everyone like this takes most of the network's computing power.",
        )

        accepted = self._attempt("Publish the longer secret chain", lambda: self._submit_chain(secret))
        self.job.secret_chain = []
        self._wait_until(self._in_agreement, "the banks to agree")
        balances = [self._balance("Bob", node) for node in self.public]
        lost = any(balance < bob_paid for balance in balances)
        self._say(
            "Check Bob's balance at every bank",
            f"Before the sale: {money(bob_before)}. After it: {money(bob_paid)}. "
            f"Now: {', '.join(money(b) for b in balances)}.",
            "breached" if lost else "blocked",
        )
        if accepted or lost:
            return "breached", "Bob's payment was erased", "Every bank switched to the longer chain, as the rules say."
        return (
            "safe",
            "Bob's payment is final",
            f"Banks refuse to undo blocks with {confirmations} confirmations, however long the other chain is.",
        )

    def majority(self):
        return self._rewrite_history(confirmations=1)

    def majority_final(self):
        return self._rewrite_history(confirmations=self.genesis.finality_depth)

    def split(self):
        self._fund("Alice", 5_000)
        self._fund("Carol", 5_000)
        self.staff[2].post("/connection", {"connected": False})
        try:
            self._say("Bank C loses its connection", "It keeps working, but the other banks cannot hear it.")
            self._send(self._payment("Alice", "Bob", 2_500), self.public[0])
            for node in self.staff[:2]:
                node.post("/mine")
                self._wait_until(lambda: self._in_agreement(self.staff[:2]), "Banks A and B to agree")
            carols = self._send(self._payment("Carol", "Bob", 1_500), self.public[2])
            self.staff[2].post("/mine")
            heights = [node.get("/status")["height"] for node in self.staff]
            self._say(
                "Both sides keep mining",
                f"There are now two versions of the ledger. Banks A and B are at block {heights[0]}, "
                f"Bank C is at block {heights[2]} with a different history.",
            )
            time.sleep(self.pace)
        finally:
            self.staff[2].post("/connection", {"connected": True})
        self._wait_until(self._in_agreement, "the banks to agree")
        self._say(
            "The connection returns",
            "Bank C sees that the other chain has more work, drops its own block and adopts the other version.",
        )
        self._wait_until(
            lambda: any(node.get("/status")["pending"] for node in self.staff), "Carol's payment to return to the queue"
        )
        self._settle()
        kept = any(carols in block.transactions for block in self._chain())
        self._say(
            "Was Carol's payment lost?",
            "No. It went back into the queue and is now confirmed at every bank." if kept else "Yes, it is missing.",
            "blocked" if kept else "breached",
        )
        if kept:
            return "safe", "The network healed itself", "Nobody had to decide which version was right."
        return "breached", "A payment was lost", "The network agreed again, but Carol's payment is missing."


@dataclass(frozen=True)
class Scenario:
    group: str
    title: str
    text: str
    stage: str  # the view that shows it best
    action: object


SCENARIOS = {
    "forge": Scenario("Payment attacks", "Forge a payment", "Spend without the key.", "network", Lab.forge),
    "replay": Scenario("Payment attacks", "Replay a payment", "Send it a second time.", "network", Lab.replay),
    "double_spend": Scenario(
        "Payment attacks", "Double spend", "Use the same money twice.", "network", Lab.double_spend
    ),
    "tamper": Scenario("Payment attacks", "Edit history", "Change an old payment.", "network", Lab.tamper),
    "majority": Scenario("Network attacks", "51% attack", "Erase a confirmed payment.", "network", Lab.majority),
    "majority_final": Scenario(
        "Network attacks", "51% against finality", "After 6 confirmations.", "network", Lab.majority_final
    ),
    "split": Scenario("Network attacks", "Cut the network", "Two ledgers, then one.", "network", Lab.split),
    "heist": Scenario("Extra: a contract bug", "Rob the vault", "Repeat the 2016 DAO hack.", "contract", Lab.heist),
    "launder": Scenario("Extra: a contract bug", "Follow the money", "Launder the loot, then trace it.", "trail", Lab.launder),
    "patched": Scenario("Extra: a contract bug", "Patch and retry", "Fix two lines of code.", "contract", Lab.patched),
}


def catch_up_probability(attacker_share: float, confirmations: int) -> float:
    """Chance that an attacker rewrites a payment, from the Bitcoin paper (section 11).

    It assumes no finality rule, so it shows why one is useful.
    """
    q, p = attacker_share, 1 - attacker_share
    if q >= p:
        return 1.0
    expected = confirmations * q / p
    honest_wins = 0.0
    poisson = math.exp(-expected)
    for k in range(confirmations + 1):
        if k:
            poisson *= expected / k
        honest_wins += poisson * (1 - (q / p) ** (confirmations - k))
    return min(1.0, max(0.0, 1 - honest_wins))
