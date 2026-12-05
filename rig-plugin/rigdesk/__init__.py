"""RigDesk: hands a RigDesk PC's session to a Rig agent. A share link from the viewer, given to an agent, lets it call desk/join(link);
from then on desk/<tool> drives that PC through the PC's own agent API, and what the human does there reaches the agent as Rig messages.
The fork's source: https://github.com/deussalo/rigdesk (AGPL-3.0); Rig talks to it over HTTP only."""
from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Mapping
from http import HTTPStatus
from pathlib import Path
from typing import Annotated, Any, Literal, NotRequired, TypedDict, cast

import aiohttp
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

from core.sdk.attention import Confirmed, Then, ThenSpent, Titled
from core.sdk.base import as_object, JsonObject, new_id, now_ms, View
from core.sdk.contrib import ContributionDescriptor, RouteContribution, ToolBranch
from core.sdk.host import Live, mcp_capability, plugin_capability, PluginHost, provider, Provision, RigReach
from core.sdk.model import AgentId, Choice, Choices, GraphName, NodeId, PluginCode, Refused, RefusedOutcome, SeatId
from core.sdk.policy import OPERATOR
from core.sdk.routes import endpoint, NoParams, Params, Request
from core.sdk.tools import (Answer, BranchTool, Call, gloss_of, ImageContent, SecretArg, TextContent, TOOL_LIMIT_S, ToolAnswer, ToolContent, ToolDef,
                            ToolInput, UpstreamSchema)

from . import adhoc, knocks, prompts
from .desks import CALL_LIMIT_S, CONNECT_ASK_S, ID, MCP_CALL_LIMIT_S, NATIVE, REPORTED, SHELL_LIMIT_S, ConnectAsk, DeniedByPerson, Desks, DeskRefused, Grantee, InviteAsk, Held, PasswordGone, PhoneAsk, NotLoggedIn, PcEntry, PcServer, RigdeskSettings, ShellLevel, SECRETS, failure, secret_files
from .health import figures_json, series
from .shots import inline
from .desks import PcName as DeskName

BRANCH = "desk"
CAPABILITY = mcp_capability(BRANCH)
REFUSED = PluginCode(f"{ID}.refused")
DOWN = PluginCode(f"{ID}.pc_down")
UNSHARED = PluginCode(f"{ID}.no_session")
SHELL_NOT_ALLOWED = PluginCode(f"{ID}.shell_not_allowed")
OPERATOR_UNNAMED = PluginCode(f"{ID}.operator_unnamed")
SYSTEM_NOT_GRANTED = PluginCode(f"{ID}.system_not_granted")
# The PC's own refusals on its agent shell, each passed on under its own code.
PC_SHELL_CODES: dict[str, HTTPStatus] = {"shell_off": HTTPStatus.FORBIDDEN, "shell_paused": HTTPStatus.FORBIDDEN, "blocked": HTTPStatus.FORBIDDEN,
                                         "jobs_full": HTTPStatus.TOO_MANY_REQUESTS, "no_job": HTTPStatus.NOT_FOUND}


NO_SESSION = ("you hold no RigDesk session. To join a PC, call desk/join(pc) for one assigned to you (desk/pcs lists every PC and which are yours), "
              "desk/join(link) with a share link from the human at the PC, desk/connect(id) with its RustDesk ID, and its password if you were given one, "
              "or desk/request(pc, why) to ask the operator.")


def _unshared(desks: Desks, agent: str, graph: str, words: str = NO_SESSION) -> str:
    """A refusal for want of a session, led by why the agent's last one ended when it ended without its asking."""
    why = desks.ended_why(agent, graph)
    return words if why is None else f"{why} {words[0].upper()}{words[1:]}"


REQUEST_CONFIRMED = Provision("rigdesk.request_confirmed", TypeAdapter(Confirmed), TypeAdapter(str))
CONNECT_CONFIRMED = Provision("rigdesk.connect_confirmed", TypeAdapter(Confirmed), TypeAdapter(str))
KNOCK_CONFIRMED = Provision(knocks.KNOCK_CONFIRMED, TypeAdapter(Confirmed), TypeAdapter(str))
# A desk/connect with a password: "always" joins and keeps the password, so that agent's later desk/connect to the ID joins with no ask.
CONNECT_CHOICES = Choices(choices=(Choice(id="accept", label="Join once", tone="allow"), Choice(id="always", label="Always allow", tone="allow"),
                                   Choice(id="deny", label="Deny", tone="deny")), safe_choice="deny")
INVITE_CONFIRMED = Provision("rigdesk.invite_confirmed", TypeAdapter(Confirmed), TypeAdapter(str))
# A RigDesk PC's ask: "always" joins and grants that agent the PC, so its later desk/request or desk/join(pc) joins with no ask.
RIGDESK_CHOICES = Choices(choices=(Choice(id="accept", label="Join once", tone="allow"), Choice(id="always", label="Always allow", tone="allow"),
                                   Choice(id="deny", label="Deny", tone="deny")), safe_choice="deny")


type RequestKind = Literal["join", "assign"]


class Requested(TypedDict):
    pc: str
    agent: str
    graph: str
    kind: RequestKind
    ask: NotRequired[str]


REQUESTED: TypeAdapter[Requested] = TypeAdapter(Requested)


class ConnectAsked(TypedDict):
    agent: str
    graph: str
    id: str
    ask: str


CONNECT_ASKED: TypeAdapter[ConnectAsked] = TypeAdapter(ConnectAsked)


class InviteAsked(TypedDict):
    pc: str
    agent: str
    graph: str
    link: str


INVITE_ASKED: TypeAdapter[InviteAsked] = TypeAdapter(InviteAsked)


class JoinInput(ToolInput):
    link: str | None = Field(default=None, description="The share link or invite the human gave you: rigdesk://<pc>/<grant>#<secret>. It works once.")
    pc: str | None = Field(default=None, description="Instead of a link: a PC assigned to you, by name.")


class LeaveInput(ToolInput):
    pass


class ConnectInput(ToolInput):
    id: str = Field(min_length=6, max_length=400, description="The PC's RustDesk ID as the operator gave it: the digits it shows (spaces allowed); "
                                                              "ID@host?key=<key> for a PC on a self-hosted ID server; ID@<tailnet address>[:port] to dial a PC directly over the tailnet "
                                                              "(100.64.0.0/10 or a *.ts.net name, no key); or the ID one of our RigDesk PCs shows.")
    password: SecretArg | None = Field(default=None, min_length=1, max_length=128, description="The PC's permanent password, or the one-time password it shows now, as the operator "
                                       "gave it; Rig keeps it in a file only Rig's user reads while the session lives, and never repeats it. Leave it out with none: the device's "
                                       "person, or the operator in Rig, then lets you in for one session.")
    why: str = Field(min_length=1, max_length=1000, description="What you need the PC for, in a sentence or two: unless it is one of our RigDesk PCs, the operator "
                                                                "reads it before deciding whether Rig dials it.")
    relay: adhoc.Relay = Field(default="private", description="Which ID server a bare ID goes through after the tailnet: \"private\", Rig's own (the default); "
                                                              "\"public\", RustDesk's public server, only when the PC is registered there and the operator said so. "
                                                              "The operator's card names the server. The tailnet is tried first either way.")


class RequestInput(ToolInput):
    pc: str = Field(description="The PC you need, by its name in Rig; desk/pcs lists them. A RigDesk PC takes it only while its own switch allows sessions started from Rig.")
    why: str = Field(min_length=1, max_length=1000, description="What you need it for, in a sentence or two; the operator reads it before deciding.")
    kind: RequestKind = Field(default="join", description="join: one session, now, until you leave or the human ends it. "
                                                           "assign: a standing grant, so you join it by name with desk/join(pc), across restarts, until unassigned.")


class PcsInput(ToolInput):
    pc: str | None = Field(default=None, description="One PC by name: its entry with its newest health sample in full.")


class ShellInput(ToolInput):
    command: str | None = Field(default=None, min_length=1, max_length=32 * 1024, description="What to run: in PowerShell on Windows, in bash on Linux. Omit it to read a job.")
    timeout_s: int | None = Field(default=None, ge=1, le=SHELL_LIMIT_S, description="How long it may run before the PC ends it; 60 by default. A job runs up to a day.")
    pc: str | None = Field(default=None, description="A RigDesk PC by name: runs there with no session and without touching its desktop, if the operator "
                                                     "allowed you its shell (desk/pcs says where). Omitted: the PC you joined.")
    run_as: Literal["system", "user"] | None = Field(default=None, alias="as", description="system runs it with the highest local rights, off every desktop: "
                                                                                           "SYSTEM on Windows, root on Linux; user as the signed-in user, refused with nobody "
                                                                                           "signed in. Default: the most you are allowed.")
    background: bool = Field(default=False, description="Start it as a job and answer its id at once; it outlives the call and Rig's restarts, a reboot ends it. "
                                                        "As system only; a PC runs at most 8.")
    job: str | None = Field(default=None, pattern=r"^j-[0-9a-f]{8}$", description="A job's id: answers its state and its output so far, instead of running anything.")


