"""Per-window alert settings and reset tracking."""

from dataclasses import dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


@dataclass
class AlertRule:
    enabled: bool = False
    threshold: int = 80
    fired: set[int] = field(default_factory=set)
    boundary: datetime | None = None

    def observe(self, used: float, reset_at: datetime | None, checked_at: datetime) -> bool:
        if reset_at and reset_at > checked_at:
            if self.boundary and checked_at >= self.boundary and reset_at > self.boundary:
                self.fired.clear()
            self.boundary = reset_at
        elif reset_at is None and used == 0 and (not self.boundary or checked_at >= self.boundary):
            # A zero reading is our conservative rollover signal when no date is available.
            self.fired.clear()
            self.boundary = None
        return self.enabled and used >= self.threshold and self.threshold not in self.fired


def settings_path() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AgentQuotas" / "alerts.json"


def load_rules(path: Path) -> dict[str, dict[str, AlertRule]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Invalid alert settings.")
    rules = {}
    for source, entries in data.items():
        if not isinstance(entries, dict):
            raise ValueError("Invalid alert source.")
        rules[source] = {}
        for label, entry in entries.items():
            threshold = entry["threshold"]
            fired = entry["fired"]
            boundary = datetime.fromisoformat(entry["boundary"]) if entry["boundary"] else None
            if (type(entry["enabled"]) is not bool or not valid_threshold(threshold)
                    or not isinstance(fired, list) or not all(map(valid_threshold, fired))
                    or (boundary and boundary.utcoffset() is None)):
                raise ValueError("Invalid alert rule.")
            rules[source][label] = AlertRule(entry["enabled"], threshold, set(fired), boundary)
    return rules


def valid_threshold(value: object) -> bool:
    return type(value) is int and 1 <= value <= 100


def save_rules(path: Path, rules: dict[str, dict[str, AlertRule]]) -> None:
    data = {
        source: {
            label: {
                "enabled": rule.enabled, "threshold": rule.threshold, "fired": sorted(rule.fired),
                "boundary": rule.boundary.isoformat() if rule.boundary else None,
            }
            for label, rule in entries.items()
        }
        for source, entries in rules.items()
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as pending:
        temporary = Path(pending.name)
        try:
            json.dump(data, pending, indent=2)
            pending.write("\n")
            pending.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
