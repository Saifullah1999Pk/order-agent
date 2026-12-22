"""The phones the agent may call, saved in the server's git-ignored phones.yaml (spec 012 FR-002).

Only an id and a name ever leave this file: the page, the records and the logs never see an address (FR-011), so
errors name the phone, not where it is. An address is ``sip:user@host[:port]``, dialled directly, or ``tel:+<digits>``,
dialled through the phone company in the settings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

Purpose = Literal["restaurant", "staff"]
PURPOSES = ("restaurant", "staff")

_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")
_SIP = re.compile(r"sip:(?P<user>[A-Za-z0-9._+-]+)@(?P<host>[A-Za-z0-9.-]+)(?::(?P<port>\d{1,5}))?")
_TEL = re.compile(r"tel:(?P<number>\+\d{7,15})")


class PhonesError(ValueError):
    """The phones file cannot be used; the message never holds an address."""


@dataclass(frozen=True)
class SavedPhone:
    id: str
    name: str
    purpose: Purpose
    scheme: Literal["sip", "tel"]
    user: str = field(repr=False)  # the user, or the number of a tel: address
    host: str | None = field(default=None, repr=False)  # host[:port]; None for tel: (the settings' phone company)


def load_phones(path: Path) -> tuple[SavedPhone, ...]:
    """Every saved phone; none when there is no file. PhonesError when anything in the file is wrong."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ()
    except (OSError, UnicodeDecodeError) as exc:
        raise PhonesError(f"the phones file cannot be read ({type(exc).__name__})") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        raise PhonesError("the phones file is not valid YAML") from None
    entries = data.get("phones") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise PhonesError("the phones file needs a list called phones")
    phones = tuple(_phone(entry, number) for number, entry in enumerate(entries, 1))
    if len({p.id for p in phones}) != len(phones):
        raise PhonesError("two saved phones have the same id")
    return phones


def _phone(entry: object, number: int) -> SavedPhone:
    if not isinstance(entry, dict) or set(entry) != {"id", "name", "to", "purpose"}:
        raise PhonesError(f"saved phone {number} needs exactly id, name, to and purpose")
    phone_id, name, to = entry["id"], entry["name"], entry["to"]
    if not isinstance(phone_id, str) or not _ID.fullmatch(phone_id):
        raise PhonesError(f"saved phone {number}: the id may hold only letters, digits, _ and -")
    if not isinstance(name, str) or not name.strip() or len(name) > 60:
        raise PhonesError(f"saved phone {phone_id}: the name must be 1 to 60 characters")
    if entry["purpose"] not in PURPOSES:
        raise PhonesError(f"saved phone {phone_id}: the purpose must be restaurant or staff")
    to = to if isinstance(to, str) else ""
    if (sip := _SIP.fullmatch(to)) and int(sip["port"] or 1) in range(1, 65536):
        host = sip["host"] + (f":{sip['port']}" if sip["port"] else "")
        return SavedPhone(phone_id, name.strip(), entry["purpose"], "sip", sip["user"], host)
    if tel := _TEL.fullmatch(to):
        return SavedPhone(phone_id, name.strip(), entry["purpose"], "tel", tel["number"])
    raise PhonesError(f"saved phone {phone_id}: the address must be sip:user@host[:port] or tel:+number")


def staff_phone(phones: tuple[SavedPhone, ...]) -> SavedPhone | None:
    """The one that callers are handed over to: the first staff phone in the file."""
    return next((p for p in phones if p.purpose == "staff"), None)


def find_phone(phones: tuple[SavedPhone, ...], phone_id: str, purpose: Purpose) -> SavedPhone | None:
    """The saved phone with this id, only if it is saved for this purpose."""
    return next((p for p in phones if p.id == phone_id and p.purpose == purpose), None)