class AttachmentInput(ToolInput):
    id: str = Field(description="An image id from the human's message.")


class PassInput(ToolInput):
    model_config = ConfigDict(extra="allow", frozen=True, defer_build=True)


class DeskAnswer(ToolAnswer):
    model_config = ConfigDict(extra="allow", frozen=True, defer_build=True)


def _who(call: Call) -> tuple[str, str, str]:
    return str(call.contract.place.agent), str(call.graph), str(call.node)


def _refused(call: Call, refused: Exception) -> Answer:
    if isinstance(refused, DeskRefused):
        return call.refused(REFUSED, str(refused))
    if isinstance(refused, aiohttp.ClientError | TimeoutError | OSError):
        return call.refused(DOWN, f"the RigDesk PC did not answer: {failure(refused)}", None)
    raise refused


async def _join(desks: Desks, call: Call, given: JoinInput) -> Answer:
    agent, graph, node = _who(call)
    if (given.link is None) == (given.pc is None):
        return call.refused("invalid_params", "desk/join takes exactly one of link (a share link) or pc (a PC assigned to you)")
    title = await call.kernel.caller_title()
    try:
        held = (await desks.join(given.link, agent, graph, node, title) if given.link is not None
                else await desks.join_assigned(str(given.pc), agent, graph, node, title))
    except InviteAsk as invite:
        return await _ask_invite(desks, call, invite.pc, str(given.link))
    except PhoneAsk as phone:
        return await _ask_phone(desks, call, phone, title)
    except Exception as failed:  # noqa: BLE001
        return _refused(call, failed)
    return {"pc": held.pc, "joined": True, "said": (f"You own {held.pc}'s session and hold its input. desk/<tool> acts there; the human sees each call live. "
                                                    "Their own input goes first: while they use the PC your actions are refused, and work again once they have been "
                                                    "inactive for 5 s; after such a refusal you are told when. If they press Stop, your turn is cut short and every call is refused until they resume you; you are told when they do.")}


async def _ask_phone(desks: Desks, call: Call, asked: PhoneAsk, title: str) -> Answer:
    """An assigned agent's desk/join on a phone Rig could not log in to: the person there is asked on the phone, with no ask in Rig."""
    agent, graph, _ = _who(call)
    unnamed = await desks.one_tap_unnamed(asked.pc)
    if unnamed is not None:
        return call.refused(OPERATOR_UNNAMED, unnamed)
    open_now = prompts.open_on(desks, asked.pc)
    if open_now is not None and open_now.agent != agent:
        return call.refused(REFUSED, f"the person at {asked.pc} is being asked for {open_now.title} now; desk/join again once they have answered")
    if open_now is not None:
        return {"pc": asked.pc, "joined": False, "ask": open_now.ask,
                "said": (f"Not joined yet: your request {open_now.ask} is still waiting on the person at {asked.pc}, so nothing more was sent to the phone. "
                         "Your next input says when the session is up, or that they denied it or it lapsed.")}
    ask = new_id("desk")
    prompts.start(desks, asked.pc, ask, call.contract.place.seat, agent, graph, title, yes="grant", password=asked.unlogged.password)
    if ask not in desks.prompts:
        return call.refused(REFUSED, f"{asked.unlogged}, and the person at {asked.pc} was not asked: an agent holds {asked.pc} now")
    tap = await desks.one_tap(asked.pc)
    if tap is not None and tap.no_tap:
        return {"pc": asked.pc, "joined": False, "ask": ask,
                "said": (f"Not joined yet: {asked.unlogged}, so {asked.pc} is knocked as assigned to you. Its person lets an assigned agent in with no tap "
                         "while its screen sharing is on; with sharing off they are asked on the phone instead. Your next input says when the session is up, "
                         "or that they denied it or it lapsed.")}
    return {"pc": asked.pc, "joined": False, "ask": ask,
            "said": (f"Not joined yet: {asked.unlogged}, so the person at {asked.pc} is asked on the phone, as your standing grant stands in for the operator "
                     "but not for them. Nothing is joined until they accept; your next input says when the session is up, or that they denied it or it lapsed.")}


async def _ask_invite(desks: Desks, call: Call, pc: str, link: str) -> Answer:
    """The operator's ruling: on a PC where an agent may run commands, an invite its person made is claimed only once the operator accepts."""
    agent, graph, _ = _who(call)
    asked = new_id("desk")
    asks = f"Was given an invite to RigDesk PC {pc}, made by the person at {pc} from its tray"
    reason = (f"An agent holds a shell grant on {pc}, so the invite is claimed only once you accept.\n\nAccept joins it to {pc} now, for one session: until it "
              "leaves, or the person at the PC ends it from the tray. Deny claims nothing; the invite lapses on the PC after 15 minutes.")[:2000]
    # The link is useless without Rig's own bearer for that PC, so keeping it in the ask gives nobody anything they lacked.
    then: JsonObject = {"pc": pc, "agent": agent, "graph": graph, "link": link}
    state = await desks.host.confirm(call.contract.place.seat, asked, Titled(asks, reason), call.kernel.activation_id, Then(provision=INVITE_CONFIRMED.name, given=then, operator_only=True))
    return {"pc": pc, "joined": False, "ask": asked, "state": state,
            "said": (f"Nothing is claimed yet: an agent may run commands on {pc}, so the operator is asked to accept this invite, and the decision arrives "
                     "as your next input. The invite lapses on the PC after 15 minutes either way.")}


async def _invite_confirmed(host: PluginHost, asked: Confirmed) -> str:
    """The operator's Accept of an invite on a PC with a shell grant: the agent it was given to claims it now, if it still stands at its seat."""
    given = INVITE_ASKED.validate_python(asked["given"])
    seat = SeatId(GraphName(asked["graph"]), NodeId(asked["node"]))
    identity = await host.roster.identity(seat)
    if identity is None or identity.agent != given["agent"] or seat in await host.roster.closed((seat,)):
        raise ThenSpent(REFUSED, f"the invite to {given['pc']} was not claimed: {given['agent']} no longer stands at {seat.graph}/{seat.node}")
    try:
        held = await host.live(Desks).join(given["link"], given["agent"], given["graph"], seat.node, identity.label, approved=True)
    except DeskRefused as refused:
        raise Refused(REFUSED, f"{refused}; nothing was done") from refused
    except (aiohttp.ClientError, TimeoutError, OSError) as failed:
        raise Refused(DOWN, f"{given['pc']} did not answer: {failure(failed)}; nothing was done") from failed
    return (f"The operator accepted, and you joined {held.pc}: its session is yours until you desk/leave or the person at the PC ends it from the tray. "
            "desk/<tool> acts there.")


async def _connect(desks: Desks, call: Call, given: ConnectInput) -> Answer:
    agent, graph, node = _who(call)
    title = await call.kernel.caller_title()
    password = given.password.get_secret_value() if given.password is not None else await desks.granted_password(given.id, agent, graph)
    if password is None:
        try:
            return await knocks.start(desks, new_id("desk"), given.id, given.why, agent, graph, call.contract.place.seat, title, call.kernel.activation_id, given.relay)
        except Exception as failed:  # noqa: BLE001
            return _refused(call, failed)
    try:
        held, reached = await desks.connect(given.id, password, agent, graph, node, title, relay=given.relay)
    except ConnectAsk as outside:
        return await _ask_connect(desks, call, given, password, outside)
    except Exception as failed:  # noqa: BLE001
        return _refused(call, failed)
    return {"pc": held.pc, "joined": True, "reached": reached, "said": _connected_words(held.pc)}


def _connected_words(pc: str) -> str:
    return (f"You own the session on {pc} and hold its input; desk/<tool> acts there. It lasts until you desk/leave, the PC ends it, or "
            f"{adhoc.IDLE_MS // 60_000} minutes pass without a desk call; a one-time password then works no more.")


async def _ask_connect(desks: Desks, call: Call, given: ConnectInput, password: str, outside: ConnectAsk) -> Answer:
    """A PC that is none of ours is dialed only once the operator accepts; its password waits in memory, never on disk, and nothing is dialed meanwhile."""
    agent, graph, _ = _who(call)
    seat, asked = call.contract.place.seat, new_id("desk")
    not_ours = f" (it is not {', '.join(outside.tried)})" if outside.tried else ""
    asks = f"Asks to connect to RustDesk ID {outside.target} through {outside.where}: {given.why.strip()}"
    reason = (f"A PC that is none of our RigDesk PCs{not_ours}.\n\nJoin once dials it now with the password the agent was given, for one session: until the agent leaves, "
              f"the PC ends it, or {adhoc.IDLE_MS // 60_000} idle minutes pass; what the PC shows then reaches the agent, and the device asks its person nothing. "
              "Always allow does the same and keeps the password, so this agent's later desk/connect to this ID joins with no ask, until you revoke it on the "
              "RigDesk page. Deny dials nothing.")[:2000]
    then = {"agent": agent, "graph": graph, "id": outside.target, "ask": asked}
    desks.connect_asked(asked, given.id, password, agent, seat, (CONNECT_CONFIRMED.name, then), given.relay)
    try:
        state = await desks.host.confirm(seat, asked, Titled(asks, reason), call.kernel.activation_id, Then(provision=CONNECT_CONFIRMED.name, given=then, operator_only=True),
                                         CONNECT_CHOICES)
    except BaseException:
        desks.connect_dropped(asked)
        raise
    return {"id": outside.target, "joined": False, "ask": asked, "state": state,
            "said": (f"Nothing is dialed yet: {outside.target} is none of our PCs, so the operator is asked to approve connecting to it through {outside.where}, "
                     f"and the decision arrives as your next input. Unanswered for {CONNECT_ASK_S // 60} minutes, it lapses and nothing is dialed.")}


