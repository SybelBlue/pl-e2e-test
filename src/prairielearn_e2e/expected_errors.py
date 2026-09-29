"""Session-level accounting for configured expected upstream errors."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class ExpectedErrorGroup:
    """A question lifecycle method whose expected errors are alternatives."""

    group_id: str
    question: str
    method: str
    config_path: str

    def payload(self) -> dict[str, str]:
        return {
            "id": self.group_id,
            "question": self.question,
            "method": self.method,
            "config_path": self.config_path,
        }


@dataclass(slots=True)
class ExpectedErrorAudit:
    """Track expected-error groups reached and observed during one pytest run."""

    required: dict[str, ExpectedErrorGroup] = field(default_factory=dict)
    matched: set[str] = field(default_factory=set)

    def require(
        self, *, question: str, method: str, config_path: str
    ) -> ExpectedErrorGroup:
        group_id = f"{question}::{method}"
        group = ExpectedErrorGroup(group_id, question, method, config_path)
        existing = self.required.setdefault(group_id, group)
        if existing != group:
            raise ValueError(f"conflicting expected-error group {group_id!r}")
        return existing

    def record_match(self, group: ExpectedErrorGroup) -> None:
        if self.required.get(group.group_id) != group:
            raise ValueError(
                f"expected-error group {group.group_id!r} was not registered"
            )
        self.matched.add(group.group_id)

    def missing(self) -> tuple[ExpectedErrorGroup, ...]:
        return tuple(
            self.required[group_id]
            for group_id in sorted(set(self.required) - self.matched)
        )

    def payload(self) -> dict[str, object]:
        return {
            "required": [
                self.required[group_id].payload() for group_id in sorted(self.required)
            ],
            "matched": sorted(self.matched),
        }
