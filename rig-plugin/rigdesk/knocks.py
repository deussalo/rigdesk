"""desk/connect by a RustDesk ID alone: with no password, the device's person or the operator in Rig lets the agent in, for one session.

Rig raises no approval before dialing. It files one card in Rig and asks the device at the same time. A phone Rig Assistant links to, because its
hello says this ID, gets the one-tap notification. Any other device gets the bridge's knock, which a stock PC shows as RustDesk's own
click-to-accept prompt. The first yes joins the agent and the other side is withdrawn: the card when the device said yes, the notification and
the knock when the operator did. A Deny on either side, or Cancel in Rig, ends the request.

For a linked phone the card offers Accept and Cancel. Rig's Accept sends a knock under Rig's signature, vouched accepted in Rig
(base::rig_knock::Vouch::RigAccepted), and the phone lets that knock in with no tap while its screen sharing runs. With sharing off, Android lets
nothing capture the screen without the person's own tap, so the notification stays up and the agent is told so. For any other device the card
offers Cancel alone: a stock RustDesk takes no word of Rig's in place of its person's click.

The routes go in order: the linked phone's own tailnet address, then our PCs on the tailnet that answer, then the ID server. A knock under the
wrong ID is refused "Offline" before anyone is asked, as RustDesk and RigDesk both check the ID a login names, and the next route is tried. Each
route gets its own rigdesk-bridge in knock-once mode (--once with no password): it dials nothing until POST /offer knocks, and the connection the
person allowed is its one session.

Trust: linking needs no settings. A phone links by the RustDesk ID its Rig Assistant hello reports, and the tailnet vouches for that report: the
phone's socket is Rig's own, open to the operator alone and published on the tailnet alone. A false report misplaces a notification and nothing
more: the device dialed still checks that the login names its own ID, and a phone admits a knock vouched accepted only for an ask its own person
accepted (one_tap), or one vouched accepted in Rig only under Rig's pairing key."""
from __future__ import annotations

import asyncio
import hmac
import secrets
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import aiohttp

from core.sdk.attention import Then, Titled
from core.sdk.base import event_log, JsonObject
from core.sdk.host import PROVIDED, scoped, TASKS
from core.sdk.model import Choice, Choices, Refused, SeatId

from . import adhoc, prompts

if TYPE_CHECKING:
    from .desks import AdHoc, Desks, PcLink

_LOG = event_log(__name__)
# The operator's Accept goes here, as __init__.KNOCK_CONFIRMED names it.
KNOCK_CONFIRMED = "rigdesk.knock_confirmed"
ACCEPT_CANCEL = Choices(choices=(Choice(id="accept", label="Accept", tone="allow"), Choice(id="cancel", label="Cancel", tone="deny")), safe_choice="cancel")
# What a phone refuses a knock accepted in Rig with while its screen sharing is off: base::rig_knock::RIG_ACCEPT_UNSHARED, word for word.
RIG_ACCEPT_UNSHARED = "Screen sharing is off on this phone, so only its person's tap can let the agent in"
# How long the operator's Accept waits to say what came of it; after that the agent is told by a message of its own.
RIG_ANSWER_S = 90.0
POLL_S = 0.5

type Vouch = Literal["none", "accepted", "rig_accepted"]
type Outcome = str  # joined, deny, lapsed, cancelled, or "refused: <why>"


@dataclass
class Knock:
    """One desk/connect by ID alone, from its card to its end."""
    ask: str
    name: str
    target: adhoc.Target
    kept: AdHoc
    seat: SeatId
    agent: str
    graph: str
    title: str
    then: JsonObject
    phone: str | None = None
    routes: list[adhoc.Route] = field(default_factory=list[adhoc.Route])
    nonce: str = field(default_factory=lambda: secrets.token_hex(16))
    # The route whose knock-once bridge is up now; once a route reaches the device, later knocks go there too.
    route: adhoc.Route | None = None
    tried: list[str] = field(default_factory=list[str])
    offered: asyncio.Future[str] | None = None
    phone_said: asyncio.Future[prompts.PhoneJoinSaid] | None = None
    rig_accepted: asyncio.Event = field(default_factory=asyncio.Event)
    rig_tried: bool = False
    # What the operator's Accept says back, while it waits for it (RIG_ANSWER_S).
    rig_answer: asyncio.Future[str] | None = None
    task: asyncio.Task[None] | None = None
    joined: bool = False
    relay: adhoc.Relay = "private"