async def _connect_confirmed(host: PluginHost, asked: Confirmed) -> str:
    """The operator's Accept of a desk/connect: the agent that asked connects now, if it still stands at its seat."""
    given = CONNECT_ASKED.validate_python(asked["given"])
    desks = host.live(Desks)
    seat = SeatId(GraphName(asked["graph"]), NodeId(asked["node"]))
    identity = await host.roster.identity(seat)
    if identity is None or identity.agent != given["agent"] or seat in await host.roster.closed((seat,)):
        desks.connect_dropped(given["ask"])
        raise ThenSpent(REFUSED, f"{given['id']} was not dialed: {given['agent']} no longer stands at {seat.graph}/{seat.node}")
    try:
        held, reached = await desks.connect_approved(given["ask"], given["agent"], given["graph"], seat.node, identity.label, always=asked.get("choice") == "always")
    except PasswordGone as gone:
        raise ThenSpent(REFUSED, f"{gone}") from gone
    except NotLoggedIn as unlogged:
        if unlogged.password != "refused":
            raise Refused(REFUSED, f"{unlogged}") from unlogged
        # A login the PC refused does not take on a redial with the same password: the request ends, and the password goes with it.
        desks.connect_dropped(given["ask"])
        raise ThenSpent(REFUSED, f"{unlogged}; the agent can desk/connect again with the right password") from unlogged
    except DeskRefused as refused:
        raise Refused(REFUSED, f"{refused}") from refused
    except (aiohttp.ClientError, TimeoutError, OSError) as failed:
        raise Refused(DOWN, f"{given['id']} could not be joined: {failure(failed)}") from failed
    kept = (" The operator allowed it always: your later desk/connect to this ID joins with no ask, with or without the password, until they revoke it."
            if asked.get("choice") == "always" else "")
    return f"The operator approved it, and you joined {held.pc} through {reached}. {_connected_words(held.pc)}{kept}"


async def _knock_confirmed(host: PluginHost, asked: Confirmed) -> str:
    """The operator's Accept of a desk/connect by ID alone: the phone is knocked on, vouched accepted in Rig, if its agent still stands at its seat."""
    given = CONNECT_ASKED.validate_python(asked["given"])
    seat = SeatId(GraphName(asked["graph"]), NodeId(asked["node"]))
    identity = await host.roster.identity(seat)
    if identity is None or identity.agent != given["agent"] or seat in await host.roster.closed((seat,)):
        raise Refused(REFUSED, f"{given['id']} was not let in: {given['agent']} no longer stands at {seat.graph}/{seat.node}")
    return await knocks.rig_accepted(host.live(Desks), given["ask"], given["agent"])


async def _leave(desks: Desks, call: Call, _given: LeaveInput) -> Answer:
    agent, graph, _ = _who(call)
    held = desks.held_by(agent, graph)
    if held is None:
        return call.refused(UNSHARED, _unshared(desks, agent, graph))
    try:
        left = await desks.leave(held)
    except Exception as failed:  # noqa: BLE001
        return _refused(call, failed)
    return {"pc": held.pc, "left": True, "pc_had_session": left}


def _held_words(entry: PcEntry, agent: str) -> str | None:
    held = entry["held_by"]
    return None if held is None else "you" if held["agent_id"] == agent else held["title"]


def _shell_level(desks: Desks, pc: str, agent: str, graph: str) -> ShellLevel | None:
    """The most an agent may run as on a PC's agent shell: its grant or its graph's, and the user at least on the PC whose session it holds."""
    held = desks.held_by(agent, graph)
    return desks.shell_level(pc, agent, graph) or ("user" if held is not None and held.pc == pc else None)


def _unknown(entry: PcEntry) -> str:
    """What a RigDesk PC's switches are while Rig has not heard from it: its absent answer says nothing about them."""
    return f"unknown until {entry['name']} is reachable"


def _shell_words(desks: Desks, entry: PcEntry, agent: str, graph: str) -> str:
    if entry["stock"]:
        return "none: stock RustDesk runs commands only in a joined session, as its user"
    level = _shell_level(desks, entry["name"], agent, graph)
    switch = entry["shell"]
    pc_says = (f"whether its RigDesk offers an agent shell is {_unknown(entry)}" if switch is None and entry["state"] != "up" else
               "its RigDesk offers no agent shell: install it with the agent shell on" if switch is None else "its agent shell is on" if switch.get("open")
              else f"{switch.get('words')} ({switch.get('code')})")
    top = desks.top_rights(entry["name"])
    may = {"system": f"you may run commands as {top} (as: system) or as the user", "user": "you may run commands as its signed-in user", None: "you may not run commands there"}[level]
    return f"{may}; {pc_says}"


def _reached_by(entry: PcEntry) -> str:
    if (joined := entry.get("adhoc")) is not None:
        return f"desk/connect(id) only: joined by its RustDesk ID through {joined['via']}, and gone when that session ends"
    if entry["stock"]:
        return "desk/request (join or assign), or a share link"
    switch = entry["join"]
    if switch is None and entry["state"] != "up":
        return f"a share link from the human in the RigDesk viewer; whether its RigDesk takes sessions started from Rig is {_unknown(entry)}"
    if switch is None:
        return "a share link from the human in the RigDesk viewer only: its RigDesk takes no sessions started from Rig"
    if switch.get("open"):
        return ("desk/request (the operator picks Join once or Always allow in Rig), desk/join(pc) while it is assigned to you, "
                "or a share link from the human in the RigDesk viewer")
    return f"a share link from the human in the RigDesk viewer only: {switch.get('words')}"


def _pc_entry(desks: Desks, entry: PcEntry, agent: str, graph: str, mine: set[str]) -> JsonObject:
    judged = entry["health"]
    return {"name": entry["name"], "client": entry["client"], "state": entry["state"],
            "reached_by": _reached_by(entry),
            "assigned_to_you": entry["name"] in mine, "held_by": _held_words(entry, agent), "shell": _shell_words(desks, entry, agent, graph),
            "health": None if judged is None else {"state": judged.state, "failing": [check.words for check in judged.failing]},
            "one_tap": None if (tap := entry["one_tap"]) is None else {"state": tap.state, "why": tap.why}}


async def _pcs(desks: Desks, call: Call, given: PcsInput) -> Answer:
    agent, graph, _ = _who(call)
    mine = set(desks.assigned_pcs(agent, graph))
    entries = desks.entries()
    if given.pc is not None:
        entry = next((each for each in entries if each["name"] == given.pc), None)
        if entry is None:
            return call.refused(REFUSED, f"no RigDesk PC named {given.pc} is set up in Rig; desk/pcs lists those that are")
        history = desks.history(given.pc)
        return {"pc": _pc_entry(desks, entry, agent, graph, mine), "sample": figures_json(history[-1]) if history else None}
    return {"pcs": [_pc_entry(desks, entry, agent, graph, mine) for entry in entries],
            "said": "desk/join(pc) joins a PC assigned to you; desk/connect(id) joins any PC or phone whose RustDesk ID you were given, with its password if you have it; desk/request(pc, why, kind) asks the operator to let you join one now or assign it to you. "
                    "desk/shell(pc, command) runs a command on a PC whose shell you are allowed, with no session; desk/pcs(pc) gives its newest health sample."}


def _shell_asked(given: ShellInput, run_as: ShellLevel) -> JsonObject:
    if given.job is not None:
        return {"job": given.job}
    asked: JsonObject = {"command": given.command, "as": run_as, "background": given.background}
    return asked | ({} if given.timeout_s is None else {"timeout_s": given.timeout_s})


async def _shell_in_session(desks: Desks, call: Call, held: Held, given: ShellInput) -> Answer:
    """The joined PC's own desk/shell, through its session, as the user: a stock PC's, or a RigDesk older than the agent shell."""
    try:
        return await desks.call(held, "shell", {"command": given.command} | ({} if given.timeout_s is None else {"timeout_s": given.timeout_s}))
    except Exception as failed:  # noqa: BLE001
        return _refused(call, failed)


def _shell_said(text: str) -> JsonObject:
    """The PC answers a command's exit code and output, or a job's state, as a JSON object in its text: the agent reads them as fields."""
    try:
        said = json.loads(text)
    except ValueError:
        return {"text": text}
    return cast(JsonObject, said) if isinstance(said, dict) else {"text": text}


