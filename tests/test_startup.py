import socket

import pytest

from run import bind_listener


def test_listener_prevents_a_second_server_from_reusing_its_port():
    with socket.socket() as listener, socket.socket() as duplicate:
        bind_listener(listener, '127.0.0.1', 0)
        listener.listen()
        duplicate.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            duplicate.bind(listener.getsockname())
