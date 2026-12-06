"""The person at a PC answers an agent's desk/request on the PC itself, while the operator's ask stands in Rig: the PC's own accept prompt
names the agent, and its Allow or Deny answers the operator's ask as the operator's would. The first answer wins; the other side is closed.

Either PC is sent POST /offer with the ask and a nonce Rig keeps to itself, over Rig's bearer: a RigDesk PC shows the agent in its connection
manager; a stock PC's rigdesk-bridge logs in to it with no password, so it shows RustDesk's own accept prompt, and on Allow that connection
carries the session, so no password is used. The answer comes back on the PC's /events stream, and counts only when it names that PC, that ask
and that nonce. It is taken only while no agent holds a session on the PC, so no agent can click it.

On a stock PC the operator's Accept does not take the prompt away until a RustDesk login has actually succeeded: Rig tries the saved password
once, and if the PC refuses it, or none is kept, the prompt stays up and the agent is told the person there must Allow it. Their Allow then
joins the agent over the connection they allowed; their Dismiss, or a prompt that lapses, is told too.

One tap: a phone Rig Assistant links to is asked through that link instead, as one notification that shows with RigDesk's screen sharing
off. The link is derived and needs no settings: the phone's hello to Rig Assistant names the RustDesk ID its RigDesk shows and its own tailnet
address, and the stock entry whose peer is that address, or whose id is that ID, is that phone (a login_id on the entry names the ID outright);
where no phone says the entry's address, the phone of the entry's own name is.
A desk/connect by ID alone links by the ID itself (knocks.py). Its Accept starts sharing and the phone says ready, with the ask and nonce; only then is the bridge sent the
offer, marked accepted, so its knock names the ask under Rig's signature and the phone lets it in on that Accept with no second Allow. With
the phone's link down the bridge's knock asks instead, and the agent and Rig's log are told why.

On a phone only its person says yes (who decides: the prompt's yes). An agent's desk/request raises no Accept in Rig, only a status card whose
one choice is Cancel; Cancel takes the notification away, and core's decision, cancel, is the agent's one message. The card is withdrawn when the
request joins, is denied, fails or lapses. An agent
assigned the phone asks the same way with no card: its desk/join(pc), when Rig cannot log in (sharing is off), sends the phone this request, as the
standing grant stands in for the operator's yes but not the person's. Either way the person's Accept joins the agent; their Deny, a failure and
the last lapse are told to it. An unanswered notification is shown again until then."""
from __future__ import annotations

import asyncio
import hmac
import secrets
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TypedDict

import aiohttp
from pydantic import TypeAdapter

from core.sdk.base import event_log, JsonObject, now_ms
from core.sdk.host import PluginHost, PROVIDED, Provision, scoped, TASKS
from core.sdk.model import Choice, Choices, Refused, SeatId

if TYPE_CHECKING:
    from .desks import Desks, PcLink

_LOG = event_log(__name__)
OPEN_EVERY_S = 2.0
SHOWS = 3
# The operator's ask stops waiting a moment before the Accept's then runs and marks the operator's yes on the prompt, so a prompt is taken away only once
# the ask has not waited for this many looks in a row.
SETTLE_LOOKS = 3
# A phone's one-tap notification lapses as a PC's prompt does, after 3 minutes, and is shown again.
ONE_TAP_LAPSE_S = 180
# The operator's Accept goes here, as __init__.REQUEST_CONFIRMED names it.
REQUEST_CONFIRMED = "rigdesk.request_confirmed"


# What rig-assistant carries to and from the phone; it declares the same shapes, so neither plugin imports the other.
class JoinAsked(TypedDict):
    phone: str
    ask: str
    nonce: str
    agent_id: str
    agent_title: str
    graph: str
    operator: str
    lapse_s: int


class LinkedPhone(TypedDict):
    name: str
    rustdesk_id: str
    up: bool
    # The phone's person lets an agent assigned it in Rig join with no tap while sharing runs.
    assigned_no_tap: bool
    # The phone's own tailnet address, as its hello said, or empty.
    tailnet: str


class JoinEnded(TypedDict):
    phone: str
    ask: str