def _shell_answered(pc: str, given: ShellInput, run_as: ShellLevel, said: JsonObject) -> JsonObject:
    """What a PC's shell answered, as the agent reads it. A job ran as system whatever the read asked: a PC starts background jobs as SYSTEM or root only."""
    return {"pc": pc, "as": "system" if given.job is not None else run_as, "ok": said.get("ok") is True} | _shell_said(str(said.get("text") or ""))


async def _shell(desks: Desks, call: Call, given: ShellInput) -> Answer:
    agent, graph, _ = _who(call)
    if (given.job is None) == (given.command is None):
        return call.refused("invalid_params", "desk/shell takes exactly one of command (to run) or job (to read)")
    held = desks.held_by(agent, graph)
    pc = given.pc if given.pc is not None else None if held is None else held.pc
    if pc is None:
        return call.refused(UNSHARED, _unshared(desks, agent, graph, "you named no pc and hold no session: desk/shell(pc, command) runs on a PC whose shell the "
                                                                  "operator allowed you (desk/pcs says where), or without pc on the PC you joined"))
    entry = next((each for each in desks.entries() if each["name"] == pc), None)
    if entry is None:
        return call.refused(REFUSED, f"no RigDesk PC named {pc} is set up in Rig; desk/pcs lists those that are")
    holds = held if held is not None and held.pc == pc else None
    if entry["stock"]:
        if holds is None:
            return call.refused(REFUSED, f"{pc} runs stock RustDesk, which runs commands only in a joined session: desk/join it, then call desk/shell without pc")
        if given.run_as == "system" or given.background or given.job is not None:
            return call.refused(REFUSED, f"{pc} runs stock RustDesk: commands run in its RustDesk terminal as its user, with no jobs")
        return await _shell_in_session(desks, call, holds, given)
    level = _shell_level(desks, pc, agent, graph)
    if level is None:
        return call.refused(SHELL_NOT_ALLOWED, f"the operator has not allowed you the agent shell on {pc}; they allow an agent or a graph, as the user or as {desks.top_rights(pc)}, "
                                               "on the RigDesk page. desk/pcs says where you may run one.")
    run_as = given.run_as or level
    if level != "system" and (run_as == "system" or given.background or given.job is not None):
        return call.refused(SYSTEM_NOT_GRANTED, f"on {pc} you may run commands as its signed-in user only (as: user): running as {desks.top_rights(pc)} (as: system), "
                                                f"and background jobs, need the operator's {desks.top_rights(pc)} grant on the RigDesk page")
    try:
        status, said = await desks.shell(pc, agent, graph, await call.kernel.caller_title(), _shell_asked(given, run_as))
    except Exception as failed:  # noqa: BLE001
        return _refused(call, failed)
    if status == HTTPStatus.OK:
        return _shell_answered(pc, given, run_as, said)
    code, words = str(said.get("code") or ""), str(said.get("error") or f"HTTP {status}")
    if code == "no_lane" and holds is not None and run_as == "user" and not given.background:
        return await _shell_in_session(desks, call, holds, given)
    if code in PC_SHELL_CODES:
        return call.refused(PluginCode(f"{ID}.{code}"), f"{pc}: {words}")
    return call.refused(REFUSED, f"{pc} refused the command ({code or status}): {words}")


async def _request(desks: Desks, call: Call, given: RequestInput) -> Answer:
    agent, graph, _ = _who(call)
    title = await call.kernel.caller_title()
    known = {entry["name"]: entry for entry in desks.entries()}
    entry = known.get(given.pc)
    if entry is None:
        return call.refused(REFUSED, f"no RigDesk PC named {given.pc} is set up in Rig; desk/pcs lists those that are")
    if not entry["stock"]:
        holder = entry["held_by"]
        if holder is not None and holder["agent_id"] != agent:
            return call.refused(REFUSED, f"{holder['title']} holds {given.pc} now; ask again once they leave or the share ends")
        try:
            switch = await desks.join_switch(given.pc)
        except Exception as failed:  # noqa: BLE001
            return _refused(call, failed)
        if switch is None:
            return call.refused(REFUSED, f"{given.pc}'s RigDesk is too old for sessions started from Rig; ask the human there for a share link and call desk/join with it")
        if not switch.get("open"):
            return call.refused(REFUSED, f"{given.pc}: {switch.get('words')} ({switch.get('code')}); ask the human there for a share link instead")
    assigned = given.pc in desks.assigned_pcs(agent, graph)
    if given.kind == "assign" and assigned:
        return call.refused(REFUSED, f"{given.pc} is already assigned to you: desk/join(pc) joins it")
    if given.kind == "join" and assigned and not entry["stock"]:
        return await _join(desks, call, JoinInput(pc=given.pc))
    if given.kind == "join" and assigned:
        return call.refused(REFUSED, f"{given.pc} is assigned to you, so you need no approval: desk/join(pc) joins it")
    held = desks.held_by(agent, graph)
    if given.kind == "join" and held is not None and held.pc == given.pc:
        return call.refused(REFUSED, f"you already own the session on {given.pc}")
    unnamed = await desks.one_tap_unnamed(given.pc) if entry["stock"] and given.kind == "join" else None
    if unnamed is not None:
        return call.refused(OPERATOR_UNNAMED, unnamed)
    seat, asked = call.contract.place.seat, new_id("desk")
    tap = await desks.one_tap(given.pc) if entry["stock"] and given.kind == "join" else None
    if tap is not None and tap.state != "no_link_match":
        return await _ask_on_phone(desks, call, given, tap, asked, title)
    unasked = desks.device_unasked(given.pc) if entry["stock"] and given.kind == "join" else None
    lets = ("Join once starts its session on that RigDesk PC now, with no share link: until it leaves, or the person at the PC ends it from RigDesk's tray "
            "icon, where they are told who it is. Always allow does the same, and lets it join again with no ask until you unassign it on the RigDesk page."
            if not entry["stock"] else
            ("Accept joins it to that PC for one session, until it leaves or you end the share, once a login succeeds: Rig tries its saved password, "
             "and the person at the PC can also Allow it on the device, where this request shows too." if unasked is None else
             f"Accept joins it to that PC for one session, until it leaves or you end the share, only if Rig's saved password logs in: the person at the PC "
             f"is not asked on the device, as {unasked}.") if given.kind == "join" else
            "Accept lets it act on that PC with no share link, across restarts, until you unassign it on the RigDesk page.")
    asks = f"Asks {'to join' if given.kind == 'join' else 'for a standing grant to'} {given.pc}: {given.why.strip()}"
    reason = Titled(asks, lets)
    then: JsonObject = {"pc": given.pc, "agent": agent, "graph": graph, "kind": given.kind if entry["stock"] else "join", "ask": asked}
    if entry["stock"]:
        state = await desks.host.confirm(seat, asked, reason, call.kernel.activation_id, Then(provision=REQUEST_CONFIRMED.name, given=then, operator_only=True))
    else:
        state = await desks.host.confirm(seat, asked, reason, call.kernel.activation_id, Then(provision=REQUEST_CONFIRMED.name, given=then, operator_only=True), RIGDESK_CHOICES)
    if unasked is not None:
        desks.unshown[given.pc] = unasked
    elif state == "active" and (given.kind == "join" or not entry["stock"]):
        prompts.start(desks, given.pc, asked, seat, agent, graph, title, then)
    return {"pc": given.pc, "kind": given.kind, "ask": asked, "state": state,
            "said": "Nothing is granted yet: the operator is asked to Accept, and the decision arrives as your next input."}


async def _ask_on_phone(desks: Desks, call: Call, given: RequestInput, tap: prompts.OneTap, asked: str, title: str) -> Answer:
    """A phone's person alone lets an agent in: Rig files a status card the operator can only Cancel, and the phone is asked."""
    agent, graph, _ = _who(call)
    seat = call.contract.place.seat
    open_now = prompts.open_on(desks, given.pc)
    if open_now is not None:
        return call.refused(REFUSED, f"the person at {given.pc} is being asked for {open_now.title} now ({open_now.ask}); ask again once they have answered")
    how = (f"It shows on the phone as one notification, through Rig Assistant ({tap.why})." if tap.state == "ready" else
           f"Rig Assistant cannot reach the phone ({tap.why}), so RigDesk on the phone asks instead, which the person sees only while its screen sharing is on.")
    reason = Titled(f"Asks to join {given.pc}: {given.why.strip()}", f"Waiting for you to accept on {given.pc}. Cancel withdraws the request.")
    then: JsonObject = {"pc": given.pc, "agent": agent, "graph": graph, "kind": "join", "ask": asked}
    state = await desks.host.confirm(seat, asked, reason, call.kernel.activation_id, Then(provision=REQUEST_CONFIRMED.name, given=then, operator_only=True),
                                     prompts.CANCEL_ONLY)
    if state == "active":
        prompts.start(desks, given.pc, asked, seat, agent, graph, title, then, yes="person")
    return {"pc": given.pc, "kind": given.kind, "ask": asked, "state": state,
            "said": (f"Nothing is joined yet: the person at {given.pc} is asked on the phone, and only they can let you in; the operator can only cancel. {how} "
                     f"Your next input says when the session is up, or that they denied it or it lapsed. A decision cancel means the operator withdrew "
                     f"this request in Rig, so you did not join {given.pc}.")}


