from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from conftest import exists_cmd, fake_agent

from waker import daemon
from waker.daemon import make_server, stop_run
from waker.planner import PlanBundle, write_tasks


def _auth_headers(token: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


def _get(url: str, token: str | None = None) -> dict:
    request = urllib.request.Request(url, headers=_auth_headers(token))
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def _post(url: str, payload: dict, token: str | None = None) -> dict:
    headers = {"Content-Type": "application/json", **_auth_headers(token)}
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def test_daemon_starts_a_detached_run_and_reports_status(repo: Path, tasks):
    contract = repo / "tasks.yaml"
    write_tasks(contract, PlanBundle(tasks=tasks))

    server = make_server(repo, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    run_id = None
    try:
        assert _get(f"{base}/health")["ok"] is True

        record = _post(
            f"{base}/start",
            {
                "repo": str(repo),
                "tasks": str(contract),
                "test": exists_cmd("src/a.txt", "src/b.txt"),
                "agent": fake_agent("good"),
                "adapter": "generic",
                "max_kicks": 1,
            },
        )
        run_id = record["run_id"]
        assert record["pid"] > 0

        status: dict = {}
        deadline = time.time() + 120
        while time.time() < deadline:
            try:
                status = _get(
                    f"{base}/status?repo={urllib.parse.quote(str(repo))}&run={run_id}"
                )
            except OSError:
                status = {}
            if status.get("status") in {
                "DONE",
                "BREAKER",
                "BLOCKED",
                "SUSPECT_TEST",
                "aborted",
            }:
                break
            time.sleep(0.3)

        assert status.get("status") == "DONE", status
        assert status["tasks"]["T1"]["status"] == "done"
        assert status["tasks"]["T2"]["status"] == "done"
        assert status["report"]
    finally:
        if run_id:
            stop_run(repo, run_id)
        server.shutdown()
        server.server_close()


def test_serve_rejects_non_loopback_without_token(repo: Path):
    with pytest.raises(ValueError, match="loopback"):
        make_server(repo, host="0.0.0.0", port=0)


def test_serve_accepts_non_loopback_with_token(repo: Path):
    server = make_server(repo, host="0.0.0.0", port=0, token="secret")
    try:
        assert server.RequestHandlerClass.auth_token == "secret"
    finally:
        server.server_close()


def test_loopback_without_token_health_is_public(repo: Path):
    server = make_server(repo, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert _get(f"{base}/health")["ok"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_start_requires_token(repo: Path):
    server = make_server(repo, port=0, token="secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post(f"{base}/start", {"repo": str(repo)})
        assert exc.value.code == 401
    finally:
        server.shutdown()
        server.server_close()


def test_stop_requires_token(repo: Path):
    server = make_server(repo, port=0, token="secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post(f"{base}/stop", {"repo": str(repo)})
        assert exc.value.code == 401
    finally:
        server.shutdown()
        server.server_close()


def test_status_and_runs_require_token(repo: Path):
    server = make_server(repo, port=0, token="secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        for path in ("/status", "/runs"):
            with pytest.raises(urllib.error.HTTPError) as exc:
                _get(f"{base}{path}?repo={urllib.parse.quote(str(repo))}")
            assert exc.value.code == 401
    finally:
        server.shutdown()
        server.server_close()


def test_token_is_not_printed(monkeypatch, capsys):
    class FakeServer:
        server_address = ("127.0.0.1", 12345)

        class RequestHandlerClass:
            auth_token = "secret"

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(daemon, "make_server", lambda *args, **kwargs: FakeServer())
    daemon.serve(".", token="secret")
    output = capsys.readouterr()
    assert "secret" not in output.out
    assert "secret" not in output.err


def test_serve_parser_accepts_token():
    from waker.cli import build_parser

    args = build_parser().parse_args(
        ["serve", "--host", "0.0.0.0", "--token", "secret"]
    )
    assert args.token == "secret"


def test_cli_serve_rejects_non_loopback_without_token(repo: Path, capsys):
    from waker.cli import main

    code = main(["serve", "--repo", str(repo), "--host", "0.0.0.0"])
    assert code == 2
    assert "loopback" in capsys.readouterr().err


def test_stop_unknown_run_returns_false(tmp_path: Path):
    assert stop_run(tmp_path, "deadbeef") is False


def test_stop_marks_running_state_aborted(tmp_path: Path):
    from waker.state import RunPaths, RunState, write_json_atomic

    paths = RunPaths(tmp_path, "r1")
    paths.root.mkdir(parents=True)
    state = RunState(
        run_id="r1",
        repo=str(tmp_path),
        prompt="",
        agent_command="true",
        test_command=None,
        baseline_commit="",
        baseline_test_hash="",
        test_globs=[],
        started_at="now",
        tasks=[],
        session_id="ses",
        status="running",
    )
    state.save(paths.state)
    daemon_dir = tmp_path / ".waker" / "daemon"
    daemon_dir.mkdir(parents=True)
    write_json_atomic(daemon_dir / "r1.json", {"pid": 999999999})

    assert stop_run(tmp_path, "r1") is True
    assert RunState.load(paths.state).status == "aborted"
