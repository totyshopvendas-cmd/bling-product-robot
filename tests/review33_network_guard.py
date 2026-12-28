"""Safety plugin: isolated review tests must never open network connections."""
import socket
import pytest

@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    original = socket.socket.connect
    def connect(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            raise AssertionError('Review33 forbids external network IO')
        return original(sock, address)
    monkeypatch.setattr(socket.socket, 'connect', connect)
    monkeypatch.setattr(socket.socket, 'connect_ex', connect)