async def _request_confirmed(host: PluginHost, asked: Confirmed) -> str:
    """The operator's Accept: the agent that asked joins the PC now, or is assigned a stock PC, if it still stands at its seat.
    Always allow, on a RigDesk PC, assigns it the PC and joins it through that grant; a join that fails takes the new grant back.
    On a stock PC the device's prompt stays up until a login has succeeded, so the person there can still let the agent in; it is marked
    accepted before anything is awaited, as the ask already no longer waits."""
    given = REQUESTED.validate_python(asked["given"])
    desks, ask = host.live(Desks), given.get("ask", "")
    device = prompts.operator_said(desks, ask) if given["kind"] == "join" and asked.get("choice") != "always" else None
    kept = False
    try:
        seat = SeatId(GraphName(asked["graph"]), NodeId(asked["node"]))
        identity = await host.roster.identity(seat)
        if identity is None or identity.agent != given["agent"] or seat in await host.roster.closed((seat,)):
            raise ThenSpent(REFUSED, f"nothing was done on {given['pc']}: {given['agent']} no longer stands at {seat.graph}/{seat.node}")
        if device is None:
            prompts.end(desks, ask)
        if asked.get("choice") == "always":
            return await _always_allowed(desks, given, seat.node, identity.label)
        if given["kind"] == "join":
            try:
                held = await desks.join_approved(given["pc"], given["agent"], given["graph"], seat.node, identity.label, ask,
                                                 denied=lambda: prompts.denied_by_person(device))
            except NotLoggedIn as unlogged:
                if prompts.denied_by_person(device) is not None:
                    return f"The operator accepted, but you did not join {given['pc']}: {unlogged}, and the person there dismissed your request on the device."
                said = prompts.waiting(desks, device, given["pc"], str(unlogged), unlogged.password)
                kept = unlogged.password != "unreached"
                return said
            except DeniedByPerson as denied:
                return f"The operator accepted, but you did not join {given['pc']}: {denied}. desk/request asks again."
            except DeskRefused:
                mine = desks.held_by(given["agent"], given["graph"])
                if mine is None or mine.pc != given["pc"] or device is None:
                    raise
                held = mine  # the person's Allow on the device joined it while Rig logged in
            return f"You joined {held.pc}: its session is yours until you desk/leave or the human ends the share. desk/<tool> acts there."
        changed = await desks.assign(given["pc"], f"agent:{given['agent']}")
    except DeskRefused as refused:
        raise Refused(REFUSED, f"{refused}; nothing was done") from refused
    except (aiohttp.ClientError, TimeoutError, OSError) as failed:
        raise Refused(DOWN, f"{given['pc']} did not answer: {failure(failed)}; nothing was done") from failed
    finally:
        if not kept:
            prompts.end(desks, ask)
    return f"{'Assigned' if changed else 'Already assigned'} {given['pc']} to you: desk/join(pc) joins it, with no share link, until the operator unassigns it on the RigDesk page."


async def _always_allowed(desks: Desks, given: Requested, node: str, title: str) -> str:
    grantee = f"agent:{given['agent']}"
    changed = await desks.assign(given["pc"], grantee)
    try:
        held = await desks.join_approved(given["pc"], given["agent"], given["graph"], node, title, given.get("ask", ""), via="assigned")
    except Exception:
        if changed:
            await desks.unassign(given["pc"], grantee)
        raise
    return (f"You joined {held.pc}, and the operator allowed you it always: from now on desk/join(pc) joins it with no ask, until they unassign you "
            "on the RigDesk page. Its session is yours until you desk/leave or the person at the PC ends it.")


async def _attachment(desks: Desks, call: Call, given: AttachmentInput) -> Answer:
    agent, graph, _ = _who(call)
    held = desks.held_by(agent, graph)
    if held is None:
        return call.refused(UNSHARED, _unshared(desks, agent, graph))
    try:
        path = await desks.attachment(held, given.id)
    except Exception as failed:  # noqa: BLE001
        return _refused(call, failed)
    return {"pc": held.pc, "id": given.id, "file": str(path), "bytes": path.stat().st_size, "mime": "image/png"}


def _upstream(tool: str, listed: dict[str, Any]) -> tuple[str, UpstreamSchema, bool]:
    """An MCP tool as its server lists it: its words, its input schema, and whether it says it only reads."""
    schema, notes = listed.get("inputSchema"), listed.get("annotations")
    read_only = isinstance(notes, dict) and cast(dict[str, Any], notes).get("readOnlyHint") is True
    raw = as_object(cast(JsonObject, schema)) if isinstance(schema, dict) else {"type": "object"}
    return str(listed.get("description") or tool), UpstreamSchema.of(raw), read_only


def _passed(desks: Desks, tool: str, listed: dict[str, Any]) -> ToolDef:
    if tool == "screenshot":
        return _shot(desks, listed)

    async def run(call: Call, given: ToolInput) -> Answer:
        agent, graph, _ = _who(call)
        held = desks.held_by(agent, graph)
        if held is None:
            return call.refused(UNSHARED, _unshared(desks, agent, graph))
        try:
            return await desks.call(held, tool, dict(given.model_extra or {}))
        except Exception as failed:  # noqa: BLE001
            return _refused(call, failed)
    words, schema, read_only = _upstream(tool, listed)
    return ToolDef(f"{BRANCH}/{tool}", f"On the RigDesk PC you joined: {words}", PassInput, DeskAnswer, run, run, read_only=read_only, plugin=plugin_capability(ID),
                   denied_alone=(CAPABILITY, mcp_capability(BRANCH, tool)), upstream_schema=schema, gloss=gloss_of(words),
                   limit_s=CALL_LIMIT_S + 10)


def _shot(desks: Desks, listed: dict[str, Any]) -> ToolDef:
    """desk/screenshot answers with the image, which a session shows the agent at once; the PNG is still kept as a file, as before."""
    async def run(call: Call, given: ToolInput) -> Answer:
        agent, graph, _ = _who(call)
        held = desks.held_by(agent, graph)
        if held is None:
            return call.refused(UNSHARED, _unshared(desks, agent, graph))
        try:
            said = await desks.call(held, "screenshot", dict(given.model_extra or {}))
        except Exception as failed:  # noqa: BLE001
            return _refused(call, failed)
        images: list[dict[str, Any]] = said.get("images") or []
        if said.get("is_error") or not images:
            return TextContent(type="text", text=str(said.get("text") or "the PC sent no screenshot"), is_error=True)
        kept = Path(images[0]["file"])
        shown = await asyncio.to_thread(lambda: inline(kept.read_bytes()))
        return ImageContent(type="image", data=shown.data, mimeType=shown.mime, note=f"{said.get('text', '')} {shown.note} Kept as {kept}.")
    _, schema, read_only = _upstream("screenshot", listed)
    words = "One display right now, shown to you in this answer. Pointer tools take x,y in this image's pixels."
    return ToolDef(f"{BRANCH}/screenshot", f"On the RigDesk PC you joined: {words}", PassInput, ToolContent, run, run, read_only=read_only, plugin=plugin_capability(ID),
                   denied_alone=(CAPABILITY, mcp_capability(BRANCH, "screenshot")), upstream_schema=schema, gloss=gloss_of(words),
                   limit_s=CALL_LIMIT_S + 10)


def _served(desks: Desks, server: PcServer, listed: dict[str, Any]) -> ToolDef:
    """One tool of an MCP server running on a PC: only the agent holding that PC may call it, under the PC's own holder and Block rules."""
    tool, key = str(listed["name"]), server.key

    async def run(call: Call, given: ToolInput) -> Answer:
        agent, graph, _ = _who(call)
        held = desks.held_by(agent, graph)
        if held is None or held.pc != server.pc:
            return call.refused(UNSHARED, _unshared(desks, agent, graph, f"{key}/{tool} runs on RigDesk PC {server.pc}, which you do not hold: only the agent "
                                                                         "holding it may call its MCP servers"))
        try:
            return await desks.mcp_call(held, key, tool, dict(given.model_extra or {}))
        except Exception as failed:  # noqa: BLE001
            return _refused(call, failed)

    def holds(call: Call) -> bool:
        agent, graph, _ = _who(call)
        held = desks.held_by(agent, graph)
        return held is not None and held.pc == server.pc
    words, schema, read_only = _upstream(tool, listed)
    return ToolDef(f"{key}/{tool}", f"On RigDesk PC {server.pc}, MCP server {server.name} ({server.says}): {words}", PassInput, DeskAnswer, run, run,
                   read_only=read_only, plugin=plugin_capability(ID), family=ID, denied_alone=(mcp_capability(key), mcp_capability(key, tool)), upstream_schema=schema,
                   gloss=gloss_of(words), limit_s=MCP_CALL_LIMIT_S + 10).applying(holds)


