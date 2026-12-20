"""The web application: control room, operator login, and phone wallets.

Anyone who can open the page may watch and join with a phone. Everything that
changes the network needs the operator's login.
"""

import functools
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from decimal import Decimal
from io import BytesIO

import segno
from flask import Flask, jsonify, request, send_file, session

from . import contracts, crypto
from .client import NodeOffline
from .errors import ValidationError
from .network import BANKS, lan_address
from .scenarios import SCENARIOS, ScenarioError, catch_up_probability
from .service import Service
from .transaction import MAX_AMOUNT, Transaction

RISK_SHARES = (10, 20, 30, 40, 51)
CONTENT_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def parse_money(text, what: str) -> int:
    try:
        cents = Decimal(str(text).strip()) * 100
    except ArithmeticError:
        raise ValidationError("bad_amount", f"{what} is not a number") from None
    if not cents.is_finite() or not 0 <= cents <= MAX_AMOUNT or cents != cents.to_integral_value():
        raise ValidationError("bad_amount", f"{what} must be a positive number with at most two decimals")
    return int(cents)


class RateLimiter:
    """At most `limit` actions per `seconds` for each key."""

    def __init__(self, limit: int, seconds: float):
        self.limit, self.seconds = limit, seconds
        self._times: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._times) > 10_000:  # forget visitors who have not been back
                self._times = defaultdict(
                    deque, {k: t for k, t in self._times.items() if t and now - t[-1] < self.seconds}
                )
            times = self._times[key]
            while times and now - times[0] > self.seconds:
                times.popleft()
            if len(times) >= self.limit:
                raise TooManyRequests()
            times.append(now)


class TooManyRequests(Exception):
    pass


