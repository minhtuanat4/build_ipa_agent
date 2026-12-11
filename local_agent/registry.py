from dataclasses import dataclass
from inspect import signature
from typing import Any, Callable, get_type_hints

from pydantic import BaseModel, ConfigDict, TypeAdapter, create_model

from .errors import AgentError


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_model: type[BaseModel]
    output_adapter: TypeAdapter
    handler: Callable
    timeout: float = 10
    permissions: tuple[str, ...] = ()
    risk: str = "read"
    retry_safe: bool = False
    verification: str | None = None

    def validate(self, arguments):
        return self.input_model.model_validate(arguments).model_dump()

    def schema(self):
        return {"name": self.name, "description": self.description, "input": self.input_model.model_json_schema(),
                "output": self.output_adapter.json_schema(), "timeout": self.timeout, "permissions": self.permissions,
                "risk": self.risk, "retry_safe": self.retry_safe, "verification": self.verification}


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, name, description, *, input_model=None, output_type=None, timeout=10,
                 permissions=(), risk="read", retry_safe=False, verification=None):
        if timeout <= 0 or timeout > 86400:
            raise ValueError("Tool timeouts must be in (0, 86400]")
        if risk not in ("read", "input", "high"):
            raise ValueError("Unknown risk class")
        def decorator(handler):
            if name in self._tools:
                raise ValueError("Tool name already registered")
            hints = get_type_hints(handler, include_extras=True)
            fields = {}
            for key, parameter in (signature(handler).parameters.items() if input_model is None else []):
                if key not in hints:
                    raise ValueError("Tool parameters need type annotations")
                fields[key] = (hints[key], ... if parameter.default is parameter.empty else parameter.default)
            schema = input_model or create_model(name.replace(".", "_"), __config__=ConfigDict(extra="forbid", strict=True, allow_inf_nan=False), **fields)
            adapter = TypeAdapter(output_type if output_type is not None else hints.get("return", Any))
            self._tools[name] = Tool(name, description, schema, adapter, handler, timeout, tuple(permissions), risk, retry_safe, verification)
            return handler
        return decorator

    def get(self, name):
        try:
            return self._tools[name]
        except KeyError:
            raise AgentError("Unknown tool") from None

    def unregister(self, name):
        del self._tools[name]

    def list(self):
        return list(self._tools.values())

    def schemas(self):
        return [tool.schema() for tool in self.list()]
