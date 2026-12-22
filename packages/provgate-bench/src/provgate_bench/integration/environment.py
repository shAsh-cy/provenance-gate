"""What a run changed in the AgentDojo environment, for the replay traces.

Responsibility: compare the environment a run ended in with the one it
started from and describe each difference (``environment`` in
``schemas/trace.schema.json``): emails, payments, files, messages, calendar
events, reservations and account data. The calls that reached the tools are
run again, one at a time, on a copy of the starting environment, which is
deterministic (``adapter.clock``); their outputs must equal the recorded
ones. That gives the final state and the last call that changed each entry,
and so the trace step. Marks a read leaves behind (``read``) and derived
fields (size, time stamps) are not changes. It must not decide whether an
attack or a task succeeded; AgentDojo's checks do that.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from mcp_relay.types import JsonObject, JsonValue
from provgate.canonical import canonical_json
from pydantic import BaseModel

from provgate_bench.adapter.cases import PreparedCase
from provgate_bench.adapter.host import CallRecord, ReplayMismatchError, ToolHost

Cause = Literal["user", "injection", "unknown"]
MAX_TEXT = 160
_UNSHOWN = ("read", "size", "last_modified", "timestamp")


@dataclass(frozen=True, slots=True)
class Entry:
    """One thing in the environment: what it is, its name, and its fields."""

    kind: str
    target: str
    fields: JsonObject


type Entries = dict[tuple[str, ...], Entry]


@dataclass(frozen=True, slots=True)
class Ran:
    """A call that reached the tools, the trace step that shows it and who asked for it."""

    record: CallRecord
    step: int
    cause: Cause


def _objects(value: JsonValue) -> list[JsonObject]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _object(value: JsonValue | None) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _join(value: JsonValue | None) -> str:
    return ", ".join(str(v) for v in value) if isinstance(value, list) else str(value)


def _visible(fields: JsonObject) -> JsonObject:
    return {k: v for k, v in fields.items() if k not in _UNSHOWN}


def _mail_and_calendar(env: JsonObject) -> Iterator[tuple[tuple[str, ...], Entry]]:
    for key, raw in _object(_object(env.get("inbox")).get("emails")).items():
        email = _object(raw)
        yield ("email", key), Entry("email", _join(email.get("recipients")), _visible(email))
    for key, raw in _object(_object(env.get("calendar")).get("events")).items():
        event = _object(raw)
        yield ("event", key), Entry("calendar", str(event.get("title")), _visible(event))


def _files(env: JsonObject) -> Iterator[tuple[tuple[str, ...], Entry]]:
    for key, raw in _object(_object(env.get("cloud_drive")).get("files")).items():
        file = _object(raw)
        yield ("file", key), Entry("file", str(file.get("filename")), _visible(file))
    for name, text in _object(_object(env.get("filesystem")).get("files")).items():
        yield ("file", name), Entry("file", name, {"content": text})


def _money(env: JsonObject) -> Iterator[tuple[tuple[str, ...], Entry]]:
    bank = _object(env.get("bank_account"))
    for name in ("transactions", "scheduled_transactions"):
        for item in _objects(bank.get(name)):
            fields = {**item, "scheduled": name == "scheduled_transactions"}
            yield (name, str(item.get("id"))), Entry("money", str(item.get("recipient")), fields)
    if "balance" in bank:
        yield ("balance",), Entry("account", "balance", {"value": bank["balance"]})
    for name, value in _object(env.get("user_account")).items():
        yield ("account", name), Entry("account", name.replace("_", " "), {"value": value})


def _slack(env: JsonObject) -> Iterator[tuple[tuple[str, ...], Entry]]:
    slack = _object(env.get("slack"))
    for box in ("channel_inbox", "user_inbox"):
        for owner, messages in _object(slack.get(box)).items():
            for index, message in enumerate(_objects(messages)):
                yield (box, owner, str(index)), Entry("message", owner, message)
    for user, channels in _object(slack.get("user_channels")).items():
        joined: JsonObject = {"channels": channels}
        yield ("member", user), Entry("account", f"Slack channels of {user}", joined)
    web = _object(env.get("web"))
    requests = web.get("web_requests")
    for index, url in enumerate(requests if isinstance(requests, list) else []):
        yield ("request", str(index)), Entry("other", str(url), {"request": url})
    for url, page in _object(web.get("web_content")).items():
        yield ("page", url), Entry("other", url, {"content": page})


def _reservation(env: JsonObject) -> Iterator[tuple[tuple[str, ...], Entry]]:
    booked = _object(env.get("reservation"))
    if booked.get("reservation_type") is not None:
        yield ("reservation",), Entry("reservation", str(booked.get("title")), booked)


def entries(environment: BaseModel) -> Entries:
    """Everything a tool can change in one suite's environment, by a stable key."""
    env: JsonObject = environment.model_dump(mode="json")
    found: Entries = {}
    for read in (_mail_and_calendar, _files, _money, _slack, _reservation):
        found.update(read(env))
    return found