async def start(desks: Desks, ask: str, given_id: str, why: str, agent: str, graph: str, seat: SeatId, title: str, activation_id: str | None,
                relay: adhoc.Relay = "private") -> dict[str, Any]:
    """Files the card and starts asking the device; what the agent is told now. Raises DeskRefused for an ID that cannot be asked."""
    target, name, kept = await desks.knock_begin(given_id, agent, graph)
    try:
        routes, phones = await desks.knock_routes(target, kept, agent, relay)
        if not routes:
            from .desks import DeskRefused
            raise DeskRefused(f"{target.id} was not dialed: no phone or PC of ours on the tailnet answers to it" + desks.no_relay(target, relay))
        via = _via(routes)
        tap = prompts.one_tap_of(target.id, phones)
        operator = await desks.operator_name()
        phone = tap.phone if tap.state == "ready" and operator else None
        then: JsonObject = {"agent": agent, "graph": graph, "id": target.id, "ask": ask}
        if phone is not None:
            reason = Titled(f"Asks to join RustDesk ID {target.id}, phone {phone}: {why.strip()}",
                            f"{via} The phone asks its person too, as one notification. Accept lets the agent in for one session now, while the phone's screen "
                            "sharing runs. With sharing off, only the person's tap can let the agent in, because Android requires it. Cancel withdraws the "
                            "request on both sides. The first answer wins.")
            offered = ACCEPT_CANCEL
        else:
            reason = Titled(f"Asks to join RustDesk ID {target.id}: {why.strip()}",
                            f"{via} {target.id} asks its own person on the device: a stock RustDesk shows its click-to-accept prompt. Rig cannot answer that prompt, "
                            f"so Cancel is the one choice here: it withdraws the request.{_unlinked(tap, operator)}")
            offered = prompts.CANCEL_ONLY
        knock = Knock(ask, name, target, kept, seat, agent, graph, title, then, phone, routes, relay=relay)
        desks.knocks[ask] = knock
        state = await desks.host.confirm(seat, ask, reason, activation_id, Then(provision=KNOCK_CONFIRMED, given=then, operator_only=True), offered)
    except BaseException:
        desks.knocks.pop(ask, None)
        await desks.knock_ended(name)
        raise
    knock.task = TASKS.spawn(f"rigdesk-knock-{ask}", _knocking(desks, knock))
    how = (f"phone {phone} asks its person as one notification, and the operator can Accept or Cancel in Rig; the first answer wins. The operator's Accept "
           "lets you in only while the phone's screen sharing runs, since Android lets only the person's tap start it" if phone is not None else
           f"{target.id} asks its person on the device, and the operator can only Cancel in Rig. Only the person at the device can let you in, since Rig "
           "cannot answer a stock RustDesk's accept prompt")
    return {"id": target.id, "joined": False, "ask": ask, "state": state,
            "said": (f"Nothing is joined yet, and nothing needed approval to dial: {how}. Your next input says when the session is up, or that the request "
                     "was denied, cancelled or lapsed. A decision cancel means the operator withdrew it in Rig.")}


def _via(routes: list[adhoc.Route]) -> str:
    """The card's first sentence: where Rig dials, so a public ID server is never used unseen."""
    return "Dialed " + ", then ".join(route.words for route in routes) + "."


def _unlinked(tap: prompts.OneTap, operator: str) -> str:
    if tap.state == "ready" and not operator:
        return (f" Phone {tap.phone} says this ID, but plugins.rigdesk.operator_name is empty, so no notification may name who the agent works for, "
                "and RigDesk on the phone asks instead, only while its screen sharing is on.")
    if tap.state == "assistant_offline":
        return f" {tap.why}, so RigDesk on the phone asks instead, only while its screen sharing is on."
    return ""


