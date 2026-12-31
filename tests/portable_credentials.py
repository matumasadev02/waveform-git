"""Run manually against an extracted portable-git directory. No network login."""
import os
from pathlib import Path
import secrets
import sys
from unittest.mock import patch

from waveform_git import forgejo, portable
from waveform_git.native import Invalid


def check(directory):
    slot = secrets.token_hex(16)
    # Only touch one synthetic credential on an unused, reserved host.
    account = forgejo.Account(f"https://{slot}.invalid/group/repo.git", "test", slot)
    value = secrets.token_hex(18)
    with patch.object(portable, "root", return_value=directory.resolve(strict=True)):
        if os.name == "nt":
            path = os.pathsep.join([str(Path(os.environ["SystemRoot"]) / "System32"), os.environ["SystemRoot"]])
        else:
            path = "/usr/bin:/bin:/usr/sbin:/sbin"
        with patch.dict(os.environ, PATH=path):
            try:
                forgejo._credential(account, "store", token=value)
                assert forgejo._credential(account, "get") == value
            finally:
                forgejo._credential(account, "erase")
            try:
                forgejo._credential(account, "get")
            except Invalid:
                print("Bundled credential manager: store, get, erase OK")
            else:
                raise AssertionError("Test entry still accessible")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