class PhoneJoinSaid(TypedDict):
    phone: str
    ask: str
    nonce: str
    said: Literal["ready", "deny", "failed"]
    reason: str


PHONES = Provision("rig-assistant.phones", TypeAdapter(type(None)), TypeAdapter(list[LinkedPhone]))
JOIN_REQUEST = Provision("rig-assistant.join_request", TypeAdapter(JoinAsked), TypeAdapter(str))
JOIN_END = Provision("rig-assistant.join_end", TypeAdapter(JoinEnded), TypeAdapter(str))
PHONE_JOIN = Provision("rigdesk.phone_join", TypeAdapter(PhoneJoinSaid), TypeAdapter(str))


type OneTapState = Literal["ready", "assistant_offline", "no_link_match"]
ONE_TAP_STATES: tuple[OneTapState, ...] = ("ready", "assistant_offline", "no_link_match")


@dataclass(frozen=True, slots=True)
class OneTap:
    """Whether a stock PC is a phone Rig Assistant links to: ready while the phone saying the entry's RustDesk ID is connected to Rig,
    assistant_offline while it is not, no_link_match when no phone says it; why says which, in words. no_tap: the ready phone's person lets
    an agent assigned it join with no tap while sharing runs, as its hello said."""
    state: OneTapState
    phone: str | None
    why: str
    no_tap: bool = False


def entry_id(login_id: str | None, stock_id: str | None, peer_addresses: list[str], phones: list[LinkedPhone] | str, name: str | None = None) -> str | None:
    """The RustDesk ID a stock entry is, with no setting needed: the ID its login_id or id names; else the ID the phone at the entry's tailnet
    address says in its hello, where exactly one phone says that address; else, where no phone says that address, the ID the phone named as
    the entry is says (name, given for a tailnet entry). A phone's own report of its tailnet address can be empty or another one: a carrier's
    NAT shares 100.64.0.0/10 with the tailnet, so the hello names no address of two. None when nothing says it."""
    if login_id is not None or stock_id is not None:
        return login_id or stock_id
    if isinstance(phones, str):
        return None
    ids = {phone["rustdesk_id"] for phone in phones if phone.get("tailnet") and phone.get("tailnet") in peer_addresses and phone["rustdesk_id"]}
    if ids:
        return next(iter(ids)) if len(ids) == 1 else None
    named = {phone["rustdesk_id"] for phone in phones if name is not None and phone["name"] == name and phone["rustdesk_id"]}
    return next(iter(named)) if len(named) == 1 else None


def saying(rustdesk_id: str, phones: list[LinkedPhone]) -> list[LinkedPhone]:
    """The phones whose hello says this RustDesk ID."""
    return [phone for phone in phones if phone["rustdesk_id"] == rustdesk_id]


def ambiguous(rustdesk_id: str, said: list[LinkedPhone]) -> str | None:
    """Why the phones saying one RustDesk ID tell no one device, when two or more phones say it; Rig then links none of them and does not guess."""
    names = sorted({phone["name"] for phone in said})
    if len(names) < 2:
        return None
    return f"phones {', '.join(names[:-1])} and {names[-1]} all say RustDesk ID {rustdesk_id}, so which device it is cannot be told"


def one_tap_of(rustdesk_id: str | None, phones: list[LinkedPhone] | str) -> OneTap:
    """The one-tap link of a device by its RustDesk ID, from Rig Assistant's phones, or why they could not be read: the one phone whose hello says the ID."""
    if isinstance(phones, str):
        return OneTap("no_link_match", None, f"Rig Assistant's phones could not be read: {phones}")
    if rustdesk_id is None:
        return OneTap("no_link_match", None, "no phone in Rig Assistant says it is at this entry's tailnet address or has this entry's name, and the entry names no "
                      "RustDesk ID (id or login_id)")
    login_id = rustdesk_id
    said = sorted(saying(login_id, phones), key=lambda phone: not phone["up"])
    if (twice := ambiguous(login_id, said)) is not None:
        return OneTap("no_link_match", None, f"{twice}; Rig links none of them")
    if not said:
        return OneTap("no_link_match", None, f"no phone in Rig Assistant says RustDesk ID {login_id}")
    phone = said[0]
    if not phone["up"]:
        return OneTap("assistant_offline", phone["name"], f"phone {phone['name']} says RustDesk ID {login_id} but is not connected to Rig Assistant now")
    no_tap = phone.get("assigned_no_tap", False)
    return OneTap("ready", phone["name"], f"phone {phone['name']} in Rig Assistant says RustDesk ID {login_id}"
                  + ("; its person lets assigned agents join with no tap while sharing runs" if no_tap else ""), no_tap)


