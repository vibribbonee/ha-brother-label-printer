"""A failed print says why in plain words."""
import errno

from custom_components.brother_label_printer import _why


def test_print_errors_are_plain():
    assert _why(TimeoutError()) == "it didn't answer. Is it on?"
    assert _why(ConnectionRefusedError()) == "it refused the connection. Check the port."
    assert _why(OSError(errno.EHOSTUNREACH, "No route to host")) == "it can't be reached. Is it on and connected?"
    assert _why(ValueError("Unsupported tape")) == "Unsupported tape"
