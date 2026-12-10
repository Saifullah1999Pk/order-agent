"""The order brief: what the customer wants and the hard rules for the call."""

from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator


def parse_yaml_time(value):
    """Turn a YAML-mangled time back into a time (shared by brief and goal)."""
    # YAML 1.1 reads an unquoted 21:00 as the int 1260 (21*60+0). Without
    # this, pydantic would take it as seconds and silently give 00:21.
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError('deliver_by must be a time like "21:00" (put it in quotes)')
    if isinstance(value, int):
        hours, minutes = divmod(value, 60)
        if not 0 <= hours <= 23:
            raise ValueError('deliver_by must be a time like "21:00" (put it in quotes)')
        return time(hours, minutes)
    return value


def menu_deadline(start: datetime, deliver_by: time) -> datetime:
    """The deliver-by moment for a menu-mode call started at `start`: a clock time earlier than the call's means
    the next day (a 23:00 call with deliver_by 00:30). Fixed-mode briefs keep the call's own date."""
    deadline = datetime.combine(start.date(), deliver_by)
    return deadline + timedelta(days=1) if deliver_by < start.time() else deadline


class WantedLine(BaseModel):
    item: str
    quantity: int = Field(ge=1)
    substitutes: list[str] = []
    optional: bool = False


class OrderBrief(BaseModel):
    customer_name: str
    callback_number: str
    delivery_address: str
    wanted: list[WantedLine] = []
    budget_pkr: Decimal = Field(gt=0)
    never: dict[str, list[str]]
    deliver_by: time
    call_time: datetime | None = None
    notes: str = ""
    goal: str = ""
    restaurant: str = ""

    @field_validator("goal", mode="before")
    @classmethod
    def _strip_goal(cls, value):
        # A goal of only spaces is no goal (it must not switch the call to menu mode).
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _wanted_or_goal(self):
        if self.wanted and self.goal:
            raise ValueError("give a wanted list or a goal, not both")
        if not self.wanted and not self.goal:
            raise ValueError("give a non-empty wanted list or a goal")
        return self

    @property
    def menu_mode(self) -> bool:
        return bool(self.goal)

    def deadline(self, start: datetime) -> datetime:
        """When the food must arrive for a call started at `start`; past midnight only in menu mode."""
        if self.menu_mode:
            return menu_deadline(start, self.deliver_by)
        return datetime.combine(start.date(), self.deliver_by)

    @field_validator("budget_pkr", mode="before")
    @classmethod
    def _money_without_float(cls, value):
        # Go via str so a YAML float never picks up binary rounding.
        if isinstance(value, float):
            return Decimal(str(value))
        return value

    @field_validator("deliver_by", mode="before")
    @classmethod
    def _yaml_sexagesimal_time(cls, value):
        return parse_yaml_time(value)

    @field_validator("never", mode="before")
    @classmethod
    def _normalise_never(cls, value):
        if isinstance(value, list):
            value = {name: [name] for name in value}
        if isinstance(value, dict):
            return {
                name: [name] + [k for k in keywords if k != name]
                for name, keywords in value.items()
            }
        return value


def load_brief(path: Path) -> OrderBrief:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return OrderBrief(**data)
