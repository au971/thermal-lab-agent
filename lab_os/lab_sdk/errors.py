class ProtocolError(RuntimeError):
    """The protocol is invalid, unsafe or failed (protocol code may catch it)."""


class ProtocolAbort(BaseException):
    """Ends the protocol. A ``BaseException`` so ``except Exception`` in agent
    code cannot swallow an operator stop or a budget overrun."""


class ProtocolCancelled(ProtocolAbort):
    """The operator or a safety rule stopped the protocol."""


class ProtocolBudgetExceeded(ProtocolAbort):
    """The protocol ran past its step or time budget."""
