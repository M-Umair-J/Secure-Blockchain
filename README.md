# Secure Blockchain

A blockchain for bank payments, built from scratch in Python and tested live against well-known attacks.
Information Security semester project on blockchain for financial purposes.

1. **Build it.** Three banks each run their own node, keep their own copy of the ledger and check every payment.
2. **Use it.** Visitors scan a QR code, get a wallet with 100 play coins on their phone and pay each other.
3. **Attack it.** Forged payments, replays, double spending, tampering, a 51% attack and a network split.
4. **Defend it.** The control room shows live what stopped each attack, and where the protection has limits.

## Run it on your computer

You need Python 3.11 or newer. On Windows, double-click one of these:

- `start_demo.bat` runs the demo on this computer.
- `start_demo_phones.bat` also lets phones on the same Wi-Fi or hotspot join. Windows may ask you to allow
  Python through the firewall.

On any system:

```
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip
.venv/bin/python run_demo.py                     # Windows: .venv\Scripts\python
```

The browser opens the control room (`/room`) and you are logged in as operator. Visitors use the
home page (`/`). Useful options: `--reset` starts a
new ledger, `--lan` lets phones join, `--pace 3` gives you more time to talk between steps.

The running demo needs about 250 MB of memory.

## Put it on a server

See [DEPLOYMENT.md](DEPLOYMENT.md) for GitHub Codespaces, Docker Compose on your own server, and Render.

## How it works

```
 Visitors' browsers and phones
            │ HTTPS
            ▼
   Dashboard: wallets, operator login, security monitoring
            │ signed transactions only, never a private key
   ┌────────┼────────┐
   ▼        ▼        ▼
 Bank A ◄► Bank B ◄► Bank C      each one checks every payment, block and contract itself
```

1. A wallet signs a transaction: a payment, a new contract, or a contract call.
2. A bank checks it and passes it on to the others.
3. A bank collects waiting transactions into a block and searches for a nonce that gives the
   block's hash 17 leading zero bits (proof of work).
4. The others check the block, run its contracts themselves, and add it to their own copy.
5. If two versions of the ledger exist, banks keep the valid one with the most work. They never
   undo a block with 6 or more confirmations.

| File in `secure_blockchain/` | Contents |
|---|---|
| `crypto.py` | Hashing, signatures, addresses, Merkle trees |
| `transaction.py`, `block.py` | Transactions, wallets, blocks, mining |
| `ledger.py` | Consensus rules, balances, finality |
| `vm.py` | The smart contract virtual machine |
| `contracts.py` | The vulnerable vault, the patched vault and the exploit |
| `node.py` | A bank's node: API, gossip, syncing, storage |
| `monitor.py` | Finds contract hacks and traces stolen money |
| `scenarios.py` | All attacks |
| `service.py`, `dashboard.py` | Control room, login, phone wallets |
| `network.py`, `__main__.py` | Network setup, encrypted key storage, command line |

## Attacks

| Attack | Result | Why |
|---|---|---|
| Forge a payment | Blocked | Addresses are hashes of public keys, and ECDSA signatures |
| Replay a payment | Blocked | Each payment number works only once |
| Double spend | Blocked | Both payments carry the same number, and it works only once |
| Edit history | Blocked | Merkle root, then proof of work, then hash links, then signature |
| 51% attack, 1 confirmation | **Succeeds** | The chain with the most work wins. This is a limit of proof of work |
| 51% attack, 6 confirmations | Blocked | Finality rule |
| Cut the network | Heals | The side with less work gives way, and its payments return to the queue |

The attacks use the same public API as everyone else. The verdicts come from the banks' answers and
the balances afterwards.

## Extra: a bug in a contract

The blockchain can also run small programs (smart contracts). This extra repeats the bug behind the
2016 DAO hack on Ethereum. The fault is in the contract, not in the blockchain.

The vault pays first and updates its records afterwards:

```python
def withdraw():
    amount = balances[caller]
    require(amount > 0, "Nothing to withdraw")
    send(caller, amount)      # the receiver's code runs here...
    balances[caller] = 0      # ...before this line
```

Sending money to a contract runs that contract's code. Mallory's contract uses that moment to ask
for the same withdrawal again, and again, until the vault is empty. Swapping the last two lines
fixes it.

The language looks like Python, but Python never executes it. The virtual machine parses the code,
allows only a short list of constructs, and interprets it step by step. Each step costs gas, so
endless loops stop. A contract that fails is rolled back completely.

| Attack | Result | Why |
|---|---|---|
| Rob the vault | **Succeeds** | Every rule of the ledger was followed. The bug is in the contract |
| Rob the patched vault | Blocked | The balance is already zero when the second request arrives |

## Security of the application itself

- Private keys are encrypted on disk (scrypt and AES) when a keystore password is set, which the
  Docker setup requires. Only the dashboard reads them.
- Banks recognise each other by a shared secret token. Mining and disconnecting need it too.
- Operator actions need a login. Login, joining and phone payments are rate limited.
- Strict content security policy, `HttpOnly` and `SameSite` cookies, JSON-only requests against CSRF.
- Containers run without root rights and with a read-only file system. The banks are on an internal
  network that cannot be reached from outside.
- Money is counted in whole cents, so nothing is lost to rounding. Miners cannot choose their own
  reward, because every bank calculates it.
- SHA-256, ECDSA, scrypt and AES come from established libraries.

## Limits

This is a teaching project. Do not use it for real money.

- In the 51% demo the honest banks do not mine while the attacker does. That stands in for an
  attacker who is faster than everyone else. Difficulty is fixed and low so that mining is quick.
- Phone wallets are custodial: the server holds the keys, as an exchange does.
- All payments are public, including the names visitors choose.
- Tracing uses the proportional ("haircut") method. Real investigators combine several methods
  with information from outside the ledger.
- If the network is split for 6 or more blocks, finality stops the two sides from merging without
  manual help.

## Tests

```
pip install -r requirements-dev.txt
python -m pytest
```

They cover the ledger rules, the contract language, every scenario against three real node
processes, and the website.

## References

- S. Nakamoto, *Bitcoin: A Peer-to-Peer Electronic Cash System*, 2008. Section 11 is the source of
  the table of confirmation risks.
- N. Atzei, M. Bartoletti, T. Cimoli, *A Survey of Attacks on Ethereum Smart Contracts*, 2017.
- D. Yaga et al., *Blockchain Technology Overview*, NISTIR 8202, 2018.
