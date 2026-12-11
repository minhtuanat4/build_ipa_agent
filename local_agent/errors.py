class AgentError(Exception):
    """Expected, user-actionable failure. Messages must not contain input data."""


class Cancelled(AgentError):
    pass


class DeadlineExceeded(AgentError):
    pass


class PermissionDenied(AgentError):
    pass


class SafetyViolation(AgentError):
    pass


class ElementNotFound(AgentError):
    pass


class AmbiguousElement(AgentError):
    pass


class VerificationFailed(AgentError):
    pass