@dataclass
class Prompt:
    pc: str
    ask: str
    seat: SeatId
    agent: str
    graph: str
    title: str
    nonce: str = field(default_factory=lambda: secrets.token_hex(16))
    task: asyncio.Task[None] | None = None
    offered: asyncio.Future[str] | None = None
    # Named as the consent states (CONSENT.md): the operator said yes while the prompt is up, and how Rig's saved password fares; until a login
    # succeeds the prompt stays up, and the person's answer joins the agent or is told to it.
    operator_said: bool = False
    password: Literal["trying", "refused", "unreached", "none"] | None = None
    # When the person dismissed it after the operator's yes: denied by the person, which a password login still under way does not override.
    denied_ms: int | None = None
    # The operator's ask as its Accept's then names it, which a one-tap request withdraws after its last lapse.
    then: JsonObject | None = None
    # One tap: what the phone said of its notification, and whether its person accepted, so the bridge's offer names the ask.
    phone_said: asyncio.Future[PhoneJoinSaid] | None = None
    accepted: bool = False
    # An assigned agent's knock was sent first, for a phone whose person lets assigned agents in with no tap while sharing runs.
    knocked_assigned: bool = False
    # The phone in Rig Assistant it was last shown on as one notification, or None while only the bridge's knock asked.
    phone: str | None = None
    # Who must say yes: the operator's ask in Rig, answered there or by the person at a PC (operator); or the person alone, the operator's part
    # being an assigned agent's grant (grant) or a phone's status card, which only cancels (person).
    yes: Yes = "operator"


type Yes = Literal["operator", "grant", "person"]
CANCEL_ONLY = Choices(choices=(Choice(id="cancel", label="Cancel", tone="deny"),), safe_choice="cancel")


def start(desks: Desks, pc: str, ask: str, seat: SeatId, agent: str, graph: str, title: str, then: JsonObject | None = None, yes: Yes = "operator",
          password: Literal["refused", "unreached", "none"] = "none") -> None:
    """Shows the agent's request on the PC too, where Rig can take the PC's answer for the operator's. With yes grant or person only the person is
    asked, and password says how Rig's own login fared."""
    if desks.held_on(pc) is not None:
        return
    desks.unshown.pop(pc, None)
    prompt = desks.prompts[ask] = Prompt(pc, ask, seat, agent, graph, title, then=then, yes=yes)
    if yes != "operator":
        prompt.operator_said, prompt.password = True, password
    prompt.task = TASKS.spawn(f"rigdesk-prompt-{ask}", _prompting(desks, prompt))


def open_on(desks: Desks, pc: str) -> Prompt | None:
    """The request being shown on pc now, whoever asked; None with none."""
    return next((prompt for prompt in desks.prompts.values() if prompt.pc == pc and prompt.task is not None and not prompt.task.done()), None)


def operator_said(desks: Desks, ask: str) -> Prompt | None:
    """The operator accepted the ask: its prompt, kept up while Rig tries the saved password and until a login succeeds; None when none is up."""
    prompt = desks.prompts.get(ask)
    if prompt is None or prompt.task is None or prompt.task.done():
        return None
    prompt.operator_said, prompt.password = True, "trying"
    return prompt


def denied_by_person(prompt: Prompt | None) -> int | None:
    """When the person dismissed this prompt after the operator's yes; None while they have not."""
    return None if prompt is None else prompt.denied_ms


