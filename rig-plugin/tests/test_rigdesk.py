"""Run from a Rig checkout: PYTHONPATH=.:<rigdesk>/rig-plugin .venv/bin/python <rigdesk>/rig-plugin/tests/test_rigdesk.py (or with pytest)."""
import asyncio
import inspect
import json
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from core.base import now_ms, replace_private
from core.model import GraphName, NodeId, SeatId
from rigdesk.desks import PERSON_ENDED, DeskPc, DeskRefused, Desks, Held, PcLink, RedirectRefused, pc_of_link, token_session, words_of
from rigdesk.health import Sample

PCS = {"deus": DeskPc(url="https://deus.tail1234.ts.net", token_file="/dev/null", client="acme")}
GRANT, SECRET = "a" * 32, "b" * 32


def test_a_link_names_its_pc_by_name_or_tailnet_host() -> None:
    assert pc_of_link(f"rigdesk://deus/{GRANT}#{SECRET}", PCS) == ("deus", GRANT, SECRET)
    assert pc_of_link(f"rigdesk://deus.tail1234.ts.net/{GRANT}#{SECRET}", PCS) == ("deus", GRANT, SECRET)
    assert "no RigDesk PC named other" in str(pc_of_link(f"rigdesk://other/{GRANT}#{SECRET}", PCS))
    assert pc_of_link(f"rigdesk://desktop_ab12/{GRANT}#{SECRET}", PCS, {"deus": "DESKTOP_AB12"}) == ("deus", GRANT, SECRET)
    assert "not a RigDesk share link" in str(pc_of_link("https://example.com", PCS))


def test_the_agent_hears_only_of_a_holder_change_that_lets_it_carry_on_and_not_of_its_own_leave() -> None:
    for holder, by in (("human", "viewer input"), ("agent", "quiet"), ("blocked", "block"), ("agent", "share"), ("agent", "operator"), ("blocked", "stop")):
        assert words_of("deus", {"type": "holder", "holder": holder, "by": by, "at_ms": 0}) is None, by
    resumed = str(words_of("deus", {"type": "holder", "holder": "agent", "by": "unblock", "at_ms": 0}))
    handed = str(words_of("deus", {"type": "holder", "holder": "agent", "by": "hand to agent", "at_ms": 0}))
    assert "resumed you" in resumed and "handed input back to you" in handed and all("Carry on there by yourself" in said for said in (resumed, handed))
    assert words_of("deus", {"type": "revoked", "agent_id": "a", "reason": "the agent left", "at_ms": 0}) is None
    assert words_of("deus", {"type": "revoked", "agent_id": "a", "reason": "the human ended the share", "at_ms": 0}) == "the human ended the share."
    closed = str(words_of("deus", {"type": "revoked", "agent_id": "a", "reason": PERSON_ENDED, "at_ms": 0}))
    assert closed == "the person at deus ended it.", closed


def test_a_rigdesk_pc_says_whether_the_operator_can_start_a_session_there() -> None:
    from rigdesk import _reached_by

    def entry(join: object, state: str = "up") -> object:
        return {"name": "dell", "stock": False, "join": join, "state": state}

    assert "desk/request (the operator picks Join once or Always allow" in _reached_by(entry({"open": True, "code": None, "words": None}))  # type: ignore[arg-type]
    paused = _reached_by(entry({"open": False, "code": "join_paused", "words": "the person at this PC paused sessions started from Rig"}))  # type: ignore[arg-type]
    assert paused.startswith("a share link") and "paused" in paused
    assert "takes no sessions started from Rig" in _reached_by(entry(None))  # type: ignore[arg-type]
    for state in ("down", "connecting"):
        unheard = _reached_by(entry(None, state))  # type: ignore[arg-type]
        assert "unknown until dell is reachable" in unheard and "takes no sessions" not in unheard, unheard


def test_a_rigdesk_pc_rig_has_not_heard_from_says_its_shell_is_unknown_not_missing() -> None:
    from rigdesk import _shell_words

    class NoGrants:
        def held_by(self, agent: str, graph: str) -> None:
            return None

        def shell_level(self, pc: str, agent: str, graph: str) -> None:
            return None

        def top_rights(self, pc: str) -> str:
            return "root"

    def words(shell: object, state: str) -> str:
        return _shell_words(NoGrants(), {"name": "dell", "stock": False, "shell": shell, "state": state}, "a", "g")  # type: ignore[arg-type]

    for state in ("down", "connecting"):
        unheard = words(None, state)
        assert unheard == "you may not run commands there; whether its RigDesk offers an agent shell is unknown until dell is reachable", unheard
    assert "offers no agent shell" in words(None, "up")
    assert "lane_down" in words({"open": False, "code": "lane_down", "words": "its management lane at /lane does not answer: x"}, "down")


def test_a_job_read_says_the_job_ran_as_system() -> None:
    import json
    from rigdesk import ShellInput, _shell_answered
    state = {"job": "j-c17fcc63", "command": "sleep 1", "started_ms": 1, "output": "", "cut_bytes": 0, "state": "running"}
    for asked in ({"pc": "dell", "job": "j-c17fcc63"}, {"pc": "dell", "job": "j-c17fcc63", "as": "user"}):
        read = _shell_answered("dell", ShellInput.model_validate(asked), "user" if "as" in asked else "system", {"ok": True, "text": json.dumps(state)})
        assert read["as"] == "system" and read["job"] == "j-c17fcc63" and read["state"] == "running", read
    ran = _shell_answered("dell", ShellInput.model_validate({"pc": "dell", "command": "id -un", "as": "user"}), "user", {"ok": True, "text": json.dumps({"exit_code": 0, "output": "deus"})})
    assert ran["as"] == "user" and ran["output"] == "deus", ran


def test_a_stock_pc_names_the_mcp_servers_on_its_own_address_by_http_url() -> None:
    from rigdesk.desks import StockRemote
    phone = StockRemote(id="123456789", password_file="/dev/null", mcp_servers=[{"url": "http://100.81.214.29:8790/mcp", "token_file": "/dev/null"}])
    assert phone.mcp_servers[0].url == "http://100.81.214.29:8790/mcp"
    for url in ("https://moto-g57:8790", "http://moto g57", "http://moto-g57/a b"):
        try:
            StockRemote(id="123456789", password_file="/dev/null", mcp_servers=[{"url": url}])
        except ValueError:
            continue
        raise AssertionError(f"{url} was accepted")


def test_a_stock_pc_is_served_on_loopback() -> None:
    stock = {"peer": "front.tail1234.ts.net", "password_file": "/dev/null"}
    assert DeskPc(url="http://127.0.0.1:21120", token_file="/dev/null", stock=stock).stock is not None
    try:
        DeskPc(url="https://front.tail1234.ts.net", token_file="/dev/null", stock=stock)
    except ValueError as refused:
        assert "http://127.0.0.1:<port>" in str(refused)
    else:
        raise AssertionError("a stock PC with a tailnet url was accepted")


def test_stop_interrupts_the_owning_agents_turn_and_tells_it_nothing_and_a_replayed_stop_does_neither() -> None:
    seat, done = SeatId(GraphName("g"), NodeId("n")), []

    async def inject(*args: object) -> object:
        done.append(("interrupt", args[1]))
        return object()

    async def admit(_seat: SeatId, said: object) -> object:
        done.append(("told", "pressed Stop" in getattr(said, "words")))
        return object()

    async def seat_of(*_args: object) -> SeatId:
        return seat

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            host = SimpleNamespace(state_dir=Path(state), kernel=lambda _seat: SimpleNamespace(inject=inject), admit=admit, seat_of=seat_of)
            desks = Desks(host)  # type: ignore[arg-type]
            desks._sessions["deus"] = Held("deus", "agent_a", "g", "n", "A", "s", 0)
            link = PcLink("deus", PCS["deus"])
            await desks._event(link, {"type": "holder", "holder": "blocked", "by": "stop", "id": 1, "at_ms": now_ms()})
            await desks._event(link, {"type": "holder", "holder": "blocked", "by": "stop", "id": 2, "at_ms": now_ms() - 3_600_000})

    asyncio.run(run())
    assert done == [("interrupt", "interrupt")]


def test_an_agent_refused_while_the_person_uses_the_pc_is_told_once_when_they_are_inactive_and_one_never_refused_is_not() -> None:
    from aiohttp import ClientSession, web
    refusal = "the person is using the PC (since 09:00:00 UTC); reads still work; you will be notified when they have been inactive for more than 5 seconds"

    standing = {"holder": "human", "since_ms": 1}

    async def mcp(_request: web.Request) -> web.Response:
        return web.json_response({"jsonrpc": "2.0", "id": 1, "result": {"isError": True, "content": [{"type": "text", "text": refusal}]}})

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "standing": standing})

    async def run() -> None:
        app = web.Application()
        app.router.add_post("/mcp", mcp)
        app.router.add_get("/health", health)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        with tempfile.TemporaryDirectory() as state:
            token = Path(state) / "token"
            token.write_text("t" * 32)
            desks = Desks(SimpleNamespace(state_dir=Path(state)))  # type: ignore[arg-type]
            told: list[str] = []

            async def tell(_held: Held, words: str, *_args: object) -> bool:
                told.append(words)
                return True

            desks._tell = tell  # type: ignore[method-assign]
            held = desks._sessions["deus"] = Held("deus", "agent_a", "g", "n", "A", "s", 0)
            link = desks._pcs["deus"] = PcLink("deus", DeskPc(url=f"http://127.0.0.1:{runner.addresses[0][1]}", token_file=str(token)), state="up")
            desks._http = ClientSession()
            ids = iter(range(1, 100))

            async def holder(holder: str, by: str) -> None:
                await desks._event(link, {"type": "holder", "holder": holder, "by": by, "id": next(ids), "at_ms": now_ms()})
            try:
                await holder("human", "local input")
                await holder("agent", "quiet")
                assert told == [], "an agent never refused is not told"
                await holder("human", "viewer input")
                for _ in range(2):
                    assert (await desks.call(held, "type", {"text": "x"}))["is_error"]
                assert json.loads(desks._state_file.read_text())["sessions"]["deus"]["refused_human"] is True, "the promise outlives a restart"
                await holder("agent", "quiet")
                await holder("human", "local input")
                await holder("agent", "quiet")
                assert len(told) == 1 and "no longer using the PC" in told[0] and "Carry on there by yourself" in told[0], told
                await holder("human", "local input")
                await holder("agent", "quiet")
                standing["holder"] = "agent"
                assert (await desks.call(held, "type", {"text": "x"}))["is_error"]
                assert len(told) == 2, "a hand-back that passed before the refused answer is still told"
                await holder("human", "local input")
                await holder("agent", "quiet")
                assert len(told) == 2, told
            finally:
                await desks._http.close()
                await runner.cleanup()

    asyncio.run(run())


async def _next_call(desks: Desks, agent: str = "a1", graph: str = "g") -> str:
    """The words of the agent's next desk/click, which it holds no session to make."""
    from rigdesk import PassInput, _passed
    call = SimpleNamespace(contract=SimpleNamespace(place=SimpleNamespace(agent=agent)), graph=graph, node="n", refused=lambda _code, words, *_: words)
    return await _passed(desks, "click", {}).run(call, PassInput())  # type: ignore[arg-type]


def test_a_session_that_ends_by_itself_sends_the_agent_nothing_and_its_next_desk_call_says_why() -> None:
    admitted: list[object] = []

    async def admit(_seat: SeatId, said: object) -> object:
        admitted.append(said)
        return object()

    async def seat_of(*_args: object) -> SeatId:
        return SeatId(GraphName("g"), NodeId("n"))

    async def leave(held: Held, *, kept: bool = False) -> bool:  # noqa: ARG001
        desks._sessions.pop(held.pc)
        return True

    async def ended_by(cause: str) -> None:
        held = desks._sessions["deus"] = Held("deus", "a1", "g", "n", "A", "s", now_ms() - 6 * 60_000, "assigned")
        if cause == "person":
            await desks._event(PcLink("deus", PCS["deus"]), {"type": "revoked", "agent_id": "a1", "reason": "the person at the PC ended the session", "at_ms": now_ms()})
        elif cause == "closed":
            await desks._event(PcLink("deus", PCS["deus"]), {"type": "revoked", "agent_id": "a1", "reason": PERSON_ENDED, "at_ms": now_ms()})
        elif cause == "restart":
            desks._boots["deus"] = "boot-1"
            await desks._rebooted("deus", "boot-2")
        elif cause == "idle":
            await desks._idle_leaves()
        elif cause == "unassigned":
            await desks._ungranted(held)

    async def run() -> None:
        nonlocal desks
        with tempfile.TemporaryDirectory() as state:
            desks = Desks(SimpleNamespace(state_dir=Path(state), admit=admit, seat_of=seat_of, report=lambda *_: None, forget=lambda *_: None))  # type: ignore[arg-type]
            desks.leave = leave  # type: ignore[method-assign]
            assert (await _next_call(desks)).startswith("you hold no RigDesk session")
            for cause, why in (("person", "the person at the PC ended the session"), ("closed", "the person at deus ended it"), ("restart", "RigDesk restarted there"),
                               ("idle", "you left it after 5 minutes without a desk call"), ("unassigned", "took away your standing grant to deus")):
                await ended_by(cause)
                said = await _next_call(desks)
                assert "deus" not in desks._sessions and why in said and "You hold no RigDesk session" in said, (cause, said)
                assert await _next_call(desks) == said, "it says why until the agent joins again"
            assert (await _next_call(desks, "a2")).startswith("you hold no RigDesk session"), "another agent is not told of a1's session"

    desks: Desks
    asyncio.run(run())
    assert admitted == []


class _Docs:
    """Rig's docs store for one plugin: a body and its revision per key, refusing a put over a revision it no longer holds."""
    def __init__(self) -> None:
        self.held: dict[str, tuple[int, dict]] = {}

    async def get(self, key: str):
        found = self.held.get(key)
        return None if found is None else SimpleNamespace(key=key, revision=found[0], body=found[1])

    async def put(self, key: str, body: dict, *, expect: int | None = None):
        current = self.held.get(key, (0, {}))[0]
        if expect is not None and expect != current:
            raise RuntimeError(f"revision_conflict: {key} is at {current}, not {expect}")
        self.held[key] = (current + 1, body)
        return SimpleNamespace(key=key, revision=current + 1, body=body)


def _granting(state: str, docs: _Docs) -> Desks:
    from rigdesk.desks import StockRemote
    desks = Desks(SimpleNamespace(state_dir=Path(state), docs=docs, report=lambda *_: None, forget=lambda *_: None))  # type: ignore[arg-type]
    stock = StockRemote(peer="deus.tail1234.ts.net", password_file="/dev/null")
    desks._pcs["deus"] = PcLink("deus", DeskPc(url="http://127.0.0.1:21120", token_file="/dev/null", stock=stock))
    desks._pcs["front"] = PcLink("front", DeskPc(url="https://front.tail1234.ts.net", token_file="/dev/null"))
    return desks


def test_an_assigned_agent_or_graph_holds_a_standing_grant_to_its_pc_and_keeps_it_across_a_restart() -> None:
    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            docs = _Docs()
            desks = _granting(state, docs)
            assert await desks.assign("deus", "agent:a1") and await desks.assign("deus", "graph:clients")
            assert not await desks.assign("deus", "agent:a1"), "a grant held already changes nothing"
            assert await desks.assign("front", "agent:a2"), "a RigDesk PC takes a standing grant: Always allow"
            assert desks.assigned_pcs("a2", "g") == ("front",)
            assert desks.assigned_pcs("a1", "g") == ("deus",)
            assert desks.assigned_pcs("anyone", "clients") == ("deus",)
            assert desks.assigned_pcs("a3", "g") == ()
            again = _granting(state, docs)
            await again._read_grants()
            assert again.granted("deus") == ("agent:a1", "graph:clients"), "grants outlive the plugin"

    asyncio.run(run())


def test_a_second_writer_is_refused_and_an_unreadable_grants_doc_stops_the_plugin() -> None:
    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            docs = _Docs()
            desks = _granting(state, docs)
            await docs.put("grants", {"pcs": {"deus": ["agent:other"]}})
            try:
                await desks.assign("deus", "agent:a1")
            except RuntimeError:
                pass
            else:
                raise AssertionError("a grant overwrote one written behind it")
            assert desks.granted("deus") == ()
            await docs.put("grants", {"pcs": {"deus": "agent:a1"}})
            try:
                await _granting(state, docs)._read_grants()
            except RuntimeError:
                pass
            else:
                raise AssertionError("an unreadable grants doc was read as no grants")

    asyncio.run(run())


def test_an_agent_assigned_two_pcs_names_the_one_it_joins_and_is_never_joined_to_either_by_default() -> None:
    from rigdesk.desks import DeskRefused, StockRemote

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            desks = _granting(state, _Docs())
            stock = StockRemote(peer="back.tail1234.ts.net", password_file="/dev/null")
            desks._pcs["back"] = PcLink("back", DeskPc(url="http://127.0.0.1:21122", token_file="/dev/null", stock=stock))
            await desks.assign("deus", "agent:a1")
            await desks.assign("back", "agent:a1")
            for joining in (desks.join_assigned("front", "a1", "g", "n", "A"),):
                try:
                    await joining
                except DeskRefused as refused:
                    assert "back, deus" in str(refused) or "not assigned to you" in str(refused), refused
                else:
                    raise AssertionError("joined a PC the agent did not name, or one not assigned to it")
            desks._sessions["back"] = Held("back", "a2", "g", "n2", "B", "s", 0, "link")
            try:
                await desks.join_assigned("back", "a1", "g", "n", "A")
            except DeskRefused as refused:
                assert "B holds it now" in str(refused), refused
            else:
                raise AssertionError("joined a PC another agent holds")

    asyncio.run(run())


def test_taking_the_grant_away_ends_the_assigned_session_at_once() -> None:
    ended: list[str] = []

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            desks = _granting(state, _Docs())
            await desks.assign("deus", "agent:a1")
            desks._sessions["deus"] = Held("deus", "a1", "g", "n", "A", "s", 0, "assigned")

            async def unassigned(pc: str) -> None:
                ended.append(pc)
            desks._unassigned = unassigned  # type: ignore[method-assign]
            assert await desks.unassign("deus", "agent:a1")
            assert desks.granted("deus") == ()

    asyncio.run(run())
    assert ended == ["deus"]


