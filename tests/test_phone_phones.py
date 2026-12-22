"""The saved phones (spec 012 FR-002, FR-011): read from the server's file, checked when read, names only outside."""

from pathlib import Path

import pytest

from order_agent.heads.livekit.phone.phones import PhonesError, find_phone, load_phones

ROOT = Path(__file__).resolve().parent.parent


def _file(tmp_path, text: str) -> Path:
    path = tmp_path / "phones.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _one(to: str, purpose: str = "restaurant", phone_id: str = "robot") -> str:
    return f'phones:\n  - {{id: {phone_id}, name: Test restaurant, to: "{to}", purpose: {purpose}}}\n'


def test_reads_saved_phones(tmp_path):
    phones = load_phones(_file(tmp_path, _one("sip:robot@203.0.113.5:5070")
                               + '  - {id: desk, name: Front desk, to: "tel:+15550100123", purpose: staff}\n'))
    assert [(p.id, p.name, p.purpose, p.scheme) for p in phones] == [
        ("robot", "Test restaurant", "restaurant", "sip"), ("desk", "Front desk", "staff", "tel")]
    assert (phones[0].user, phones[0].host) == ("robot", "203.0.113.5:5070")
    assert (phones[1].user, phones[1].host) == ("+15550100123", None)
    assert find_phone(phones, "desk", "staff") is phones[1]
    assert find_phone(phones, "desk", "restaurant") is None  # a staff phone is never called as a restaurant
    assert find_phone(phones, "nope", "restaurant") is None


def test_no_file_means_no_phones(tmp_path):
    assert load_phones(tmp_path / "phones.yaml") == ()


@pytest.mark.parametrize("to", ["sip:robot@sip.example.com", "sip:a.b-c_1@host:5060"])
def test_sip_addresses_accepted(tmp_path, to):
    assert load_phones(_file(tmp_path, _one(to)))[0].scheme == "sip"


@pytest.mark.parametrize("to", ["", "robot@203.0.113.5", "sips:robot@host", "sip:203.0.113.5", "sip:robot@host:99999",
                                "sip:robot@host;transport=tcp", "sip:robot@host\\nX-Header: 1", "sip:a b@host",
                                "tel:15550100123", "tel:+1", "http://host/", "sip:robot@host?x=1"])
def test_any_other_address_is_refused_without_showing_it(tmp_path, to):
    with pytest.raises(PhonesError) as error:
        load_phones(_file(tmp_path, _one(to)))
    assert "robot" in str(error.value)  # which saved phone
    assert not to or to not in str(error.value)


@pytest.mark.parametrize("text", [
    "phones: {}", "- 1", "phones: [unclosed", "phones: [1]", _one("sip:a@b", purpose="friend"),
    _one("sip:a@b", phone_id="../x"), _one("sip:a@b") + '  - {id: robot, name: Two, to: "sip:c@d", purpose: staff}\n',
    'phones:\n  - {id: robot, to: "sip:a@b", purpose: staff}\n',
    'phones:\n  - {id: robot, name: X, to: "sip:a@b", purpose: staff, extra: 1}\n',
])
def test_a_broken_file_is_a_plain_error(tmp_path, text):
    with pytest.raises(PhonesError):
        load_phones(_file(tmp_path, text))


def test_a_file_in_another_encoding_is_a_plain_error(tmp_path):
    """Review I5: PowerShell's ">" writes UTF-16; Notepad may add a byte order mark, which is fine."""
    path = tmp_path / "phones.yaml"
    path.write_bytes(_one("sip:robot@203.0.113.5").encode("utf-16"))
    with pytest.raises(PhonesError, match="cannot be read"):
        load_phones(path)
    path.write_bytes(_one("sip:robot@203.0.113.5").encode("utf-8-sig"))
    assert len(load_phones(path)) == 1
    with pytest.raises(PhonesError, match="cannot be read"):
        load_phones(tmp_path)  # a folder


def test_an_address_never_shows_in_a_repr(tmp_path):
    phone = load_phones(_file(tmp_path, _one("sip:robot@203.0.113.5:5070")))[0]
    assert "203.0.113.5" not in repr(phone) and "203.0.113.5" not in str(phone)


def test_the_example_file_is_valid_and_the_real_one_is_ignored():
    phones = load_phones(ROOT / "phones.example.yaml")
    assert {p.purpose for p in phones} == {"restaurant", "staff"}
    assert "phones.yaml" in (ROOT / ".gitignore").read_text(encoding="utf-8").split()