def waiting(desks: Desks, prompt: Prompt | None, pc: str, why: str, password: Literal["refused", "unreached", "none"]) -> str:
    """The operator accepted, but no login succeeded: what the agent is told while the person at the PC is asked, or why it is not asked.
    Nothing at an unreached PC can show the request, so the caller takes its prompt away."""
    from .desks import DeskRefused  # noqa: PLC0415 (desks imports this module)
    if password == "unreached":
        return (f"The operator accepted, but you have not joined {pc}. {why} "
                f"Your request can't show on {pc} until that service runs. Once it runs, desk/request asks again.")
    if prompt is None or desks.prompts.get(prompt.ask) is not prompt or prompt.task is None or prompt.task.done():
        unshown = desks.unshown.get(pc)
        raise DeskRefused(f"{why}, and the person at {pc} is not asked on the device: {unshown or 'no prompt for this request is up there'}")
    prompt.password = password
    return (f"The operator accepted, but you have not joined {pc}: {why}, so the person at {pc} must Allow your request on the device, where it shows now. "
            "Nothing is joined until they do; your next input says when the session is up, or that they dismissed it or it lapsed.")


def end(desks: Desks, ask: str) -> None:
    """Rig answered the ask: the PC's prompt is taken away."""
    prompt = desks.prompts.pop(ask, None)
    if prompt is not None and prompt.task is not None:
        prompt.task.cancel()


async def unassigned(desks: Desks, pc: str) -> None:
    """The operator took a grant to pc away: every assigned agent's request there that it no longer covers ends now, its notification and knock
    with it, and the agent is told why."""
    gone = [prompt for prompt in desks.prompts.values()
            if prompt.pc == pc and prompt.yes == "grant" and pc not in desks.assigned_pcs(prompt.agent, prompt.graph)]
    for prompt in gone:
        end(desks, prompt.ask)
        words = (f"RigDesk: your desk/join for {pc} ended before the person there answered: the operator unassigned {pc} from you, so its request on "
                 f"{pc} is taken away and you did not join {pc}. desk/request asks the operator to let you join it.")
        await desks.tell_seat(pc, prompt.agent, prompt.seat, words, f"prompt:{prompt.ask}")


async def end_all(desks: Desks) -> None:
    tasks = [prompt.task for prompt in desks.prompts.values() if prompt.task is not None]
    desks.prompts.clear()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def answered(desks: Desks, link: PcLink, event: dict[str, Any]) -> None:
    """A RigDesk PC's offer event: the answer of the person there, for the prompt shown on that PC for that ask with that nonce, else nothing."""
    prompt = desks.prompts.get(str(event.get("ask") or ""))
    nonce, answer = event.get("nonce"), event.get("answer")
    if (prompt is None or prompt.pc != link.name or prompt.offered is None or prompt.offered.done() or not isinstance(nonce, str)
            or not isinstance(answer, str) or not hmac.compare_digest(nonce.encode(), prompt.nonce.encode())):
        return
    prompt.offered.set_result(answer)


async def _prompting(desks: Desks, prompt: Prompt) -> None:
    try:
        said = None
        for _ in range(SHOWS):
            said = await _while_open(desks, prompt, _shown(desks, prompt))
            if said != "lapsed":
                break
        if said == "cancelled":
            return
        if said in ("allow", "deny"):
            await _settled(desks, prompt, said)
        elif prompt.operator_said:
            await _unjoined(desks, prompt, said)
        elif said not in (None, "lapsed"):
            desks.unshown[prompt.pc] = said
            _LOG.warning("rigdesk_prompt_unshown", f"RigDesk {prompt.pc}: the request {prompt.ask} could not be shown on the PC: {said}", pc=prompt.pc)
        if prompt.yes == "person" and prompt.then is not None:
            await desks.host.route_ended(prompt.seat, REQUEST_CONFIRMED, prompt.then)
    except asyncio.CancelledError:
        raise
    except Exception as failed:  # noqa: BLE001
        _LOG.warning("rigdesk_prompt_failed", f"RigDesk {prompt.pc}: the request {prompt.ask} shown on the PC failed: {type(failed).__name__}: {failed}", pc=prompt.pc)
    finally:
        if desks.prompts.get(prompt.ask) is prompt:
            desks.prompts.pop(prompt.ask, None)