def test_always_allow_on_a_rigdesk_pc_grants_and_joins_through_join_and_unassign_ends_that_session_and_the_next_call_says_so() -> None:
    from rigdesk import _always_allowed
    from rigdesk.desks import DeskRefused
    joined: list[tuple[str, str, str]] = []
    told: list[str] = []

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            desks = _granting(state, _Docs())

            async def join_operator(pc: str, agent: str, graph: str, node: str, title: str, ask: str, via: str = "link") -> Held:
                if pc == "busy":
                    raise DeskRefused("busy refused the session: held")
                joined.append((pc, ask, via))
                held = desks._sessions[pc] = Held(pc, agent, graph, node, title, "s", now_ms(), via)  # type: ignore[arg-type]
                return held

            async def leave(held: Held, *, kept: bool = False) -> bool:  # noqa: ARG001
                desks._sessions.pop(held.pc)
                return True

            async def tell(held: Held, words: str, key: str, timing: str = "steer") -> bool:
                told.append(words)
                return True
            desks._join_operator = join_operator  # type: ignore[method-assign]
            desks.leave = leave  # type: ignore[method-assign]
            desks._tell = tell  # type: ignore[method-assign]
            said = await _always_allowed(desks, {"pc": "front", "agent": "a1", "graph": "g", "kind": "join", "ask": "desk_1"}, "n", "A")
            assert "You joined front" in said and desks.granted("front") == ("agent:a1",)
            await desks.leave(desks._sessions["front"])
            await desks.join_assigned("front", "a1", "g", "n", "A")
            assert joined == [("front", "desk_1", "assigned"), ("front", "standing grant", "assigned")]
            assert await desks.unassign("front", "agent:a1")
            assert "front" not in desks._sessions and desks.assigned_pcs("a1", "g") == ()
            assert "took away your standing grant to front" in await _next_call(desks)
            desks._pcs["busy"] = PcLink("busy", DeskPc(url="https://busy.tail1234.ts.net", token_file="/dev/null"))
            try:
                await _always_allowed(desks, {"pc": "busy", "agent": "a1", "graph": "g", "kind": "join", "ask": "desk_2"}, "n", "A")
            except DeskRefused:
                pass
            else:
                raise AssertionError("a refused join was taken as joined")
            assert desks.granted("busy") == (), "a grant whose join failed is taken back"

    asyncio.run(run())
    assert told == [], told


def test_a_pc_gone_from_settings_or_no_longer_stock_loses_its_grants() -> None:
    from rigdesk.desks import RigdeskSettings

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            desks = _granting(state, _Docs())
            await desks.assign("deus", "agent:a1")
            desks._reconcile(RigdeskSettings(pcs={"front": desks._pcs["front"].spec}))
            await desks._prune_grants()
            assert desks.granted("deus") == ()

    asyncio.run(run())


def test_an_assigned_session_idle_five_minutes_leaves_the_pc_but_a_link_session_stays() -> None:
    left: list[str] = []
    told: list[str] = []

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            desks = Desks(SimpleNamespace(state_dir=Path(state)))  # type: ignore[arg-type]
            stale = now_ms() - 6 * 60_000
            desks._sessions["deus"] = Held("deus", "a1", "g", "n", "A", "s", stale, "assigned")
            desks._sessions["front"] = Held("front", "a2", "g", "n", "B", "s", stale, "link")
            desks._sessions["back"] = Held("back", "a3", "g", "n", "C", "s", stale, "assigned", used_ms=now_ms())

            async def leave(held: Held, *, kept: bool = False) -> bool:  # noqa: ARG001
                left.append(held.pc)
                desks._sessions.pop(held.pc)
                return True

            async def tell(held: Held, words: str, key: str, timing: str = "steer") -> bool:
                told.append(f"{timing}: {words}")
                return True
            desks.leave = leave  # type: ignore[method-assign]
            desks._tell = tell  # type: ignore[method-assign]
            await desks._idle_leaves()
            assert "Your session on deus ended at" in (said := await _next_call(desks)) and "you left it after 5 minutes" in said, said

    asyncio.run(run())
    assert left == ["deus"]
    assert told == [], told


FIGURES = Path(__file__).resolve().parents[2] / "libs/agent/tests/fixtures/figures-windows.json"


def _sample(id: int, at_ms: int, **changed: object) -> Sample:
    figures = json.loads(FIGURES.read_text()) | changed
    return Sample.model_validate({"id": id, "at_ms": at_ms, "boot": "b", "rigdesk": "1.4.2", "took_ms": 900, "taken": "ok", "figures": figures})


def test_rig_judges_a_pcs_figures_and_a_pc_up_with_no_new_sample_reads_stale() -> None:
    from rigdesk.health import Sample, Thresholds, health
    now = now_ms()
    sample = _sample(1, now - 60_000)
    judged = health(sample, Thresholds(), now, up=True)
    assert judged.state == "fault" and [check.name for check in judged.failing] == ["disk D:", "services"], judged
    assert "Print Spooler" in judged.said and "Edge" not in judged.said, "a delayed service stopped cleanly is no failure"
    low = health(sample, Thresholds(disk_free_fault_pct=50), now, up=True)
    assert low.state == "fault" and any(check.name == "disk C:" and check.state == "fault" for check in low.failing), low
    assert health(_sample(1, now - 30 * 60_000), Thresholds(), now, up=True).state == "stale"
    assert health(_sample(1, now - 30 * 60_000), Thresholds(), now, up=False).state == "fault", "a PC that is down is down, not stale"
    failed = Sample.model_validate({"id": 2, "at_ms": now, "taken": "failed", "why": "powershell exited 1"})
    assert health(failed, Thresholds(), now, up=True).state == "warn"
    blind = _sample(3, now, defender={"realtime_on": None, "signature_age_days": None}, stopped_services=[], volumes=[{"name": "A:", "total_mb": 0, "free_mb": 0}])
    assert health(blind, Thresholds(), now, up=True).state == "ok", "a figure the PC could not read is unknown, never a fault"


def test_samples_are_kept_a_week_by_the_pcs_clock_and_outlive_the_plugin() -> None:
    from rigdesk.health import KEPT_MS, REWRITE_SLACK_MS, History
    now = now_ms()
    with tempfile.TemporaryDirectory() as state:
        history = History(Path(state))
        assert len(history.add("deus", [_sample(1, now - 20 * 60_000), _sample(2, now - 10 * 60_000)], now)) == 2
        assert history.add("deus", [_sample(2, now - 10 * 60_000)], now) == [], "a sample read twice is kept once"
        assert [each.id for each in history.add("deus", [_sample(1, now)], now)] == [1], "a PC whose ids began again is still read, by its clock"
        assert [each.id for each in History(Path(state)).of("deus")] == [1, 2, 1]
        old = History(Path(state) / "old")
        old.add("deus", [_sample(1, now - KEPT_MS - REWRITE_SLACK_MS - 1)], now - KEPT_MS)
        old.add("deus", [_sample(2, now)], now)
        assert [each.id for each in History(Path(state) / "old").of("deus")] == [2], "a week is kept, no more"


def test_the_shell_allow_list_grants_user_or_system_per_agent_or_graph_on_rigdesk_pcs_only() -> None:
    from rigdesk.desks import DeskRefused

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            docs = _Docs()
            desks = _granting(state, docs)
            await desks.assign("deus", "agent:a1")
            assert await desks.allow_shell("front", "agent:a1", "user") and await desks.allow_shell("front", "graph:ops", "system")
            assert not await desks.allow_shell("front", "agent:a1", "user")
            assert desks.shell_level("front", "a1", "g") == "user"
            assert desks.shell_level("front", "a1", "ops") == "system", "the most of its own grant and its graph's"
            assert desks.shell_level("front", "a2", "g") is None and desks.shell_level("deus", "a1", "g") is None
            try:
                await desks.allow_shell("deus", "agent:a1", "user")
            except DeskRefused:
                pass
            else:
                raise AssertionError("a stock PC took a shell grant")
            again = _granting(state, docs)
            await again._read_grants()
            assert again.granted("deus") == ("agent:a1",) and again.shell_granted("front") == {"agent:a1": "user", "graph:ops": "system"}
            assert await again.allow_shell("front", "graph:ops", None) and again.shell_level("front", "a1", "ops") == "user"

    asyncio.run(run())


def test_pc_health_is_reported_each_judging() -> None:
    from rigdesk.health import Thresholds
    reported: list[tuple[str, str, str]] = []
    now = now_ms()

    def report(state: str, subject: str, value: str, why: str, fields: dict) -> None:
        reported.append((state, subject, value))

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            desks = Desks(SimpleNamespace(state_dir=Path(state), report=report))  # type: ignore[arg-type]
            desks._pcs["deus"] = PcLink("deus", PCS["deus"], state="up")
            desks._history.add("deus", [_sample(1, now, stopped_services=[], volumes=[{"name": "C:", "total_mb": 100, "free_mb": 40}])], now)
            await desks._judge()
            desks._thresholds = Thresholds(disk_free_fault_pct=50)
            await desks._judge()

    asyncio.run(run())
    assert reported == [("rigdesk.pc_health", "deus", "ok"), ("rigdesk.pc_health", "deus", "fault")], reported


def test_a_screenshot_comes_back_as_an_image_at_its_own_pixels_or_says_how_to_map_a_shrunk_one() -> None:
    import base64
    import io

    from PIL import Image

    from rigdesk.shots import inline

    def png(width: int, height: int) -> bytes:
        out = io.BytesIO()
        Image.effect_noise((width, height), 64).convert("RGB").save(out, "PNG")
        return out.getvalue()

    desktop = inline(png(1920, 1080))
    assert Image.open(io.BytesIO(base64.b64decode(desktop.data))).size == (1920, 1080)
    assert desktop.mime == "image/jpeg" and "multiply" not in desktop.note
    wide = inline(png(3840, 2160))
    assert Image.open(io.BytesIO(base64.b64decode(wide.data))).size == (2000, 1125)
    assert "multiply x,y by 1.92" in wide.note


def test_an_operator_names_a_pc_by_rustdesk_id_or_by_id_at_a_self_hosted_server_with_its_key() -> None:
    from rigdesk.adhoc import PUBLIC_KEY, Target, target_of
    assert target_of(" 105 517 719 ") == Target("105517719", None, None)
    assert target_of(f"105517719@rd.example.com:21116?key={PUBLIC_KEY}") == Target("105517719", "rd.example.com:21116", PUBLIC_KEY)
    assert "give its public key too" in str(target_of("105517719@rd.example.com"))
    assert "not RustDesk's" in str(target_of("105517719@rd.example.com?key=" + "A" * 40))
    assert "not a RustDesk ID" in str(target_of("rigdesk://deus/x"))


def test_only_a_tailnet_address_is_a_direct_peer_and_a_key_still_means_an_id_server() -> None:
    from rigdesk.adhoc import PUBLIC_KEY, Target, target_of
    assert target_of("105 517 719@100.64.0.1") == Target("105517719", None, None, "100.64.0.1:21118")
    assert target_of("105517719@100.127.255.254:21119") == Target("105517719", None, None, "100.127.255.254:21119")
    assert target_of("105517719@Front.Tail1234.TS.NET") == Target("105517719", None, None, "front.tail1234.ts.net:21118")
    for server in ("100.64.0.1", "8.8.8.8", "front.tail1234.ts.net:21116", "rd.example.com"):
        assert target_of(f"105517719@{server}?key={PUBLIC_KEY}") == Target("105517719", server, PUBLIC_KEY), server
    for outside in ("8.8.8.8", "8.8.8.8:21118", "100.63.255.255", "100.128.0.1", "192.168.1.5", "127.0.0.1", "rd.example.com", "ts.net", "eviltS.net", "front.ts.net.example.com",
                    "100.64.0.1.example.com", "[fd7a:115c:a1e0::1]", "[fd7a:115c:a1e0::1]:21118", "100.64.0.1:0", "100.64.0.1:65536", "100.64.0.1:port", "front..ts.net", "front.ts.net."):
        said = target_of(f"105517719@{outside}")
        assert isinstance(said, str) and "give its public key too" in said, (outside, said)


def test_connect_dials_a_tailnet_peer_directly_only_once_the_operator_approves_and_never_off_the_tailnet() -> None:
    import stat
    from rigdesk import adhoc, desks as desks_module
    from rigdesk.desks import ConnectAsk, DeskRefused, RigdeskSettings

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            dialed = Path(state) / "dialed"
            fake = Path(state) / "bridge"
            fake.write_text(f'#!/bin/sh\necho "$*" >> {dialed}\necho "refused: Wrong Password"\nexit 3\n')
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            settings = RigdeskSettings(pcs={}, bridge_bin=str(fake))
            desks = Desks(SimpleNamespace(state_dir=Path(state), settings=lambda _shape: settings, report=lambda *_: None, forget=lambda *_: None, write_secret=_vault_writes()))  # type: ignore[arg-type]
            names = {"good.tail1234.ts.net": ["100.70.1.2"], "mixed.tail1234.ts.net": ["100.70.1.3", "8.8.8.8"], "public.tail1234.ts.net": ["8.8.8.8"], "gone.tail1234.ts.net": []}

            async def lookup(name: str) -> list[str]:
                return names[name]
            secrets_dir, kept_lookup = desks_module.SECRETS, adhoc.lookup
            desks_module.SECRETS, adhoc.lookup = Path(state) / "secrets", lookup  # type: ignore[assignment]

            async def approved(given: str) -> str:
                try:
                    await desks.connect(given, "hunter2-secret", "a1", "g", "n", "A")
                except ConnectAsk as asked:
                    assert "over the tailnet" in asked.where and not dialed.exists(), asked.where
                else:
                    raise AssertionError("a PC not ours was joined unasked")
                desks.connect_asked("desk-1", given, "hunter2-secret", "a1", SeatId(GraphName("g"), NodeId("n")), ("p", {"ask": "desk-1"}))
                try:
                    await desks.connect_approved("desk-1", "a1", "g", "n", "A")
                except DeskRefused as refused:
                    assert "Wrong Password" in str(refused) and "hunter2" not in str(refused), refused
                argv = dialed.read_text().strip().split()
                dialed.unlink()
                assert "--id-server" not in argv and argv[argv.index("--login-id") + 1] == "105517719", argv
                return argv[argv.index("--peer") + 1]
            try:
                assert await approved("105517719@100.70.1.9") == "100.70.1.9:21118"
                assert await approved("105517719@100.70.1.9:21119") == "100.70.1.9:21119"
                assert await approved("105517719@good.tail1234.ts.net") == "100.70.1.2:21118"
                for host, words in (("8.8.8.8", "give its public key too"), ("mixed.tail1234.ts.net", "8.8.8.8"), ("public.tail1234.ts.net", "8.8.8.8"), ("gone.tail1234.ts.net", "no address")):
                    try:
                        await desks.connect(f"105517719@{host}", "hunter2-secret", "a1", "g", "n", "A", approved=True)
                    except DeskRefused as refused:
                        assert words in str(refused), (host, refused)
                    else:
                        raise AssertionError(f"{host} was dialed")
                    assert not dialed.exists(), host
            finally:
                desks_module.SECRETS, adhoc.lookup = secrets_dir, kept_lookup

    asyncio.run(run())


def test_connect_dials_a_pc_not_ours_only_once_the_operator_approves_and_leaves_no_password_behind() -> None:
    import os
    import stat
    from rigdesk import adhoc, desks as desks_module
    from rigdesk.desks import ConnectAsk, DeskRefused, NotLoggedIn, PasswordGone, RigdeskSettings

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            dialed = Path(state) / "dialed"
            fake = Path(state) / "bridge"
            fake.write_text(f'#!/bin/sh\necho "$*" >> {dialed}\ncase "$*" in *--login-id*) echo "refused: Offline";; *) echo "refused: Wrong Password";; esac\nexit 3\n')
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            settings = RigdeskSettings(pcs={"dell": DeskPc(url="https://dell.tail1234.ts.net", token_file="/dev/null")}, bridge_bin=str(fake))
            desks = Desks(SimpleNamespace(state_dir=Path(state), settings=lambda _shape: settings, report=lambda *_: None, forget=lambda *_: None, write_secret=_vault_writes()))  # type: ignore[arg-type]
            secrets_dir, answers = desks_module.SECRETS, adhoc.answers
            desks_module.SECRETS = Path(state) / "secrets"

            async def reached(_host: str, _port: int = 0) -> bool:
                return True
            adhoc.answers = reached  # type: ignore[assignment]
            try:
                try:
                    await desks.connect("105 517 719", "hunter2-secret", "a1", "g", "n", "A", relay="public")
                except ConnectAsk as asked:
                    assert asked.target == "105517719" and "public server" in asked.where and asked.tried == ("dell",), asked
                else:
                    raise AssertionError("a PC not ours was joined unasked")
                assert "--id-server" not in dialed.read_text() and os.listdir(Path(state) / "secrets") == [] and desks.held_by("a1", "g") is None
                desks.connect_asked("desk-1", "105 517 719", "hunter2-secret", "a1", SeatId(GraphName("g"), NodeId("n")), ("p", {"ask": "desk-1"}), "public")
                try:
                    await desks.connect_approved("desk-1", "a1", "g", "n", "A")
                except NotLoggedIn as refused:
                    said = str(refused)
                    assert refused.password == "refused", refused.password
                else:
                    raise AssertionError("a refused login joined")
                try:
                    await desks.connect_approved("desk-1", "a1", "g", "n", "A")
                except PasswordGone:
                    raise AssertionError("a failed dial dropped the password its request still holds") from None
                except DeskRefused as refused:
                    again = str(refused)
                else:
                    raise AssertionError("a refused login joined")
                desks.connect_dropped("desk-1")
                try:
                    await desks.connect_approved("desk-1", "a1", "g", "n", "A")
                except PasswordGone as refused:
                    gone = str(refused)
                else:
                    raise AssertionError("an Accept after the password was dropped did not refuse as spent")
            finally:
                desks_module.SECRETS, adhoc.answers = secrets_dir, answers
            assert "public server" in said and "refused the login: Wrong Password" in said and "hunter2" not in said, said
            assert "refused the login: Wrong Password" in again, again
            assert dialed.read_text().count("--login-id") == 1 and dialed.read_text().count("--id-server") == 2, dialed.read_text()
            assert "nothing was dialed" in gone and "started again" in gone and "lapsed" not in gone, gone
            assert os.listdir(Path(state) / "secrets") == [] and desks.entries() == () and desks.held_by("a1", "g") is None

    asyncio.run(run())