def _native[I: ToolInput](desks: Desks, tool: str, words: str, shape: type[I], handler: Any, read_only: bool = False, limit_s: float = TOOL_LIMIT_S) -> ToolDef:
    async def run(call: Call, given: ToolInput) -> Answer:
        if not isinstance(given, shape):
            return call.refused("invalid_params", f"{BRANCH}/{tool} takes {shape.__name__}")
        return await handler(desks, call, given)
    return ToolDef(f"{BRANCH}/{tool}", words, shape, DeskAnswer, run, run, read_only=read_only, plugin=plugin_capability(ID), family=ID,
                   denied_alone=(CAPABILITY, mcp_capability(BRANCH, tool)), gloss=gloss_of(words), limit_s=limit_s)


def _built(desks: Desks) -> tuple[ToolDef, ...]:
    return (_native(desks, "join", "Join a RigDesk PC with the share link its human gave you (it works once), or a stock PC assigned to you by name; you then own its session alone. "
                                  "Given a RustDesk ID and password instead, call desk/connect.",
                    JoinInput, _join),
            _native(desks, "leave", "Leave the RigDesk PC you joined; its session ends.", LeaveInput, _leave),
            _native(desks, "connect", "Join a PC or phone by the RustDesk ID you were given: over the tailnet, then through Rig's own ID server (relay \"private\", "
                                      "the default) or RustDesk's public server (relay \"public\"), one on another self-hosted server as ID@host?key=<key>, one on the tailnet as ID@<100.64.0.0/10 address or *.ts.net name>, or a phone or RigDesk PC of ours by the "
                                      "ID it shows. Nothing needs setting up in Rig. With no password, nothing needs approval to dial: the device asks its person (one tap on a "
                                      "phone with Rig Assistant, RustDesk's own accept prompt on a PC), the operator can also accept a phone in Rig, and the answer arrives as "
                                      "your next input. With the password you were given (permanent or one-time), one of ours joins at once and any other PC is dialed only once "
                                      "the operator approves, with why. You then own its session alone; desk/screenshot, click, type and the rest act there; desk/leave ends it.", ConnectInput, _connect,
                    limit_s=CALL_LIMIT_S + 4 * adhoc.LOGIN_LIMIT_S),
            _native(desks, "pcs", "Every RigDesk PC in Rig: its client, whether it is up, whether it is assigned to you, who holds it now, whether you may run "
                                  "commands there, and its health; with pc, that PC's newest health sample in full.", PcsInput, _pcs, read_only=True),
            _native(desks, "shell", "Run a command on a RigDesk PC: named by pc, with no session and nothing on its screen, as SYSTEM (Windows) or root (Linux), "
                                    "or as its user, where the operator "
                                    "allowed you; unnamed, on the PC you joined. background starts a job; job reads one.", ShellInput, _shell,
                    limit_s=CALL_LIMIT_S + SHELL_LIMIT_S + 10),
            _native(desks, "request", "Ask the operator to let you join a PC now (kind join), or to assign a stock RustDesk PC to you (kind assign).", RequestInput, _request),
            _native(desks, "attachment", "An image the human sent you from the RigDesk viewer, as a PNG file you can read.", AttachmentInput, _attachment, read_only=True),
            *(_passed(desks, name, listed) for name, listed in desks.catalog().items() if name not in NATIVE),
            *(_served(desks, server, listed) for server in desks.pc_servers() for listed in server.tools))


def _tools(host: PluginHost) -> tuple[ToolDef, ...]:
    """A branch tool's run is given the Call alone, so each closes over the live Desks it reaches; rebuilt only when the catalog or a PC's servers change."""
    return host.live(Desks).tools(_built)


def _why_missing(host: PluginHost, name: str, listed: bool) -> str | None:
    branch, slash, tool = name.partition("/")
    desks = host.live(Desks)
    pc, dot, server = branch.partition(".")
    if dot and slash and pc in {entry["name"] for entry in desks.entries()}:
        opened = desks.pc_server(branch)
        if opened is None:
            return (f"no MCP server {server} is open on RigDesk PC {pc}: its servers reach only the agent holding it, while they run there, "
                    "and that agent is told each one's tools by name")
        return f"MCP server {server} on {pc} has no tool {tool!r}; it has " + ", ".join(each["name"] for each in opened.tools)
    if branch != BRANCH or not slash:
        return None
    if not host.live(Desks).catalog():
        return f"no RigDesk PC has answered yet, so Rig knows none of their tools; desk/join works now, and {name} shows once a PC answers"
    return f"RigDesk PCs offer no tool {tool!r}" + ("; tool_load `desk/` lists the ones they do" if listed else "")


def _capabilities(host: PluginHost) -> Mapping[str, str]:
    servers = {mcp_capability(server.key): f"MCP server {server.name} ({server.says}) on RigDesk PC {server.pc}, for the agent holding it."
               for server in host.live(Desks).pc_servers()}
    return {CAPABILITY: "Join a RigDesk PC with a share link and use its tools."} | servers


def _reach(host: PluginHost) -> Mapping[str, RigReach]:
    """A PC's servers load on request, `<pc>.<server>/` listing their tools, in the lists of the agent holding the PC alone: any other is shown none and refused."""
    desks = host.live(Desks)
    reach: dict[str, RigReach] = {BRANCH: "listed" if desks.for_fleet else "withheld"}
    for server in desks.pc_servers():
        reach[server.key] = "server"
    return reach


def _listing(host: PluginHost, capability: str) -> tuple[BranchTool, ...]:
    branch = capability.removeprefix("mcp:")
    if capability not in _capabilities(host):
        return ()
    return tuple(BranchTool(capability=mcp_capability(branch, defined.name.split("/", 1)[1]), name=defined.name.split("/", 1)[1], about=defined.description,
                            says_read_only=defined.read_only, held=None) for defined in _tools(host) if defined.name.split("/", 1)[0] == branch)


async def _decide(_host: PluginHost, _capability: str, _tools_named: tuple[str, ...]) -> tuple[str, ...]:
    return ()


class GrantRow(View):
    grantee: str = Field(description='"agent:<id>" or "graph:<name>", as rigdesk keeps it.')
    label: str = Field(description="The agent's title, or every agent in the graph; the id when the agent is gone.")
    graph: str | None = Field(description="The agent's home graph, or the graph granted; null for an agent Rig no longer has.")
    agent_id: str | None


async def _grant_row(host: PluginHost, grantee: str) -> GrantRow:
    kind, _, name = grantee.partition(":")
    if kind == "graph":
        return GrantRow(grantee=grantee, label=f"every agent in {name}", graph=name, agent_id=None)
    home = await host.agent_home(AgentId(name))
    if home is None:
        return GrantRow(grantee=grantee, label=f"{name} (gone)", graph=None, agent_id=name)
    seat = await host.seat_of(AgentId(name), home, "rigdesk")
    identity = None if isinstance(seat, RefusedOutcome) else await host.roster.identity(seat)  # type: ignore[arg-type]
    return GrantRow(grantee=grantee, label=identity.label if identity is not None and identity.label else name, graph=home, agent_id=name)


class PcServerRow(View):
    name: str
    key: str = Field(description="Its tools' branch for the holding agent: <pc>.<server>/<tool>.")
    says: str = Field(description="Its own words for itself: serverInfo's name and version.")
    tools: tuple[str, ...]
    since_ms: int = Field(description="When the holding agent's session opened it.")
    failing: str | None = Field(default=None, description="Why its last call failed, in its own words where it gave any; null once it answers again.")
    failing_since_ms: int | None = Field(default=None, description="When that call failed.")


class PcMcpRow(View):
    allowed: bool = Field(description="Rig's switch, the PC's mcp setting: off, Rig opens none of its servers.")
    on: bool | None = Field(description="The PC's own switch, as it last said; null while no agent holds the PC, since it looks for servers only then.")
    why: str | None = Field(description="Why no server is offered, or the last one that could not be opened.")
    servers: tuple[PcServerRow, ...] = Field(description="The servers open for the agent holding the PC now.")


class ShellSwitchRow(View):
    open: bool
    code: str | None = Field(description="Why it is closed: shell_off (the install line or the PC's settings), shell_paused (the person at the PC) or lane_down (a Linux PC's management lane does not answer).")
    words: str | None


class ShellGrantRow(GrantRow):
    level: ShellLevel = Field(description="user: as the signed-in user; system: with the highest local rights too (SYSTEM on Windows, root on Linux), and background jobs.")


class PcShellRow(View):
    switch: ShellSwitchRow | None = Field(description="The PC's own switch, as it last said; null for a RigDesk without the agent shell.")
    granted: tuple[ShellGrantRow, ...] = Field(description="Who may run commands there with no session; an agent holding the PC's session may as the user.")


class CheckRow(View):
    name: str
    state: Literal["warn", "fault", "stale"]
    words: str


class VolumeRow(View):
    name: str
    free_pct: float
    free_mb: int
    total_mb: int


class HealthFiguresRow(View):
    volumes: tuple[VolumeRow, ...]
    ram_used_pct: float | None
    cpu_pct: float | None
    build: str
    uptime_s: int
    pending_reboot: bool | None