async def _while_open(desks: Desks, prompt: Prompt, shown: Awaitable[str]) -> str | None:
    """What the PC said, or None once the operator's ask no longer waits or an agent holds the PC, or cancelled once a phone's status card no
    longer waits: the prompt is then taken away."""
    task = scoped(f"rigdesk-prompt-shown-{prompt.ask}", shown)
    unwaited = 0
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=OPEN_EVERY_S)
            if task.done():
                break
            if desks.held_on(prompt.pc) is not None:
                return None
            waits = prompt.yes == "grant" or (prompt.yes == "operator" and prompt.operator_said) or await desks.host.confirming(prompt.seat, prompt.ask) is not None
            unwaited = 0 if waits else unwaited + 1
            if unwaited >= SETTLE_LOOKS:
                return "cancelled" if prompt.yes == "person" else None
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _shown(desks: Desks, prompt: Prompt) -> str:
    tap = await desks.one_tap(prompt.pc)
    if prompt.yes == "grant" and tap is not None and tap.no_tap and not prompt.knocked_assigned:
        prompt.knocked_assigned = True
        said = await _offered(desks, prompt)
        # Only the phone's own answer stands: its yes, its no, or its person not answering it in time. Anything else reached no one.
        if said in ("allow", "deny", "lapsed"):
            return said
        _LOG.info("rigdesk_no_tap_unreached", f"RigDesk {prompt.pc}: the no-tap knock for {prompt.ask} did not reach the phone ({said}), so it is asked by notification",
                  pc=prompt.pc)
    if tap is not None and tap.state == "ready" and tap.phone is not None:
        prompt.phone = tap.phone
        return await _one_tap(desks, prompt, tap.phone)
    if tap is not None and tap.state == "assistant_offline":
        await _unreached(desks, prompt, tap.why)
    return await _offered(desks, prompt)


async def _unreached(desks: Desks, prompt: Prompt, why: str) -> None:
    """The phone's one notification could not be shown, so the bridge's knock asks instead: said as a warning, and told to the agent."""
    _LOG.warning("rigdesk_one_tap_unreached", f"RigDesk {prompt.pc}: {prompt.ask} could not be shown on the phone through Rig Assistant ({why}); the bridge's knock asks instead",
                 pc=prompt.pc)
    words = (f"RigDesk: your desk/request for {prompt.pc} could not be shown on the phone through Rig Assistant: {why}. RigDesk on the phone is asked "
             "instead, which the person there sees only while its screen sharing is on.")
    await desks.tell_seat(prompt.pc, prompt.agent, prompt.seat, words, f"one-tap-unreached:{prompt.ask}")


async def _one_tap(desks: Desks, prompt: Prompt, phone: str) -> str:
    """The request as the phone's one notification; its Accept, once the phone is ready, sends the bridge's offer marked accepted, whose answer
    is this one's. Said as the PC's offer is: allow, deny, lapsed, or why it could not be shown. The notification goes when this ends."""
    unnamed = await desks.one_tap_unnamed(prompt.pc)
    if unnamed is not None:
        return f"refused: {unnamed}"
    prompt.phone_said = asyncio.get_running_loop().create_future()
    asked = JoinAsked(phone=phone, ask=prompt.ask, nonce=prompt.nonce, agent_id=prompt.agent, agent_title=prompt.title, graph=prompt.graph,
                      operator=await desks.operator_name(), lapse_s=ONE_TAP_LAPSE_S)
    try:
        await PROVIDED.ask(JOIN_REQUEST, asked)
    except Refused as unreached:
        await _unreached(desks, prompt, unreached.rendered)
        return await _offered(desks, prompt)
    try:
        try:
            said = await asyncio.wait_for(asyncio.shield(prompt.phone_said), ONE_TAP_LAPSE_S)
        except TimeoutError:
            return "lapsed"
        if said["said"] == "deny":
            return "deny"
        if said["said"] == "failed":
            return f"refused: {said['reason'] or 'the phone could not start sharing'}"
        prompt.accepted = True
        return await _offered(desks, prompt)
    finally:
        prompt.phone_said = None
        try:
            await PROVIDED.ask(JOIN_END, JoinEnded(phone=phone, ask=prompt.ask))
        except Refused as unended:
            _LOG.warning("rigdesk_one_tap_unended", f"RigDesk {prompt.pc}: {prompt.ask} could not be taken off {phone}, it lapses there: {unended.rendered}", pc=prompt.pc)