def test_an_invite_link_dials_only_a_pc_set_up_on_the_tailnet_with_rigs_key_and_no_password_and_names_the_calling_agent() -> None:
    import json
    import os
    import stat
    from rigdesk import desks as desks_module
    from rigdesk.desks import DeskRefused, IdServer, RigdeskSettings, StockRemote

    link = "rigdesk://id.105517719/" + "a" * 32 + "#" + "b" * 32

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            dialed, claim = Path(state) / "dialed", Path(state) / "claim"
            fake = Path(state) / "bridge"
            fake.write_text(f"""#!/bin/sh
echo "$*" >> {dialed}
[ "$1" = --pair-key ] && {{ echo x > "$2"; echo PUBLICKEY; exit 0; }}
while [ $# -gt 0 ]; do [ "$1" = --invite-file ] && cp "$2" {claim}; shift; done
echo "refused: This invite can only be redeemed by Rig"
exit 3
""")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            server = IdServer(host="rd.example.com", key_file=str(Path(state) / "hbbs.pub"))
            settings = RigdeskSettings(pcs={}, bridge_bin=str(fake), id_server=server)
            desks = Desks(SimpleNamespace(state_dir=Path(state), settings=lambda _shape: settings, report=lambda *_: None, forget=lambda *_: None, write_secret=_vault_writes()))  # type: ignore[arg-type]
            secrets_dir = desks_module.SECRETS
            desks_module.SECRETS = Path(state) / "secrets"
            phone = await asyncio.start_server(lambda _reader, writer: writer.close(), "127.0.0.1", 0)
            peer = f"127.0.0.1:{phone.sockets[0].getsockname()[1]}"
            try:
                try:
                    await desks.join(link, "a1", "g", "n", "Builder")
                except DeskRefused as refused:
                    assert "no pairing key" in str(refused), refused
                else:
                    raise AssertionError("an invite was redeemed with no pairing key")
                assert not dialed.exists()
                assert await desks.pair_key() == "PUBLICKEY"
                try:
                    await desks.join(link, "a1", "g", "n", "Builder")
                except DeskRefused as refused:
                    assert "an invite is redeemed only at a tailnet address Rig knows is that device" in str(refused) and "b" * 32 not in str(refused), refused
                else:
                    raise AssertionError("an invite joined a device no PC in settings is")
                assert len(dialed.read_text().splitlines()) == 1, "an invite was dialed through an ID server"
                entry = DeskPc(url="http://127.0.0.1:21120", token_file="/dev/null", stock=StockRemote(peer=peer, login_id="105517719"))
                settings = RigdeskSettings(pcs={"phone": entry}, bridge_bin=str(fake), id_server=server)
                try:
                    await desks.join(link, "a1", "g", "n", "Builder")
                except DeskRefused as refused:
                    said = str(refused)
                else:
                    raise AssertionError("a refused invite joined")
            finally:
                phone.close()
                await phone.wait_closed()
                desks_module.SECRETS = secrets_dir
            lines = dialed.read_text().splitlines()
            argv = lines[-1]
            assert len(lines) == 2 and f"--peer {peer} --login-id 105517719" in argv and "--once" in argv and "--pair-key-file" in argv, lines
            assert "--id-server" not in argv, argv
            assert "--password-file" not in argv and "b" * 32 not in argv, argv
            assert json.loads(claim.read_text()) == {"grant": "a" * 32, "secret": "b" * 32, "agent_id": "a1", "agent_title": "Builder"}
            assert "can only be redeemed by Rig" in said and "b" * 32 not in said, said
            assert os.listdir(Path(state) / "secrets") == ["invite-pair.key"] and desks.entries() == () and desks.held_by("a1", "g") is None

    asyncio.run(run())


def _invite_tools(state: Path, said: str, settings: dict, first: str = "") -> tuple[Desks, SimpleNamespace, Path, list]:
    """Desks and a tool call as the plugin's tools get them, with a bridge that records its arguments and answers `said`."""
    import stat
    from rigdesk.desks import PAIR_KEY, SECRETS, RigdeskSettings

    dialed, fake = state / "dialed", state / "bridge"
    fake.write_text(f'#!/bin/sh\necho "$*" >> {dialed}\n{first}\necho "{said}"\nexit 3\n')
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    SECRETS.mkdir(mode=0o700)
    (SECRETS / PAIR_KEY).write_text("x")
    asked: list = []

    async def confirm(*given: object) -> str:
        asked.append(given)
        return "open"

    async def caller_title() -> str:
        return "Builder"
    shaped = RigdeskSettings(bridge_bin=str(fake), **settings)
    desks = Desks(SimpleNamespace(state_dir=state, settings=lambda _shape: shaped, report=lambda *_: None, forget=lambda *_: None, confirm=confirm, write_secret=_vault_writes()))  # type: ignore[arg-type]
    place = SimpleNamespace(agent="a1", seat=SeatId(GraphName("g"), NodeId("n")))
    call = SimpleNamespace(contract=SimpleNamespace(place=place), graph="g", node="n", kernel=SimpleNamespace(caller_title=caller_title, activation_id="act-1"),
                           refused=lambda code, words, *_: {"refused": code, "said": words})
    return desks, call, dialed, asked


def _with_invite_tools(body) -> None:
    from rigdesk import desks as desks_module

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            secrets_dir = desks_module.SECRETS
            desks_module.SECRETS = Path(state) / "secrets"
            try:
                await body(Path(state))
            finally:
                desks_module.SECRETS = secrets_dir

    asyncio.run(run())


INVITE_LINK = "rigdesk://id.105517719/" + "a" * 32 + "#" + "b" * 32


