# Secure Blockchain: understanding notes

Read sections 1 to 5 to understand the project. Use section 6 to run the demo, section 7 to prepare
for questions, and section 9 to see what is left.

1. [The project in one minute](#1-the-project-in-one-minute)
2. [The basics you need](#2-the-basics-you-need)
3. [What happens when Alice pays Bob](#3-what-happens-when-alice-pays-bob)
4. [What we built](#4-what-we-built)
5. [The ten demonstrations](#5-the-ten-demonstrations)
6. [Running the demo](#6-running-the-demo)
7. [Questions you may be asked](#7-questions-you-may-be-asked)
8. [What is done](#8-what-is-done)
9. [To do](#9-to-do)

---

## 1. The project in one minute

**Topic:** blockchain for financial purposes.

**What it is:** three banks that share one record of payments (a ledger) without any of them being in
charge. Each bank keeps a full copy and checks everything itself. We wrote the blockchain ourselves
in Python.

**Our goal:** build a blockchain for financial payments, show that it works by letting the audience use it
on their phones, attack it with six well-known attacks, and show what defends it.

**The main message:**

> We built a blockchain for payments and tested it with six well-known attacks. Five fail, and the 51%
> attack fails once a payment is 6 blocks deep.

The vault, the stolen money trail and the fix are an extra about a bug in a program. They are not part of
the talk.

**How it connects to information security:**

| Security goal | Where the project shows it |
|---|---|
| Integrity (data cannot be changed unnoticed) | "Edit history" fails |
| Authentication (proof of who sent it) | "Forge a payment" fails |
| Non-repudiation (the sender cannot deny it) | Every payment is signed and has a receipt |
| Availability (it keeps working) | "Cut the network": both sides keep working and then reunite |
| Confidentiality (secrets stay secret) | Only private keys are secret. Payments are public **on purpose** |
| Defence in depth | "Edit history": four layers catch it |
| Monitoring and forensics | The security alerts in the control room |

---

## 2. The basics you need

**Ledger.** A list of payments. Balances are worked out from it.

**Hash (SHA-256).** A fingerprint of data. The same input always gives the same fingerprint, and any
small change gives a completely different one. You cannot go backwards from fingerprint to data.

**Block.** A group of payments plus the hash of the block before it.

**Blockchain.** Blocks linked by those hashes. If you change an old block, its hash changes and the
next block no longer points to it.

**Merkle root.** One hash that stands for all payments in a block. It also lets you prove that one
payment is in the block without showing the others. That proof is our "receipt".

**Private and public key.** The private key signs, and the public key lets anyone check the signature.
Whoever has the private key controls the money. Your **address** is made from your public key.

**Digital signature (ECDSA).** Proves that the owner of the private key approved exactly this payment.
Change the amount or the receiver and the signature no longer fits.

**Node.** A computer that keeps a copy of the ledger and checks everything. Here, each bank is a node.

**Mining, or proof of work.** To add a block, a bank must find a number that makes the block's hash
start with 17 zero bits. That takes about 131,000 tries on average, but checking it takes one. So
blocks are costly to make and cheap to check, which makes rewriting history expensive.

**Consensus.** How the banks agree. If two versions exist, they keep the valid one with the most work.

**Confirmations.** How many blocks deep a payment is. Its own block counts as 1.

**Finality.** Our rule that a block with 6 confirmations can never be undone.

**Payment number (nonce).** Each account numbers its payments 0, 1, 2 and so on. Each number works once.
(The number miners search for is also called a nonce. They are two different things.)

**Smart contract.** A program stored on the blockchain that can hold and send money. Nobody can stop it
or quietly change it, so its bugs are public and permanent too.

**Gas.** A limit on how many steps a contract may run, so that an endless loop stops.

**Reentrancy.** The bug in our heist. A contract is called again before it has finished the first call.

---

## 3. What happens when Alice pays Bob

1. Alice's wallet writes the payment: from, to, amount, fee and payment number.
2. The wallet **signs** it with Alice's private key.
3. It goes to one bank. The bank checks the address, the signature, the payment number and the balance.
4. The bank passes it on to the other two, and they check it as well.
5. A bank puts waiting payments into a **block** and **mines** it.
6. The other banks check the whole block themselves and add it to their own copy.
7. The payment has 1 confirmation. Each new block adds one, and at 6 it is final.

The mining bank earns a reward of 50 SLC plus the fees. Every bank calculates that amount itself, so
a miner cannot claim more. **SLC** is our made-up coin.

---

## 4. What we built

```
 Browsers and phones
        │
        ▼
   Dashboard  (control room, wallets, login, alerts)
        │  signed payments
   ┌────┼────┐
   ▼    ▼    ▼
 Bank A ◄► Bank B ◄► Bank C     separate programs, each with its own ledger
```

| Part | In plain words | File in `secure_blockchain/` |
|---|---|---|
| Cryptography | Hashes, signatures, addresses, Merkle trees | `crypto.py` |
| Payments and blocks | What they contain, and mining | `transaction.py`, `block.py` |
| Rules | What makes a payment or block valid, and finality | `ledger.py` |
| Contract machine | Runs smart contracts safely, with gas limits | `vm.py` |
| Vaults and exploit | The code of the robbery and of the fix | `contracts.py` |
| Bank node | Talks to the other banks and saves the ledger | `node.py` |
| Security monitoring | Detects the hack and traces the money | `monitor.py` |
| Demonstrations | All ten scenarios | `scenarios.py` |
| Control room | Website, login, phone wallets | `service.py`, `dashboard.py`, `static/` |

**What is our own and what is not.** The blockchain rules, the contract machine, the attacks and the
monitoring are written for this project. The basic cryptography (SHA-256, ECDSA, encryption) comes from
established libraries. That is the right choice: writing your own basic cryptography is a well-known
security mistake.

If you read only three files, read `contracts.py`, `ledger.py` and `scenarios.py`.

---

## 5. The ten demonstrations

Nothing is scripted to fail or succeed. The attacker sends real requests to the banks, and the result
comes from the banks' answers and the balances afterwards. **Mallory** is the attacker.

The amounts below are from a run on a new ledger.

### Extra: a bug in a contract

**1. Rob the vault: the attack succeeds**

- Alice, Bob and Carol put 2,000, 1,500 and 1,000 SLC into a shared vault. Total: 4,500.
- Mallory deposits 500 and withdraws *once*. The vault pays out **10 times** and is empty.
- Mallory has stolen **4,500 SLC in one transaction**.
- If phones have joined, the vault first opens for them for up to 25 seconds. Everyone can put 50 SLC in.
  Mallory then takes that too, and the phones turn red. The total depends on how many people joined.

The reason is the order of two lines:

```python
send(caller, amount)      # 1. pays first. This runs the receiver's code...
balances[caller] = 0      # 2. ...which asks again before this line is reached
```

Think of a cash machine that hands out the money first and updates your balance afterwards. If you can
press the button again in between, it still sees your old balance.

This is the kind of bug behind the 2016 DAO hack on Ethereum. No signature was forged and no rule of
the blockchain was broken. **The blockchain did its job. The program was wrong.**

**2. Follow the money: the thief is traced**

- Mallory splits the loot over 6 mule accounts, merges it into 2 shell companies and sends it to an
  exchange. This is classic money laundering.
- The monitoring links **11 accounts and 15 money flows** to the theft and finds **3,148.89 SLC** of it
  at the exchange, where it could be frozen.
- Method ("haircut"): if 80% of an account's money is stolen, 80% of every payment from it counts as
  stolen.

Lesson: a public ledger is hard to hide on.

**3. Patch and retry: the attack is blocked**

- The two lines change places: first set the balance to zero, then pay.
- The second request fails with "Nothing to withdraw", and the whole transaction is undone. The vault
  keeps its money. Phones can join in here too. They turn green, and people can take their coins out again.

The general rule is called **checks, effects, interactions**: check, update your own records, and only
then deal with the outside world.

### Attacks on the network

**4. 51% attack: the attack succeeds**

- Mallory buys something from Bob for 50 SLC. Bob waits for 1 confirmation and hands over the goods.
- Meanwhile Mallory has mined a longer chain in secret, where that money went to Mallory's second wallet.
- When it is published, every bank switches to it, because it has more work. Bob's payment is gone.

This is a real limit of proof of work. Whoever has most of the computing power can undo recent payments.

**5. 51% against finality: blocked**

- The same attack, but Bob waits for 6 confirmations. The banks refuse to undo final blocks.

**6. Cut the network: it heals**

- Bank C loses its connection, and for a while there are two versions of the ledger.
- When it returns, Bank C sees more work on the other side and switches over.
- Carol's payment on the dropped side is not lost. It goes back into the queue and is confirmed.

### Attacks on payments

**7. Double spend: blocked.** Mallory signs the same 20 SLC for Bob and for Carol. Both payments have
the same payment number, so only one can be confirmed.

**8. Edit history: blocked.** Mallory changes an old payment from 1 to 5,000 SLC and keeps repairing the
evidence. Each repair is caught by the next layer:

| Mallory does this | It is caught by |
|---|---|
| Changes the amount | Merkle root |
| Recalculates the Merkle root | Proof of work |
| Mines that block again | Link from the next block |
| Mines all later blocks again | Alice's signature, which Mallory cannot make |

**9. Forge a payment: blocked.** Mallory tries to spend Alice's money without Alice's private key, in
three ways. The key or the signature does not fit.

**10. Replay a payment: blocked.** Mallory sends Alice's old, genuine payment again. Its number has
already been used. Changing the number breaks the signature.

**Summary: two attacks succeed and eight end well.** The two that succeed are the most interesting part
of the presentation, because they show where a blockchain does *not* protect you.

---

## 6. Running the demo

Double-click `start_demo.bat`. The browser opens and you are logged in. To start with a new ledger:

```
start_demo.bat --reset
```

**Suggested order**

| Step | Click | Point to make |
|---|---|---|
| 1 | Network tab | Three banks, three copies, all in agreement |
| 2 | Join by phone | The audience pays each other, so it works |
| 3 | Forge a payment | The signature stops it |
| 4 | Replay a payment | Each payment number works once |
| 5 | Double spend | Only one of the two payments is confirmed |
| 6 | Edit history | Four layers of protection |
| 7 | 51% attack | Works on a payment that is one block deep |
| 8 | 51% against finality | Waiting for 6 blocks stops it |
| 9 | Cut the network, *if there is time* | The banks agree again by themselves |

**Useful to know**

- "Follow the money" only works after "Rob the vault".
- The **All 5 steps** button (the number varies) shows every step of a scenario again. In the Contract tab, **Play again** repeats the
  robbery step by step.
- Click a block to see its contents, then **Receipt** for proof that a payment is in it.
- The table in the Accounts tab shows how risky it is to accept a payment early. With 30% of the
  computing power, an attacker succeeds 62.8% of the time after 1 confirmation and 13.2% after 6.
- `start_demo_phones.bat` lets phones on the same Wi-Fi or hotspot join with a QR code. Each gets 100 play coins.
- `--pace 3` slows the scenarios down, so that you have more time to talk.

---

## 7. Questions you may be asked

**Why use a blockchain and not a normal database?**
With a database, someone owns it and can change it. Here the banks do not need to trust each other or a
central party. If everybody trusts one company, a database is simpler and faster.

**Did you write it yourselves or use a framework?**
No blockchain framework. The rules, mining, networking between banks and contract machine are in the
repository. Standard libraries provide the basic cryptography and the web server.

**If blockchain is secure, how was the vault robbed?**
The blockchain ran the contract exactly as it was written. The contract had a bug. Secure
infrastructure does not make insecure code secure.

**Can the stolen money be taken back?**
Not by the blockchain, since nobody can reverse a final payment. An exchange can freeze the money if it
is traced in time. After the DAO hack, most of the Ethereum community agreed to change the rules to
return the money. Those who disagreed stayed on the old chain, now called Ethereum Classic.

**Why did you make 6 confirmations final?**
Bitcoin users often wait for 6. Our banks enforce it as a rule. The price is that if the network is
split for 6 blocks or more, the two sides cannot merge without manual help.

**Is the 51% attack real or staged?**
The secret chain is really mined, and the banks really choose it by their normal rules. What we simplify
is the race: the other banks do not mine meanwhile, which stands in for an attacker with more power.

**Does proof of work waste energy?**
In large public networks it uses a lot. Ours is set very low. Known banks could use a voting method
instead. We chose proof of work because it shows clearly what rewriting history costs.

**Are payments private?**
No. Everyone can see addresses and amounts. That is what makes tracing possible, and it is also a real
drawback for banks.

**Where are the private keys?**
The dashboard holds them for this demo, as an exchange does for its customers. They can be encrypted
with a password, and the Docker setup requires that. The banks never receive them.

**What if someone steals a private key?**
Then they can spend the money, and the blockchain cannot tell the difference. Protecting keys matters
as much as the blockchain itself.

**How do you know it works?**
There are 128 automatic tests. They run on every push to GitHub, on Linux and Windows, and a separate
check starts the whole system in Docker.

**Could a real bank use this?**
No, it is a teaching project. It would need an independent security audit, better key storage, privacy,
much higher speed and legal compliance.

---

## 8. What is done

- [x] Blockchain with three independent banks
- [x] Smart contracts, with our own machine to run them
- [x] Ten live demonstrations
- [x] Control room with network map, contract view, money trail, accounts and security alerts
- [x] Phone wallets with a QR code
- [x] Security of the app itself: login, rate limits, optional key encryption, protected web pages
- [x] Public home page with live numbers, and a vault that the audience can put coins in
- [x] 128 automatic tests, passing on Windows and Linux
- [x] Docker setup, started successfully on GitHub's computers
- [x] Files ready for putting it online ([DEPLOYMENT.md](DEPLOYMENT.md))
- [x] Private GitHub repository

---

## 9. To do

**Before the presentation**

- [x] **Make the slides.** They and the study guide are in `presentation/`.
- [ ] **Put your group's names** on the first slide and decide who presents which part.
- [x] **Put it online.** It runs on GitHub Codespaces with a public link. Steps are in
      [DEPLOYMENT.md](DEPLOYMENT.md).
- [ ] **On presentation day:** start the codespace about 10 minutes early, log in as operator, and open
      the link on a phone to check it.
- [ ] **Add your friend** on GitHub: Settings → Collaborators → Add people.
- [ ] **Go over the basics** in sections 2 and 7 until you can explain them without reading.

**Test**

- [ ] Run the vault robbery once with two or three real phones.
- [ ] Try it on the university Wi-Fi. Many such networks stop phones from reaching a laptop. If so, use
      a hotspot or the online version.
- [ ] Try it on the projector and check that the text can be read from the back.
- [ ] Run the demo on your friend's laptop too, as a backup.

**Last steps**

- [ ] Record a video of the demo in case something fails on the day.
- [ ] Practise the whole presentation with a timer at least twice.
- [ ] Free some space on drive C: of the demo laptop. It was almost full.
- [ ] On the day, start with `start_demo.bat --reset`.