class PcHealthRow(View):
    state: Literal["ok", "warn", "fault", "stale"] | None = Field(description="Rig's verdict on the newest sample; null while Rig holds none.")
    failing: tuple[CheckRow, ...]
    why: str | None = Field(description="Why samples are not being read, when they are not.")
    sample_ms: int | None
    rigdesk: str | None = Field(description="The RigDesk version that took the newest sample.")
    figures: HealthFiguresRow | None


class OneTapRow(View):
    state: Literal["ready", "assistant_offline", "no_link_match"]
    phone: str | None = Field(description="The phone in Rig Assistant saying the entry's RustDesk ID, or null with none.")
    why: str


class PcRow(View):
    name: str
    client: str
    url: str
    stock: bool = Field(description="A stock RustDesk PC, driven through rigdesk-bridge on this host; its share and holder buttons are on this page.")
    os: str | None = Field(description="windows or linux, as its agent API says; null until it answers, and for a stock PC.")
    state: str
    why: str | None
    down_since_ms: int | None
    holder: str | None = Field(description="human, agent or blocked while an agent owns the session; null with none.")
    owner: dict[str, str | None] | None = Field(description="The agent owning the session: id, title and graph.")
    owned_here: bool = Field(description="The owner joined through this Rig.")
    assigned: tuple[GrantRow, ...] = Field(description="Who holds a standing grant to it; a stock PC only.")
    mcp: PcMcpRow = Field(description="The MCP servers running on the PC, as they reach the agent holding it.")
    shell: PcShellRow | None = Field(description="A RigDesk PC's agent shell: its switch and who may use it; null for a stock PC.")
    health: PcHealthRow | None = Field(description="A RigDesk PC's health; null for a stock PC.")
    adhoc: dict[str, str] | None = Field(default=None, description="A PC an agent joined by RustDesk ID and password: id, and via, how it was reached; null otherwise.")
    password_file: str | None = Field(default=None, description="Where a stock PC's saved password is kept, which POST password replaces; never the password. Null for a RigDesk PC.")
    device_unasked: str | None = Field(default=None, description="Why the person at a stock PC is not asked on the device for an agent's desk/request, as its rigdesk-bridge "
                                                                 "is too old to; null when they are, and for a RigDesk PC.")
    one_tap: OneTapRow | None = Field(default=None, description="Whether a stock PC is a phone Rig Assistant links to by its login_id; null for a RigDesk PC, "
                                                                "and until the first settings pass has asked.")


class ListenerRow(View):
    role: Literal["hbbs", "hbbr"]
    address: str
    state: Literal["unchecked", "up", "down"] = Field(description="up when it took a TCP connection at the last probe, every 30 s.")
    why: str | None
    since_ms: int | None = Field(description="When it entered this state.")
    checked_ms: int | None


class IdServerRow(View):
    host: str
    listeners: tuple[ListenerRow, ...]
    install: str | None = Field(description="The one administrator PowerShell line that puts a Windows PC on this ID server with stock RustDesk; null when the key file is unreadable.")
    install_why: str | None = Field(description="Why there is no install line.")


class IdGrantRow(View):
    id: str = Field(description="The device's RustDesk ID.")
    grantees: tuple[GrantRow, ...] = Field(description="Who may desk/connect to it with no ask, by the operator's Always allow.")


class PcsView(View):
    pcs: tuple[PcRow, ...]
    id_grants: tuple[IdGrantRow, ...] = Field(description="The standing grants to devices by RustDesk ID; revoking one takes effect on the agent's next desk/connect.")
    id_server: IdServerRow | None = Field(description="Our RustDesk ID server and its health; null with no id_server set.")
    for_fleet: bool = Field(description="desk/* is open to every agent; when false, an agent assigned a PC also needs desk among its mcp_servers.")


# The script's own commit on GitHub, so the line runs exactly what was reviewed; a new script is a new commit here and its hash.
STOCK_SCRIPT = "https://raw.githubusercontent.com/deussalo/rigdesk/115856446a704bc787beb39a492d18c961fe0ff1/install/stock-rustdesk.ps1"
STOCK_SCRIPT_SHA256 = "FDB8A79D16F25D8B2BF7803B142559F7D609DFABB5D8EE45EE7DCD9D9D0ADF5A"


def install_line(config: str) -> str:
    return ("[Net.ServicePointManager]::SecurityProtocol='Tls12'; $f=\"$env:TEMP\\stock-rustdesk.ps1\"; "
            f"iwr -UseBasicParsing {STOCK_SCRIPT} -OutFile $f; "
            f"if ((Get-FileHash $f -Algorithm SHA256).Hash -ne '{STOCK_SCRIPT_SHA256}') {{ throw 'stock-rustdesk.ps1 checksum mismatch' }}; "
            f"& ([scriptblock]::Create((Get-Content -Raw $f))) -Config '{config}'; Remove-Item $f")


def _id_server_row(desks: Desks) -> IdServerRow | None:
    server = desks.id_server()
    if server is None:
        return None
    try:
        install, why = install_line(desks.install_config()), None
    except DeskRefused as refused:
        install, why = None, str(refused)
    return IdServerRow(host=server["host"], listeners=tuple(ListenerRow(**each) for each in server["listeners"]), install=install, install_why=why)


@endpoint(NoParams, OPERATOR)
async def get_pcs(request: Request[NoParams]) -> PcsView:
    host = request.host()
    desks = host.live(Desks)
    rows = desks.pcs()
    by_id = desks.id_grants()
    named: set[str] = {each for row in rows for each in (*row["assigned"], *desks.shell_granted(row["name"]))} | {each for held in by_id.values() for each in held}
    labels = {grantee: await _grant_row(host, grantee) for grantee in named}

    def shell(row: dict[str, Any]) -> dict[str, Any] | None:
        kept = row["shell"]
        return None if kept is None else kept | {"granted": tuple(ShellGrantRow(**labels[grantee].model_dump(), level=level) for grantee, level in kept["granted"].items())}
    return PcsView(pcs=tuple(PcRow.model_validate(row | {"assigned": tuple(labels[each] for each in row["assigned"]), "shell": shell(row)}) for row in rows),
                   id_grants=tuple(IdGrantRow(id=rustdesk_id, grantees=tuple(labels[each] for each in held)) for rustdesk_id, held in sorted(by_id.items())),
                   id_server=await asyncio.to_thread(_id_server_row, desks), for_fleet=desks.for_fleet)


class SessionParams(Params):
    graph: str
    agent: str


class SessionView(View):
    session: dict[str, Any] | None = Field(description="The RigDesk session this agent owns: pc, state, holder, since_ms, joined_ms; null with none.")


@endpoint(SessionParams, OPERATOR)
async def get_session(request: Request[SessionParams]) -> SessionView:
    return SessionView(session=request.host().live(Desks).session_of(request.params.graph, request.params.agent))


type ViewerVerb = Literal["mint", "hand", "human", "stop", "block", "unblock", "revoke"]