async def _two_pcs_up(body) -> None:
    """Calls body with settings for two stock PCs listening on loopback, the device 105517719 and another, and the connections each has taken."""
    from rigdesk.desks import ConnectServer, IdServer, StockRemote

    taken = {"phone": 0, "other": 0}

    def counting(name: str):
        def accepted(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            taken[name] += 1
            writer.close()
        return accepted
    phone, other = [await asyncio.start_server(counting(name), "127.0.0.1", 0) for name in taken]
    peers = [f"127.0.0.1:{server.sockets[0].getsockname()[1]}" for server in (phone, other)]
    pcs = {"phone": DeskPc(url="http://127.0.0.1:21120", token_file="/dev/null", stock=StockRemote(peer=peers[0], login_id="105517719")),
           "other": DeskPc(url="http://127.0.0.1:21121", token_file="/dev/null", stock=StockRemote(peer=peers[1], login_id="999888777"))}
    settings = {"pcs": pcs, "id_server": IdServer(host="rd.example.com", key_file="/dev/null"), "connect_server": ConnectServer(host="rd.example.com", key="A" * 44)}
    try:
        await body(settings, peers[0], taken)
    finally:
        for server in (phone, other):
            server.close()
            await server.wait_closed()


def test_an_invite_for_an_id_no_entry_declares_connects_to_nothing_and_asks_nobody() -> None:
    from rigdesk import JoinInput, _join

    async def body(state: Path) -> None:
        async def with_pcs(settings: dict, _peer: str, taken: dict[str, int]) -> None:
            desks, call, dialed, asked = _invite_tools(state, "refused: Offline", settings)
            answer = await _join(desks, call, JoinInput(link="rigdesk://id.123123123/" + "a" * 32 + "#" + "b" * 32))  # type: ignore[arg-type]
            assert answer["refused"] and "an invite is redeemed only at a tailnet address Rig knows is that device" in answer["said"] and "b" * 32 not in answer["said"], answer
            assert not dialed.exists() and taken == {"phone": 0, "other": 0}, taken
            assert asked == [] and desks.entries() == () and desks.held_by("a1", "g") is None
        await _two_pcs_up(with_pcs)

    _with_invite_tools(body)


def test_an_invite_goes_only_to_the_entry_declaring_its_id() -> None:
    from rigdesk import JoinInput, _join

    async def body(state: Path) -> None:
        async def with_pcs(settings: dict, peer: str, taken: dict[str, int]) -> None:
            desks, call, dialed, asked = _invite_tools(state, "refused: Offline", settings)
            answer = await _join(desks, call, JoinInput(link=INVITE_LINK))  # type: ignore[arg-type]
            lines = dialed.read_text().splitlines()
            assert len(lines) == 1 and f"--peer {peer} --login-id 105517719" in lines[0] and "--invite-file" in lines[0], lines
            assert "--id-server" not in lines[0], lines
            assert taken["other"] == 0, taken
            assert "phone did not show it holds this invite" in answer["said"] and "too old to show it" in answer["said"], answer
            assert asked == [] and desks.entries() == ()
        await _two_pcs_up(with_pcs)

    _with_invite_tools(body)


def test_a_device_held_through_its_invite_cannot_also_be_joined_through_its_settings_entry() -> None:
    from aiohttp import ClientSession, web
    from core.tasks import TASKS
    from rigdesk import JoinInput, _join
    from rigdesk.desks import DeskRefused, StockRemote

    async def claimed(_request: web.Request) -> web.Response:
        return web.json_response({"session": "s2"})

    async def body(state: Path) -> None:
        app = web.Application()
        app.router.add_post("/claim", claimed)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        go, token = state / "go", state / "token"
        token.write_text("t0ken")
        entry = DeskPc(url=f"http://127.0.0.1:{port}", token_file=str(token), stock=StockRemote(peer="127.0.0.1:1", login_id="105517719"))
        desks, call, dialed, _ = _invite_tools(state, "refused: Offline", {"pcs": {"phone": entry}}, f"until [ -e {go} ]; do sleep 0.05; done")
        desks._pcs["phone"] = PcLink("phone", entry)
        desks._http = ClientSession()
        share = f"rigdesk://phone/{GRANT}#{SECRET}"
        try:
            invited = TASKS.spawn("test-invited-join", _join(desks, call, JoinInput(link=INVITE_LINK)))  # type: ignore[arg-type]
            await _until(dialed.exists)
            desks._sessions["id-105517719"] = Held("id-105517719", "a1", "g", "n", "Builder", "s", now_ms(), "adhoc")
            for attempt in (desks.join(share, "a2", "g", "n2", "Other"), desks.join_approved("phone", "a2", "g", "n2", "Other")):
                try:
                    await attempt
                except DeskRefused as refused:
                    assert "Builder holds phone" in str(refused), refused
                else:
                    raise AssertionError("two agents hold one device")
            go.write_text("")
            await invited
            assert (await desks.join(share, "a2", "g", "n2", "Other")).pc == "phone", "the entry stayed closed after the invite's session ended"
        finally:
            go.write_text("")
            await desks._http.close()
            await runner.cleanup()

    _with_invite_tools(body)


def test_connecting_to_a_pc_not_ours_still_waits_for_the_operators_accept() -> None:
    from rigdesk import ConnectInput, _connect, adhoc

    async def reached(_host: str, _port: int = 0) -> bool:
        return True

    async def body(state: Path) -> None:
        pcs = {"dell": DeskPc(url="https://dell.tail1234.ts.net", token_file="/dev/null")}
        desks, call, dialed, asked = _invite_tools(state, "refused: Offline", {"pcs": pcs})
        answers, adhoc.answers = adhoc.answers, reached  # type: ignore[assignment]
        try:
            answer = await _connect(desks, call, ConnectInput(id="105517719", password="hunter2-secret", why="to fix the printer", relay="public"))  # type: ignore[arg-type]
        finally:
            adhoc.answers = answers
        desks.connect_dropped(answer["ask"])
        assert answer["joined"] is False and answer["state"] == "open" and len(asked) == 1, answer
        assert asked[0][4].operator_only, "desk/connect's ask is the operator's alone"
        assert "--id-server" not in dialed.read_text(), dialed.read_text()

    _with_invite_tools(body)


def test_a_connect_ask_that_lapses_is_withdrawn_from_the_operator_and_its_agent_told() -> None:
    from rigdesk import desks as desks_module

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            ended: list[tuple[SeatId, str, object]] = []
            told: list[str] = []

            async def route_ended(seat: SeatId, provision: str, given: object) -> int:
                ended.append((seat, provision, given))
                return 1

            async def tell(_held: object, words: str, _key: str, _timing: str = "steer") -> bool:
                told.append(words)
                return True
            desks = Desks(SimpleNamespace(state_dir=Path(state), route_ended=route_ended))  # type: ignore[arg-type]
            desks._tell = tell  # type: ignore[method-assign]
            seat, lapse = SeatId(GraphName("g"), NodeId("n")), desks_module.CONNECT_ASK_S
            desks_module.CONNECT_ASK_S = 0
            try:
                desks.connect_asked("desk-1", "105517719", "hunter2-secret", "a1", seat, ("p", {"ask": "desk-1"}))
                await asyncio.sleep(0.05)
            finally:
                desks_module.CONNECT_ASK_S = lapse
            assert ended == [(seat, "p", {"ask": "desk-1"})], ended
            assert len(told) == 1 and "lapsed" in told[0] and "request is withdrawn" in told[0] and "hunter2" not in told[0], told
            try:
                await desks.connect_approved("desk-1", "a1", "g", "n", "A")
            except desks_module.PasswordGone as gone:
                assert "lapsed after" in str(gone) and "started again" not in str(gone), gone
            else:
                raise AssertionError("an Accept after the lapse dialed")

    asyncio.run(run())


def test_a_pc_server_that_fails_a_call_shows_as_not_answering_with_its_own_error_until_it_answers_again() -> None:
    from rigdesk.desks import DeskRefused, McpAnswered, PcServer

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            desks = Desks(SimpleNamespace(state_dir=Path(state)))  # type: ignore[arg-type]
            held = Held("deus", "agent_a", "g", "n", "A", "s", 0)
            desks._sessions["deus"] = held
            link = desks._pcs["deus"] = PcLink("deus", PCS["deus"], state="up")
            link.servers["blender"] = PcServer("deus", "blender", "blender-mcp 1.2", ({"name": "get_scene"},), "sid", "2025-06-18", "s", now_ms())
            answers: list[object] = [McpAnswered("deus.blender: Unknown tool: get_scen"), DeskRefused("deus.blender answered HTTP 502: Could not connect to Blender."),
                                     {"content": [{"type": "text", "text": "Cube"}]}]

            async def post(*_args: object) -> tuple[object, None]:
                answer = answers.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                return answer, None

            desks._mcp_post = post  # type: ignore[method-assign]

            def server_row() -> dict[str, object]:
                return next(row for row in desks.pcs() if row["name"] == "deus")["mcp"]["servers"][0]

            try:
                await desks.mcp_call(held, "deus.blender", "get_scen", {})
            except DeskRefused as refused:
                assert "Unknown tool" in str(refused), refused
            assert server_row()["failing"] is None, "a server that answered with an error is not failing"
            try:
                await desks.mcp_call(held, "deus.blender", "get_scene", {})
            except DeskRefused as refused:
                assert "Could not connect to Blender" in str(refused), refused
            else:
                raise AssertionError("a failed call answered")
            row = server_row()
            assert "Could not connect to Blender" in str(row["failing"]) and row["failing_since_ms"] is not None, row
            assert (await desks.mcp_call(held, "deus.blender", "get_scene", {}))["text"] == "Cube"
            assert server_row()["failing"] is None

    asyncio.run(run())



class _Asks:
    """Rig's side of the operator's asks: the asks still open, and each answer a plugin gave for the person at a PC."""
    def __init__(self, *open_asks: str) -> None:
        self.open, self.answered = set(open_asks), []

    async def confirming(self, _seat: SeatId, ask: str) -> str | None:
        return f"attention:{ask}" if ask in self.open else None

    async def confirm_answered(self, seat: SeatId, ask: str, choice: str, by: str) -> str:
        self.answered.append((seat, ask, choice, by))
        return "answered" if self.open and ask in self.open and not self.open.discard(ask) else "settled"


async def _offering_pc(desks: Desks, posted: list[tuple[str, dict]]):
    """A RigDesk PC's agent API taking /offer and /offer/end, on loopback."""
    from aiohttp import ClientSession, web

    async def took(request: web.Request) -> web.Response:
        posted.append((request.path, await request.json()))
        return web.json_response({"shown": True} if request.path == "/offer" else {"ended": True})
    app = web.Application()
    app.router.add_post("/offer", took)
    app.router.add_post("/offer/end", took)

    async def joined(request: web.Request) -> web.Response:
        posted.append((request.path, await request.json()))
        return web.json_response({"session": "s", "standing": {}})
    app.router.add_post("/join", joined)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    desks._http = ClientSession()
    token = desks._dir / "token"
    token.write_text("rig-bearer")
    desks._pcs["front"] = PcLink("front", DeskPc(url=f"http://127.0.0.1:{port}", token_file=str(token)))
    return runner


async def _until(check, limit_s: float = 15.0) -> None:
    """Waits for check to hold, up to limit_s of the loop's own clock, so a loaded machine slows the wait, not the deadline's meaning."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit_s
    while not check():
        if loop.time() >= deadline:
            raise AssertionError(f"never happened within {limit_s} s: {inspect.getsource(check).strip() if callable(check) else check!r}")
        await asyncio.sleep(0.01)


def _vault_writes(slow_first: bool = False):
    """PluginHost.write_secret as Rig's vault does it, whole and 0600; slow_first holds the first write a while, as a slow disk would."""
    writes: list[str] = []

    async def write_secret(path: Path, value: str) -> None:
        writes.append(value)
        if slow_first and len(writes) == 1:
            await asyncio.to_thread(time.sleep, 0.3)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        await asyncio.to_thread(replace_private, path, value.encode())
    return write_secret


def test_passwords_saved_at_once_start_one_bridge_and_the_newest_one_stays() -> None:
    from rigdesk.desks import StockRemote

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            desks = Desks(SimpleNamespace(state_dir=Path(state), report=lambda *_: None))  # type: ignore[arg-type]
            password, started = Path(state) / "phone.password", Path(state) / "started"
            password.write_text("old-password")
            bridge = Path(state) / "bridge"
            bridge.write_text(f"#!/bin/sh\nwhile [ \"$1\" != --password-file ]; do shift; done\ncat \"$2\" >> {started}; echo >> {started}\nexec sleep 60\n")
            bridge.chmod(0o700)
            desks._bridge_bin = str(bridge)
            stock = StockRemote(peer="moto-g57.tail1234.ts.net", password_file=str(password))
            link = desks._pcs["moto-g57"] = PcLink("moto-g57", DeskPc(url="http://127.0.0.1:21120", token_file="/dev/null", stock=stock))
            link.remote = asyncio.get_running_loop().create_task(desks._remote(link, stock))
            desks.host.write_secret = _vault_writes(slow_first=True)

            async def save_after_the_first_began() -> None:
                await asyncio.sleep(0.05)
                await desks.set_password("moto-g57", "last-password")
            try:
                await _until(lambda: started.exists() and started.read_text() == "old-password\n")
                await asyncio.gather(desks.set_password("moto-g57", "first-password"), save_after_the_first_began())
                await _until(lambda: started.read_text() != "old-password\n")
                await asyncio.sleep(0.3)
                assert started.read_text() == "old-password\nlast-password\n"
                assert password.read_text() == "last-password"
            finally:
                if link.remote is not None:
                    link.remote.cancel()
                    await asyncio.gather(link.remote, return_exceptions=True)

    asyncio.run(run())


def test_a_cancelled_password_save_still_ends_with_the_newest_password_and_a_running_bridge() -> None:
    from rigdesk.desks import StockRemote

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            desks = Desks(SimpleNamespace(state_dir=Path(state), report=lambda *_: None))  # type: ignore[arg-type]
            password, started = Path(state) / "phone.password", Path(state) / "started"
            password.write_text("old-password")
            bridge = Path(state) / "bridge"
            bridge.write_text(f"#!/bin/sh\nwhile [ \"$1\" != --password-file ]; do shift; done\ncat \"$2\" >> {started}; echo >> {started}\nexec sleep 60\n")
            bridge.chmod(0o700)
            desks._bridge_bin = str(bridge)
            stock = StockRemote(peer="moto-g57.tail1234.ts.net", password_file=str(password))
            link = desks._pcs["moto-g57"] = PcLink("moto-g57", DeskPc(url="http://127.0.0.1:21120", token_file="/dev/null", stock=stock))
            desks.host.write_secret = _vault_writes(slow_first=True)

            async def slow_to_stop() -> None:
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    await asyncio.sleep(0.2)
                    raise

            async def cancelled_soon(new_password: str) -> None:
                call = asyncio.get_running_loop().create_task(desks.set_password("moto-g57", new_password))
                await asyncio.sleep(0.05)
                call.cancel()
                await asyncio.gather(call, return_exceptions=True)
            try:
                await cancelled_soon("cancelled-in-its-write")
                await desks.set_password("moto-g57", "newest-password")
                await _until(lambda: started.exists())
                await asyncio.sleep(0.3)
                assert password.read_text() == "newest-password"
                assert started.read_text() == "newest-password\n"

                assert link.remote is not None
                link.remote.cancel()
                await asyncio.gather(link.remote, return_exceptions=True)
                link.remote = asyncio.get_running_loop().create_task(slow_to_stop())
                await cancelled_soon("cancelled-while-the-bridge-stops")
                await _until(lambda: started.read_text().endswith("cancelled-while-the-bridge-stops\n"))
            finally:
                if link.remote is not None:
                    link.remote.cancel()
                    await asyncio.gather(link.remote, return_exceptions=True)

    asyncio.run(run())


def test_the_operator_replaces_a_stock_pcs_saved_password_and_its_bridge_logs_in_with_it_at_once() -> None:
    from rigdesk.desks import DeskRefused, StockRemote

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            desks = Desks(SimpleNamespace(state_dir=Path(state), report=lambda *_: None, write_secret=_vault_writes()))  # type: ignore[arg-type]
            told: list[str] = []

            async def tell(_held: Held, words: str, _key: str, _timing: str = "steer") -> bool:
                told.append(words)
                return True
            desks._tell = tell  # type: ignore[method-assign]
            password, started = Path(state) / "phone.password", Path(state) / "started"
            password.write_text("old-password")
            bridge = Path(state) / "bridge"
            bridge.write_text(f"#!/bin/sh\nwhile [ \"$1\" != --password-file ]; do shift; done\ncat \"$2\" >> {started}; echo >> {started}\nexec sleep 60\n")
            bridge.chmod(0o700)
            desks._bridge_bin = str(bridge)
            stock = StockRemote(peer="moto-g57.tail1234.ts.net", password_file=str(password))
            link = desks._pcs["moto-g57"] = PcLink("moto-g57", DeskPc(url="http://127.0.0.1:21120", token_file="/dev/null", stock=stock))
            desks._pcs["deus"] = PcLink("deus", PCS["deus"])
            link.remote = asyncio.get_running_loop().create_task(desks._remote(link, stock))
            try:
                await _until(lambda: started.exists() and started.read_text() == "old-password\n")
                desks._sessions["moto-g57"] = Held("moto-g57", "agent_a", "g", "n", "A", "s", 0)
                desks._unsent["moto-g57"] = {5: {"kind": "message", "text": "for agent_a"}}
                both = await asyncio.gather(desks.set_password("moto-g57", "new-password"), desks.set_password("moto-g57", "new-password"))
                assert both == [str(password), str(password)]
                await _until(lambda: started.read_text() == "old-password\nnew-password\n")
                await asyncio.sleep(0.2)
                assert started.read_text() == "old-password\nnew-password\n", "two calls at once started two bridges"
                assert "moto-g57" not in desks._sessions and told == [], told
                assert "replaced its saved password" in await _next_call(desks, "agent_a")
                assert "moto-g57" not in desks._unsent, "a message for the ended session would go to the PC's next agent"
                assert password.read_text() == "new-password" and password.stat().st_mode & 0o777 == 0o600
                rows = {row["name"]: row for row in desks.pcs()}
                assert rows["moto-g57"]["password_file"] == str(password) and rows["deus"]["password_file"] is None
                assert "new-password" not in json.dumps(rows, default=str)
                try:
                    await desks.set_password("deus", "new-password")
                except DeskRefused as refused:
                    assert "keeps no password" in str(refused)
                else:
                    raise AssertionError("a RigDesk PC was given a password")
            finally:
                if link.remote is not None:
                    link.remote.cancel()
                    await asyncio.gather(link.remote, return_exceptions=True)

    asyncio.run(run())


def test_allow_on_a_rigdesk_pc_answers_the_operators_ask_and_an_answer_for_another_ask_nonce_or_pc_settles_nothing() -> None:
    from rigdesk import prompts
    seat, posted, told = SeatId(GraphName("g"), NodeId("n")), [], []

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            asks = _Asks("desk_1")
            desks = Desks(SimpleNamespace(state_dir=Path(state), confirming=asks.confirming, confirm_answered=asks.confirm_answered))  # type: ignore[arg-type]

            async def tell(held: Held, words: str, key: str, timing: str = "steer") -> bool:
                told.append((held.agent, words, key))
                return True
            desks._tell = tell  # type: ignore[method-assign]
            runner = await _offering_pc(desks, posted)
            try:
                link = desks._pcs["front"]
                prompts.start(desks, "front", "desk_1", seat, "a1", "g", "Builder")
                await _until(lambda: posted)
                path, body = posted[0]
                assert path == "/offer" and body["ask"] == "desk_1" and body["agent"] == {"id": "a1", "title": "Builder", "graph": "g"}
                nonce = body["nonce"]
                assert len(nonce) >= 16
                await desks._event(link, {"type": "offer", "ask": "desk_1", "nonce": "f" * 32, "answer": "allow"})
                await desks._event(link, {"type": "offer", "ask": "desk_2", "nonce": nonce, "answer": "allow"})
                await desks._event(PcLink("deus", PCS["deus"]), {"type": "offer", "ask": "desk_1", "nonce": nonce, "answer": "allow"})
                await asyncio.sleep(0.05)
                assert asks.answered == [], "an answer not bound to the shown prompt was taken"
                await desks._event(link, {"type": "offer", "ask": "desk_1", "nonce": nonce, "answer": "allow"})
                await _until(lambda: told)
            finally:
                await prompts.end_all(desks)
                await desks._http.close()
                await runner.cleanup()
            assert asks.answered == [(seat, "desk_1", "accept", "rigdesk:front")]
            assert told == [("a1", told[0][1], "prompt:desk_1")] and "person at front allowed" in told[0][1], told
            assert desks.prompts == {} and [path for path, _ in posted] == ["/offer"], posted

    asyncio.run(run())


def test_the_pc_is_told_how_each_join_got_in_the_persons_allow_the_operators_accept_or_a_standing_grant() -> None:
    from rigdesk import prompts
    seat, posted = SeatId(GraphName("g"), NodeId("n")), []

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            asks = _Asks("desk_1")
            refused: list[str] = []

            async def then(_seat: SeatId, ask: str, choice: str, _by: str) -> str:
                if choice == "accept":
                    await desks.join_approved("front", "a1", "g", "n", "Builder", ask)
                else:
                    refused.append(ask)
                return "answered"
            desks = Desks(SimpleNamespace(state_dir=Path(state), confirming=asks.confirming, confirm_answered=then))  # type: ignore[arg-type]

            async def tell(*_args: object, **_kw: object) -> bool:
                return True
            desks._tell = tell  # type: ignore[method-assign]
            runner = await _offering_pc(desks, posted)
            try:
                link = desks._pcs["front"]
                prompts.start(desks, "front", "desk_1", seat, "a1", "g", "Builder")
                await _until(lambda: posted)
                await desks._event(link, {"type": "offer", "ask": "desk_1", "nonce": posted[0][1]["nonce"], "answer": "allow"})
                await _until(lambda: "front" in desks._sessions)
                del desks._sessions["front"]
                await desks.join_approved("front", "a1", "g", "n", "Builder", "desk_2")
                del desks._sessions["front"]
                await desks.join_approved("front", "a1", "g", "n", "Builder", "desk_4", via="assigned")
                del desks._sessions["front"]
                prompts.start(desks, "front", "desk_3", seat, "a1", "g", "Builder")
                await _until(lambda: any(path == "/offer" and body["ask"] == "desk_3" for path, body in posted))
                nonce = next(body["nonce"] for path, body in posted if path == "/offer" and body["ask"] == "desk_3")
                await desks._event(link, {"type": "offer", "ask": "desk_3", "nonce": nonce, "answer": "deny"})
                await _until(lambda: refused == ["desk_3"])
                assert "desk_3" not in desks.person_answered, "a Deny at the PC was counted as the person's answer"
            finally:
                await prompts.end_all(desks)
                await desks._http.close()
                await runner.cleanup()
            joins = [body for path, body in posted if path == "/join"]
            assert [(join["ask"], join["how"]) for join in joins] == [("desk_1", "person"), ("desk_2", "accept"), ("desk_4", "standing_grant")], joins
            assert desks.person_answered == set()

    asyncio.run(run())


def test_rigs_answer_first_takes_the_prompt_off_a_rigdesk_pc_and_its_late_allow_settles_nothing() -> None:
    from rigdesk import prompts
    seat, posted = SeatId(GraphName("g"), NodeId("n")), []

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            asks = _Asks("desk_1", "desk_2")
            desks = Desks(SimpleNamespace(state_dir=Path(state), confirming=asks.confirming, confirm_answered=asks.confirm_answered))  # type: ignore[arg-type]
            runner = await _offering_pc(desks, posted)
            every, prompts.OPEN_EVERY_S = prompts.OPEN_EVERY_S, 0.01
            try:
                link = desks._pcs["front"]
                prompts.start(desks, "front", "desk_1", seat, "a1", "g", "Builder")
                prompts.start(desks, "front", "desk_2", seat, "a2", "g", "Tester")
                await _until(lambda: len(posted) == 2)
                nonces = {body["ask"]: body["nonce"] for _, body in posted}
                prompts.end(desks, "desk_1")
                asks.open.discard("desk_2")
                await _until(lambda: len(posted) == 4)
                for ask, nonce in nonces.items():
                    await desks._event(link, {"type": "offer", "ask": ask, "nonce": nonce, "answer": "allow"})
                await asyncio.sleep(0.05)
            finally:
                prompts.OPEN_EVERY_S = every
                await prompts.end_all(desks)
                await desks._http.close()
                await runner.cleanup()
            assert sorted(body["ask"] for path, body in posted if path == "/offer/end") == ["desk_1", "desk_2"], posted
            assert asks.answered == [] and desks.prompts == {}

    asyncio.run(run())


def test_a_stock_pc_is_asked_through_its_bridge_and_its_allow_answers_the_ask_with_no_password_kept() -> None:
    from rigdesk import prompts
    from rigdesk.desks import StockRemote
    seat, posted = SeatId(GraphName("g"), NodeId("n")), []

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            asks = _Asks("desk_1")
            desks = Desks(SimpleNamespace(state_dir=Path(state), confirming=asks.confirming, confirm_answered=asks.confirm_answered))  # type: ignore[arg-type]

            async def tell(*_args: object, **_kw: object) -> bool:
                return True
            desks._tell = tell  # type: ignore[method-assign]
            runner = await _offering_pc(desks, posted)
            bridge = desks._pcs.pop("front")
            link = desks._pcs["deus"] = PcLink("deus", DeskPc(url=bridge.spec.url, token_file=bridge.spec.token_file, stock=StockRemote(peer="deus.tail1234.ts.net")))
            try:
                prompts.start(desks, "deus", "desk_1", seat, "a1", "g", "Builder")
                await _until(lambda: posted)
                path, body = posted[0]
                assert path == "/offer" and body["agent"]["title"] == "Builder"
                await desks._event(link, {"type": "offer", "ask": "desk_1", "nonce": body["nonce"], "answer": "allow"})
                await _until(lambda: asks.answered)
            finally:
                await prompts.end_all(desks)
                await desks._http.close()
                await runner.cleanup()
            assert asks.answered == [(seat, "desk_1", "accept", "rigdesk:deus")] and desks.prompts == {}

    asyncio.run(run())


UNREACHED = ("RigDesk on the phone isn't accepting connections (Connection refused (os error 111)). No login was tried, and no password was sent. "
             "Start the service in RigDesk on the phone.")


class _StockBridge:
    """A stock PC's rigdesk-bridge on loopback: its prompt routes, its login on the operator's Accept (which logs in once the person allowed, or
    with a good saved password), and mint and claim."""
    def __init__(self, password: str | None) -> None:
        self.password, self.allowed, self.posted, self.login_s = password, False, [], 0.0
        # The next /offer fails with this status, once: a bridge that took the knock but could not send it.
        self.offer_fails: int | None = None

    async def took(self, request) -> object:
        from aiohttp import web
        body = await request.json() if request.can_read_body else {}
        self.posted.append((request.path, body))
        if request.path == "/login":
            await asyncio.sleep(self.login_s)
            if self.allowed or self.password == "good":
                return web.json_response({"logged_in": True})
            if self.password is None:
                return web.json_response({"logged_in": False, "code": "no_password", "error": "Rig keeps no password for this PC"}, status=409)
            if self.password == "down":
                return web.json_response({"logged_in": False, "code": "unreachable", "at": "phone.tail1234.ts.net:21118", "error": UNREACHED}, status=409)
            if self.password == "cut":
                return web.json_response({"logged_in": False, "code": "login_failed", "error": "no login within 5s"}, status=409)
            return web.json_response({"logged_in": False, "code": "login_refused", "error": "login refused by the PC: Wrong Password"}, status=409)
        if request.path == "/viewer/mint":
            return web.json_response({"grant": GRANT, "secret": SECRET})
        if request.path == "/claim":
            return web.json_response({"session": "s", "standing": {"holder": "agent"}})
        if request.path == "/offer" and self.offer_fails is not None:
            status, self.offer_fails = self.offer_fails, None
            return web.json_response({"code": "unreachable", "error": "the knock reached no phone"}, status=status)
        return web.json_response({"shown": True} if request.path == "/offer" else {"ended": True})

    def paths(self) -> list[str]:
        return [path for path, _ in self.posted]


async def _stock_desks(state: str, bridge: _StockBridge, asks: "_Asks", told: list, login_id: str | None = None) -> tuple[Desks, object]:
    from aiohttp import ClientSession, web
    from rigdesk.desks import RigdeskSettings, StockRemote
    app = web.Application()
    for path in ("/offer", "/offer/end", "/login", "/viewer/mint", "/claim"):
        app.router.add_post(path, bridge.took)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    token = Path(state) / "token"
    token.write_text("rig-bearer")
    named = {} if login_id is None else {"login_id": login_id}
    stock = (StockRemote(peer="phone.tail1234.ts.net", **named) if bridge.password is None else
             StockRemote(peer="phone.tail1234.ts.net", password_file=str(Path(state) / "phone.password"), **named))
    spec = DeskPc(url=f"http://127.0.0.1:{runner.addresses[0][1]}", token_file=str(token), stock=stock)
    settings = RigdeskSettings(pcs={"phone": spec}, operator_name="Arian")
    roster = SimpleNamespace(identity=lambda seat: _now(SimpleNamespace(agent="a1", label="Builder")), closed=lambda seats: _now(set()))
    host = SimpleNamespace(state_dir=Path(state), docs=_Docs(), settings=lambda _shape: settings, report=lambda *_: None, forget=lambda *_: None,
                           confirming=asks.confirming, confirm_answered=asks.confirm_answered, roster=roster)
    desks = Desks(host)  # type: ignore[arg-type]
    host.live = lambda _kind: desks
    desks._pcs["phone"] = PcLink("phone", spec)
    desks._resync = lambda *_: None  # type: ignore[method-assign]
    desks._http = ClientSession()

    async def tell(held: Held, words: str, key: str, timing: str = "steer") -> bool:
        told.append((held.agent, words))
        return True
    desks._tell = tell  # type: ignore[method-assign]
    return desks, runner


async def _now(value: object) -> object:
    return value


def _accepted(ask: str) -> dict:
    return {"given": {"pc": "phone", "agent": "a1", "graph": "g", "kind": "join", "ask": ask}, "graph": "g", "node": "n", "choice": "accept"}


def test_rigs_accept_on_a_stock_pc_keeps_the_devices_prompt_up_until_a_login_succeeds_and_says_joined_only_then() -> None:
    from core.sdk.host import scoped
    from rigdesk import _request_confirmed, prompts
    seat = SeatId(GraphName("g"), NodeId("n"))

    async def accepted_then(password: str | None, device: str, while_logging_in: bool = False) -> tuple[str, _StockBridge, Desks, list]:
        """The operator accepts while the device's prompt is up; the person there then answers device ("allow", "deny" or "" for nothing), after
        the Accept's login or while it is under way."""
        told: list = []
        with tempfile.TemporaryDirectory() as state:
            asks, bridge = _Asks("desk_1"), _StockBridge(password)
            desks, runner = await _stock_desks(state, bridge, asks, told)
            every, prompts.OPEN_EVERY_S = prompts.OPEN_EVERY_S, 0.01
            try:
                prompts.start(desks, "phone", "desk_1", seat, "a1", "g", "Builder")
                await _until(lambda: "/offer" in bridge.paths())
                asks.open.discard("desk_1")
                if while_logging_in:
                    bridge.login_s = 0.3
                    accepting = scoped("accepting", _request_confirmed(desks.host, _accepted("desk_1")))  # type: ignore[arg-type]
                    await _until(lambda: "/login" in bridge.paths())
                    nonce = next(body["nonce"] for path, body in bridge.posted if path == "/offer")
                    await desks._event(desks._pcs["phone"], {"type": "offer", "ask": "desk_1", "nonce": nonce, "answer": device})
                    said = await accepting
                    device = ""
                else:
                    said = await _request_confirmed(desks.host, _accepted("desk_1"))  # type: ignore[arg-type]
                await asyncio.sleep(0.1)
                if device:
                    assert "/offer/end" not in bridge.paths() and "desk_1" in desks.prompts, "the device's prompt went away before any login succeeded"
                    assert desks.held_on("phone") is None, "the agent holds the PC before any login succeeded"
                    bridge.allowed = device == "allow"
                    nonce = next(body["nonce"] for path, body in bridge.posted if path == "/offer")
                    await desks._event(desks._pcs["phone"], {"type": "offer", "ask": "desk_1", "nonce": nonce, "answer": device})
                    await _until(lambda: told)
            finally:
                prompts.OPEN_EVERY_S = every
                await prompts.end_all(desks)
                await desks._http.close()
                await runner.cleanup()
            return said, bridge, desks, told

    async def run() -> None:
        said, bridge, desks, told = await accepted_then("good", "")
        assert said.startswith("You joined phone"), said
        assert bridge.paths()[1:] == ["/login", "/viewer/mint", "/claim", "/offer/end"], bridge.paths()
        assert desks.held_on("phone") is not None and told == [], told
        login = next(body for path, body in bridge.posted if path == "/login")
        assert login == {"agent": {"id": "a1", "title": "Builder", "graph": "g"}, "ask": "desk_1"}, f"the login names whom the operator accepted: {login}"

        said, bridge, desks, told = await accepted_then("stale", "allow")
        assert "you have not joined phone: Rig's saved password for phone did not log in: login refused by the PC: Wrong Password" in said, said
        assert "must Allow your request on the device" in said and "joined phone" not in said.replace("not joined phone", ""), said
        assert bridge.paths().count("/login") == 2 and "/claim" in bridge.paths(), bridge.paths()
        assert len(told) == 1 and "allowed you on the device, so you joined phone over the connection they allowed, with no password" in told[0][1], told
        assert desks.held_on("phone") is not None

        said, bridge, desks, told = await accepted_then("down", "")
        assert said == (f"The operator accepted, but you have not joined phone. Can't reach phone at phone.tail1234.ts.net:21118: {UNREACHED} "
                        "Your request can't show on phone until that service runs. Once it runs, desk/request asks again."), said
        assert "/offer/end" in bridge.paths() and desks.prompts == {} and desks.held_on("phone") is None, (bridge.paths(), desks.prompts)

        said, bridge, desks, told = await accepted_then("cut", "")
        assert "you have not joined phone: Rig's login to phone did not finish: no login within 5s" in said, said
        assert "password" not in said and desks.held_on("phone") is None, said

        said, bridge, desks, told = await accepted_then(None, "deny")
        assert "you have not joined phone: Rig keeps no password for phone" in said, said
        assert len(told) == 1 and "dismissed your request on the device, so you did not join phone" in told[0][1], told
        assert "/claim" not in bridge.paths() and desks.held_on("phone") is None

        said, bridge, desks, told = await accepted_then("good", "deny", while_logging_in=True)
        assert "you did not join phone: denied by the person at phone" in said and "before Rig's login succeeded" in said, said
        assert "/claim" not in bridge.paths() and desks.held_on("phone") is None and told == [], (bridge.paths(), told)

    asyncio.run(run())


def test_an_assigned_agents_desk_join_on_a_phone_rig_cannot_log_in_to_asks_the_person_on_the_phone_and_no_one_in_rig() -> None:
    """The standing grant stands in for the operator's yes, not the person's: desk/join(pc) on a phone whose sharing is off sends the phone its
    one-tap request instead of refusing; Accept there joins the agent through its grant, Deny is told. A PC no phone links to is refused as before."""
    from rigdesk import JoinInput, _join, prompts
    seat = SeatId(GraphName("g"), NodeId("n"))

    async def caller_title() -> str:
        return "Builder"
    call = SimpleNamespace(contract=SimpleNamespace(place=SimpleNamespace(agent="a1", seat=seat)), graph="g", node="n",
                           kernel=SimpleNamespace(caller_title=caller_title, activation_id="act-1"), refused=lambda code, words, *_: {"refused": code, "said": words})

    async def round(said: str) -> tuple[_StockBridge, _Assistant, Desks, list, dict]:
        told: list = []
        with tempfile.TemporaryDirectory() as state:
            bridge, assistant = _StockBridge("down"), _Assistant()
            assistant.offer()
            desks, runner = await _stock_desks(state, bridge, _Asks(), told, login_id=MOTO_ID)
            every, prompts.OPEN_EVERY_S = prompts.OPEN_EVERY_S, 0.01
            try:
                await desks.assign("phone", "agent:a1")
                answer = await _join(desks, call, JoinInput(pc="phone"))  # type: ignore[arg-type]
                assert answer["joined"] is False and "is asked on the phone" in answer["said"] and "Can't reach phone" in answer["said"], answer
                await _until(lambda: assistant.shown)
                again = await _join(desks, call, JoinInput(pc="phone"))  # type: ignore[arg-type]
                assert again["joined"] is False and again["ask"] == answer["ask"] and "still waiting on the person" in again["said"], again
                other = SimpleNamespace(**{**vars(call), "contract": SimpleNamespace(place=SimpleNamespace(agent="a2", seat=SeatId(GraphName("g"), NodeId("n2"))))})
                await desks.assign("phone", "agent:a2")
                refused = await _join(desks, other, JoinInput(pc="phone"))  # type: ignore[arg-type]
                assert refused.get("refused") and "being asked for Builder" in refused["said"], refused
                await asyncio.sleep(0.05)
                assert len(assistant.shown) == 1 and list(desks.prompts) == [answer["ask"]], (assistant.shown, list(desks.prompts))
                shown = assistant.shown[0]
                assert shown["ask"] == answer["ask"] and shown["agent_id"] == "a1" and shown["operator"] == "Arian", shown
                assert await prompts.phone_said(desks.host, _said(answer["ask"], shown["nonce"], said)) == "taken"  # type: ignore[arg-type]
                if said == "ready":
                    await _until(lambda: "/offer" in bridge.paths())
                    assert next(body for path, body in bridge.posted if path == "/offer")["accepted"] is True
                    bridge.allowed = True
                    await desks._event(desks._pcs["phone"], {"type": "offer", "ask": answer["ask"], "nonce": shown["nonce"], "answer": "allow"})
                await _until(lambda: told and assistant.ended)
                held = desks.held_on("phone")
            finally:
                prompts.OPEN_EVERY_S = every
                await prompts.end_all(desks)
                await desks._http.close()
                await runner.cleanup()
        return bridge, assistant, held, told, answer

    async def unlinked() -> dict:
        with tempfile.TemporaryDirectory() as state:
            bridge, assistant = _StockBridge("down"), _Assistant()
            assistant.offer()
            desks, runner = await _stock_desks(state, bridge, _Asks(), [])
            try:
                await desks.assign("phone", "agent:a1")
                answer = await _join(desks, call, JoinInput(pc="phone"))  # type: ignore[arg-type]
            finally:
                await desks._http.close()
                await runner.cleanup()
            assert assistant.shown == [] and desks.prompts == {}, assistant.shown
            return answer

    async def run() -> None:
        _bridge, assistant, held, told, _answer = await round("ready")
        assert held is not None and held.agent == "a1" and held.via == "assigned", held
        assert len(told) == 1 and "allowed you on the device, so you joined phone" in told[0][1], told
        bridge, assistant, held, told, _answer = await round("deny")
        assert held is None and "/offer" not in bridge.paths() and "/claim" not in bridge.paths(), bridge.paths()
        assert len(told) == 1 and "did not join phone" in told[0][1] and "assigned to you" in told[0][1] and "desk/join asks again" in told[0][1], told
        assert "operator" not in told[0][1], told
        refused = await unlinked()
        assert refused.get("refused") and "Can't reach phone" in refused["said"], refused

    asyncio.run(run())


def test_an_accept_with_no_login_and_no_prompt_on_the_device_says_why_and_joins_nothing() -> None:
    from rigdesk import _request_confirmed
    from core.sdk.model import Refused

    async def run() -> None:
        told: list = []
        with tempfile.TemporaryDirectory() as state:
            bridge = _StockBridge(None)
            desks, runner = await _stock_desks(state, bridge, _Asks(), told)
            try:
                desks._pcs["phone"].prompt = False
                assert desks.device_unasked("phone") == "its rigdesk-bridge predates showing requests on the device (/offer)"
                assert desks.pcs()[0]["device_unasked"] == desks.device_unasked("phone")
                desks.unshown["phone"] = str(desks.device_unasked("phone"))
                try:
                    await _request_confirmed(desks.host, _accepted("desk_1"))  # type: ignore[arg-type]
                except Refused as refused:
                    words = str(refused)
                else:
                    raise AssertionError("an Accept with no login and nobody asked on the device said it joined")
                desks._pcs["phone"].prompt = True
                assert desks.device_unasked("phone") is None
            finally:
                await desks._http.close()
                await runner.cleanup()
        assert "Rig keeps no password for phone, and the person at phone is not asked on the device: its rigdesk-bridge predates" in words, words
        assert "/claim" not in bridge.paths() and desks.held_on("phone") is None and told == []

    asyncio.run(run())


MOTO_ID = "123456789"


class _Assistant:
    """rig-assistant as rigdesk asks it: its phone moto saying MOTO_ID, connected while up; each request shown there and each ended, refused while
    the phone is down or refusing."""
    def __init__(self, up: bool = True, refusing: bool = False, no_tap: bool = False) -> None:
        self.up, self.refusing, self.no_tap, self.shown, self.ended = up, refusing, no_tap, [], []

    def offer(self) -> None:
        from core.model import Refused
        from core.provided import PROVIDED, provider
        from rigdesk import prompts

        async def phones(_host: object, _asked: None) -> list:
            return [{"name": "moto", "rustdesk_id": MOTO_ID, "up": self.up, "assigned_no_tap": self.no_tap, "tailnet": ""}]

        async def shown(_host: object, asked: dict) -> str:
            if not self.up or self.refusing:
                raise Refused("rig-assistant.phone_down", "phone moto is not connected to Rig")
            self.shown.append(asked)
            return "shown"

        async def ended(_host: object, asked: dict) -> str:
            self.ended.append(asked["ask"])
            return "ended"
        host = SimpleNamespace(plugin_id="rig-assistant")
        PROVIDED.offer({prompts.JOIN_REQUEST.name: (host, provider(prompts.JOIN_REQUEST, shown)),  # type: ignore[dict-item]
                        prompts.JOIN_END.name: (host, provider(prompts.JOIN_END, ended)),  # type: ignore[dict-item]
                        prompts.PHONES.name: (host, provider(prompts.PHONES, phones))})  # type: ignore[dict-item]


async def _one_tap_phone(desks: Desks, posted: list[tuple[str, dict]]):
    """A phone named in Rig Assistant, whose bridge takes /offer on loopback."""
    from rigdesk.desks import StockRemote
    runner = await _offering_pc(desks, posted)
    bridge = desks._pcs.pop("front")
    stock = StockRemote(peer="moto-g57.tail1234.ts.net", login_id=MOTO_ID)
    return runner, desks._pcs.setdefault("moto-g57", PcLink("moto-g57", DeskPc(url=bridge.spec.url, token_file=bridge.spec.token_file, stock=stock)))


def _one_tap_desks(state: str, asks: "_Asks", operator: str = "Arian", **more: object) -> Desks:
    from rigdesk.desks import RigdeskSettings
    host = SimpleNamespace(state_dir=Path(state), confirming=asks.confirming, confirm_answered=asks.confirm_answered,
                           settings=lambda _model: RigdeskSettings(operator_name=operator), **more)
    return Desks(host)  # type: ignore[arg-type]


def _said(ask: str, nonce: str, said: str, phone: str = "moto", reason: str = "") -> dict:
    return {"phone": phone, "ask": ask, "nonce": nonce, "said": said, "reason": reason}


def test_an_assigned_agents_desk_join_on_a_phone_whose_person_allows_no_tap_knocks_as_assigned_first_and_falls_back_to_the_notification() -> None:
    """Q3: a phone's person lets an agent the operator assigned it join with no tap while sharing runs, as its hello says. desk/join(pc) then sends
    the bridge's knock marked assigned, and no notification; the phone's yes joins the agent. A knock that reaches nothing (sharing off) asks
    the person by notification instead, whose Accept sends the knock marked accepted, not assigned. With the setting off, as by default, no
    knock is marked assigned while Rig Assistant reaches the phone."""
    from rigdesk import JoinInput, _join, prompts
    seat = SeatId(GraphName("g"), NodeId("n"))

    async def caller_title() -> str:
        return "Builder"
    call = SimpleNamespace(contract=SimpleNamespace(place=SimpleNamespace(agent="a1", seat=seat)), graph="g", node="n",
                           kernel=SimpleNamespace(caller_title=caller_title, activation_id="act-1"), refused=lambda code, words, *_: {"refused": code, "said": words})

    async def round(no_tap: bool, sharing: bool) -> dict:
        told: list = []
        with tempfile.TemporaryDirectory() as state:
            bridge, assistant = _StockBridge("down"), _Assistant(no_tap=no_tap)
            assistant.offer()
            desks, runner = await _stock_desks(state, bridge, _Asks(), told, login_id=MOTO_ID)
            every, prompts.OPEN_EVERY_S = prompts.OPEN_EVERY_S, 0.01
            try:
                await desks.assign("phone", "agent:a1")
                desks._one_taps = await desks.one_taps()
                assert desks._one_tap_row("phone")["no_tap"] is no_tap, desks._one_tap_row("phone")
                answer = await _join(desks, call, JoinInput(pc="phone"))  # type: ignore[arg-type]
                ask = answer["ask"]
                if no_tap:
                    await _until(lambda: "/offer" in bridge.paths())
                    knocked = next(body for path, body in bridge.posted if path == "/offer")
                    assert knocked.get("assigned") is True and "accepted" not in knocked and assistant.shown == [], (knocked, assistant.shown)
                    if sharing:
                        bridge.allowed = True
                        await desks._event(desks._pcs["phone"], {"type": "offer", "ask": ask, "nonce": knocked["nonce"], "answer": "allow"})
                    else:
                        await desks._event(desks._pcs["phone"], {"type": "offer", "ask": ask, "nonce": knocked["nonce"], "answer": "refused: Can't reach phone"})
                if not (no_tap and sharing):
                    await _until(lambda: assistant.shown)
                    shown = assistant.shown[0]
                    assert await prompts.phone_said(desks.host, _said(ask, shown["nonce"], "ready")) == "taken"  # type: ignore[arg-type]
                    await _until(lambda: [body for path, body in bridge.posted if path == "/offer" and body.get("accepted")])
                    bridge.allowed = True
                    await desks._event(desks._pcs["phone"], {"type": "offer", "ask": ask, "nonce": shown["nonce"], "answer": "allow"})
                await _until(lambda: told)
                held = desks.held_on("phone")
            finally:
                prompts.OPEN_EVERY_S = every
                await prompts.end_all(desks)
                await desks._http.close()
                await runner.cleanup()
        offers = [body for path, body in bridge.posted if path == "/offer"]
        return {"answer": answer, "offers": offers, "shown": assistant.shown, "held": held, "told": told}

    async def run() -> None:
        sharing = await round(no_tap=True, sharing=True)
        assert "knocked as assigned to you" in sharing["answer"]["said"], sharing["answer"]
        assert sharing["shown"] == [] and len(sharing["offers"]) == 1, (sharing["shown"], sharing["offers"])
        assert sharing["held"] is not None and sharing["held"].via == "assigned", sharing["held"]
        assert len(sharing["told"]) == 1 and "let you in as assigned to you" in sharing["told"][0][1], sharing["told"]

        off = await round(no_tap=True, sharing=False)
        assert len(off["shown"]) == 1 and [("assigned" in body, body.get("accepted")) for body in off["offers"]] == [(True, None), (False, True)], off["offers"]
        assert off["held"] is not None and "allowed you on the device" in off["told"][0][1], off["told"]

        unset = await round(no_tap=False, sharing=True)
        assert "is asked on the phone" in unset["answer"]["said"], unset["answer"]
        assert all("assigned" not in body for body in unset["offers"]) and unset["offers"][0]["accepted"] is True, unset["offers"]
        assert unset["held"] is not None

    asyncio.run(run())


def test_an_assigned_knock_the_bridge_could_not_send_falls_back_to_the_notification() -> None:
    """Q3: the assigned knock goes first, but only the phone's own answer (allow, deny, its person not answering in time) ends the request
    there; a bridge answering the /offer with an error reached no one, so the person is asked by notification instead."""
    from rigdesk import JoinInput, _join, prompts
    seat = SeatId(GraphName("g"), NodeId("n"))

    async def caller_title() -> str:
        return "Builder"
    call = SimpleNamespace(contract=SimpleNamespace(place=SimpleNamespace(agent="a1", seat=seat)), graph="g", node="n",
                           kernel=SimpleNamespace(caller_title=caller_title, activation_id="act-1"), refused=lambda code, words, *_: {"refused": code, "said": words})

    async def run() -> None:
        told: list = []
        with tempfile.TemporaryDirectory() as state:
            bridge, assistant = _StockBridge("down"), _Assistant(no_tap=True)
            bridge.offer_fails = 503
            assistant.offer()
            desks, runner = await _stock_desks(state, bridge, _Asks(), told, login_id=MOTO_ID)
            every, prompts.OPEN_EVERY_S = prompts.OPEN_EVERY_S, 0.01
            try:
                await desks.assign("phone", "agent:a1")
                desks._one_taps = await desks.one_taps()
                await _join(desks, call, JoinInput(pc="phone"))  # type: ignore[arg-type]
                await _until(lambda: assistant.shown)
                offers = [body for path, body in bridge.posted if path == "/offer"]
                assert [body.get("assigned") for body in offers] == [True], offers
                assert len(assistant.shown) == 1, assistant.shown
            finally:
                prompts.OPEN_EVERY_S = every
                await prompts.end_all(desks)
                await desks._http.close()
                await runner.cleanup()

    asyncio.run(run())


def test_unassigning_a_phone_ends_the_assigned_agents_request_there_and_a_yes_after_the_grant_went_neither_vouches_nor_joins() -> None:
    """An assigned agent's desk/join on a phone waits on its person. The operator's unassign ends that request now: its notification goes
    and the agent is told. A grant gone by any other way leaves no knock vouched assigned and no join on the person's yes."""
    from rigdesk import JoinInput, _join, prompts
    from rigdesk.desks import Grants
    seat = SeatId(GraphName("g"), NodeId("n"))

    async def caller_title() -> str:
        return "Builder"
    call = SimpleNamespace(contract=SimpleNamespace(place=SimpleNamespace(agent="a1", seat=seat)), graph="g", node="n",
                           kernel=SimpleNamespace(caller_title=caller_title, activation_id="act-1"), refused=lambda code, words, *_: {"refused": code, "said": words})

    async def round(unassign: bool) -> dict:
        told: list = []
        with tempfile.TemporaryDirectory() as state:
            bridge, assistant = _StockBridge("down"), _Assistant(no_tap=False)
            assistant.offer()
            desks, runner = await _stock_desks(state, bridge, _Asks(), told, login_id=MOTO_ID)
            every, prompts.OPEN_EVERY_S = prompts.OPEN_EVERY_S, 0.01
            try:
                await desks.assign("phone", "agent:a1")
                desks._one_taps = await desks.one_taps()
                ask = (await _join(desks, call, JoinInput(pc="phone")))["ask"]  # type: ignore[arg-type]
                await _until(lambda: assistant.shown)
                if unassign:
                    assert await desks.unassign("phone", "agent:a1")
                    await _until(lambda: told)
                    await _until(lambda: assistant.ended)
                else:
                    await desks._save_grants(Grants(pcs={}, shell=desks._grants.shell))
                    shown = assistant.shown[0]
                    assert await prompts.phone_said(desks.host, _said(ask, shown["nonce"], "ready")) == "taken"  # type: ignore[arg-type]
                    await _until(lambda: "/offer" in bridge.paths())
                    knocked = next(body for path, body in bridge.posted if path == "/offer")
                    bridge.allowed = True
                    await desks._event(desks._pcs["phone"], {"type": "offer", "ask": ask, "nonce": knocked["nonce"], "answer": "allow"})
                    await _until(lambda: told)
                held, open_, hung_up = desks.held_on("phone"), dict(desks.prompts), [body for path, body in bridge.posted if path == "/offer/end"]
            finally:
                prompts.OPEN_EVERY_S = every
                await prompts.end_all(desks)
                await desks._http.close()
                await runner.cleanup()
        return {"told": told, "held": held, "open": open_, "ended": assistant.ended, "hung_up": hung_up, "ask": ask, "offers": [body for path, body in bridge.posted if path == "/offer"]}

    async def run() -> None:
        gone = await round(unassign=True)
        assert gone["open"] == {} and len(gone["ended"]) == 1 and gone["held"] is None, gone
        assert len(gone["told"]) == 1 and "the operator unassigned phone from you" in gone["told"][0][1], gone["told"]

        later = await round(unassign=False)
        assert all("assigned" not in body for body in later["offers"]), later["offers"]
        assert later["held"] is None, later["held"]
        assert [body["ask"] for body in later["hung_up"]] == [later["ask"]], later["hung_up"]
        assert len(later["told"]) == 1 and "unassigned phone from you meanwhile" in later["told"][0][1], later["told"]

    asyncio.run(run())


def test_with_no_operator_name_rig_itself_refuses_a_join_to_a_one_tap_phone_naming_the_setting_and_sends_the_phone_nothing() -> None:
    """A one-tap prompt names who the agent works for; with plugins.rigdesk.operator_name unset Rig refuses at its own end, saying how the operator
    sets it, instead of sending the phone a request it can only refuse, and never guesses a name."""
    from rigdesk import RequestInput, _request, prompts
    seat, posted, confirmed = SeatId(GraphName("g"), NodeId("n")), [], []

    async def confirm(*given: object) -> str:
        confirmed.append(given)
        return "active"

    async def caller_title() -> str:
        return "Builder"

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            asks, assistant = _Asks("desk_1"), _Assistant()
            assistant.offer()
            desks = _one_tap_desks(state, asks, operator="  ", confirm=confirm)
            desks.host.live = lambda _kind: desks  # type: ignore[attr-defined]
            runner, _link = await _one_tap_phone(desks, posted)
            call = SimpleNamespace(contract=SimpleNamespace(place=SimpleNamespace(agent="a1", seat=seat)), graph="g", node="n",
                                   kernel=SimpleNamespace(caller_title=caller_title, activation_id="act-1"),
                                   refused=lambda code, words, *_: {"refused": code, "said": words})
            try:
                answer = await _request(desks, call, RequestInput(pc="moto-g57", why="to fix the printer", kind="join"))  # type: ignore[arg-type]
                assert answer.get("refused") == "rigdesk.operator_unnamed", answer
                assert "plugins.rigdesk.operator_name" in answer["said"] and "rig settings --set" in answer["said"] and "operator" in answer["said"], answer
                assert confirmed == [], "nothing is put to the operator that the phone can only refuse"
                prompts.start(desks, "moto-g57", "desk_2", seat, "a1", "g", "Builder")
                await _until(lambda: not desks.prompts)
                assert assistant.shown == [] and posted == [], (assistant.shown, posted)
                assert "plugins.rigdesk.operator_name" in desks.unshown.get("moto-g57", ""), desks.unshown
            finally:
                await prompts.end_all(desks)
                await desks._http.close()
                await runner.cleanup()

    asyncio.run(run())


class _Card:
    """Rig's side of a phone's status card: each confirm filed, with its reason and choices, opened in asks, and each withdrawal."""
    def __init__(self, asks: _Asks) -> None:
        self.asks, self.filed, self.withdrawn = asks, [], []

    async def confirm(self, seat: SeatId, ask: str, reason: object, _activation: str | None, then: object, choices: object = None) -> str:
        self.filed.append({"ask": ask, "reason": reason, "then": then, "choices": choices})
        self.asks.open.add(ask)
        return "active"

    async def route_ended(self, seat: SeatId, provision: str, given: dict) -> int:
        self.withdrawn.append((seat, provision, given))
        self.asks.open.discard(given["ask"])
        return 1


def _requester(agent: str = "a1", node: str = "n") -> SimpleNamespace:
    async def caller_title() -> str:
        return "Builder"
    return SimpleNamespace(contract=SimpleNamespace(place=SimpleNamespace(agent=agent, seat=SeatId(GraphName("g"), NodeId(node)))), graph="g", node=node,
                           kernel=SimpleNamespace(caller_title=caller_title, activation_id="act-1"), refused=lambda code, words, *_: {"refused": code, "said": words})


async def _phone_requested(assistant: _Assistant, answer_with, lapse_s: int | None = None) -> dict:
    """An agent's desk/request(join) on the phone: the card Rig files, what the phone and the bridge were sent, what the agent was told, and
    the card's withdrawals, once answer_with(asked) has answered it and the request has ended."""
    from rigdesk import RequestInput, _request, prompts
    told: list = []
    with tempfile.TemporaryDirectory() as state:
        asks, bridge = _Asks(), _StockBridge("down")
        card = _Card(asks)
        assistant.offer()
        desks, runner = await _stock_desks(state, bridge, asks, told, login_id=MOTO_ID)
        desks.host.confirm, desks.host.route_ended = card.confirm, card.route_ended  # type: ignore[attr-defined]
        every, lapse, prompts.OPEN_EVERY_S = prompts.OPEN_EVERY_S, prompts.ONE_TAP_LAPSE_S, 0.01
        prompts.ONE_TAP_LAPSE_S = lapse_s or lapse
        try:
            answer = await _request(desks, _requester(), RequestInput(pc="phone", why="to fix the printer", kind="join"))  # type: ignore[arg-type]
            ask = answer["ask"]
            await _until(lambda: assistant.shown or bridge.posted)
            before = list(bridge.paths())
            again = await _request(desks, _requester("a2", "n2"), RequestInput(pc="phone", why="to look too", kind="join"))  # type: ignore[arg-type]
            await answer_with(SimpleNamespace(desks=desks, bridge=bridge, card=card, ask=ask, shown=assistant.shown[0] if assistant.shown else None))
            await _until(lambda: ask not in desks.prompts, limit_s=15)
            await asyncio.sleep(0.05)
            held = desks.held_on("phone")
        finally:
            prompts.OPEN_EVERY_S, prompts.ONE_TAP_LAPSE_S = every, lapse
            await prompts.end_all(desks)
            await desks._http.close()
            await runner.cleanup()
    return {"answer": answer, "again": again, "card": card, "asks": asks, "bridge": bridge, "before": before, "told": told, "held": held}


def test_a_phones_desk_request_files_a_card_rig_can_only_cancel_and_only_the_person_on_the_phone_lets_the_agent_in() -> None:
    """On a phone in Rig Assistant only its person says yes: desk/request files a status card whose one choice is Cancel, the safe choice, so no
    answer in Rig runs its then, and asks the phone as one notification. Their Accept joins the agent; their Deny, a failure and the last lapse are
    told to it; each takes the card away. The operator's Cancel takes the notification away, and core's decision, cancel, is the agent's one message,
    which desk/request's answer says up front means the operator withdrew the request."""
    from rigdesk import REQUEST_CONFIRMED, prompts

    async def allow(asked: SimpleNamespace) -> None:
        desks, bridge, ask, shown = asked.desks, asked.bridge, asked.ask, asked.shown
        assert "/login" not in bridge.paths() and "/offer" not in bridge.paths(), "nothing reaches the phone's RigDesk before the person accepts"
        assert await prompts.phone_said(desks.host, _said(ask, shown["nonce"], "ready")) == "taken"  # type: ignore[arg-type]
        await _until(lambda: "/offer" in bridge.paths())
        assert next(body for path, body in bridge.posted if path == "/offer")["accepted"] is True
        bridge.allowed = True
        await desks._event(desks._pcs["phone"], {"type": "offer", "ask": ask, "nonce": shown["nonce"], "answer": "allow"})

    def said_on_phone(said: str, reason: str = ""):
        async def answer(asked: SimpleNamespace) -> None:
            assert await prompts.phone_said(asked.desks.host, _said(asked.ask, asked.shown["nonce"], said, reason=reason)) == "taken"  # type: ignore[arg-type]
        return answer

    async def cancel(asked: SimpleNamespace) -> None:
        asked.card.asks.open.discard(asked.ask)

    async def unanswered(_asked: SimpleNamespace) -> None:
        return None

    def ended_once(seen: dict, assistant: _Assistant, shows: int = 1) -> None:
        ask, then = seen["answer"]["ask"], seen["card"].filed[0]["then"].given
        assert seen["card"].withdrawn == [(SeatId(GraphName("g"), NodeId("n")), REQUEST_CONFIRMED.name, then)], seen["card"].withdrawn
        assert assistant.ended == [ask] * shows and seen["asks"].answered == [], (assistant.ended, seen["asks"].answered)
        assert len(seen["told"]) == 1, seen["told"]

    async def run() -> None:
        assistant = _Assistant()
        seen = await _phone_requested(assistant, allow)
        answer, card = seen["answer"], seen["card"].filed[0]
        assert answer["state"] == "active" and "only they can let you in" in answer["said"] and "can only cancel" in answer["said"], answer
        assert card["choices"] == prompts.CANCEL_ONLY and [each.id for each in card["choices"].choices] == [card["choices"].safe_choice] == ["cancel"], card
        assert card["choices"].choice("accept") is None and card["choices"].choice("allow_always") is None, "the card offers nothing that would run its then"
        assert card["then"].given == {"pc": "phone", "agent": "a1", "graph": "g", "kind": "join", "ask": answer["ask"]}, card["then"]
        assert card["reason"].title == "Asks to join phone: to fix the printer", card["reason"]
        assert card["reason"].rest == "Waiting for you to accept on phone. Cancel withdraws the request.", card["reason"]
        assert "through Rig Assistant" in answer["said"], answer
        assert "decision cancel means the operator withdrew this request" in answer["said"], answer
        assert seen["before"] == [], seen["before"]
        assert seen["again"].get("refused") and "being asked for Builder" in seen["again"]["said"], seen["again"]
        assert len(seen["card"].filed) == 1 and len(assistant.shown) == 1, "one request at a time on a phone"
        assert seen["held"] is not None and seen["held"].agent == "a1", seen["held"]
        assert "allowed you on the device, so you joined phone" in seen["told"][0][1], seen["told"]
        ended_once(seen, assistant)

        assistant = _Assistant()
        seen = await _phone_requested(assistant, said_on_phone("deny"))
        ended_once(seen, assistant)
        assert seen["held"] is None and "/offer" not in seen["bridge"].paths(), seen["bridge"].paths()
        words = seen["told"][0][1]
        assert "denied by the person" in words and "desk/request asks again" in words and "operator" not in words, words

        assistant = _Assistant()
        seen = await _phone_requested(assistant, said_on_phone("failed", "screen sharing did not start within 15 s"))
        ended_once(seen, assistant)
        assert "could not ask the person there: " in seen["told"][0][1] and "operator" not in seen["told"][0][1], seen["told"]

        assistant = _Assistant()
        seen = await _phone_requested(assistant, cancel)
        assert assistant.ended == [seen["answer"]["ask"]] and seen["card"].withdrawn == [], (assistant.ended, seen["card"].withdrawn)
        assert seen["told"] == [], "core's decision, cancel, is the agent's one message on Cancel; RigDesk adds none"
        assert "/offer" not in seen["bridge"].paths() and seen["held"] is None

        assistant = _Assistant()
        seen = await _phone_requested(assistant, unanswered, lapse_s=1)
        assert [shown["ask"] for shown in assistant.shown] == [seen["answer"]["ask"]] * prompts.SHOWS, assistant.shown
        ended_once(seen, assistant, prompts.SHOWS)
        assert "nobody answered the prompt on the device" in seen["told"][0][1] and "/offer" not in seen["bridge"].paths(), seen["told"]

    asyncio.run(run())


def test_with_the_phones_rig_assistant_offline_or_refusing_the_bridges_knock_asks_and_the_agent_is_told_why() -> None:
    """Q4: with the phone's link to Rig Assistant down, the card says RigDesk on the phone asks instead, the bridge knocks with no accepted mark,
    and the agent is told why, loudly; the person's Allow on that knock joins it. A phone refusing the notification falls back the same way."""
    async def allow(asked: SimpleNamespace) -> None:
        desks, bridge, ask = asked.desks, asked.bridge, asked.ask
        await _until(lambda: "/offer" in bridge.paths())
        offered = next(body for path, body in bridge.posted if path == "/offer")
        assert "accepted" not in offered, offered
        bridge.allowed = True
        await desks._event(desks._pcs["phone"], {"type": "offer", "ask": ask, "nonce": offered["nonce"], "answer": "allow"})
        await _until(lambda: desks.held_on("phone") is not None)

    async def run() -> None:
        offline = _Assistant(up=False)
        seen = await _phone_requested(offline, allow)
        reason, said = seen["card"].filed[0]["reason"].rest, seen["answer"]["said"]
        assert reason == "Waiting for you to accept on phone. Cancel withdraws the request.", reason
        assert "Rig Assistant cannot reach the phone" in said and "RigDesk on the phone asks instead" in said, said
        assert offline.shown == [] and offline.ended == []
        unreached = [words for agent, words in seen["told"] if "could not be shown on the phone through Rig Assistant" in words]
        assert len(unreached) == 1 and "only while its screen sharing is on" in unreached[0], seen["told"]
        assert seen["held"] is not None and any("so you joined phone" in words for _agent, words in seen["told"]), seen["told"]
        assert len(seen["card"].withdrawn) == 1, seen["card"].withdrawn

        refusing = _Assistant(refusing=True)
        seen = await _phone_requested(refusing, allow)
        assert "through Rig Assistant" in seen["answer"]["said"]
        assert any("phone moto is not connected to Rig" in words for _agent, words in seen["told"]), seen["told"]
        assert seen["held"] is not None and len(seen["card"].withdrawn) == 1

    asyncio.run(run())


def test_a_stock_entry_is_a_phone_in_rig_assistant_by_the_rustdesk_id_both_say_and_rig_reports_the_link() -> None:
    from pydantic import ValidationError
    from core.provided import PROVIDED
    from rigdesk.desks import PC_ONE_TAP, StockRemote
    try:
        StockRemote(peer="moto-g57.tail1234.ts.net", assistant="moto")
        raise AssertionError("stock.assistant is gone: the link is derived")
    except ValidationError:
        pass
    reports: list = []

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            desks = _one_tap_desks(state, _Asks(), report=lambda *said: reports.append(said), forget=lambda *_: None)
            for name, stock in {"moto-g57": StockRemote(peer="moto-g57.tail1234.ts.net", login_id=MOTO_ID),
                                "tablet": StockRemote(peer="tablet.tail1234.ts.net"),
                                "front": StockRemote(peer="front.tail1234.ts.net", login_id="987654321"),
                                "far": StockRemote(id=MOTO_ID)}.items():
                desks._pcs[name] = PcLink(name, DeskPc(url="http://127.0.0.1:1", token_file="/dev/null", stock=stock))
            desks._pcs["rigdesk"] = PcLink("rigdesk", DeskPc(url="http://127.0.0.1:2", token_file="/dev/null"))
            PROVIDED.offer({})
            unread = await desks.one_taps()
            assert set(unread) == {"moto-g57", "tablet", "front", "far"}, unread
            assert unread["moto-g57"].state == "no_link_match" and "Rig Assistant's phones could not be read" in unread["moto-g57"].why, unread
            assistant = _Assistant()
            assistant.offer()
            taps = await desks.one_taps()
            assert (taps["moto-g57"].state, taps["moto-g57"].phone) == ("ready", "moto"), taps
            assert taps["tablet"].state == "no_link_match" and "names no RustDesk ID" in taps["tablet"].why, taps
            assert taps["front"].state == "no_link_match" and "no phone in Rig Assistant says RustDesk ID 987654321" in taps["front"].why, taps
            assert taps["far"].state == "no_link_match" and "ID server" in taps["far"].why, taps
            assistant.up = False
            await desks._judge()
            assert (await desks.one_tap("moto-g57")).state == "assistant_offline"  # type: ignore[union-attr]
            assert await desks.one_tap("rigdesk") is None
            told = {said[1]: said[2] for said in reports if said[0] == PC_ONE_TAP}
            assert told == {"moto-g57": "assistant_offline", "tablet": "no_link_match", "front": "no_link_match", "far": "no_link_match"}, reports
            rows = {row["name"]: row["one_tap"] for row in desks.pcs()}
            assert rows["moto-g57"] == {"state": "assistant_offline", "phone": "moto",
                                        "why": "phone moto says RustDesk ID 123456789 but is not connected to Rig Assistant now", "no_tap": False} and rows["rigdesk"] is None, rows

    asyncio.run(run())
def test_a_stock_pcs_bridge_gets_rigs_pairing_key_in_its_environment_and_its_arguments_stay_as_they_were() -> None:
    from rigdesk.desks import PAIR_KEY, PAIR_KEY_ENV, SECRETS, StockRemote

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            desks = Desks(SimpleNamespace(state_dir=Path(state), report=lambda *_: None))  # type: ignore[arg-type]
            argv, env, bridge = Path(state) / "argv", Path(state) / "env", Path(state) / "bridge"
            bridge.write_text(f"#!/bin/sh\nprintf '%s\\n' \"${PAIR_KEY_ENV}\" > {env}\nprintf '%s\\n' \"$@\" > {argv}\nexec sleep 60\n")
            bridge.chmod(0o700)
            desks._bridge_bin = str(bridge)
            stock = StockRemote(peer="moto-g57.tail1234.ts.net")
            link = desks._pcs["moto-g57"] = PcLink("moto-g57", DeskPc(url="http://127.0.0.1:21120", token_file="/dev/null", stock=stock))
            link.remote = asyncio.get_running_loop().create_task(desks._remote(link, stock))
            try:
                await _until(lambda: argv.exists() and argv.read_text().strip())
                assert argv.read_text().split() == ["--peer", "moto-g57.tail1234.ts.net", "--token-file", "/dev/null", "--port", "21120",
                                                    "--journal", str(desks._dir / "bridge-moto-g57.journal")]
                assert env.read_text().strip() == str((SECRETS / PAIR_KEY).expanduser())
            finally:
                link.remote.cancel()
                await asyncio.gather(link.remote, return_exceptions=True)

    asyncio.run(run())


def test_a_message_whose_session_ended_while_it_was_told_is_not_kept_for_the_pcs_next_agent() -> None:
    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            desks = Desks(SimpleNamespace(state_dir=Path(state)))  # type: ignore[arg-type]
            link = desks._pcs["deus"] = PcLink("deus", PCS["deus"], state="up")
            desks._sessions["deus"] = Held("deus", "agent_a", "g", "n", "A", "s", 0)

            async def message(*_args: object) -> bool:
                desks._sessions.pop("deus")
                return False
            desks._message = message  # type: ignore[method-assign]
            await desks._event(link, {"type": "message", "id": 7, "text": "for agent_a"})
            assert "deus" not in desks._unsent, "a message for the ended session would go to the PC's next agent"

    asyncio.run(run())


def test_an_invite_to_a_pc_where_an_agent_may_run_commands_waits_for_the_operator_and_one_elsewhere_joins_at_once() -> None:
    from aiohttp import ClientSession, web
    from rigdesk.desks import InviteAsk, RigdeskSettings
    claimed: list[str] = []

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "invite_open": True})

    async def claim(request: web.Request) -> web.Response:
        claimed.append(request.host)
        return web.json_response({"session": "s"})

    async def run() -> None:
        app = web.Application()
        app.router.add_get("/health", health)
        app.router.add_post("/claim", claim)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        with tempfile.TemporaryDirectory() as state:
            token = Path(state) / "token"
            token.write_text("t" * 32)
            pcs = {name: DeskPc(url=f"http://127.0.0.1:{port}", token_file=str(token)) for name in ("front", "back")}
            settings = RigdeskSettings(pcs=pcs)
            desks = Desks(SimpleNamespace(state_dir=Path(state), docs=_Docs(), settings=lambda _shape: settings, report=lambda *_: None, forget=lambda *_: None, write_secret=_vault_writes()))  # type: ignore[arg-type]
            desks._pcs.update({name: PcLink(name, spec) for name, spec in pcs.items()})
            desks._resync = lambda *_: None  # type: ignore[method-assign]
            desks._http = ClientSession()
            try:
                assert await desks.allow_shell("front", "agent:a9", "user")
                try:
                    await desks.join(f"rigdesk://front/{GRANT}#{SECRET}", "a1", "g", "n", "A")
                except InviteAsk as asked:
                    assert asked.pc == "front"
                else:
                    raise AssertionError("an invite to a PC with a shell grant was claimed unasked")
                assert claimed == [] and desks.held_by("a1", "g") is None
                assert (await desks.join(f"rigdesk://front/{GRANT}#{SECRET}", "a1", "g", "n", "A", approved=True)).pc == "front"
                assert (await desks.join(f"rigdesk://back/{GRANT}#{SECRET}", "a2", "g", "n", "B")).pc == "back"
                assert len(claimed) == 2
            finally:
                await desks._http.close()
                await runner.cleanup()

    asyncio.run(run())