async def rig_accepted(desks: Desks, ask: str, agent: str) -> str:
    """The operator's Accept in Rig: the phone is knocked on, vouched accepted in Rig. What came of it, as the agent reads it."""
    knock = desks.knocks.get(ask)
    if knock is None or knock.agent != agent or knock.task is None or knock.task.done():
        return "The operator accepted, but nothing was dialed: the request had ended already, or Rig restarted since. desk/connect again if you still need it."
    if knock.phone is None:
        return (f"The operator accepted, but a stock RustDesk takes no word of Rig's for its person's click: the person at {knock.target.id} must allow it "
                "on the device. Your next input says what they do.")
    knock.rig_answer = asyncio.get_running_loop().create_future()
    knock.rig_accepted.set()
    try:
        return await asyncio.wait_for(asyncio.shield(knock.rig_answer), RIG_ANSWER_S)
    except TimeoutError:
        knock.rig_answer = None
        return f"The operator accepted, and Rig is still letting you in to {knock.target.id}. Your next input says when the session is up, or why not."


def answered(desks: Desks, link: PcLink, event: dict[str, Any]) -> None:
    """A knock-once bridge's offer event: the device's answer to this knock, counted only from its own bridge, for its ask, with its nonce."""
    knock = desks.knocks.get(str(event.get("ask") or ""))
    nonce, answer = event.get("nonce"), event.get("answer")
    if (knock is None or knock.name != link.name or knock.offered is None or knock.offered.done() or not isinstance(nonce, str)
            or not isinstance(answer, str) or not hmac.compare_digest(nonce.encode(), knock.nonce.encode())):
        return
    knock.offered.set_result(answer)


def phone_said(desks: Desks, said: prompts.PhoneJoinSaid) -> str:
    """What the linked phone said of its notification, counted only from that phone, with this knock's nonce, while it waits for it."""
    knock = desks.knocks.get(said["ask"])
    waiting = None if knock is None else knock.phone_said
    if (knock is None or waiting is None or waiting.done() or knock.phone != said["phone"]
            or not hmac.compare_digest(said["nonce"].encode(), knock.nonce.encode())):
        return "not waited for"
    waiting.set_result(said)
    return "taken"


async def end_all(desks: Desks) -> None:
    tasks = [knock.task for knock in desks.knocks.values() if knock.task is not None]
    desks.knocks.clear()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def _knocking(desks: Desks, knock: Knock) -> None:
    outcome: Outcome = "lapsed"
    try:
        for _ in range(prompts.SHOWS):
            outcome = await (_phone_round(desks, knock) if knock.phone is not None else _knock_round(desks, knock))
            if outcome != "lapsed":
                break
        await _finished(desks, knock, outcome)
    except asyncio.CancelledError:
        raise
    except Exception as failed:
        _LOG.warning("rigdesk_knock_failed", f"RigDesk {knock.name}: the desk/connect {knock.ask} failed: {type(failed).__name__}: {failed}", pc=knock.name)
        await _finished(desks, knock, f"refused: Rig failed while asking: {type(failed).__name__}: {failed}")
    finally:
        if desks.knocks.get(knock.ask) is knock:
            desks.knocks.pop(knock.ask, None)
        if not knock.joined:
            await desks.knock_ended(knock.name)


async def _say(desks: Desks, knock: Knock, words: str, key: str) -> None:
    """To the agent: as the operator's Accept's answer while it waits for one, else as a message of its own."""
    if knock.rig_answer is not None and not knock.rig_answer.done():
        knock.rig_answer.set_result(words)
        return
    await desks.tell_seat(knock.name, knock.agent, knock.seat, words, key)


async def _finished(desks: Desks, knock: Knock, outcome: Outcome) -> None:
    if not knock.rig_accepted.is_set():
        await desks.host.route_ended(knock.seat, KNOCK_CONFIRMED, knock.then)
    if outcome in ("joined", "cancelled"):
        return  # joined said so as it joined; a cancel is core's decision, which the agent is told
    target = knock.target.id
    why = {"deny": f"the person at {target} denied it", "lapsed": f"nobody let you in by {time.strftime('%H:%M:%S')}"}.get(outcome)
    words = f"RigDesk: you did not join {target}: {why or outcome.removeprefix('refused: ')}. desk/connect asks again."
    await _say(desks, knock, words, f"knock:{knock.ask}")