class ViewerBody(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", defer_build=True)
    pc: str
    verb: ViewerVerb


class ViewerParams(Params):
    body: ViewerBody


class ViewerDone(View):
    link: str | None = Field(default=None, description="For mint: the share link to give an agent, rigdesk://<pc>/<grant>#<secret>; it works once.")
    changed: bool | None = Field(default=None, description="For the holder verbs: whether the standing changed.")


@endpoint(ViewerParams, OPERATOR)
async def post_viewer(request: Request[ViewerParams]) -> ViewerDone | RefusedOutcome:
    """A stock PC's viewer buttons: mint a share link, hand input to the agent, take it back (human), stop the agent, block, unblock or revoke the share."""
    body = request.params.body
    try:
        return ViewerDone(**await request.host().live(Desks).viewer(body.pc, body.verb))
    except DeskRefused as refused:
        return request.refused(REFUSED, str(refused))
    except (aiohttp.ClientError, TimeoutError, OSError) as failed:
        return request.refused(DOWN, f"{body.pc}'s rigdesk-bridge did not answer: {failure(failed)}")


class AssignBody(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", defer_build=True)
    pc: str
    grantee: Grantee
    granted: bool


class AssignParams(Params):
    body: AssignBody


class AssignDone(View):
    changed: bool = Field(description="false when the grant already stood as asked.")


@endpoint(AssignParams, OPERATOR)
async def post_assign(request: Request[AssignParams]) -> AssignDone | RefusedOutcome:
    """Gives or takes away one standing grant to a stock PC: to any agent, or every agent in a graph. A grant to a device by RustDesk ID, pc
    id-<ID>, is only taken away here: the operator gives one with Always allow on a desk/connect, which brings its password."""
    body = request.params.body
    desks = request.host().live(Desks)
    try:
        if body.pc.startswith("id-") and body.pc not in desks.entries_named():
            if body.granted:
                return request.refused(REFUSED, f"a standing grant to {body.pc} comes from Always allow on an agent's desk/connect with its password, not from here")
            return AssignDone(changed=await desks.ungrant_id(body.pc.removeprefix("id-"), body.grantee))
        changed = await (desks.assign if body.granted else desks.unassign)(body.pc, body.grantee)
    except DeskRefused as refused:
        return request.refused(REFUSED, str(refused))
    return AssignDone(changed=changed)


class ShellGrantBody(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", defer_build=True)
    pc: str
    grantee: Grantee
    level: ShellLevel | None = Field(description="user or system; null takes the grant away.")


class ShellGrantParams(Params):
    body: ShellGrantBody


@endpoint(ShellGrantParams, OPERATOR)
async def post_shell_grant(request: Request[ShellGrantParams]) -> AssignDone | RefusedOutcome:
    """Lets one agent, or every agent in a graph, run commands on a RigDesk PC's agent shell as the user or with the highest local rights (SYSTEM on Windows, root on Linux), or takes that away."""
    body = request.params.body
    try:
        changed = await request.host().live(Desks).allow_shell(body.pc, body.grantee, body.level)
    except DeskRefused as refused:
        return request.refused(REFUSED, str(refused))
    return AssignDone(changed=changed)


class PcParams(Params):
    pc: DeskName


class HealthView(View):
    sample: dict[str, Any] | None = Field(description="The newest sample in full, as the PC took it; null while Rig holds none.")
    series: tuple[dict[str, Any], ...] = Field(description="The week's free space per volume, in percent, oldest first: {at_ms, free_pct: {volume: pct}}.")


@endpoint(PcParams, OPERATOR)
async def get_health(request: Request[PcParams]) -> HealthView:
    """One PC's newest health sample and its week of free space, for its opened row."""
    history = request.host().live(Desks).history(request.params.pc)
    return HealthView(sample=figures_json(history[-1]) if history else None, series=tuple(series(history)))


class ShellRan(View):
    at_ms: int
    who: str = Field(description="The agent, as title (id).")
    graph: str | None
    run_as: Literal["system", "user"] | None = Field(alias="as")
    command: str
    outcome: str = Field(description="exit N, timed out, started, refused: <code>, failed.")
    took_ms: int | None
    job: str | None


class ShellRanView(View):
    ran: tuple[ShellRan, ...] = Field(description="The PC's newest agent-shell commands from its own journal, newest first.")


@endpoint(PcParams, OPERATOR)
async def get_shell_ran(request: Request[PcParams]) -> ShellRanView | RefusedOutcome:
    """What agents ran on a PC's agent shell, read from the PC's journal when its row is open."""
    pc = request.params.pc
    try:
        ran = await request.host().live(Desks).shell_ran(pc)
    except DeskRefused as refused:
        return request.refused(REFUSED, str(refused))
    except (aiohttp.ClientError, TimeoutError, OSError) as failed:
        return request.refused(DOWN, f"{pc} did not answer: {failure(failed)}")
    return ShellRanView(ran=tuple(ShellRan.model_validate(each) for each in ran))


class ScreenshotBody(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", defer_build=True)
    pc: DeskName


class ScreenshotParams(Params):
    body: ScreenshotBody


class Screenshot(View):
    mime: Literal["image/png"]
    data: str = Field(description="The PNG, base64.")
    taken_ms: int


@endpoint(ScreenshotParams, OPERATOR)
async def post_screenshot(request: Request[ScreenshotParams]) -> Screenshot | RefusedOutcome:
    """One picture of a PC's screen, taken when the operator asks and kept nowhere here; the PC journals it."""
    pc = request.params.body.pc
    try:
        png = await request.host().live(Desks).frame(pc)
    except DeskRefused as refused:
        return request.refused(REFUSED, str(refused))
    except (aiohttp.ClientError, TimeoutError, OSError) as failed:
        return request.refused(DOWN, f"{pc} did not answer: {failure(failed)}")
    return Screenshot(mime="image/png", data=base64.b64encode(png).decode("ascii"), taken_ms=now_ms())


type PcName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]
type Token = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{32,128}$")]


class TokenBody(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", defer_build=True)
    pc: PcName
    token: Token
    lane: bool = False


class TokenParams(Params):
    body: TokenBody


class TokenKept(View):
    token_file: str = Field(description="Where the token is kept, readable by this user alone: name it as the PC's token_file, or for a lane token its lane_token_file, "
                                        "in plugins.rigdesk.pcs.")


@endpoint(TokenParams, OPERATOR)
async def post_token(request: Request[TokenParams]) -> TokenKept:
    """Keeps a PC's agent-API token, or with lane a Linux PC's management-lane token, the one its install line sets, in a 0600 file of its own; a second call for
    the same PC replaces it, as rerunning the line rotates it."""
    body = request.params.body
    path = SECRETS / f"{body.pc}.lane.token" if body.lane else SECRETS / f"{body.pc}.token"
    await request.host().write_secret(path.expanduser(), body.token)
    return TokenKept(token_file=str(path))


type RustdeskId = Annotated[str, StringConstraints(pattern=r"^[0-9]{6,32}$")]
type RustdeskPassword = Annotated[str, StringConstraints(pattern=r"^[\x21-\x7e]{6,128}$")]


class AddBody(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", defer_build=True)
    name: PcName
    id: RustdeskId
    password: RustdeskPassword
    client: Annotated[str, StringConstraints(max_length=64)] = ""


class AddParams(Params):
    body: AddBody


class PcAdded(View):
    name: str
    entry: dict[str, Any] = Field(description="Its plugins.rigdesk.pcs entry, to write under its name; once settings hold it, Rig starts its rigdesk-bridge within seconds.")


@endpoint(AddParams, OPERATOR)
async def post_pc(request: Request[AddParams]) -> PcAdded | RefusedOutcome:
    """Adds a stock RustDesk PC by its ID and permanent password, as its install line printed them: keeps the password and a fresh bridge token in 0600 files
    and answers its settings entry on a free loopback port. The page writes the entry; the password never reaches settings."""
    body = request.params.body
    try:
        added = await request.host().live(Desks).added(body.name, body.id, body.password, body.client.strip())
    except DeskRefused as refused:
        return request.refused(REFUSED, str(refused))
    return PcAdded(name=body.name, entry=added.model_dump(mode="json", exclude_none=True))


class PasswordBody(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", defer_build=True)
    pc: PcName
    password: RustdeskPassword


class PasswordParams(Params):
    body: PasswordBody


class PasswordSet(View):
    password_file: str = Field(description="The file now holding it, the one the PC's entry names; its rigdesk-bridge restarted to log in with it.")


@endpoint(PasswordParams, OPERATOR)
async def post_password(request: Request[PasswordParams]) -> PasswordSet | RefusedOutcome:
    """Replaces a stock PC's saved password, its permanent RustDesk password, in the file its settings entry names, and restarts its rigdesk-bridge
    with it; settings are unchanged, and the password never reaches them or any answer."""
    body = request.params.body
    try:
        path = await request.host().live(Desks).set_password(body.pc, body.password)
    except DeskRefused as refused:
        return request.refused(REFUSED, str(refused))
    return PasswordSet(password_file=path)


class PairKeyView(View):
    key: str = Field(description="Rig's public pairing key, base64: the device keeps it and accepts only invites proved with its private half.")


@endpoint(NoParams, OPERATOR)
async def get_pair_key(request: Request[NoParams]) -> PairKeyView | RefusedOutcome:
    """Rig's public pairing key, made on first asking, for RigDesk on a device to keep."""
    try:
        return PairKeyView(key=await request.host().live(Desks).pair_key())
    except DeskRefused as refused:
        return request.refused(REFUSED, str(refused))


CONTRIBUTION = ContributionDescriptor(
    id=ID, release="0.1.0", live=Live(Desks, Desks.settle, Desks.end), settings=RigdeskSettings, states=REPORTED,
    tool_branch=ToolBranch(_tools, _why_missing, _capabilities, _reach, _listing, _decide),
    refusal_codes={REFUSED: HTTPStatus.CONFLICT, DOWN: HTTPStatus.SERVICE_UNAVAILABLE, UNSHARED: HTTPStatus.FORBIDDEN, SHELL_NOT_ALLOWED: HTTPStatus.FORBIDDEN,
                   SYSTEM_NOT_GRANTED: HTTPStatus.FORBIDDEN, **{f"{ID}.{code}": status for code, status in PC_SHELL_CODES.items()}},
    secret_files=lambda host: secret_files(host.settings(RigdeskSettings)),
    provisions=(provider(REQUEST_CONFIRMED, _request_confirmed), provider(CONNECT_CONFIRMED, _connect_confirmed), provider(INVITE_CONFIRMED, _invite_confirmed),
                provider(KNOCK_CONFIRMED, _knock_confirmed),
                provider(prompts.PHONE_JOIN, prompts.phone_said)),
    routes=(RouteContribution("GET", "pcs", get_pcs), RouteContribution("GET", "session", get_session), RouteContribution("POST", "token", post_token),
            RouteContribution("POST", "viewer", post_viewer), RouteContribution("POST", "assign", post_assign),
            RouteContribution("POST", "pc", post_pc), RouteContribution("POST", "password", post_password), RouteContribution("POST", "screenshot", post_screenshot),
            RouteContribution("POST", "shell_grant", post_shell_grant), RouteContribution("GET", "health", get_health), RouteContribution("GET", "shell_ran", get_shell_ran),
            RouteContribution("GET", "pair_key", get_pair_key)))