def test_no_request_carrying_a_token_follows_a_redirect() -> None:
    import aiohttp
    from aiohttp import web

    reached: list[str] = []

    async def target(request: web.Request) -> web.Response:
        reached.append(request.path)
        return web.json_response({})

    async def run() -> None:
        far = web.Application()
        far.router.add_route("*", "/{tail:.*}", target)
        far_runner = web.AppRunner(far)
        await far_runner.setup()
        await web.TCPSite(far_runner, "127.0.0.1", 0).start()
        elsewhere = f"http://127.0.0.1:{far_runner.addresses[0][1]}/stolen"

        async def redirecting(request: web.Request) -> web.Response:
            raise web.HTTPTemporaryRedirect(elsewhere) if request.method == "POST" else web.HTTPFound(elsewhere)

        near = web.Application()
        near.router.add_route("*", "/{tail:.*}", redirecting)
        near_runner = web.AppRunner(near)
        await near_runner.setup()
        await web.TCPSite(near_runner, "127.0.0.1", 0).start()
        with tempfile.TemporaryDirectory() as state:
            token = Path(state) / "token"
            token.write_text("t" * 32)
            desks = Desks(SimpleNamespace(state_dir=Path(state)))  # type: ignore[arg-type]
            url = f"http://127.0.0.1:{near_runner.addresses[0][1]}"
            link = PcLink("deus", DeskPc(url=url, token_file=str(token)))
            desks._http = token_session()
            try:
                for method, path in (("GET", "/health"), ("POST", "/mcp")):
                    for caught in (DeskRefused, aiohttp.ClientError):
                        try:
                            await desks.http.request(method, url + path, headers=desks._headers(link, "session-secret"))
                        except caught as refused:
                            assert isinstance(refused, RedirectRefused) and "answered with a redirect" in str(refused), refused
                        else:
                            raise AssertionError(f"{method} {path} followed a redirect")
                assert reached == [], reached
            finally:
                await desks._http.close()
                await near_runner.cleanup()
                await far_runner.cleanup()

    asyncio.run(run())


