"""The smart contract virtual machine.

Contracts are written in a small language that looks like Python. The source is
parsed into a syntax tree, checked against a list of allowed constructs, and then
interpreted step by step. It is never handed to Python's own exec or eval, so a
contract can only touch its own storage and the functions listed in BUILTINS.

Every step costs gas. A contract that runs out of gas, fails a `require`, or hits
any other error is rolled back completely; the sender still pays the fee.
"""

import ast
import copy
import json
import sys
import warnings
from dataclasses import dataclass
from functools import lru_cache

from .crypto import is_address

GAS_LIMIT = 20_000
CALL_GAS = 100
MAX_CALL_DEPTH = 32
MAX_SOURCE = 4000
MAX_NESTING = 20
MAX_INTEGER = 2**128

BUILTINS = {"require": (1, 2), "send": (2, 2), "call": (2, 10), "balance": (1, 1)}
CONTEXT = ("caller", "value", "self")

ALLOWED = (
    ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.Assign, ast.AugAssign, ast.If, ast.While,
    ast.Return, ast.Expr, ast.Pass, ast.Constant, ast.Name, ast.Load, ast.Store, ast.Subscript, ast.Dict,
    ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod, ast.Compare, ast.Eq, ast.NotEq, ast.Lt,
    ast.LtE, ast.Gt, ast.GtE, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub, ast.Call,
)  # fmt: skip

# Contracts may call each other 32 levels deep, and each level uses many Python
# frames. The default limit of 1000 could stop a run before our own limit does.
sys.setrecursionlimit(max(sys.getrecursionlimit(), 6000))


class ContractError(Exception):
    """The contract failed. Everything it did is undone."""


# --- compiling -------------------------------------------------------------


@dataclass(frozen=True)
class Program:
    constants: dict
    storage: dict  # initial values: {} for a mapping, otherwise a number or text
    functions: dict


def _fail(node, message: str):
    raise ContractError(f"Line {getattr(node, 'lineno', 1)}: {message}")


def _check_tree(tree) -> None:
    level = [tree]
    for _ in range(MAX_NESTING):
        level = [child for node in level for child in ast.iter_child_nodes(node)]
        if not level:
            break
    else:
        raise ContractError("The code is nested too deeply")
    for node in ast.walk(tree):
        if not isinstance(node, ALLOWED):
            _fail(node, f"{type(node).__name__} is not allowed in contracts")
        if isinstance(node, ast.Constant):
            if type(node.value) not in (int, str, bool) or (type(node.value) is int and node.value > MAX_INTEGER):
                _fail(node, "only whole numbers, text, True and False are allowed")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in BUILTINS or node.keywords:
                _fail(node, f"only these functions exist: {', '.join(BUILTINS)}")
            fewest, most = BUILTINS[node.func.id]
            if not fewest <= len(node.args) <= most:
                _fail(node, f"wrong number of arguments for {node.func.id}")


@lru_cache(maxsize=128)
def compile_source(source: str) -> Program:
    if len(source) > MAX_SOURCE:
        raise ContractError(f"Contract source is longer than {MAX_SOURCE} characters")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise ContractError("The source code has a syntax error") from None
    _check_tree(tree)

    constants, storage, functions = {}, {}, {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            a = node.args
            if a.vararg or a.kwarg or a.kwonlyargs or a.posonlyargs or a.defaults or node.decorator_list:
                _fail(node, "functions can only have plain parameters")
            if any(isinstance(inner, (ast.FunctionDef, ast.Dict)) for part in node.body for inner in ast.walk(part)):
                _fail(node, "functions and mappings can only be declared at the top level")
            functions[node.name] = node
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if isinstance(node.value, ast.Dict) and not node.value.keys:
                storage[name] = {}
            elif isinstance(node.value, ast.Constant):
                (constants if name.isupper() else storage)[name] = node.value.value
            else:
                _fail(node, "state must start as {}, a number or text")
        elif not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):
            _fail(node, "only state and functions are allowed at the top level")
    if not functions:
        raise ContractError("A contract needs at least one function")
    for name in (*CONTEXT, *BUILTINS):
        if name in constants or name in storage:
            raise ContractError(f"The name '{name}' is reserved")
    return Program(constants, storage, functions)


# --- running ---------------------------------------------------------------


