"""Ordinary test runs must never read or modify the developer's OS credential vault."""
import os

import pytest


@pytest.fixture(scope="session", autouse=True)
def isolated_nyx_profile(tmp_path_factory):
    """Keep logs, databases and settings in pytest storage, including in child CLIs."""
    from nyx_ai_translator.credentials import PROVIDER_ENV

    root = tmp_path_factory.mktemp("nyx-profile")
    with pytest.MonkeyPatch.context() as patch:
        for name in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                     "XDG_CACHE_HOME", "HOME", "USERPROFILE"):
            folder = root / name
            folder.mkdir()
            patch.setenv(name, str(folder))
        for name in tuple(os.environ):
            if name in PROVIDER_ENV or name.startswith("NYX_") or name.endswith(("_API_KEY", "_API_TOKEN")):
                patch.delenv(name)
        yield


def pytest_configure(config):
    name = "PYTHON_KEYRING_BACKEND"
    previous = os.environ.get(name)
    os.environ[name] = "keyring.backends.fail.Keyring"
    def restore():
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous
    config.add_cleanup(restore)