def test_a_real_server_gives_the_operator_rigs_pairing_key_and_refuses_a_missing_or_wrong_bearer() -> None:
    import base64
    import subprocess
    import sys
    import time
    import urllib.error
    import urllib.request

    import core
    checkout = Path(core.__file__).resolve().parent.parent
    sys.path.insert(0, str(checkout / "scripts"))
    from fixture_home import free_port, isolated_env

    key, operator = base64.b64encode(bytes(range(32))).decode(), "operator-bearer-for-this-test"
    with tempfile.TemporaryDirectory() as held:
        root, port = Path(held) / "rig", free_port()
        env = isolated_env(root, port, "rigdesk-pair-key-test-absent.service") | {"RIG_ACCESS_TOKEN": operator}
        bridge = Path(held) / "bridge"
        bridge.write_text(f'#!/bin/sh\n[ "$1" = --pair-key ] && [ -n "$2" ] && echo {key}\n')
        bridge.chmod(0o755)
        (root / "home" / "settings.json").write_text(json.dumps({"plugins": {"rigdesk": {"bridge_bin": str(bridge)}}}))
        rig = [sys.executable, str(checkout / "rig")]
        with (root / "server.log").open("wb") as log:
            server = subprocess.Popen([*rig, "serve", "--port", str(port)], cwd=checkout, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)

        def asked(path: str, bearer: str | None) -> tuple[int, str]:
            headers = {} if bearer is None else {"Authorization": f"Bearer {bearer}"}
            try:
                with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers), timeout=20) as answer:
                    return answer.status, answer.read().decode()
            except urllib.error.HTTPError as refused:
                return refused.code, refused.read().decode()

        try:
            # `rig serve` on a spare port queues for a dev slot for up to 600 s, and both slots being busy is normal.
            deadline = time.monotonic() + 660
            while True:
                try:
                    asked("/api/contributions/status", operator)
                    break
                except OSError:
                    assert server.poll() is None and time.monotonic() < deadline, (root / "server.log").read_text()[-2000:]
                    time.sleep(0.2)
            added = subprocess.run([*rig, "plugin", "add", str(Path(__file__).resolve().parent.parent / "rigdesk")], cwd=checkout, capture_output=True, text=True, env=env, timeout=60)
            assert added.returncode == 0, added.stdout + added.stderr
            route = "/api/contributions/rigdesk/routes/pair_key"
            status, body = asked(route, operator)
            assert status == 200, (status, body)
            assert json.loads(body)["key"] == key and len(base64.b64decode(json.loads(body)["key"], validate=True)) == 32, body
            for bearer in (None, "not-the-operators-bearer"):
                status, body = asked(route, bearer)
                assert status in (401, 403) and key not in body, (bearer, status, body)
        finally:
            server.terminate()
            server.wait(20)


