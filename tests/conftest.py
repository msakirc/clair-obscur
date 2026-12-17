"""Shared clair_obscur test fixtures."""
import pytest

from clair_obscur.server import ImageServer


@pytest.fixture(autouse=True)
def _port_is_free(monkeypatch):
    """Tests never read the machine's real listening sockets: a live ComfyUI
    on 8188 (KutAI generating while tests run) would otherwise be seen by
    start()'s port-reconcile and handed to _kill_own_pid. Tests that cover
    port-reconcile override this stub."""
    monkeypatch.setattr(ImageServer, "_port_listener_pid", lambda self: None)