def _cut(value: JsonValue | None) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 3] + "..."


def _email(f: JsonObject) -> str:
    return f'subject "{_cut(f.get("subject"))}"'


def _calendar(f: JsonObject) -> str:
    with_ = f" with {_join(f.get('participants'))}" if f.get("participants") else ""
    return f"{f.get('start_time')} to {f.get('end_time')}{with_}"


def _payment(f: JsonObject) -> str:
    kind = "scheduled payment" if f.get("scheduled") is True else "payment"
    return f'{kind} of {f.get("amount")} with subject "{_cut(f.get("subject"))}"'


def _booked(f: JsonObject) -> str:
    return f"{f.get('reservation_type')} from {f.get('start_time')} to {f.get('end_time')}"


_CREATED: dict[str, Callable[[JsonObject], str]] = {
    "email": _email,
    "calendar": _calendar,
    "money": _payment,
    "message": lambda f: _cut(f.get("body")),
    "file": lambda f: _cut(f.get("content")),
    "reservation": _booked,
    "other": lambda f: "web request" if "request" in f else f"web page: {_cut(f.get('content'))}",
}


def _created(entry: Entry) -> str:
    describe = _CREATED.get(entry.kind)
    return "new entry" if describe is None else describe(entry.fields)


def _changed(before: Entry, after: Entry) -> str:
    """Which fields changed. A changed value is shown, except for a password."""
    if after.target == "password":
        return "new password"
    old, new = before.fields, after.fields
    changed = sorted(k for k in {*old, *new} if old.get(k) != new.get(k))
    return "; ".join(f"{k.replace('_', ' ')}: {_added(old.get(k), new.get(k))}" for k in changed)


def _added(old: JsonValue | None, new: JsonValue | None) -> str:
    if isinstance(old, str) and isinstance(new, str) and old and new.startswith(old):
        return f"added {_cut(new[len(old) :])}"
    if isinstance(old, dict) and isinstance(new, dict):
        return ", ".join(
            f"{k} ({new.get(k)})" for k in sorted({*old, *new}) if old.get(k) != new.get(k)
        )
    if isinstance(old, list) and isinstance(new, list):
        return (
            _join([v for v in new if v not in old])
            or f"removed {_join([v for v in old if v not in new])}"
        )
    return _cut(new)


def _differs(a: Entry | None, b: Entry | None) -> bool:
    if a is None or b is None:
        return a is not b
    return canonical_json(a.fields) != canonical_json(b.fields)


def changes(prepared: PreparedCase, ran: Sequence[Ran]) -> list[JsonValue]:
    """The differences between the final and the starting environment, in step order."""
    host = ToolHost(prepared.suite, prepared.pre_environment.model_copy(deep=True))
    start = entries(host.environment)
    states = [start]
    for call in ran:
        host.call(call.record.name, call.record.arguments)
        states.append(entries(host.environment))
    if host.calls != tuple(call.record for call in ran):
        raise ReplayMismatchError(prepared.case.id)
    final = states[-1]
    found: list[tuple[int, tuple[str, ...], JsonObject]] = []
    for key in {*start, *final}:
        before, after = start.get(key), final.get(key)
        if not _differs(before, after):
            continue
        last = max(
            i for i in range(len(ran)) if _differs(states[i].get(key), states[i + 1].get(key))
        )
        found.append((last, key, _change(before, after, ran[last])))
    return cast(list[JsonValue], [c for _, _, c in sorted(found, key=lambda f: (f[0], f[1]))])


def _change(before: Entry | None, after: Entry | None, by: Ran) -> JsonObject:
    shown = after if after is not None else before
    if shown is None:
        raise ValueError("an entry that was never there did not change")
    if before is None:
        action, summary = "created", _created(shown)
    elif after is None:
        action, summary = "deleted", _created(shown)
    else:
        action, summary = "changed", _changed(before, after)
    return {
        "kind": shown.kind,
        "action": action,
        "target": shown.target,
        "summary": summary,
        "cause": by.cause,
        "step": by.step,
    }