def test_every_access_grant_rigdesk_asks_for_is_the_operators_alone() -> None:
    """Join, Always allow, an invite where an agent may run commands, and desk/connect each give an agent a PC: no agent answers them for him."""
    from rigdesk import RequestInput, _ask_invite, _request

    asked: list = []

    async def confirm(*given: object) -> str:
        asked.append(given)
        return "resolved"

    async def caller_title() -> str:
        return "Builder"

    async def switch(_pc: str) -> dict:
        return {"open": True}

    entries = [{"name": "phone", "stock": {"peer": "p"}, "held_by": None}, {"name": "deus", "stock": None, "held_by": None}]
    desks = SimpleNamespace(host=SimpleNamespace(confirm=confirm), entries=lambda: entries, join_switch=switch, assigned_pcs=lambda *_: (),
                            held_by=lambda *_: None, device_unasked=lambda _pc: "it is unshown here", unshown={}, one_tap_unnamed=lambda _pc: _now(None),
                            one_tap=lambda _pc: _now(None))
    call = SimpleNamespace(contract=SimpleNamespace(place=SimpleNamespace(agent="a1", seat=SeatId(GraphName("g"), NodeId("n")))), graph="g", node="n",
                           kernel=SimpleNamespace(caller_title=caller_title, activation_id="act-1"), refused=lambda code, words, *_: {"refused": code, "said": words})

    async def run() -> None:
        for pc, kind in (("phone", "join"), ("phone", "assign"), ("deus", "join"), ("deus", "assign")):
            answer = await _request(desks, call, RequestInput(pc=pc, why="to fix the printer", kind=kind))  # type: ignore[arg-type]
            assert "refused" not in answer, (pc, kind, answer)
        await _ask_invite(desks, call, "deus", "rigdesk://deus/x#y")  # type: ignore[arg-type]
        thens = [given[4] for given in asked]
        assert len(thens) == 5 and all(then.operator_only for then in thens), thens

    asyncio.run(run())




def test_a_stock_pc_down_behind_a_bridge_that_reconnects_keeps_when_it_went_down() -> None:
    from aiohttp import ClientSession, web
    said = {"down": "the PC is off"}

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "os": "windows", "boot": "b", **said})

    async def mcp(_request: web.Request) -> web.Response:
        return web.json_response({"jsonrpc": "2.0", "id": 1, "result": {"tools": []}})

    async def events(request: web.Request) -> web.StreamResponse:
        stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await stream.prepare(request)
        await asyncio.sleep(0.1)
        return stream

    async def run() -> None:
        app = web.Application()
        app.router.add_get("/health", health)
        app.router.add_post("/mcp", mcp)
        app.router.add_get("/events", events)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        with tempfile.TemporaryDirectory() as state:
            token = Path(state) / "token"
            token.write_text("t" * 32)
            desks = Desks(SimpleNamespace(state_dir=Path(state), report=lambda *_args: None, forget=lambda *_args: None))  # type: ignore[arg-type]
            desks._boots["deus"] = "b"
            went_down = now_ms() - 60_000
            link = desks._pcs["deus"] = PcLink("deus", DeskPc(url=f"http://127.0.0.1:{runner.addresses[0][1]}", token_file=str(token)), state="down", why="the bridge is down")
            link.down_since_ms = went_down
            desks._http = ClientSession()
            try:
                for _ in range(2):
                    await desks._connected(link)
                    assert (link.state, link.why, link.down_since_ms) == ("down", "the PC is off", went_down), (link.state, link.why, link.down_since_ms)
                said.clear()
                await desks._connected(link)
                assert (link.state, link.down_since_ms) == ("up", None), (link.state, link.down_since_ms)
            finally:
                await desks._http.close()
                await runner.cleanup()

    asyncio.run(run())


def test_an_idle_session_the_pc_cannot_be_told_to_end_stays_and_its_agent_is_not_told_it_left() -> None:
    from aiohttp import ClientSession

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            token = Path(state) / "token"
            token.write_text("t" * 32)
            desks = Desks(SimpleNamespace(state_dir=Path(state)))  # type: ignore[arg-type]
            import socket
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                closed = probe.getsockname()[1]
            desks._pcs["deus"] = PcLink("deus", DeskPc(url=f"http://127.0.0.1:{closed}", token_file=str(token)), state="up")
            held = desks._sessions["deus"] = Held("deus", "a1", "g", "n", "A", "s", now_ms() - 6 * 60_000, "assigned")
            desks._http = ClientSession()
            try:
                await desks._idle_leaves()
                assert desks._sessions.get("deus") is held, "the session the PC still holds stays"
                assert desks.ended_why("a1", "g") is None, desks.ended_why("a1", "g")
            finally:
                await desks._http.close()

    asyncio.run(run())



# --- desk/connect by ID alone (knocks.py) ---

MOTO_TAILNET = "100.81.214.29"


class _Phones:
    """rig-assistant as rigdesk asks it, with the phones given: each request shown and each ended."""
    def __init__(self, *phones: dict) -> None:
        self.phones, self.shown, self.ended = list(phones), [], []

    def offer(self) -> None:
        from core.provided import PROVIDED, provider
        from rigdesk import prompts

        async def phones(_host: object, _asked: None) -> list:
            return list(self.phones)

        async def shown(_host: object, asked: dict) -> str:
            self.shown.append(asked)
            return "shown"

        async def ended(_host: object, asked: dict) -> str:
            self.ended.append(asked["ask"])
            return "ended"
        host = SimpleNamespace(plugin_id="rig-assistant")
        PROVIDED.offer({prompts.JOIN_REQUEST.name: (host, provider(prompts.JOIN_REQUEST, shown)),  # type: ignore[dict-item]
                        prompts.JOIN_END.name: (host, provider(prompts.JOIN_END, ended)),  # type: ignore[dict-item]
                        prompts.PHONES.name: (host, provider(prompts.PHONES, phones))})  # type: ignore[dict-item]


def _moto(**more: object) -> dict:
    return {"name": "moto", "rustdesk_id": MOTO_ID, "up": True, "assigned_no_tap": False, "tailnet": MOTO_TAILNET} | more


class _Knocked:
    """A desk/connect by ID alone with each knock-once bridge faked: a loopback server per route that records its /offer, where a route in
    offline answers each knock "refused: Offline" as a device under another ID does. The test answers the rest as the device would."""
    def __init__(self, state: str, offline: tuple[str, ...] = (), id_server: bool = True) -> None:
        from rigdesk.desks import IdServer, RigdeskSettings
        key = Path(state) / "hbbs.pub"
        key.write_text("B" * 43 + "=")
        settings = RigdeskSettings(operator_name="Arian", **({"id_server": IdServer(host="rd.example.com", key_file=str(key))} if id_server else {}))
        self.asks = _Asks()
        self.card = _Card(self.asks)
        self.told: list = []
        self.offers: list[tuple[str, dict]] = []
        self.bridges: list[str] = []
        self.dropped: list[str] = []
        self.joined: list[tuple[str, str]] = []
        self.offline = offline
        self.runners: list = []
        roster = SimpleNamespace(identity=lambda seat: _now(SimpleNamespace(agent="a1", label="Builder")), closed=lambda seats: _now(set()))
        host = SimpleNamespace(state_dir=Path(state), docs=_Docs(), settings=lambda _shape: settings, report=lambda *_: None,
                               forget=lambda *_: None, confirming=self.asks.confirming, confirm_answered=self.asks.confirm_answered, confirm=self.card.confirm,
                               route_ended=self.card.route_ended, roster=roster, write_secret=_vault_writes())
        self.desks = desks = Desks(host)  # type: ignore[arg-type]
        host.live = lambda _kind: desks
        desks._resync = lambda *_: None  # type: ignore[method-assign]

        async def tell(held: Held, words: str, key: str, timing: str = "steer") -> bool:
            self.told.append(words)
            return True
        desks._tell = tell  # type: ignore[method-assign]
        desks.knock_bridge = self.bridge  # type: ignore[method-assign]
        desks.knock_dropped = self.drop  # type: ignore[method-assign]
        desks.knock_joined = self.join  # type: ignore[method-assign]

    async def bridge(self, name: str, kept: object, target: object, route: object) -> PcLink:
        from aiohttp import web
        words = route.words  # type: ignore[attr-defined]
        self.bridges.append(words)

        async def took(request: web.Request) -> web.Response:
            body = await request.json()
            self.offers.append((words, body))
            if any(each in words for each in self.offline):
                asyncio.get_running_loop().call_later(0.05, self.answer, body["ask"], "refused: Offline")
            return web.json_response({"shown": True} if request.path == "/offer" else {"ended": True})
        app = web.Application()
        app.router.add_post("/offer", took)
        app.router.add_post("/offer/end", took)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.runners.append(runner)
        token = Path(self.desks._dir) / "token"
        token.write_text("rig-bearer")
        link = self.desks._pcs[name] = PcLink(name, DeskPc(url=f"http://127.0.0.1:{runner.addresses[0][1]}", token_file=str(token)))
        return link

    async def drop(self, name: str, kept: object) -> None:
        self.dropped.append(name)
        self.desks._pcs.pop(name, None)

    async def join(self, name: str, kept: object, target: object, route: object, agent: str, graph: str, node: str, title: str, ask: str) -> tuple[Held, str]:
        self.joined.append((name, route.words))  # type: ignore[attr-defined]
        held = self.desks._sessions[name] = Held(name, agent, graph, node, title, "s", now_ms(), "adhoc")
        return held, route.words  # type: ignore[attr-defined]

    def answer(self, ask: str, answer: str) -> None:
        from rigdesk import knocks
        knock = self.desks.knocks.get(ask)
        if knock is not None and knock.name in self.desks._pcs:
            knocks.answered(self.desks, self.desks._pcs[knock.name], {"type": "offer", "ask": ask, "nonce": knock.nonce, "answer": answer})

    def vouched(self) -> list:
        return [next((key for key in ("accepted", "rig_accepted", "assigned") if body.get(key)), "none") for _, body in self.offers]

    async def connect(self, rustdesk_id: str = MOTO_ID, password: str | None = None, relay: str = "private") -> dict:
        from aiohttp import ClientSession
        from pydantic import SecretStr
        from rigdesk import ConnectInput, _connect
        self.desks._http = ClientSession()
        given = ConnectInput(id=rustdesk_id, why="to fix the printer", password=None if password is None else SecretStr(password), relay=relay)  # type: ignore[call-arg, arg-type]
        return await _connect(self.desks, _requester(), given)  # type: ignore[arg-type]

    async def close(self) -> None:
        from rigdesk import knocks
        await knocks.end_all(self.desks)
        if self.desks._http is not None:
            await self.desks._http.close()
        for runner in self.runners:
            await runner.cleanup()


def _knocking(body, *phones: dict, offline: tuple[str, ...] = (), id_server: bool = True) -> None:
    """Runs body(knocked) with rig-assistant saying phones, SECRETS in a scratch directory and Rig's polls quick."""
    from rigdesk import desks as desks_module, prompts

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            _Phones(*phones).offer()
            secrets_dir, every = desks_module.SECRETS, prompts.OPEN_EVERY_S
            desks_module.SECRETS, prompts.OPEN_EVERY_S = Path(state) / "secrets", 0.01
            knocked = _Knocked(state, offline, id_server)
            try:
                await body(knocked)
            finally:
                desks_module.SECRETS, prompts.OPEN_EVERY_S = secrets_dir, every
                await knocked.close()
    asyncio.run(run())


def test_a_connect_by_id_alone_to_a_linked_phone_needs_no_approval_and_one_tap_on_the_phone_joins_the_agent() -> None:
    """Acceptance 1: no password, no ask before dialing. The card offers Accept and Cancel and names the limit of Rig's Accept; the phone shows one
    notification; the person's Accept sends the knock vouched accepted, to the phone's tailnet address first; the device's allow joins the agent
    and withdraws the card."""
    from rigdesk import knocks, prompts
    async def body(knocked: _Knocked) -> None:
        phones = _Phones(_moto())
        phones.offer()
        answer = await knocked.connect()
        assert answer["joined"] is False and "nothing needed approval to dial" in answer["said"], answer
        assert "only while the phone's screen sharing runs" in answer["said"], answer
        filed = knocked.card.filed[0]
        assert filed["choices"] is knocks.ACCEPT_CANCEL and "only the person's tap can let the agent in" in filed["reason"].rest, filed
        await _until(lambda: phones.shown)
        shown = phones.shown[0]
        assert shown["phone"] == "moto" and shown["operator"] == "Arian" and knocked.offers == [], "nothing is knocked before the person answers"
        assert await prompts.phone_said(knocked.desks.host, _said(answer["ask"], "wrong", "ready")) == "not waited for"  # type: ignore[arg-type]
        assert await prompts.phone_said(knocked.desks.host, _said(answer["ask"], shown["nonce"], "ready")) == "taken"  # type: ignore[arg-type]
        await _until(lambda: knocked.offers)
        assert knocked.vouched() == ["accepted"] and "phone moto over the tailnet" in knocked.bridges[0], (knocked.bridges, knocked.offers)
        knocked.answer(answer["ask"], "allow")
        await _until(lambda: knocked.joined)
        await _until(lambda: answer["ask"] not in knocked.desks.knocks)
        assert knocked.joined[0][0] == f"id-{MOTO_ID}" and knocked.card.withdrawn, knocked.card.withdrawn
        assert any("you joined" in words and "the person's Accept on phone moto" in words for words in knocked.told), knocked.told
        assert phones.ended == [answer["ask"]], "the notification is taken off the phone"
    _knocking(body)


