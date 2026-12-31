"""The loopback HTTP endpoint of team mode (http.py), and what it may write to the game."""

from __future__ import annotations

import json
import re

import pytest
from starlette.testclient import TestClient

from factorio_mcp import multi as M
from factorio_mcp.http import HOST, MAX_BODY_BYTES, build_http_app
from factorio_mcp.multi import MultiConfig, MultiServer, ServerCfg

from test_multi import FakeApp, FakeRcon, call


@pytest.fixture
def live(tmp_path, monkeypatch):
    """The live-game configuration: no idle pause, no mod settings, and a paused.json left by another world."""
    real_build = M.build_app
    monkeypatch.setattr(M, "build_app", lambda cfg: real_build(cfg) if cfg.character == "template" else FakeApp(cfg))
    (tmp_path / "paused.json").write_text('{"live": true}')
    s = MultiServer(MultiConfig(servers={"live": ServerCfg("live", "127.0.0.1", 27401, "pw")}, default_server="live",
                                state_dir=tmp_path))
    s.servers["live"].rcon = FakeRcon()
    return s


@pytest.fixture
def client(live):
    return TestClient(build_http_app(live))


def test_listens_on_the_loopback_only():
    assert HOST == "127.0.0.1"


def test_answers_messages_batches_and_notifications(client):
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    r = client.post("/mcp", json=ping)
    assert r.status_code == 200 and r.json() == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert [x["id"] for x in client.post("/mcp", json=[ping, {**ping, "id": 2}]).json()] == [1, 2]
    r = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r.status_code == 202 and r.content == b""


def test_refuses_what_is_not_a_json_rpc_post(client):
    js = {"content-type": "application/json"}
    assert client.get("/mcp").status_code == 405
    assert client.post("/other", json={}).status_code == 404
    assert client.post("/mcp", json={"id": 1}, headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post("/mcp", content="{}", headers={"content-type": "text/plain"}).status_code == 415
    assert client.post("/mcp", content="nonsense", headers=js).status_code == 400
    assert client.post("/mcp", content="[]", headers=js).status_code == 400
    assert client.post("/mcp", content="[1]", headers=js).status_code == 400
    assert client.post("/mcp", content=b" " * (MAX_BODY_BYTES + 1), headers=js).status_code == 413


async def test_a_live_game_is_never_paused_resumed_or_sped_up(live, monkeypatch):
    st = live.servers["live"]
    assert not st.paused_by_us  # the stale paused.json is ignored
    for paused in (False, True):  # also when someone else paused it
        st.rcon.probe["paused"] = paused
        for players in (0, 1, 0):
            st.rcon.probe["players"] = players
            st.last_activity -= 10**6
            await live.admin_once()
        for tool in ("team_status", "game_chat", "play_guide"):
            await call(live, tool)
        await call(live, "walk_to", character="a", x=1, y=1)
    await live.close()
    assert st.rcon.probe["paused"] is True  # as the other side left it
    written = [c for c in st.rcon.commands if re.search(r"(tick_paused|speed)\s*=(?!=)|server_save|set_settings", c)
               and c != M.STATUS_LUA]
    assert written == []
    assert not re.search(r"game\.(tick_paused|speed)\s*=(?!=)|server_save", M.STATUS_LUA + M.PAUSE_PROBE + M.CHAT_LUA)


async def test_reads_never_bind_a_character(live):
    FakeApp.made = []
    await live.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    await live.list_tools()
    for tool in ("team_status", "game_chat", "play_guide", "team_board"):
        await call(live, tool)
    assert FakeApp.made == [] and live.sessions == {}
    assert not any('"bind"' in c for c in live.servers["live"].rcon.commands)


async def test_game_chat_is_oldest_first_and_validates_its_arguments(live):
    sent = []

    async def chat(cmd):
        sent.append(cmd)
        return json.dumps({"tick": 7200, "last_id": 9, "messages": [
            {"id": 9, "tick": 7200, "from": "human", "text": 'hi "é"'}, {"id": 8, "tick": 3600, "from": "server", "text": "x"}]})

    live.servers["live"].exec = chat
    text, err = await call(live, "game_chat", since_id=7, limit=5)
    got = json.loads(text)
    assert not err and got["last_id"] == 9
    assert [(m["id"], m["minutes_ago"]) for m in got["messages"]] == [(8, 1.0), (9, 0.0)]
    assert "since,limit=7,5 " in sent[0] and "\n" not in sent[0]
    for bad in ({"limit": 0}, {"limit": 201}, {"since_id": -1}, {"since_id": "1 game.speed=9"}, {"limit": True}):
        assert (await call(live, "game_chat", **bad))[1], bad
    assert len(sent) == 1  # nothing invalid reaches the game


async def test_game_chat_with_no_messages(live):
    async def chat(_):
        return '{"tick":5,"last_id":0,"messages":{}}'

    live.servers["live"].exec = chat
    assert json.loads((await call(live, "game_chat"))[0])["messages"] == []


async def test_game_chat_is_annotated_read_only(live):
    tool = next(t for t in await live.list_tools() if t["name"] == "game_chat")
    assert tool["annotations"] == M.READ_ONLY_ANNOTATIONS