async def phone_said(host: PluginHost, said: PhoneJoinSaid) -> str:
    """rig-assistant passes on what a phone said of a one-tap request: it counts only for that request's prompt, from the phone it was shown on,
    with its nonce, while the prompt waits for it."""
    from . import knocks
    from .desks import Desks  # noqa: PLC0415 (desks imports this module)
    desks = host.live(Desks)
    if said["ask"] in desks.knocks:
        return knocks.phone_said(desks, said)
    prompt = desks.prompts.get(said["ask"])
    waiting = None if prompt is None else prompt.phone_said
    if (prompt is None or waiting is None or waiting.done() or prompt.phone != said["phone"]
            or not hmac.compare_digest(said["nonce"].encode(), prompt.nonce.encode())):
        return "not waited for"
    waiting.set_result(said)
    return "taken"


async def _offered(desks: Desks, prompt: Prompt) -> str:
    """The agent in the PC's own prompt, answered by an offer event; taken away with POST /offer/end when Rig answers first."""
    url, headers = desks.offer_at(prompt.pc)
    prompt.offered = asyncio.get_running_loop().create_future()
    body = {"agent": {"id": prompt.agent, "title": prompt.title, "graph": prompt.graph}, "ask": prompt.ask, "nonce": prompt.nonce}
    if prompt.accepted:
        body["accepted"] = True
    elif prompt.yes == "grant" and prompt.pc in desks.assigned_pcs(prompt.agent, prompt.graph):
        body["assigned"] = True
    async with desks.http.post(f"{url}/offer", json=body, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as answer:
        said: dict[str, Any] = await answer.json(content_type=None) if answer.content_type == "application/json" else {}
        if answer.status != 200:
            return f"{said.get('code') or f'HTTP {answer.status}'}: {said.get('error') or 'refused'}"
    try:
        return await prompt.offered
    except asyncio.CancelledError:
        try:
            async with desks.http.post(f"{url}/offer/end", json={"ask": prompt.ask}, headers=headers, timeout=aiohttp.ClientTimeout(total=15)):
                pass
        except (aiohttp.ClientError, TimeoutError, OSError) as failed:
            _LOG.warning("rigdesk_prompt_unended", f"RigDesk {prompt.pc}: the request {prompt.ask} could not be taken off the PC, it lapses there: {failed}", pc=prompt.pc)
        raise


async def _hang_up(desks: Desks, prompt: Prompt) -> None:
    """The PC let the agent in, but Rig will not join it: the bridge hangs up the connection it holds for the ask, so the PC's "joined" goes now."""
    url, headers = desks.offer_at(prompt.pc)
    try:
        async with desks.http.post(f"{url}/offer/end", json={"ask": prompt.ask}, headers=headers, timeout=aiohttp.ClientTimeout(total=15)):
            pass
    except (aiohttp.ClientError, TimeoutError, OSError) as failed:
        _LOG.warning("rigdesk_prompt_unended", f"RigDesk {prompt.pc}: the connection let in for {prompt.ask} could not be hung up, it lapses there: {failed}", pc=prompt.pc)


async def _settled(desks: Desks, prompt: Prompt, said: str) -> None:
    """The person at the PC answered first: the operator's ask is answered as they did. Taken off the open prompts first, so the Then's end()
    does not cancel this answer while it runs."""
    desks.prompts.pop(prompt.ask, None)
    if desks.held_on(prompt.pc) is not None:
        _LOG.warning("rigdesk_prompt_held", f"RigDesk {prompt.pc}: the answer to {prompt.ask} on the PC was ignored, as an agent holds the PC", pc=prompt.pc)
        if prompt.operator_said:
            await _unjoined(desks, prompt, None)
        return
    if prompt.operator_said:
        await _answered_after_accept(desks, prompt, said)
        return
    choice = "accept" if said == "allow" else "deny"
    if said == "allow":
        desks.person_answered.add(prompt.ask)
    try:
        done = await desks.host.confirm_answered(prompt.seat, prompt.ask, choice, f"rigdesk:{prompt.pc}")  # type: ignore[attr-defined]
    except BaseException:
        desks.person_answered.discard(prompt.ask)
        raise
    if done != "answered":
        desks.person_answered.discard(prompt.ask)
        return
    words = (f"RigDesk: the person at {prompt.pc} {'allowed' if said == 'allow' else 'refused'} your desk/request on the PC itself, "
             "so they answered it rather than the operator.")
    await desks.tell_seat(prompt.pc, prompt.agent, prompt.seat, words, f"prompt:{prompt.ask}")


async def _answered_after_accept(desks: Desks, prompt: Prompt, said: str) -> None:
    """The person at a stock PC answered after the operator's Accept found no login: their Allow joins the agent over the connection they allowed."""
    from .desks import DeskRefused  # noqa: PLC0415 (desks imports this module)
    pc = prompt.pc
    if said == "deny":
        prompt.denied_ms = now_ms()
        if prompt.password == "trying":
            return  # the operator's Accept, still logging in, drops its login and tells the agent
        words = (f"RigDesk {pc}: denied by the person at {_clock(prompt.denied_ms)}: they dismissed your request on the device, so you did not join {pc}"
                 f"{_though(prompt)}. {_again(prompt)}")
    else:
        identity = await desks.host.roster.identity(prompt.seat)
        if identity is None or identity.agent != prompt.agent:
            _LOG.warning("rigdesk_prompt_gone", f"RigDesk {pc}: the person allowed {prompt.ask}, but {prompt.agent} no longer stands at its seat, so nobody joined", pc=pc)
            return
        if prompt.yes == "grant" and pc not in desks.assigned_pcs(prompt.agent, prompt.graph):
            await _hang_up(desks, prompt)
            words = (f"RigDesk: the person at {pc} allowed you on the device, but the operator unassigned {pc} from you meanwhile, so you did not join {pc}. "
                     "desk/request asks the operator to let you join it.")
            await desks.tell_seat(pc, prompt.agent, prompt.seat, words, f"prompt:{prompt.ask}")
            return
        try:
            await desks.join_approved(pc, prompt.agent, prompt.graph, prompt.seat.node, prompt.title, prompt.ask, via="assigned" if prompt.yes == "grant" else "link")
        except (DeskRefused, aiohttp.ClientError, TimeoutError, OSError) as failed:
            mine = desks.held_by(prompt.agent, prompt.graph)
            if mine is not None and mine.pc == pc:
                return  # the operator's Accept logged in meanwhile, and said so
            words = f"RigDesk: the person at {pc} allowed you on the device, but you did not join {pc}: {failed}. {_again(prompt)}"
        else:
            how = (f"{pc} let you in as assigned to you, by its person's no-tap setting or their Allow, so you joined {pc} with no password. "
                   if prompt.knocked_assigned and not prompt.accepted else
                   f"the person at {pc} allowed you on the device, so you joined {pc} over the connection they allowed, with no password. ")
            words = f"RigDesk: {how}Its session is yours until you desk/leave or the human ends the share. desk/<tool> acts there."
    await desks.tell_seat(pc, prompt.agent, prompt.seat, words, f"prompt:{prompt.ask}")


async def _unjoined(desks: Desks, prompt: Prompt, said: str | None) -> None:
    """The operator accepted and no login succeeded, and the device's prompt ended with no Allow: the agent is told it did not join, and why."""
    pc, holder = prompt.pc, desks.held_on(prompt.pc)
    if holder is not None and holder.agent == prompt.agent:
        return
    why = (f"{holder.title} joined {pc} while the person there was asked, so the prompt was taken away" if holder is not None else
           "nobody answered the prompt on the device by " + _clock(now_ms()) if said in (None, "lapsed") else
           f"the device could not ask the person there: {said}")
    await desks.tell_seat(pc, prompt.agent, prompt.seat, f"RigDesk: you did not join {pc}{_though(prompt)}: {why}. {_again(prompt)}", f"prompt:{prompt.ask}")


def _though(prompt: Prompt) -> str:
    return {"operator": ", though the operator accepted it", "grant": ", though it is assigned to you", "person": ""}[prompt.yes]


def _again(prompt: Prompt) -> str:
    return "desk/join asks again." if prompt.yes == "grant" else "desk/request asks again."


def _clock(at_ms: int) -> str:
    import time  # noqa: PLC0415
    return time.strftime("%H:%M:%S", time.localtime(at_ms / 1000))
