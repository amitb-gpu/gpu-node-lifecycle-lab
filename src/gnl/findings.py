"""One observed (or injected) problem."""
from dataclasses import dataclass

from gnl import rules


@dataclass
class Finding:
    fault: str
    code: int | None = None
    simulated: bool = False
    detail: str = ""
    since: str = ""  # identifies this occurrence

    @property
    def action(self) -> str:
        return rules.action_for(self.fault, self.code)

    @property
    def label(self) -> str:
        name = f"xid={self.code}" if self.fault == "xid" else self.fault
        prefix = "SIMULATED " if self.simulated else ""
        return f"{prefix}{name} ({rules.meaning(self.fault, self.code)})"
