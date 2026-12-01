"""Manual dogfood for the v2.3.1 phase-reporting fix.

Creates a throwaway git repo, runs a real two-phase Waker handoff with a local
fake agent (no credentials or network), and prints the status surfaces the
chatbox should quote:

    .venv\\Scripts\\python.exe scripts\\dogfood_phase_reporting.py --keep
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from waker.engine import Engine, EngineConfig  # noqa: E402
from waker.models import PhaseSpec, Task  # noqa: E402
from waker.state import RunPaths, RunState, read_json  # noqa: E402
from waker.ui import WakerViewModel, build_cyber_deck, phase_snapshot, render_markdown  # noqa: E402
from rich.console import Console  # noqa: E402


def _run(command: list[str], *, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _run(["git", "init", "-b", "main", str(repo)], cwd=ROOT)
    _run(["git", "-C", str(repo), "config", "user.name", "waker-dogfood"], cwd=ROOT)
    _run(["git", "-C", str(repo), "config", "user.email", "waker@local"], cwd=ROOT)
    (repo / ".gitignore").write_text(".waker/\n.fake_state.json\n", encoding="utf-8")
    (repo / "src").mkdir(exist_ok=True)
    _run(["git", "-C", str(repo), "add", "-A"], cwd=ROOT)
    _run(["git", "-C", str(repo), "commit", "-q", "-m", "dogfood init"], cwd=ROOT)


def _exists(path: str) -> str:
    command = [
        sys.executable,
        "-c",
        f"import os,sys; sys.exit(0 if os.path.exists({path!r}) else 1)",
    ]
    return subprocess.list2cmdline(command)


AGENT_SOURCE = '''\
import json
import pathlib
import sys
import time

repo = pathlib.Path(sys.argv[1]).resolve()
state_file = repo / ".fake_state.json"
state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {"turns": 0}
state["turns"] += 1
state_file.write_text(json.dumps(state), encoding="utf-8")
turn = state["turns"]

src = repo / "src"
src.mkdir(parents=True, exist_ok=True)
if turn == 1:
    (src / "a.txt").write_text("a", encoding="utf-8")
    print("P1 work finished; handing off to P2.")
else:
    (src / "b.txt").write_text("b", encoding="utf-8")
    print("P2 is running; this pause lets the chatbox inspect the handoff.", flush=True)
    time.sleep(8)
    print("P2 work finished.")
'''


def _agent_command(repo: Path) -> str:
    agent = repo / "dogfood_agent.py"
    agent.write_text(AGENT_SOURCE, encoding="utf-8")
    command = [sys.executable, str(agent), str(repo)]
    return subprocess.list2cmdline(command)


def _cli(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "waker", *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env=env,
    )


def _demo_tasks() -> list[Task]:
    return [
        Task(
            id="T1",
            desc="P1 handoff task",
            scope=["src/a.txt"],
            verify=_exists("src/a.txt"),
            phase="P1",
        ),
        Task(
            id="T2",
            desc="P2 pending task",
            scope=["src/b.txt"],
            verify=_exists("src/b.txt"),
            phase="P2",
        ),
    ]


def _demo_engine(repo: Path) -> Engine:
    return Engine(
        EngineConfig(
            repo=str(repo),
            tasks=_demo_tasks(),
            agent_command=_agent_command(repo),
            test_command=None,
            phases=[PhaseSpec("P1", "Core", "1h"), PhaseSpec("P2", "Docs", "2h")],
            max_kicks=3,
            turn_timeout=30.0,
            verify_timeout=30.0,
            freeze_probe=False,
        )
    )


def _wait_for_handoff(engine: Engine) -> RunState:
    deadline = time.time() + 20
    while time.time() < deadline:
        if engine.paths is not None and engine.paths.state.exists():
            live = RunState.load(engine.paths.state)
            if (
                live.status == "running"
                and live.phase_id == "P2"
                and live.phase_status == "running"
            ):
                return live
        time.sleep(0.05)
    raise RuntimeError("dogfood did not reach the P1 -> P2 handoff in time")


def _status_payload(repo: Path, run_id: str, env: dict[str, str]) -> dict:
    status = _cli(
        "status",
        "--repo",
        str(repo),
        "--run",
        run_id,
        "--format",
        "json",
        env=env,
    )
    if status.returncode != 0:
        raise RuntimeError(status.stderr)
    return json.loads(status.stdout)


def _print_live_state(
    repo: Path,
    state: RunState,
    ledger: dict,
    payload: dict,
    run_id: str,
    env: dict[str, str],
) -> None:
    print("PHASE HANDOFF DOGFOOD (live run)")
    print(f"repo: {repo}")
    print(f"run:  {run_id}")
    print(f"run_status: {state.status}")
    print(f"phase_id: {state.phase_id}")
    print(f"phase_status: {state.phase_status}")
    print(
        "phases: "
        + ", ".join(
            f"{phase['id']}={phase['status']}" for phase in payload["phases"]
        )
    )
    print()
    print(render_markdown(state, ledger))
    print()
    print("status --format json:")
    print(
        json.dumps(
            {"phase": payload["phase"], "phases": payload["phases"]},
            ensure_ascii=False,
            indent=2,
        )
    )
    print()
    view = WakerViewModel.from_paths(RunPaths(repo, run_id))
    console = Console(width=120, force_terminal=False)
    console.print(build_cyber_deck(view, compact=False, frame=0, fx=False))
    print()
    print("live UI commands:")
    print(f"  waker watch --repo {repo} --run {run_id}")
    print(f"  waker watch --repo {repo} --run {run_id} --window")
    print(f"  waker watch --repo {repo} --run {run_id} --mini")
    mini = _cli(
        "watch",
        "--repo",
        str(repo),
        "--run",
        run_id,
        "--mini",
        env=env,
    )
    if mini.returncode != 0:
        raise RuntimeError(mini.stderr)
    print(f"\nwatch --mini: {mini.stdout.strip()}")


def _finish_worker(
    worker: threading.Thread,
    errors: list[BaseException],
    paths,
) -> None:
    worker.join(timeout=30)
    if worker.is_alive():
        raise RuntimeError("dogfood engine did not finish in time")
    if errors:
        raise errors[0]
    final_state = RunState.load(paths.state)
    print(f"\nfinal diagnosis: {final_state.diagnosis}")
    print(f"final phases: {final_state.phase_statuses}")
    print(f"report: {paths.report}")
    print("\nWindow launcher is covered by test_open_watch_window_is_idempotent.")
    print("No token, secret, network, or real agent was used.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--keep",
        action="store_true",
        help="keep the temporary demo repo for inspection",
    )
    args = parser.parse_args()
    repo = Path(tempfile.mkdtemp(prefix="waker-phase-dogfood-"))
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    env["WAKER_UPDATE_CHECK"] = "0"

    try:
        _init_repo(repo)
        engine = _demo_engine(repo)
        errors: list[BaseException] = []

        def run_engine() -> None:
            try:
                engine.run()
            except BaseException as exc:  # noqa: BLE001 - report dogfood failure
                errors.append(exc)

        worker = threading.Thread(target=run_engine, name="waker-dogfood", daemon=True)
        worker.start()
        state = _wait_for_handoff(engine)
        assert engine.paths is not None
        paths = engine.paths
        ledger = read_json(paths.ledger)
        snapshot = phase_snapshot(state, ledger)
        assert state.phase_statuses == {"P1": "completed", "P2": "running"}
        assert snapshot is not None
        assert [phase["status"] for phase in snapshot["phases"]] == [
            "completed",
            "running",
        ]
        payload = _status_payload(repo, state.run_id, env)
        _print_live_state(repo, state, ledger, payload, state.run_id, env)
        _finish_worker(worker, errors, paths)
        return 0
    finally:
        if args.keep:
            print(f"\nkept demo repo: {repo}")
        else:
            shutil.rmtree(repo, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
