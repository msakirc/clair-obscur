# packages/clair_obscur/tests/test_port_reconcile.py
"""start() must own the port it health-probes.

Live 2026-12-11: a backend the lock no longer named kept 8188. Each later
start() launched a child that died on the port bind, while the health probe
got its answer from the untracked backend: "healthy" 45 ms after launch, with
the dead child's PID written to the lock. The untracked backend kept ~6.8 GB
VRAM and nothing could ever reap it."""
import types

import pytest

from clair_obscur.config import ClairObscurConfig
from clair_obscur.server import ImageServer


def _cfg(tmp_path, *, working_dir=""):
    exe = tmp_path / "fake_exe"; exe.write_text("x")
    return ClairObscurConfig(
        backend="comfyui", host="127.0.0.1", port=8188,
        base_url="http://127.0.0.1:8188",
        exe_path=str(exe), working_dir=working_dir,
        idle_release_seconds=60,
    )


def _wire(monkeypatch, s, *, listeners, ours, launches, killed):
    """listeners: successive _port_listener_pid() results (last one repeats)."""
    seq = list(listeners)

    def _listener(_self=None):
        return seq.pop(0) if len(seq) > 1 else seq[0]

    async def _fake_launch():
        launches.append(1)
        s._pid = 555

    async def _healthy(*_a):
        return True

    monkeypatch.setattr(s, "_port_listener_pid", _listener)
    monkeypatch.setattr(s, "_is_our_install", lambda pid: pid in ours)
    monkeypatch.setattr(s, "_kill_own_pid", lambda pid: killed.append(pid))
    monkeypatch.setattr(s, "_launch_process", _fake_launch)
    monkeypatch.setattr(s, "_health_probe", _healthy)
    monkeypatch.setattr(s, "_acquire_lock", lambda: None)
    monkeypatch.setattr(s, "_reconcile_orphan", lambda: None)
    monkeypatch.setattr(s, "_notify_nerd_herd_resident", lambda vram_mb=0: None)
    monkeypatch.setattr(s, "_arm_idle_backstop", lambda: None)
    s._health_poll_interval = 0.01


@pytest.mark.asyncio
async def test_untracked_own_backend_on_port_is_killed_before_launch(
        monkeypatch, tmp_path):
    s = ImageServer(_cfg(tmp_path))
    launches, killed = [], []
    _wire(monkeypatch, s, listeners=[9916, None], ours={9916},
          launches=launches, killed=killed)
    await s.start()
    assert killed == [9916]
    assert launches == [1]
    assert s.status()["resident"] is True


@pytest.mark.asyncio
async def test_foreign_port_holder_refuses_launch_and_is_not_touched(
        monkeypatch, tmp_path):
    s = ImageServer(_cfg(tmp_path))
    launches, killed = [], []
    _wire(monkeypatch, s, listeners=[4242], ours=set(),
          launches=launches, killed=killed)
    with pytest.raises(RuntimeError, match="4242"):
        await s.start()
    assert killed == []
    assert launches == []
    assert s.status()["resident"] is False


@pytest.mark.asyncio
async def test_port_still_held_after_kill_refuses_launch(monkeypatch, tmp_path):
    s = ImageServer(_cfg(tmp_path))
    launches, killed = [], []
    _wire(monkeypatch, s, listeners=[9916], ours={9916},
          launches=launches, killed=killed)
    with pytest.raises(RuntimeError, match="8188"):
        await s.start()
    assert killed == [9916]
    assert launches == []


@pytest.mark.asyncio
async def test_free_port_launches_without_killing(monkeypatch, tmp_path):
    s = ImageServer(_cfg(tmp_path))
    launches, killed = [], []
    _wire(monkeypatch, s, listeners=[None], ours=set(),
          launches=launches, killed=killed)
    await s.start()
    assert killed == []
    assert launches == [1]


# ── _is_our_install: identity for a PID we never wrote to the lock ───────

def _fake_psutil(monkeypatch, *, cmdline, cwd):
    import psutil

    class _P:
        def __init__(self, pid):
            self.pid = pid

        def cmdline(self):
            return cmdline

        def cwd(self):
            return cwd

    monkeypatch.setattr(psutil, "Process", _P)


def test_our_install_requires_the_configured_checkout_dir(monkeypatch, tmp_path):
    comfy = tmp_path / "ComfyUI"; comfy.mkdir()
    other = tmp_path / "SomeApp"; other.mkdir()
    s = ImageServer(_cfg(tmp_path, working_dir=str(comfy)))
    cmd = ["python.exe", "-u", "main.py", "--listen", "127.0.0.1", "--port", "8188"]

    _fake_psutil(monkeypatch, cmdline=cmd, cwd=str(comfy))
    assert s._is_our_install(9916) is True

    # Same cmdline, different checkout: someone else's main.py on our port.
    _fake_psutil(monkeypatch, cmdline=cmd, cwd=str(other))
    assert s._is_our_install(9916) is False


def test_our_install_rejects_non_backend_cmdline(monkeypatch, tmp_path):
    comfy = tmp_path / "ComfyUI"; comfy.mkdir()
    s = ImageServer(_cfg(tmp_path, working_dir=str(comfy)))
    _fake_psutil(monkeypatch, cmdline=["llama-server.exe", "--port", "8188"],
                 cwd=str(comfy))
    assert s._is_our_install(1234) is False


def test_our_install_unknown_process_is_not_ours(monkeypatch, tmp_path):
    import psutil

    def _gone(pid):
        raise psutil.NoSuchProcess(pid)

    monkeypatch.setattr(psutil, "Process", _gone)
    s = ImageServer(_cfg(tmp_path, working_dir=str(tmp_path)))
    assert s._is_our_install(1) is False


def test_port_listener_pid_reads_listen_socket_on_our_port(monkeypatch, tmp_path):
    import psutil
    # The autouse conftest stub replaces the method; restore the real one.
    monkeypatch.undo()
    conns = [
        types.SimpleNamespace(status=psutil.CONN_ESTABLISHED,
                              laddr=types.SimpleNamespace(port=8188), pid=11),
        types.SimpleNamespace(status=psutil.CONN_LISTEN,
                              laddr=types.SimpleNamespace(port=9000), pid=22),
        types.SimpleNamespace(status=psutil.CONN_LISTEN,
                              laddr=types.SimpleNamespace(port=8188), pid=33),
    ]
    monkeypatch.setattr(psutil, "net_connections", lambda kind="tcp": conns)
    s = ImageServer(_cfg(tmp_path))
    assert s._port_listener_pid() == 33

    monkeypatch.setattr(psutil, "net_connections", lambda kind="tcp": conns[:2])
    assert s._port_listener_pid() is None


def test_port_listener_pid_finds_a_real_listening_socket(monkeypatch, tmp_path):
    """Real socket table, no admin: the lookup must see our own listener."""
    import os
    import socket
    monkeypatch.undo()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        exe = tmp_path / "fake_exe"; exe.write_text("x")
        s = ImageServer(ClairObscurConfig(
            backend="comfyui", host="127.0.0.1", port=port,
            base_url=f"http://127.0.0.1:{port}", exe_path=str(exe),
            idle_release_seconds=60,
        ))
        assert s._port_listener_pid() == os.getpid()
    finally:
        sock.close()