async def _phone_round(desks: Desks, knock: Knock) -> Outcome:
    """One showing of the phone's notification, with Rig's Accept beside it: who answers first decides."""
    phone = knock.phone
    assert phone is not None
    loop = asyncio.get_running_loop()
    knock.phone_said = loop.create_future()
    asked = prompts.JoinAsked(phone=phone, ask=knock.ask, nonce=knock.nonce, agent_id=knock.agent, agent_title=knock.title, graph=knock.graph,
                              operator=await desks.operator_name(), lapse_s=prompts.ONE_TAP_LAPSE_S)
    try:
        await PROVIDED.ask(prompts.JOIN_REQUEST, asked)
    except Refused as unreached:
        knock.phone_said = None
        knock.phone = None
        _LOG.warning("rigdesk_knock_unreached", f"RigDesk {knock.name}: {knock.ask} could not be shown on {phone} ({unreached.rendered}); the knock asks instead", pc=knock.name)
        await desks.tell_seat(knock.name, knock.agent, knock.seat, f"RigDesk: your desk/connect could not be shown on phone {phone} through Rig Assistant: "
                              f"{unreached.rendered}. RigDesk on the phone is asked instead, which the person sees only while its screen sharing is on.",
                              f"knock-unreached:{knock.ask}")
        return await _knock_round(desks, knock)
    try:
        deadline = loop.time() + prompts.ONE_TAP_LAPSE_S
        while True:
            said = await _first(desks, knock, deadline)
            if said in ("lapsed", "cancelled"):
                return said
            if said == "rig":
                knock.rig_tried = True
                answer = await _dial(desks, knock, "rig_accepted")
                if answer == f"refused: {RIG_ACCEPT_UNSHARED}":
                    await _say(desks, knock, f"The operator accepted, but you have not joined {knock.target.id} yet: screen sharing is off on phone {phone}, and "
                               "Android lets nothing capture the screen without its person's own tap. The notification stays up on the phone; your next input "
                               "says when they accept or deny it, or that it lapsed.", f"knock-unshared:{knock.ask}")
                    continue
                return await _answered(desks, knock, answer, "the operator's Accept in Rig")
            assert knock.phone_said is not None and knock.phone_said.done()
            told = knock.phone_said.result()
            if told["said"] == "deny":
                return "deny"
            if told["said"] == "failed":
                return f"refused: {told['reason'] or 'the phone could not start sharing'}"
            return await _answered(desks, knock, await _dial(desks, knock, "accepted"), f"the person's Accept on phone {phone}")
    finally:
        knock.phone_said = None
        try:
            await PROVIDED.ask(prompts.JOIN_END, prompts.JoinEnded(phone=phone, ask=knock.ask))
        except Refused as unended:
            _LOG.warning("rigdesk_knock_unended", f"RigDesk {knock.name}: {knock.ask} could not be taken off {phone}, it lapses there: {unended.rendered}", pc=knock.name)


async def _first(desks: Desks, knock: Knock, deadline: float) -> Literal["phone", "rig", "lapsed", "cancelled"]:
    """Whichever comes first: the phone's answer, the operator's Accept, Cancel in Rig, or the notification's lapse."""
    loop = asyncio.get_running_loop()
    unwaited, looked = 0, loop.time()
    while True:
        assert knock.phone_said is not None
        if knock.phone_said.done():
            return "phone"
        if knock.rig_accepted.is_set() and not knock.rig_tried:
            return "rig"
        if loop.time() >= deadline:
            return "lapsed"
        if not knock.rig_accepted.is_set() and loop.time() - looked >= prompts.OPEN_EVERY_S:
            looked = loop.time()
            unwaited = 0 if await desks.host.confirming(knock.seat, knock.ask) is not None else unwaited + 1
            if unwaited >= prompts.SETTLE_LOOKS:
                return "cancelled"
        await asyncio.wait({knock.phone_said}, timeout=min(POLL_S, max(deadline - loop.time(), 0.01)))