class _Return(Exception):
    def __init__(self, value):
        self.value = value


class Machine:
    """Runs one transaction. Contracts may call each other, or themselves."""

    def __init__(self, state):
        self.state = state
        self.gas = GAS_LIMIT
        self.trace: list[dict] = []
        self.active: list[str] = []  # contracts that have not finished yet

    def use_gas(self, amount: int) -> None:
        self.gas -= amount
        if self.gas < 0:
            raise ContractError("Out of gas")

    def move(self, sender: str, recipient: str, amount: int) -> None:
        if type(amount) is not int or amount < 0:
            raise ContractError("An amount must be a whole number and not negative")
        if not is_address(recipient):
            raise ContractError("Money can only be sent to an address")
        if self.state.balance(sender) < amount:
            raise ContractError("Not enough money to send")
        self.state.credit(sender, -amount)
        self.state.credit(recipient, amount)
        self.trace.append(
            {
                "type": "transfer",
                "depth": len(self.active),
                "from": sender,
                "to": recipient,
                "amount": amount,
                "left": self.state.balance(sender),
            }
        )

    def call(self, address: str, function: str, caller: str, value: int, args: list):
        self.use_gas(CALL_GAS)
        contract = self.state.contracts.get(address)
        if contract is None:
            raise ContractError("There is no contract at this address")
        program = compile_source(contract["source"])
        body = program.functions.get(function)
        if body is None:
            raise ContractError(f"The contract has no function '{function}'")
        names = [a.arg for a in body.args.args]
        if len(names) != len(args):
            raise ContractError(f"'{function}' needs {len(names)} arguments, got {len(args)}")
        if len(self.active) >= MAX_CALL_DEPTH:
            raise ContractError("Too many nested calls")
        self.trace.append(
            {
                "type": "call",
                "depth": len(self.active),
                "contract": address,
                "function": function,
                "caller": caller,
                "reentrant": address in self.active,
            }
        )
        self.active.append(address)
        try:
            if value:
                self.move(caller, address, value)
            frame = Frame(self, program, contract["storage"], address, caller, value, dict(zip(names, args)))
            frame.run(body.body)
            return 0
        except _Return as result:
            return result.value
        finally:
            self.active.pop()