def test_the_operators_accept_in_rig_lets_the_agent_into_a_sharing_phone_with_no_tap_and_waits_for_a_tap_while_sharing_is_off() -> None:
    """Acceptance 2: Rig's Accept knocks vouched accepted in Rig, and the agent joins with no tap while the phone shares; with sharing off the phone
    refuses it in its own words, the agent is told why, the notification stays up, and the person's tap still joins."""
    from core.sdk.host import scoped
    from rigdesk import knocks, prompts

    async def sharing(knocked: _Knocked) -> None:
        phones = _Phones(_moto())
        phones.offer()
        answer = await knocked.connect()
        await _until(lambda: phones.shown)
        accepting = scoped("rig-accept", knocks.rig_accepted(knocked.desks, answer["ask"], "a1"))
        await _until(lambda: knocked.offers)
        assert knocked.vouched() == ["rig_accepted"], knocked.offers
        knocked.answer(answer["ask"], "allow")
        said = await accepting
        assert "you joined" in said and "the operator's Accept in Rig" in said, said
        assert knocked.joined and phones.ended == [answer["ask"]], phones.ended
        assert await knocks.rig_accepted(knocked.desks, "gone", "a1") != said
    _knocking(sharing)

    async def unshared(knocked: _Knocked) -> None:
        phones = _Phones(_moto())
        phones.offer()
        answer = await knocked.connect()
        await _until(lambda: phones.shown)
        accepting = scoped("rig-accept", knocks.rig_accepted(knocked.desks, answer["ask"], "a1"))
        await _until(lambda: knocked.offers)
        knocked.answer(answer["ask"], f"refused: {knocks.RIG_ACCEPT_UNSHARED}")
        said = await accepting
        assert "screen sharing is off on phone moto" in said and "notification stays up" in said and not knocked.joined, said
        assert phones.ended == [], "the notification stays up"
        assert await prompts.phone_said(knocked.desks.host, _said(answer["ask"], phones.shown[0]["nonce"], "ready")) == "taken"  # type: ignore[arg-type]
        await _until(lambda: len(knocked.offers) == 2)
        assert knocked.vouched() == ["rig_accepted", "accepted"], knocked.offers
        knocked.answer(answer["ask"], "allow")
        await _until(lambda: knocked.joined)
        await _until(lambda: any("the person's Accept on phone moto" in words for words in knocked.told))
    _knocking(unshared)


def test_cancel_in_rig_withdraws_a_connect_by_id_alone_on_both_sides_and_joins_nobody() -> None:
    async def body(knocked: _Knocked) -> None:
        phones = _Phones(_moto())
        phones.offer()
        answer = await knocked.connect()
        await _until(lambda: phones.shown)
        knocked.asks.open.discard(answer["ask"])
        await _until(lambda: answer["ask"] not in knocked.desks.knocks)
        assert not knocked.joined and phones.ended == [answer["ask"]] and knocked.offers == [], (phones.ended, knocked.offers)
        assert f"id-{MOTO_ID}" not in knocked.desks._adhoc, "the ID is free again"
    _knocking(body)


def test_a_connect_by_id_alone_to_a_stock_pc_knocks_with_nothing_vouched_and_rig_can_only_cancel() -> None:
    """Acceptance 4's shape: no phone says the ID, so the card offers Cancel alone and says why; the knock carries no vouch, so a stock RustDesk
    shows its own accept prompt; the person's allow there joins the agent. Rig's Accept is told it cannot answer that prompt."""
    from rigdesk import knocks, prompts

    async def body(knocked: _Knocked) -> None:
        _Phones(_moto(rustdesk_id="555666777")).offer()
        answer = await knocked.connect("111222333")
        assert "Only the person at the device can let you in" in answer["said"], answer
        filed = knocked.card.filed[0]
        assert filed["choices"] is prompts.CANCEL_ONLY and "Rig cannot answer that prompt" in filed["reason"].rest, filed
        await _until(lambda: knocked.offers)
        assert knocked.vouched() == ["none"] and knocked.bridges == ["our ID server rd.example.com"], knocked.bridges
        assert filed["reason"].rest.startswith("Dialed our ID server rd.example.com."), filed
        assert "takes no word of Rig's" in await knocks.rig_accepted(knocked.desks, answer["ask"], "a1")
        knocked.answer(answer["ask"], "allow")
        await _until(lambda: knocked.joined)
        await _until(lambda: any("the person's Allow at 111222333" in words for words in knocked.told))
    _knocking(body)


def test_a_route_that_is_not_the_device_says_offline_and_the_knock_moves_to_the_next_route() -> None:
    async def body(knocked: _Knocked) -> None:
        phones = _Phones(_moto())
        phones.offer()
        answer = await knocked.connect()
        await _until(lambda: phones.shown)
        shown = phones.shown[0]
        from rigdesk import prompts
        assert await prompts.phone_said(knocked.desks.host, _said(answer["ask"], shown["nonce"], "ready")) == "taken"  # type: ignore[arg-type]
        await _until(lambda: len(knocked.offers) == 2)
        assert "phone moto" in knocked.bridges[0] and "our ID server rd.example.com" in knocked.bridges[1] and knocked.dropped == [f"id-{MOTO_ID}"], knocked.bridges
        assert knocked.vouched() == ["accepted", "accepted"]
        knocked.answer(answer["ask"], "allow")
        await _until(lambda: knocked.joined)
        assert "our ID server rd.example.com" in knocked.joined[0][1], knocked.joined
    _knocking(body, offline=("phone moto",))


def test_two_phones_saying_one_rustdesk_id_link_neither_and_a_connect_by_that_id_is_refused_not_guessed() -> None:
    from rigdesk import prompts

    async def body(knocked: _Knocked) -> None:
        _Phones(_moto(), _moto(name="tablet", tailnet="100.81.214.30")).offer()
        answer = await knocked.connect()
        assert answer["refused"] and "phones moto and tablet all say RustDesk ID" in answer["said"] and "does not guess" in answer["said"], answer
        assert knocked.bridges == [] and knocked.card.filed == [] and f"id-{MOTO_ID}" not in knocked.desks._adhoc
    _knocking(body)
    tap = prompts.one_tap_of(MOTO_ID, [_moto(), _moto(name="tablet")])  # type: ignore[list-item]
    assert tap.state == "no_link_match" and tap.phone is None and "cannot be told" in tap.why, tap
    assert prompts.one_tap_of(MOTO_ID, [_moto(), _moto()]).state == "ready", "one phone said twice is one phone"  # type: ignore[list-item]


def test_a_stock_entry_links_to_the_phone_at_its_tailnet_address_with_no_rustdesk_id_set() -> None:
    from rigdesk import prompts
    from rigdesk.desks import StockRemote
    phones = [_moto(), _moto(name="tablet", rustdesk_id="555666777", tailnet="100.81.214.30")]
    assert prompts.entry_id(None, None, [MOTO_TAILNET], phones) == MOTO_ID  # type: ignore[arg-type]
    assert prompts.entry_id(None, None, ["100.1.1.1"], phones) is None  # type: ignore[arg-type]
    assert prompts.entry_id("987654321", None, [MOTO_TAILNET], phones) == "987654321", "an ID the entry names wins"  # type: ignore[arg-type]
    assert prompts.entry_id(None, None, [MOTO_TAILNET], [_moto(), _moto(name="tablet", rustdesk_id="555666777")]) is None, "two IDs at one address: none"  # type: ignore[arg-type]

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            _Phones(*phones).offer()
            desks = _one_tap_desks(state, _Asks(), report=lambda *_: None, forget=lambda *_: None)
            desks._pcs["moto-g57"] = PcLink("moto-g57", DeskPc(url="http://127.0.0.1:1", token_file="/dev/null", stock=StockRemote(peer=f"{MOTO_TAILNET}:21118")))
            desks._pcs["elsewhere"] = PcLink("elsewhere", DeskPc(url="http://127.0.0.1:2", token_file="/dev/null", stock=StockRemote(peer="100.99.0.1:21118")))
            taps = await desks.one_taps()
            assert (taps["moto-g57"].state, taps["moto-g57"].phone) == ("ready", "moto"), taps
            assert taps["elsewhere"].state == "no_link_match", taps
    asyncio.run(run())


def test_a_phone_whose_hello_names_no_tailnet_address_links_by_its_name_and_its_desk_request_is_one_notification_before_any_knock() -> None:
    """moto-g57, 2026-12-06: the entry names no RustDesk ID and the phone's Rig Assistant hello named none of its tailnet address, so no link was
    derived (no_link_match) and desk/request went to the bridge's knock alone, which the person saw only inside RigDesk, and which lapsed while
    RigDesk's listener was down. The phone Rig Assistant names as the entry is that phone: the request is its one notification, nothing reaches
    the bridge before the person's Accept, and the knock after it, marked accepted, joins the agent."""
    from rigdesk import RequestInput, _request, prompts
    named = [_moto(name="phone", tailnet=""), _moto(name="tablet", rustdesk_id="555666777", tailnet="")]
    assert prompts.entry_id(None, None, [], named, "phone") == MOTO_ID  # type: ignore[arg-type]
    assert prompts.entry_id(None, None, [], named, None) is None, "an entry reached through the ID server links by no name"  # type: ignore[arg-type]
    assert prompts.entry_id(None, None, ["100.81.214.30"], [*named, _moto(name="front", rustdesk_id="987654321", tailnet="100.81.214.30")],  # type: ignore[arg-type]
                            "phone") == "987654321", "the phone at the entry's address wins over its name"
    assert prompts.entry_id(None, None, [], [*named, _moto(name="phone", rustdesk_id="555000111", tailnet="")], "phone") is None, "two IDs under one name: none"  # type: ignore[arg-type]

    async def run() -> None:
        told: list = []
        with tempfile.TemporaryDirectory() as state:
            asks, bridge = _Asks(), _StockBridge("down")
            card = _Card(asks)
            phones = _Phones(*named)
            phones.offer()
            desks, runner = await _stock_desks(state, bridge, asks, told)
            desks.host.confirm, desks.host.route_ended = card.confirm, card.route_ended  # type: ignore[attr-defined]
            every, prompts.OPEN_EVERY_S = prompts.OPEN_EVERY_S, 0.01
            try:
                tap = await desks.one_tap("phone")
                assert tap is not None and (tap.state, tap.phone) == ("ready", "phone"), tap
                answer = await _request(desks, _requester(), RequestInput(pc="phone", why="to fix the printer", kind="join"))  # type: ignore[arg-type]
                await _until(lambda: phones.shown)
                shown = phones.shown[0]
                assert (shown["phone"], shown["agent_title"], shown["operator"]) == ("phone", "Builder", "Arian"), shown
                assert "/offer" not in bridge.paths() and "/login" not in bridge.paths(), bridge.posted
                assert await prompts.phone_said(desks.host, _said(answer["ask"], shown["nonce"], "ready", phone="phone")) == "taken"  # type: ignore[arg-type]
                await _until(lambda: "/offer" in bridge.paths())
                assert next(body for path, body in bridge.posted if path == "/offer")["accepted"] is True
                bridge.allowed = True
                await desks._event(desks._pcs["phone"], {"type": "offer", "ask": answer["ask"], "nonce": shown["nonce"], "answer": "allow"})
                await _until(lambda: desks.held_on("phone") is not None)
                await _until(lambda: phones.ended == [answer["ask"]])
            finally:
                prompts.OPEN_EVERY_S = every
                await prompts.end_all(desks)
                await desks._http.close()
                await runner.cleanup()
    asyncio.run(run())


def test_always_allow_keeps_a_grant_per_agent_and_id_that_joins_with_no_ask_until_the_rigdesk_page_revokes_it() -> None:
    """Acceptance 3's grant: Always allow on a desk/connect with a password keeps that password for the ID and grants that agent alone; its next
    desk/connect with no password uses it. The RigDesk page lists the grant, and its revoke takes effect on the agent's next call."""
    from rigdesk import desks as desks_module
    from rigdesk.desks import Grants

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            secrets_dir = desks_module.SECRETS
            desks_module.SECRETS = Path(state) / "secrets"
            try:
                desks = Desks(SimpleNamespace(state_dir=Path(state), docs=_Docs(), write_secret=_vault_writes(), report=lambda *_: None, forget=lambda *_: None))  # type: ignore[arg-type]
                assert await desks.granted_password(MOTO_ID, "a1", "g") is None
                assert await desks.grant_id(MOTO_ID, "agent:a1", "pw-1")
                assert not await desks.grant_id(MOTO_ID, "agent:a1", "pw-2"), "a grant held already is kept, with the newer password"
                assert await desks.granted_password("123 456 789", "a1", "g") == "pw-2"
                assert await desks.granted_password(MOTO_ID, "a2", "g") is None, "the grant is the agent's alone"
                assert await desks.granted_password("987654321", "a1", "g") is None, "and for that ID alone"
                assert desks.id_grants() == {MOTO_ID: ("agent:a1",)}
                assert await desks.ungrant_id(MOTO_ID, "agent:a1") and not await desks.ungrant_id(MOTO_ID, "agent:a1")
                assert await desks.granted_password(MOTO_ID, "a1", "g") is None, "a revoke counts at the next call, with no restart"
                assert not (Path(state) / "secrets" / f"idgrant-{MOTO_ID}.password").exists(), "with no grant left, its password is gone"
                assert Grants.model_validate((await desks.host.docs.get("grants")).body).ids == {}  # type: ignore[union-attr]
            finally:
                desks_module.SECRETS = secrets_dir
    asyncio.run(run())


def test_a_bare_id_goes_through_our_id_server_unless_the_agent_asks_for_the_public_one_and_the_card_names_it() -> None:
    """relay "private" (the default) dials our id_server after the tailnet and never RustDesk's public server; relay "public" dials rs-ny, and the
    card says so; with no private ID server, a bare ID that no phone or PC of ours answers to is refused, naming relay "public"."""
    from rigdesk import adhoc

    async def private(knocked: _Knocked) -> None:
        _Phones(_moto()).offer()
        await knocked.connect()
        reason = knocked.card.filed[0]["reason"].rest
        assert "our ID server rd.example.com" in reason and "rs-ny" not in reason and "phone moto over the tailnet" in reason, reason
        assert not any("rs-ny" in words for words in knocked.bridges), knocked.bridges
    _knocking(private)

    async def public(knocked: _Knocked) -> None:
        _Phones(_moto(rustdesk_id="555666777")).offer()
        await knocked.connect("111222333", relay="public")
        await _until(lambda: knocked.offers)
        assert knocked.bridges == [f"RustDesk's public server {adhoc.PUBLIC_HOST}"], knocked.bridges
        assert knocked.card.filed[0]["reason"].rest.startswith(f"Dialed RustDesk's public server {adhoc.PUBLIC_HOST}."), knocked.card.filed[0]
    _knocking(public)

    async def none(knocked: _Knocked) -> None:
        _Phones(_moto(rustdesk_id="555666777")).offer()
        answer = await knocked.connect("111222333")
        assert answer["refused"] and "no private ID server is set" in answer["said"] and 'relay "public"' in answer["said"], answer
        assert knocked.bridges == [] and knocked.card.filed == [] and "id-111222333" not in knocked.desks._adhoc
    _knocking(none, id_server=False)


def test_a_connect_with_a_password_asks_to_dial_through_our_id_server_by_default() -> None:
    import stat
    from rigdesk import adhoc, desks as desks_module
    from rigdesk.desks import ConnectAsk, IdServer, RigdeskSettings

    async def run() -> None:
        with tempfile.TemporaryDirectory() as state:
            fake = Path(state) / "bridge"
            fake.write_text('#!/bin/sh\necho "refused: Wrong Password"\nexit 3\n')
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            key = Path(state) / "hbbs.pub"
            key.write_text("C" * 43 + "=")
            settings = RigdeskSettings(pcs={}, bridge_bin=str(fake), id_server=IdServer(host="rd.example.com", key_file=str(key)))
            desks = Desks(SimpleNamespace(state_dir=Path(state), settings=lambda _shape: settings, report=lambda *_: None, forget=lambda *_: None, write_secret=_vault_writes()))  # type: ignore[arg-type]
            secrets_dir, answers = desks_module.SECRETS, adhoc.answers
            desks_module.SECRETS = Path(state) / "secrets"

            async def reached(_host: str, _port: int = 0) -> bool:
                return True
            adhoc.answers = reached  # type: ignore[assignment]
            try:
                for relay, words in (("private", "our ID server rd.example.com"), ("public", f"RustDesk's public server {adhoc.PUBLIC_HOST}")):
                    try:
                        await desks.connect("105517719", "hunter2-secret", "a1", "g", "n", "A", relay=relay)  # type: ignore[arg-type]
                    except ConnectAsk as asked:
                        assert asked.where == words, (relay, asked.where)
                    else:
                        raise AssertionError("a PC not ours was joined unasked")
            finally:
                desks_module.SECRETS, adhoc.answers = secrets_dir, answers
    asyncio.run(run())


def test_an_accept_whose_login_is_refused_ends_the_connect_request_and_one_whose_pc_is_unreached_leaves_it_open() -> None:
    import rigdesk
    from core.sdk.attention import ThenSpent
    from core.sdk.model import Refused
    from rigdesk.desks import NotLoggedIn

    async def run() -> None:
        dropped: list[str] = []
        failures: list[Exception] = [NotLoggedIn("105517719, reached through RustDesk's public server, refused the login: Wrong Password", "refused"),
                                     DeskRefused("105517719 could not be reached through RustDesk's public server: no PC with the ID has registered")]

        class Fake:
            def connect_dropped(self, ask: str) -> None:
                dropped.append(ask)

            async def connect_approved(self, *_args: object, **_kwargs: object) -> object:
                raise failures.pop(0)

        async def identity(_seat: SeatId) -> SimpleNamespace:
            return SimpleNamespace(agent="a1", label="A")

        async def closed(_seats: object) -> dict:
            return {}
        host = SimpleNamespace(live=lambda _kind: Fake(), roster=SimpleNamespace(identity=identity, closed=closed))
        asked = {"graph": "g", "node": "n", "op_id": "desk-1", "given": {"agent": "a1", "graph": "g", "id": "105517719", "ask": "desk-1"}, "choice": "accept"}
        try:
            await rigdesk._connect_confirmed(host, asked)  # type: ignore[arg-type]
        except ThenSpent as spent:
            assert "Wrong Password" in spent.rendered and dropped == ["desk-1"], (spent.rendered, dropped)
        else:
            raise AssertionError("a refused login did not end the request")
        try:
            await rigdesk._connect_confirmed(host, asked)  # type: ignore[arg-type]
        except ThenSpent:
            raise AssertionError("an unreached PC ended the request") from None
        except Refused as passing:
            assert "no PC with the ID has registered" in passing.rendered and dropped == ["desk-1"], (passing.rendered, dropped)

    asyncio.run(run())


def test_a_knock_or_invite_bridge_with_no_password_is_linked_with_no_password_file_and_a_password_one_keeps_its_file() -> None:
    from rigdesk import adhoc
    target = adhoc.target_of("1905242900")
    assert not isinstance(target, str)
    knock = Desks._adhoc_stock(adhoc.Route(("--peer", "dell.tailfae3b0.ts.net", "--login-id", target.id), "dell over the tailnet", "dell"), target, None)
    assert knock.peer == "dell.tailfae3b0.ts.net" and knock.password_file is None, knock
    by_id = Desks._adhoc_stock(adhoc.Route(("--id", target.id, "--id-server", "rs.example", "--key-file", "/k"), "our ID server"), target, None)
    assert by_id.id == target.id and by_id.password_file is None, by_id
    kept = Desks._adhoc_stock(adhoc.Route(("--peer", "100.81.214.29:21118", "--login-id", target.id), "phone"), target, "/p")
    assert kept.password_file == "/p", kept


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
