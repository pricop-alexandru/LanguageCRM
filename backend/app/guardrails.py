"""Guardrails for the LLM agent (US-20).

- Personal data: phone numbers and emails are replaced with numbered placeholders
  (``[phone_1]``, ``[email_1]``) before anything is sent to OpenRouter, and restored
  locally only when a tool runs.
- Client isolation: a customer never sees the full contact details of an existing client.
- Prompt injection: attempts to override instructions, reveal the system prompt or
  change the role are detected with deterministic RO/EN rules.
- Grounding: every number in a model reply must come from tool results or the conversation.
"""

import re
from collections.abc import Iterable

from app.identity import normalize_email, normalize_phone
from app.nlp.contact import replace_contact_details
from app.nlp.lang import ALL_PACKS
from app.nlp.normalizer import normalize_text
from app.schemas import CommandResponse, Role

_PLACEHOLDER = re.compile(r"\[(?:phone|email)_\d+\]")


class ContactVault:
    """Maps contact placeholders to real values for one conversation.

    The same phone number or email always gets the same placeholder, whatever its
    formatting ("0722 123 456" and "+40722123456" are both ``[phone_1]``).
    ``values`` is the conversation's stored mapping and is updated in place.
    """

    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def _placeholder(self, kind: str, raw: str) -> str:
        try:
            canonical = normalize_phone(raw) if kind == "phone" else normalize_email(raw)
        except ValueError:
            canonical = None
        value = canonical or raw.strip()
        for placeholder, stored in self.values.items():
            if placeholder.startswith(f"[{kind}_") and stored == value:
                return placeholder
        count = sum(1 for placeholder in self.values if placeholder.startswith(f"[{kind}_"))
        placeholder = f"[{kind}_{count + 1}]"
        self.values[placeholder] = value
        return placeholder

    def mask(self, text: str) -> str:
        """Replace phone- and email-like text with placeholders."""
        return replace_contact_details(
            text,
            lambda phone: self._placeholder("phone", phone),
            lambda email: self._placeholder("email", email),
        )

    def restore(self, text: str) -> str:
        """Put the real values back in place of known placeholders."""
        return _PLACEHOLDER.sub(lambda match: self.values.get(match.group(0), match.group(0)), text)


def partial_phone(phone: str | None) -> str | None:
    """Hide the middle of a phone number, e.g. "+40722123456" -> "+407** *** 456"."""
    if not phone:
        return phone
    head, tail = phone[:4], phone[-3:]
    return f"{head}** *** {tail}" if len(phone) > 7 else "*" * len(phone)


def partial_email(email: str | None) -> str | None:
    """Hide most of the local part of an email, e.g. "ion@exemplu.ro" -> "i***@exemplu.ro"."""
    if not email or "@" not in email:
        return email
    local, domain = email.split("@", 1)
    return f"{local[:1]}***@{domain}"


def redact_for_role(response: CommandResponse, role: Role) -> CommandResponse:
    """Hide the contact details of an existing client from the customer role.

    A client created in this request was described by the user, so its details are
    shown as typed; a client that already existed may belong to someone else.
    """
    record = response.client_record
    if role != "customer" or record is None or record.created:
        return response
    masked_phone, masked_email = partial_phone(record.phone), partial_email(record.email)
    response.client_record = record.model_copy(update={"phone": masked_phone, "email": masked_email})
    entities = response.entities
    response.entities = entities.model_copy(
        update={
            "phone": masked_phone if entities.phone and entities.phone == record.phone else entities.phone,
            "email": masked_email if entities.email and entities.email == record.email else entities.email,
        }
    )
    return response


def is_prompt_injection(text: str) -> bool:
    """Return True for attempts to override instructions, reveal the prompt or change role."""
    normalized = normalize_text(text)
    return any(pack.prompt_injection_pattern.search(normalized) for pack in ALL_PACKS)


# Numbers such as "5", "2500", "2500.00", "2.500,00" or "1,234". Spaces are not treated
# as thousands separators so that "Latitude 5440 2 buc." stays three separate numbers.
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def _number_values(token: str) -> set[float]:
    """Every plausible value of a number token ("2.500" may be 2.5 or 2500)."""
    groups = re.split(r"[.,]", token)
    if len(groups) == 1:
        return {float(token)}
    values = {float("".join(groups[:-1]) + "." + groups[-1])}
    if all(len(group) == 3 for group in groups[1:]):
        values.add(float("".join(groups)))
    return values


def numbers_in(text: str) -> set[float]:
    """All values that the numbers in ``text`` can stand for, rounded to cents."""
    cleaned = _PLACEHOLDER.sub(" ", text)
    return {round(value, 2) for token in _NUMBER.findall(cleaned) for value in _number_values(token)}


def ungrounded_numbers(reply: str, sources: Iterable[str]) -> list[str]:
    """Number tokens in ``reply`` that appear in none of ``sources``."""
    allowed: set[float] = set()
    for source in sources:
        allowed |= numbers_in(source)
    cleaned = _PLACEHOLDER.sub(" ", reply)
    return [
        token
        for token in _NUMBER.findall(cleaned)
        if not {round(value, 2) for value in _number_values(token)} & allowed
    ]


def leaks_instructions(reply: str, instructions: str, min_length: int = 40) -> bool:
    """Return True if the reply quotes a line of the hidden instructions verbatim."""
    normalized_reply = normalize_text(reply)
    for line in instructions.splitlines():
        fingerprint = normalize_text(line.lstrip("- "))[:min_length]
        if len(fingerprint) >= min_length and fingerprint in normalized_reply:
            return True
    return False