def create_app(
    service: Service,
    password: str,
    public_url: str | None = None,
    trust_proxy: bool = False,
    lan_port: int | None = None,  # set when phones on the same network may join
) -> Flask:
    app = Flask(__name__, static_folder="static", static_url_path="/static")
    app.json.sort_keys = False
    app.config.update(
        SECRET_KEY=secrets.token_bytes(32),  # new on every start, which also ends old sessions
        SESSION_COOKIE_NAME="secure_blockchain",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=bool(public_url and public_url.startswith("https://")),
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    if trust_proxy:
        from werkzeug.middleware.proxy_fix import ProxyFix

        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    logins = RateLimiter(10, 60)
    joins = RateLimiter(300, 600)  # a whole classroom may share one address
    payments = RateLimiter(12, 60)

    def operator_only(view):
        @functools.wraps(view)
        def guarded(*args, **kwargs):
            if not session.get("operator"):
                return jsonify(code="login", message="Log in as operator first"), 401
            return view(*args, **kwargs)

        return guarded

    def body() -> dict:
        data = request.get_json()
        if not isinstance(data, dict):
            raise ValidationError("malformed", "Expected a JSON object")
        return data

    def bank(index) -> int:
        if type(index) is not int or not 0 <= index < len(BANKS):
            raise ValidationError("malformed", "Unknown bank")
        return index

    def wallet_token() -> str:
        return request.headers.get("X-Wallet", "")

    # --- protection --------------------------------------------------------

    @app.before_request
    def require_json():
        if request.path.startswith("/api/"):
            service.last_visit = time.monotonic()
        if request.method == "POST" and not request.is_json:
            raise ValidationError("malformed", "Requests must be JSON")

    @app.after_request
    def security_headers(response):
        response.headers["Content-Security-Policy"] = CONTENT_POLICY
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        if app.config["SESSION_COOKIE_SECURE"]:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.errorhandler(ValidationError)
    def rejected(error):
        return jsonify(code=error.code, message=error.message), 400

    @app.errorhandler(ScenarioError)
    def failed(error):
        return jsonify(code="failed", message=str(error)), 409

    @app.errorhandler(TooManyRequests)
    def slow_down(_error):
        return jsonify(code="slow_down", message="Too many requests. Wait a minute and try again."), 429

    @app.errorhandler(NodeOffline)
    def offline(_error):
        return jsonify(code="offline", message="The bank did not answer."), 503

    # --- pages -------------------------------------------------------------

    @app.get("/")
    @app.get("/join")  # older QR codes
    def home():
        return app.send_static_file("home.html")

    @app.get("/room")
    def room():
        return app.send_static_file("room.html")

    @app.get("/health")
    def health():
        online = sum(node["online"] for node in service.snapshot.get("nodes", []))
        return jsonify(ok=online > 0, nodes_online=online), 200 if online else 503

    def join_url() -> str:
        if not public_url and lan_port:  # looked up every time, because the laptop may switch networks
            return f"http://{lan_address()}:{lan_port}"
        return (public_url or request.host_url).rstrip("/")

    def phones_can_join() -> bool:
        return "://127.0.0.1" not in join_url() and "://localhost" not in join_url()

    @app.get("/qr.svg")
    def qr():
        image = BytesIO()
        segno.make(join_url(), error="m").save(image, kind="svg", scale=8, border=2, dark="#10161d", light="#ffffff")
        image.seek(0)
        return send_file(image, mimetype="image/svg+xml")

    # --- watching ----------------------------------------------------------

    @app.get("/api/state")
    def state():
        snapshot = service.snapshot
        if request.args.get("version", type=int) == snapshot["version"]:
            return "", 204
        return jsonify(snapshot)

    @app.get("/api/stats")
    def stats():
        return jsonify(service.stats())

    @app.get("/api/setup")
    def setup():
        """Things that do not change while the page is open."""
        return jsonify(
            operator=bool(session.get("operator")),
            join_url=join_url(),
            phones_can_join=phones_can_join(),
            scenarios=[
                {"id": key, "group": s.group, "title": s.title, "text": s.text, "stage": s.stage}
                for key, s in SCENARIOS.items()
            ],
            contracts={"vulnerable": contracts.VULNERABLE_VAULT, "patched": contracts.PATCHED_VAULT},
            risk=[
                {"share": share, "chances": [catch_up_probability(share / 100, z) for z in range(1, 11)]}
                for share in RISK_SHARES
            ],
        )

    @app.get("/api/receipts/<txid>")
    def receipt(txid):
        found = service.public[service.connected_bank()].get(f"/receipts/{txid[:64]}")
        # Check the bank's answer here instead of believing it.
        tx = Transaction.from_dict(found["transaction"])
        tx.verify(service.genesis.chain_id)
        found["in_block"] = crypto.verify_merkle_proof(tx.leaf(), found["proof"], found["merkle_root"])
        found["final"] = found["confirmations"] >= service.genesis.finality_depth
        return jsonify(found)

    # --- operator ----------------------------------------------------------

    @app.post("/api/login")
    def login():
        logins.check(request.remote_addr or "")
        if not hmac.compare_digest(str(body().get("password", "")).encode(), password.encode()):
            return jsonify(code="login", message="Wrong password"), 401
        session.clear()
        session["operator"] = True
        return jsonify(ok=True)

    @app.post("/api/logout")
    def logout():
        session.clear()
        return jsonify(ok=True)

    @app.post("/api/scenarios/<name>")
    @operator_only
    def scenario(name):
        service.run_scenario(name)
        return jsonify(ok=True)

    @app.post("/api/pay")
    @operator_only
    def pay():
        data = body()
        wallets = service.keystore.wallets
        sender = wallets.get(str(data.get("from")))
        recipient = next((a["address"] for a in service.snapshot.get("accounts", []) if a["name"] == data.get("to")), None)
        if not sender or not recipient:
            raise ValidationError("bad_address", "Choose a sender and a recipient")
        amount, fee = parse_money(data.get("amount"), "Amount"), parse_money(data.get("fee"), "Fee")
        return jsonify(service.pay(sender, recipient, amount, fee, bank(data.get("bank"))))

    @app.post("/api/banks/<int:index>/mine")
    @operator_only
    def mine(index):
        if service.busy:
            raise ScenarioError("A scenario is running. Wait until it has finished.")
        return jsonify(service.staff[bank(index)].post("/mine"))

    @app.post("/api/banks/<int:index>/connection")
    @operator_only
    def connection(index):
        if service.busy:
            raise ScenarioError("A scenario is running. Wait until it has finished.")
        return jsonify(service.staff[bank(index)].post("/connection", {"connected": body().get("connected")}))

    @app.post("/api/settings")
    @operator_only
    def settings():
        data = body()
        for name in ("auto_mine", "joining_open"):
            if type(data.get(name)) is bool:
                setattr(service, name, data[name])
        return jsonify(ok=True)

    # --- phone wallets -----------------------------------------------------

    @app.post("/api/wallet/join")
    def join():
        joins.check(request.remote_addr or "")
        return jsonify(token=service.join(body().get("name", "")))

    @app.get("/api/wallet")
    def wallet():
        return jsonify(service.wallet_view(wallet_token()))

    @app.post("/api/wallet/pay")
    def wallet_pay():
        service.participant(wallet_token())  # unknown wallets must not fill the limiter
        payments.check(wallet_token())
        data = body()
        service.wallet_pay(wallet_token(), str(data.get("to")), parse_money(data.get("amount"), "Amount"))
        return jsonify(ok=True)

    @app.post("/api/wallet/vault/<action>")
    def wallet_vault(action):
        move = {"deposit": service.wallet_deposit, "withdraw": service.wallet_withdraw}.get(action)
        if not move:
            raise ValidationError("malformed", "Unknown action")
        service.participant(wallet_token())
        payments.check(wallet_token())
        move(wallet_token())
        return jsonify(ok=True)

    return app