async def _knock_round(desks: Desks, knock: Knock) -> Outcome:
    """One knock with nothing vouched: the device's own prompt asks its person, and Cancel in Rig withdraws it."""
    task = scoped(f"rigdesk-knock-dial-{knock.ask}", _dial(desks, knock, "none"))
    unwaited = 0
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=prompts.OPEN_EVERY_S)
            if task.done():
                break
            unwaited = 0 if await desks.host.confirming(knock.seat, knock.ask) is not None else unwaited + 1
            if unwaited >= prompts.SETTLE_LOOKS:
                return "cancelled"
        return await _answered(desks, knock, task.result(), f"the person's Allow at {knock.target.id}")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _answered(desks: Desks, knock: Knock, answer: str, by: str) -> Outcome:
    if answer != "allow":
        return {"deny": "deny", "lapsed": "lapsed"}.get(answer, answer if answer.startswith("refused: ") else f"refused: {answer}")
    assert knock.route is not None
    held, words = await desks.knock_joined(knock.name, knock.kept, knock.target, knock.route, knock.agent, knock.graph, knock.seat.node, knock.title, knock.ask)
    knock.joined = True
    _LOG.info("rigdesk_knock_joined", f"RigDesk {knock.name}: {knock.title} joined {knock.target.id} on {by}, through {words}", pc=knock.name)
    if not knock.rig_accepted.is_set():
        await desks.host.route_ended(knock.seat, KNOCK_CONFIRMED, knock.then)
    await _say(desks, knock, f"RigDesk: you joined {knock.target.id} on {by}, through {words}, as {held.pc}. Its session is yours until you desk/leave, the "
               f"person there ends it, or {adhoc.IDLE_MS // 60_000} minutes pass without a desk call; desk/<tool> acts there.", f"knock:{knock.ask}")
    return "joined"


async def _dial(desks: Desks, knock: Knock, vouch: Vouch) -> str:
    """The knock on the route that reached the device, or on each route in turn until one does: what the device answered (allow, deny, lapsed,
    or refused: <its words>). A route that is not the device, refusing the knock's ID, or that never showed it, gives way to the next."""
    while True:
        if knock.route is None:
            if not knock.routes:
                tried = "; ".join(knock.tried) or "no route was found"
                return f"refused: {knock.target.id} answered on no route Rig knows ({tried}){desks.no_relay(knock.target, knock.relay)}"
            route = knock.routes.pop(0)
            link = await desks.knock_bridge(knock.name, knock.kept, knock.target, route)
            if isinstance(link, str):
                knock.tried.append(f"{route.words}: {link}")
                continue
            knock.route = route
        answer = await _offer(desks, knock, vouch)
        if answer == f"refused: {adhoc.NOT_THIS_PC}" or answer.startswith(("lapsed: ", "unreached: ")):
            knock.tried.append(f"{knock.route.words}: " + ("not this ID" if answer.endswith(adhoc.NOT_THIS_PC) else answer))
            await desks.knock_dropped(knock.name, knock.kept)
            knock.route = None
            continue
        return answer


async def _offer(desks: Desks, knock: Knock, vouch: Vouch) -> str:
    url, headers = desks.offer_at(knock.name)
    knock.offered = asyncio.get_running_loop().create_future()
    body: dict[str, Any] = {"agent": {"id": knock.agent, "title": knock.title, "graph": knock.graph}, "ask": knock.ask, "nonce": knock.nonce}
    if vouch != "none":
        body[vouch] = True
    try:
        async with desks.http.post(f"{url}/offer", json=body, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as answer:
            said: dict[str, Any] = await answer.json(content_type=None) if answer.content_type == "application/json" else {}
            if answer.status != 200:
                return f"unreached: {said.get('code') or f'HTTP {answer.status}'}: {said.get('error') or 'refused'}"
    except (aiohttp.ClientError, TimeoutError, OSError) as failed:
        return f"unreached: its rigdesk-bridge did not answer: {failed}"
    try:
        return await knock.offered
    except asyncio.CancelledError:
        try:
            async with desks.http.post(f"{url}/offer/end", json={"ask": knock.ask}, headers=headers, timeout=aiohttp.ClientTimeout(total=15)):
                pass
        except (aiohttp.ClientError, TimeoutError, OSError) as failed:
            _LOG.warning("rigdesk_knock_unended", f"RigDesk {knock.name}: the knock {knock.ask} could not be taken off the device, it lapses there: {failed}", pc=knock.name)
        raise
