class ValidationError(Exception):
    """A transaction, block or chain broke a rule.

    `code` is a short stable name for the rule (the attack lab and the tests
    check it), `message` is the explanation shown to people.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message
