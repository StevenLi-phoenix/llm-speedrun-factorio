"""Team mode (multi.py): one MCP endpoint, many characters, many game servers.

Game apps are replaced by fakes (no RCON); the admin RCON connection per
server is a scripted fake."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from factorio_mcp import multi as M
from factorio_mcp.multi import MultiConfig, MultiServer, ServerCfg


class FakeResult:
    def __init__(self, text, is_error=False):
        self.content = [type("T", (), {"text": text})()]
        self.is_error = is_error


class FakeGame:
    def __init__(self, cfg):
        self.cfg = cfg
        self.bound = 0
        self.closed = False

    async def bridge(self):
        self.bound += 1

    async def heartbeat_loop(self):
        return None

    async def close(self):
        self.closed = True


class FakeApp:
    made: list["FakeApp"] = []

    def __init__(self, cfg):
        self.cfg = cfg
        self._game = FakeGame(cfg)
        self.calls = []
        FakeApp.made.append(self)

    async def call_tool(self, name, args):
        self.calls.append((name, dict(args)))
        if name == "mine" and args.get("count") == 666:
            raise M.ToolError("mine: nothing to mine there")
        return FakeResult(f"{self.cfg.character}@{self.cfg.port} did {name}")


class FakeRcon:
    """Answers console commands by substring; records every command."""

    def __init__(self, probe=None):
        self.commands: list[str] = []
        self.probe = probe or {"tick": 100, "paused": False, "players": 0}

    async def exec(self, cmd):
        self.commands.append(cmd)
        if "connected_players})" in cmd:
            return json.dumps(self.probe)
        if "game.tick_paused = true" in cmd:
            self.probe["paused"] = True
            return ""
        if "game.tick_paused = false" in cmd:
            self.probe["paused"] = False
            return ""
        if '"set_settings"' in cmd:
            return json.dumps({"ok": True, "data": {"changed": ["factorio-mcp-archive-minutes"], "ignored": []}})
        return "{}"

    def close(self):
        pass


@pytest.fixture
def server(tmp_path, monkeypatch):
    real_build = M.build_app
    FakeApp.made = []

    def fake_build(cfg):
        if cfg.character == "template":  # the tool list comes from the real app
            return real_build(cfg)
        return FakeApp(cfg)

    monkeypatch.setattr(M, "build_app", fake_build)
    cfg = MultiConfig(
        servers={
            "mini": ServerCfg("mini", "127.0.0.1", 27015, "pw", label="always on", idle_pause_minutes=15,
                              mod_settings={"factorio-mcp-archive-minutes": 0}),
            "host": ServerCfg("host", "100.64.0.9", 27016, "pw2", label="hosted"),
        },
        default_server="mini", max_characters=3, max_wait_s=90, state_dir=tmp_path,
    )
    s = MultiServer(cfg)
    for st in s.servers.values():
        st.rcon = FakeRcon()
    return s


async def call(s, name, **args):
    r = await s.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    res = r["result"]
    return res["content"][0]["text"], bool(res.get("isError"))


async def test_initialize_echoes_supported_protocol_and_carries_the_guide(server):
    r = await server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    assert r["result"]["protocolVersion"] == "2025-03-26"
    assert "character" in r["result"]["instructions"]
    r = await server.handle({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}})
    assert r["result"]["protocolVersion"] == M.DEFAULT_PROTOCOL


async def test_notifications_get_no_answer_and_unknown_methods_do(server):
    assert await server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    r = await server.handle({"jsonrpc": "2.0", "id": 9, "method": "sampling/whatever"})
    assert r["error"]["code"] == -32601


async def test_every_game_tool_takes_character_and_server(server):
    tools = await server.list_tools()
    names = {t["name"] for t in tools}
    assert {"walk_to", "status", "say", "team_status", "team_board", "play_guide"} <= names
    for t in tools:
        assert "outputSchema" not in t
        if t["name"] in M.TEAM_TOOLS:
            continue
        props = t["inputSchema"]["properties"]
        assert list(props)[:2] == ["character", "server"], t["name"]
        assert t["inputSchema"]["required"][0] == "character"
        assert props["server"]["enum"] == ["mini", "host"]


async def test_wait_parameters_are_capped_in_the_schema(server):
    tools = {t["name"]: t for t in await server.list_tools()}
    walk = tools["walk_to"]["inputSchema"]["properties"]["wait_s"]
    nums = [s for s in walk.get("anyOf", [walk]) if s.get("type") == "number"]
    assert nums and all(s["maximum"] <= 90 for s in nums)
    assert tools["job_wait"]["inputSchema"]["properties"]["timeout_s"]["maximum"] == 90


async def test_characters_get_their_own_apps_and_servers(server):
    t1, e1 = await call(server, "walk_to", character="astra-1", x=1, y=2)
    t2, e2 = await call(server, "walk_to", character="astra-2", x=3, y=4)
    t3, e3 = await call(server, "status", character="astra-1")
    t4, e4 = await call(server, "status", character="astra-1", server="host")
    assert not (e1 or e2 or e3 or e4)
    assert t1.startswith("astra-1@27015") and t2.startswith("astra-2@27015")
    assert t4.startswith("astra-1@27016")
    keys = sorted(server.sessions)
    assert keys == [("host", "astra-1"), ("mini", "astra-1"), ("mini", "astra-2")]
    a1 = server.sessions[("mini", "astra-1")].app
    assert a1.calls == [("walk_to", {"x": 1, "y": 2}), ("status", {})]  # character/server are stripped
    assert a1.cfg.takeover and a1._game.bound == 1
    host = server.sessions[("host", "astra-1")].app
    assert host.cfg.host == "100.64.0.9" and host.cfg.password == "pw2"


async def test_character_is_required_and_validated(server):
    for bad in (None, "", "-x", "a b", "x" * 25, 7):
        args = {} if bad is None else {"character": bad}
        text, err = await call(server, "look_around", **args)
        assert err and "character is required" in text
    assert server.sessions == {}


async def test_unknown_server_and_tool(server):
    text, err = await call(server, "status", character="a", server="moon")
    assert err and "unknown server" in text
    text, err = await call(server, "no_such_tool", character="a")
    assert err and "unknown tool" in text


async def test_tool_errors_come_back_as_is_error(server):
    text, err = await call(server, "mine", character="a", count=666)
    assert err and "nothing to mine" in text


async def test_waits_are_clamped(server):
    text, err = await call(server, "walk_to", character="a", x=0, y=0, wait_s=600)
    assert not err and text.startswith("(wait capped at 90 s")
    assert server.sessions[("mini", "a")].app.calls[-1] == ("walk_to", {"x": 0, "y": 0, "wait_s": 90})
    await call(server, "wait_until", character="a", seconds=10, timeout_s=3000)  # a job's own limit: untouched
    assert server.sessions[("mini", "a")].app.calls[-1][1]["timeout_s"] == 3000
    await call(server, "job_wait", character="a", job_id=1, timeout_s=3000)
    assert server.sessions[("mini", "a")].app.calls[-1][1]["timeout_s"] == 90


async def test_character_cap(server):
    for c in ("a", "b", "c"):
        assert not (await call(server, "status", character=c))[1]
    text, err = await call(server, "status", character="d")
    assert err and "3 characters are active" in text and "a@mini" in text
    assert not (await call(server, "status", character="b"))[1]  # an active one still works


async def test_idle_characters_are_released(server):
    await call(server, "status", character="a")
    sess = server.sessions[("mini", "a")]
    sess.last_used = time.monotonic() - 31 * 60
    await server.admin_once()
    assert server.sessions == {} and sess.app._game.closed


async def test_mod_settings_are_applied_once_before_the_first_character(server):
    rcon = server.servers["mini"].rcon
    await call(server, "status", character="a")
    await call(server, "status", character="b")
    sets = [c for c in rcon.commands if '"set_settings"' in c]
    assert len(sets) == 1 and 'factorio-mcp-archive-minutes\\":0' in sets[0]
    assert not [c for c in server.servers["host"].rcon.commands if "set_settings" in c]  # host has none


async def test_idle_game_is_paused_and_the_next_call_resumes_it(server):
    st = server.servers["mini"]
    st.last_activity = time.monotonic() - 16 * 60
    await server.admin_once()
    assert st.paused_by_us and st.rcon.probe["paused"]
    assert json.loads((server.cfg.state_dir / "paused.json").read_text())["mini"] is True
    assert not server.servers["host"].paused_by_us  # idle_pause_minutes 0: never paused
    await call(server, "status", character="a")
    assert not st.paused_by_us and not st.rcon.probe["paused"]
    resume = st.rcon.commands.index("/silent-command game.tick_paused = false")
    assert resume < len(st.rcon.commands)


async def test_no_pause_while_humans_are_online_and_a_join_resumes(server):
    st = server.servers["mini"]
    st.last_activity = time.monotonic() - 60 * 60
    st.rcon.probe["players"] = 1
    await server.admin_once()
    assert not st.paused_by_us
    st.rcon.probe["players"] = 0
    await server.admin_once()
    assert st.paused_by_us
    st.rcon.probe["players"] = 1  # a human joined the paused game
    await server.admin_once()
    assert not st.paused_by_us and not st.rcon.probe["paused"]


async def test_a_pause_by_someone_else_is_left_alone(server):
    st = server.servers["mini"]
    st.rcon.probe["paused"] = True  # paused by a human / another tool
    st.last_activity = time.monotonic() - 60 * 60
    await server.admin_once()
    await call(server, "status", character="a")
    assert "/silent-command game.tick_paused = false" not in st.rcon.commands


async def test_team_board_append_write_and_version_check(server):
    text, err = await call(server, "team_board", action="append", text="iron  at (40,-20)", character="astra-1")
    assert not err
    board = json.loads((await call(server, "team_board"))[0])
    assert board["text"].endswith("astra-1] iron at (40,-20)\n")
    text, err = await call(server, "team_board", action="write", text="new plan", version="stale")
    assert err and "changed since your read" in text
    text, err = await call(server, "team_board", action="write", text="new plan", version=board["version"])
    assert not err and json.loads((await call(server, "team_board"))[0])["text"] == "new plan\n"
    text, err = await call(server, "team_board", action="append", text="x" * (M.BOARD_MAX_CHARS + 1))
    assert err and "max" in text
    host = json.loads((await call(server, "team_board", server="host"))[0])
    assert host["text"] == ""  # one board per game


async def test_team_status_offline_still_shows_the_board(server):
    class Down(FakeRcon):
        async def exec(self, cmd):
            raise M.RconError("cannot connect")

    server.servers["host"].rcon = Down()
    await call(server, "team_board", server="host", action="append", text="waiting for the owner to host")
    text, err = await call(server, "team_status", server="host")
    assert not err and "OFFLINE" in text and "waiting for the owner" in text
    assert "owner's rules" not in text
    server.servers["host"].cfg.rules = "Tear down and rebuild freely."
    text, err = await call(server, "team_status", server="host")
    assert "owner's rules: Tear down and rebuild freely." in text


def test_load_config_reads_passwords_from_env_and_files(tmp_path, monkeypatch):
    pw = tmp_path / "pw"
    pw.write_text("secret2\n")
    monkeypatch.setenv("RCON_PW", "secret1")
    path = tmp_path / "c.json"
    path.write_text(json.dumps({
        "default_server": "host", "max_wait_s": 60, "state_dir": str(tmp_path / "st"),
        "servers": {"mini": {"port": 27015, "password_env": "RCON_PW", "idle_pause_minutes": 15},
                    "host": {"host": "10.0.0.2", "password_file": str(pw)}},
    }))
    cfg, raw = M.load_config(path)
    assert cfg.default_server == "host" and cfg.max_wait_s == 60
    assert cfg.servers["mini"].password == "secret1" and cfg.servers["host"].password == "secret2"
    path.write_text(json.dumps({"servers": {"bad name": {}}}))
    with pytest.raises(ValueError):
        M.load_config(path)
    path.write_text(json.dumps({"servers": {"a": {"mod_settings": {"factorio-mcp-x": [1]}}}}))
    with pytest.raises(ValueError):
        M.load_config(path)


def test_owner_rules_reach_guide_and_status(tmp_path, monkeypatch):
    monkeypatch.setenv("PW", "x")
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"servers": {
        "mini": {"password_env": "PW", "rules": "Rebuild freely; keep it modular."},
        "other": {"password_env": "PW"}}}))
    cfg, _ = M.load_config(path)
    assert cfg.servers["mini"].rules == "Rebuild freely; keep it modular."
    guide = M.guide_text(cfg)
    assert "## The owner's rules" in guide and '- "mini": Rebuild freely; keep it modular.' in guide
    assert '"other":' not in guide.split("## The owner's rules")[1].split("##")[0]
    cfg.servers["mini"].rules = ""
    assert "## The owner's rules" not in M.guide_text(cfg)


async def test_failed_tool_log_carries_error_and_args(server, caplog):
    import logging
    with caplog.at_level(logging.INFO, logger="factorio_mcp.multi"):
        text, err = await call(server, "status", character="bad name!")
    assert err
    entries = [json.loads(r.getMessage()) for r in caplog.records if '"evt": "tool"' in r.getMessage()]
    assert entries and entries[-1]["ok"] is False and "character is required" in entries[-1]["error"]
    assert entries[-1]["args"] == "{}"


async def test_full_board_moves_oldest_signed_lines_to_the_archive(server):
    plan = "PLAN: keep this head\n"
    _, err = await call(server, "team_board", action="write", text=plan)
    assert not err
    for i in range(40):
        _, err = await call(server, "team_board", action="append", text=f"note {i:02d} " + "y" * 500, character="nyx-a")
        assert not err
    board = json.loads((await call(server, "team_board"))[0])["text"]
    assert len(board) <= M.BOARD_MAX_CHARS
    assert board.startswith(plan) and "note 39 " in board and "note 00 " not in board
    arch = json.loads((await call(server, "team_board", action="read_archive"))[0])
    assert arch["text"].startswith("- [") and "note 00 " in arch["text"] and arch["total_chars"] > 0
    # the reply says what moved
    text, err = await call(server, "team_board", action="append", text="z" * 900, character="nyx-a")
    assert not err and "moved to the archive" in text
    # a lead's rewrite keeps the lines as "- [HH:MMZ who]" (no date): they are archived the same way
    rewritten = "PLAN v2\n" + "".join(f"- [10:{i:02d}Z nyx-b] old {i:02d} " + "w" * 400 + "\n" for i in range(36))
    _, err = await call(server, "team_board", action="write", text=rewritten,
                        version=json.loads((await call(server, "team_board"))[0])["version"])
    assert not err
    text, err = await call(server, "team_board", action="append", text="fresh " + "v" * 900, character="nyx-a")
    assert not err and "moved to the archive" in text
    board = json.loads((await call(server, "team_board"))[0])["text"]
    assert board.startswith("PLAN v2\n") and "fresh " in board and "old 00 " not in board
    # a plan alone over the limit is still refused
    text, err = await call(server, "team_board", action="write", text="p" * (M.BOARD_MAX_CHARS + 5),
                           version=json.loads((await call(server, "team_board"))[0])["version"])
    assert err and "max" in text


async def test_game_tool_schemas_forbid_unknown_arguments(server):
    tools = {t["name"]: t for t in await server.list_tools()}
    assert tools["status"]["inputSchema"]["additionalProperties"] is False


async def test_team_status_flags_infinite_only_research_and_stale_characters(server):
    class Live(FakeRcon):
        status = {"tick": 600, "paused": False, "players": [], "research": "steel-plate-productivity",
                  "research_progress": 11, "research_queue": ["steel-plate-productivity"], "techs_done": 181,
                  "techs_total": 320, "rockets_launched": 44, "infinite_only": True, "finite_available": 12,
                  "finite_ready": 9, "finite_ready_names": ["research-speed-6", "turbo-transport-belt"]}

        async def exec(self, cmd):
            if "finite_available" in cmd:
                return json.dumps(self.status)
            if '"ping"' in cmd:
                return json.dumps({"ok": True, "data": {"factorio_version": "2.1.25", "mod_version": "0.3.17",
                                                        "characters": [{"name": "nyx-mall", "idle_s": 1725},
                                                                       {"name": "nyx-power", "idle_s": 3}]}})
            return await super().exec(cmd)

    server.servers["mini"].rcon = Live()
    text, err = await call(server, "team_status")
    assert not err
    assert ("! only infinite technologies are queued while 9 finite ones are researchable now (prerequisites done, "
            "every science pack they need has been made by your force): research-speed-6, turbo-transport-belt, ...") in text
    assert "nyx-mall: idle 1725s — no call for 28 min; is its agent still running?" in text
    assert "nyx-power: idle 3s" in text and "nyx-power: idle 3s —" not in text
    # the agent's own silence counts, not the character's: a busy character (low idle_s) whose agent stopped
    import types
    server.sessions[("mini", "nyx-power")] = types.SimpleNamespace(
        last_used=time.monotonic() - 1259, last_tool="inspect_entity", calls=6)
    text, _ = await call(server, "team_status")
    assert "nyx-power: idle 3s, last tool inspect_entity 1259s ago, 6 calls — no call for 20 min" in text
    del server.sessions[("mini", "nyx-power")]
    Live.status = {**Live.status, "infinite_only": False}
    text, _ = await call(server, "team_status")
    assert "only infinite" not in text


async def test_every_tool_is_annotated_for_clients_that_gate_writes(server):
    tools = {t["name"]: t for t in await server.list_tools()}
    for name, t in tools.items():
        a = t.get("annotations")
        assert a and set(a) >= {"readOnlyHint", "destructiveHint", "openWorldHint"}, name
        assert a["openWorldHint"] is False, name
        assert not (a["readOnlyHint"] and a["destructiveHint"]), name
    assert tools["team_status"]["annotations"]["readOnlyHint"] is True
    assert tools["scan_area"]["annotations"]["readOnlyHint"] is True
    assert tools["insert_items"]["annotations"] == {"readOnlyHint": False, "destructiveHint": False,
                                                    "idempotentHint": False, "openWorldHint": False}
    assert tools["deconstruct"]["annotations"]["destructiveHint"] is True
    from factorio_mcp.tools import READ_ONLY_TOOLS, DESTRUCTIVE_TOOLS
    assert READ_ONLY_TOOLS | DESTRUCTIVE_TOOLS <= set(tools), "annotation sets name only real tools"