class Frame:
    """One running function."""

    def __init__(self, machine, program, storage, address, caller, value, variables):
        self.machine = machine
        self.program = program
        self.storage = storage
        self.address = address
        self.context = {"caller": caller, "value": value, "self": address}
        self.variables = variables

    # --- statements ---

    def run(self, statements) -> None:
        for node in statements:
            self.machine.use_gas(1)
            if isinstance(node, ast.Assign):
                if len(node.targets) != 1:
                    _fail(node, "assign one name at a time")
                self.store(node.targets[0], self.eval(node.value))
            elif isinstance(node, ast.AugAssign):
                self.store(node.target, self.arithmetic(node, self.eval(node.target), self.eval(node.value)))
            elif isinstance(node, ast.If):
                self.run(node.body if self.eval(node.test) else node.orelse)
            elif isinstance(node, ast.While):
                while self.eval(node.test):
                    self.run(node.body)
            elif isinstance(node, ast.Return):
                raise _Return(self.eval(node.value) if node.value else 0)
            elif isinstance(node, ast.Expr):
                self.eval(node.value)

    def store(self, target, value) -> None:
        if isinstance(target, ast.Subscript):
            self.mapping(target)[self.key(target)] = value
        elif isinstance(target, ast.Name):
            name = target.id
            if name in self.context or name in self.program.constants or name in BUILTINS:
                _fail(target, f"'{name}' cannot be changed")
            if isinstance(self.program.storage.get(name), dict):
                _fail(target, f"'{name}' is a mapping, change one of its entries instead")
            (self.storage if name in self.program.storage else self.variables)[name] = value
        else:
            _fail(target, "cannot assign to this")

    # --- expressions ---

    def mapping(self, node) -> dict:
        if not isinstance(node.value, ast.Name) or not isinstance(self.storage.get(node.value.id), dict):
            _fail(node, "only mappings have entries")
        return self.storage[node.value.id]

    def key(self, node) -> str:
        return str(self.eval(node.slice))

    def eval(self, node):
        self.machine.use_gas(1)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            for scope in (self.context, self.variables, self.program.constants, self.storage):
                if node.id in scope and not isinstance(scope[node.id], dict):
                    return scope[node.id]
            _fail(node, f"'{node.id}' has no value")
        if isinstance(node, ast.Subscript):
            return self.mapping(node).get(self.key(node), 0)
        if isinstance(node, ast.BinOp):
            return self.arithmetic(node, self.eval(node.left), self.eval(node.right))
        if isinstance(node, ast.UnaryOp):
            value = self.eval(node.operand)
            return not value if isinstance(node.op, ast.Not) else self.number(node, -self.number(node, value))
        if isinstance(node, ast.BoolOp):
            stop_at = isinstance(node.op, ast.Or)
            for part in node.values:
                value = self.eval(part)
                if bool(value) == stop_at:
                    break
            return value
        if isinstance(node, ast.Compare):
            left = self.eval(node.left)
            for op, right_node in zip(node.ops, node.comparators):
                right = self.eval(right_node)
                if not self.compare(node, op, left, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.Call):
            return self.builtin(node, node.func.id, [self.eval(arg) for arg in node.args])
        _fail(node, "this expression is not allowed here")

    def number(self, node, value) -> int:
        if type(value) is not int:
            _fail(node, "expected a whole number")
        if abs(value) > MAX_INTEGER:
            _fail(node, "number is too large")
        return value

    def arithmetic(self, node, left, right) -> int:
        left, right = self.number(node, left), self.number(node, right)
        if isinstance(node.op, (ast.FloorDiv, ast.Mod)) and right == 0:
            _fail(node, "division by zero")
        operations = {
            ast.Add: lambda: left + right,
            ast.Sub: lambda: left - right,
            ast.Mult: lambda: left * right,
            ast.FloorDiv: lambda: left // right,
            ast.Mod: lambda: left % right,
        }
        return self.number(node, operations[type(node.op)]())

    def compare(self, node, op, left, right) -> bool:
        if isinstance(op, ast.Eq):
            return left == right
        if isinstance(op, ast.NotEq):
            return left != right
        left, right = self.number(node, left), self.number(node, right)
        return {ast.Lt: left < right, ast.LtE: left <= right, ast.Gt: left > right, ast.GtE: left >= right}[type(op)]

    def builtin(self, node, name: str, args: list):
        machine = self.machine
        if name == "require":
            if not args[0]:
                raise ContractError(str(args[1]) if len(args) > 1 else "A requirement was not met")
            return True
        if name == "balance":
            return machine.state.balance(str(args[0]))
        if name == "send":
            # Sending to a contract runs its code. This is what makes reentrancy
            # possible, exactly as on Ethereum.
            recipient, amount = args
            if recipient in machine.state.contracts:
                machine.call(recipient, "receive", self.address, amount, [])
            else:
                machine.move(self.address, recipient, amount)
            return True
        address, function, *rest = args  # call(contract, function, value, arguments...)
        value = rest[0] if rest else 0
        return machine.call(address, function, self.address, value, rest[1:])


def execute(state, tx) -> dict:
    """Run a transaction whose signature, nonce and fee are already dealt with."""
    machine = Machine(state)
    balances = dict(state.balances)
    contracts = copy.deepcopy(state.contracts)
    error = None
    try:
        if tx.action == "deploy":
            program = compile_source(tx.data)
            state.contracts[tx.recipient] = {
                "source": tx.data,
                "creator": tx.sender,
                "storage": copy.deepcopy(program.storage),
            }
            if tx.amount:
                machine.move(tx.sender, tx.recipient, tx.amount)
        elif tx.action == "call":
            request = json.loads(tx.data)  # its shape was checked by Transaction.verify
            machine.call(tx.recipient, request["function"], tx.sender, tx.amount, request["args"])
        elif tx.recipient in state.contracts:
            machine.call(tx.recipient, "receive", tx.sender, tx.amount, [])
        else:
            machine.move(tx.sender, tx.recipient, tx.amount)
    except ContractError as failure:
        error = str(failure)
    except RecursionError:
        error = "The code is nested too deeply"
    if error:
        state.balances, state.contracts = balances, contracts
    return {"ok": error is None, "error": error, "gas": GAS_LIMIT - max(machine.gas, 0), "trace": machine.trace}
