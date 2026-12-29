import asyncio

from app.agent import trim_context
from app.llm import LLMError

from conftest import tool_call, wait_idle


def types(manager, sid):
    return [e["type"] for e in manager.store.events_after(sid)]


async def test_runs_tools_then_answers(make_manager):
    manager = make_manager(
        [
            tool_call("update_plan", steps=[{"title": "Write file", "status": "in_progress"}]),
            tool_call("write_file", path="hello.txt", content="hi\n"),
            tool_call("shell", command="cat hello.txt"),
            {"role": "assistant", "content": "Created hello.txt."},
        ]
    )
    session = manager.create_session("make a file")
    await wait_idle(manager, session["id"])

    events = manager.store.events_after(session["id"])
    assert manager.store.get_session(session["id"])["status"] == "waiting"
    assert [e["data"]["steps"] for e in events if e["type"] == "plan"] == [
        [{"title": "Write file", "status": "in_progress"}]
    ]
    shell_result = [e["data"] for e in events if e["type"] == "tool_result" and e["data"]["name"] == "shell"][0]
    assert shell_result["ok"] and "hi" in shell_result["output"] and shell_result["exit_code"] == 0
    assert events[-2]["type"] == "assistant_message" and events[-2]["data"]["text"] == "Created hello.txt."
    # every tool call sent back to the model has a matching result
    last = manager.test_llm.calls[-1]
    assert [m["role"] for m in last] == [
        "system", "user", "assistant", "tool", "assistant", "tool", "assistant", "tool",
    ]


async def test_failed_command_is_reported_to_the_model(make_manager):
    manager = make_manager([tool_call("shell", command="exit 3"), {"role": "assistant", "content": "It failed."}])
    session = manager.create_session("run it")
    await wait_idle(manager, session["id"])
    result = [e["data"] for e in manager.store.events_after(session["id"]) if e["type"] == "tool_result"][0]
    assert result["ok"] is False and result["exit_code"] == 3
    assert "exit code: 3" in manager.test_llm.calls[-1][-1]["content"]


async def test_bad_tool_arguments_do_not_crash(make_manager):
    bad = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": "a", "type": "function", "function": {"name": "shell", "arguments": "{not json"}},
            {"id": "b", "type": "function", "function": {"name": "nope", "arguments": "{}"}},
            {"id": "c", "type": "function", "function": {"name": "shell", "arguments": "{}"}},
        ],
    }
    manager = make_manager([bad, {"role": "assistant", "content": "ok"}])
    session = manager.create_session("x")
    await wait_idle(manager, session["id"])
    results = [e["data"] for e in manager.store.events_after(session["id"]) if e["type"] == "tool_result"]
    assert [r["ok"] for r in results] == [False, False, False]
    assert "not valid JSON" in results[0]["output"]
    assert "Unknown tool" in results[1]["output"]
    assert "Bad arguments" in results[2]["output"]
    assert manager.store.get_session(session["id"])["status"] == "waiting"


async def test_edit_file_requires_a_unique_match(make_manager):
    manager = make_manager(
        [
            tool_call("write_file", path="a.py", content="x = 1\ny = 1\n"),
            tool_call("edit_file", path="a.py", old_text="= 1", new_text="= 2"),
            tool_call("edit_file", path="a.py", old_text="x = 1", new_text="x = 2"),
            tool_call("read_file", path="a.py"),
            tool_call("read_file", path="missing.py"),
            {"role": "assistant", "content": "ok"},
        ]
    )
    session = manager.create_session("edit")
    await wait_idle(manager, session["id"])
    results = [e["data"] for e in manager.store.events_after(session["id"]) if e["type"] == "tool_result"]
    assert [r["ok"] for r in results] == [True, False, True, True, False]
    assert "appears 2 times" in results[1]["output"]
    assert "x = 2" in results[3]["output"] and "y = 1" in results[3]["output"]


async def test_step_limit_stops_the_loop(make_manager):
    manager = make_manager([tool_call("shell", command="true", call_id=f"c{i}") for i in range(20)])
    session = manager.create_session("loop")
    await wait_idle(manager, session["id"])
    assert len(manager.test_llm.calls) == 8
    events = manager.store.events_after(session["id"])
    assert "stopped after 8 steps" in events[-2]["data"]["text"]


async def test_llm_failure_sets_error_and_follow_up_recovers(make_manager):
    manager = make_manager([LLMError("boom"), {"role": "assistant", "content": "back"}])
    session = manager.create_session("x")
    await wait_idle(manager, session["id"])
    assert manager.store.get_session(session["id"])["status"] == "error"
    assert [e["data"]["message"] for e in manager.store.events_after(session["id"]) if e["type"] == "error"] == ["boom"]

    manager.send_message(session["id"], "try again")
    await wait_idle(manager, session["id"])
    assert manager.store.get_session(session["id"])["status"] == "waiting"
    assert [m["content"] for m in manager.test_llm.calls[-1] if m["role"] == "user"] == ["x", "try again"]


async def test_stop_mid_tool_keeps_transcript_valid(make_manager):
    manager = make_manager([{"role": "assistant", "content": "resumed"}])
    manager.test_llm.gate = asyncio.Event()
    session = manager.create_session("x")
    runner = manager.runners[session["id"]]
    await asyncio.sleep(0.05)
    await manager.stop(session["id"])
    manager.test_llm.gate.set()
    # a stop can land after the assistant's tool call was recorded but before its result
    runner.messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "x"},
        tool_call("shell", command="sleep 5"),
    ]
    assert manager.store.get_session(session["id"])["status"] == "stopped"

    manager.send_message(session["id"], "continue")
    await wait_idle(manager, session["id"])
    sent = manager.test_llm.calls[-1]
    roles = [m["role"] for m in sent]
    assert roles[:5] == ["system", "user", "assistant", "tool", "user"]
    assert sent[3]["content"] == "Interrupted by the user."
    interrupted = [e["data"] for e in manager.store.events_after(session["id"]) if e["type"] == "tool_result"]
    assert interrupted == [{"id": "c1", "name": "shell", "ok": False, "output": "Interrupted."}]


async def test_message_sent_while_running_is_picked_up(make_manager):
    manager = make_manager([{"role": "assistant", "content": "first"}, {"role": "assistant", "content": "second"}])
    manager.test_llm.gate = asyncio.Event()
    session = manager.create_session("one")
    await asyncio.sleep(0.05)
    manager.send_message(session["id"], "two")
    manager.test_llm.gate.set()
    await wait_idle(manager, session["id"])
    assert len(manager.test_llm.calls) == 2
    assert [m["content"] for m in manager.test_llm.calls[1] if m["role"] == "user"] == ["one", "two"]


async def test_interrupted_sessions_are_marked_stopped_on_restart(make_manager):
    manager = make_manager([])
    session = manager.store.create_session("t", None)
    manager.store.set_status(session["id"], "running")
    from app.agent import AgentManager

    AgentManager(manager.settings, manager.store, manager.llm, manager.github, manager.sandbox_factory)
    assert manager.store.get_session(session["id"])["status"] == "stopped"


def test_trim_context_shortens_old_tool_output_only():
    messages = [{"role": "system", "content": "s"}]
    for i in range(10):
        messages.append({"role": "tool", "tool_call_id": str(i), "content": "x" * 1000})
    trimmed = trim_context(messages, budget=5000)
    assert len(trimmed) == len(messages)
    assert trimmed[1]["content"].endswith("[older output removed to save space]")
    assert all(len(m["content"]) == 1000 for m in trimmed[-6:])
    assert messages[1]["content"] == "x" * 1000
