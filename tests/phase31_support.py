"""Offline checks shared by Phase 31 tests. No global or autouse patches."""

from contextlib import ExitStack, contextmanager
from hashlib import sha256
import http.client
from multiprocessing.process import BaseProcess
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
from time import monotonic

import pytest

from nyx_ai_translator import core, providers
from nyx_ai_translator.agent import service
from nyx_ai_translator.agent.exchange import AgentTranslationExchange
from nyx_ai_translator.ocr import components
from nyx_ai_translator.pipeline import best_review, glossary
from nyx_ai_translator.projects import cast_budget
from nyx_ai_translator.providers import backends, discovery, free, glossary_analysis, self_test
from nyx_ai_translator.providers import http as provider_http
from nyx_ai_translator.reports import review_dispatch


FIXTURES = Path(__file__).parent / "fixtures" / "phase31"


def source_hash(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def cue_signature(path: Path) -> tuple:
    doc = core.parse_subtitle_text(path.read_text(encoding="utf-8-sig"), path.suffix.lower())
    return tuple(
        (unit.id, doc.cues[unit.cue_index]["number"] if unit.cue_index is not None else None,
         unit.tags["__start__"], unit.tags["__end__"])
        for unit in doc.units
    )


def inventory(root: Path) -> dict[str, str]:
    """Include empty directories and changed bytes, without retaining dialogue."""
    return {
        path.relative_to(root).as_posix(): "directory" if path.is_dir() else source_hash(path)
        for path in root.rglob("*")
    }


class ForbiddenAttempt(AssertionError):
    """Only fixed boundary names belong in diagnostics, never call arguments."""


def _dispatch_spies(patch, block):
    def spy(owner, name, category):
        label = f"{category}.{name}"
        patch.setattr(owner, name, lambda *args, **kwargs: block(label))

    for module in (core, backends, free):
        for name in vars(module):
            if name.startswith("translate_"):
                spy(module, name, "translation")
    for adapter in (free.GoogleFreeTranslator, free.MyMemoryFreeTranslator):
        spy(adapter, "translate", "adapter")
    for module in (core, glossary_analysis):
        spy(module, "analyze_glossary_with_provider", "glossary")
    spy(glossary, "analyze_glossary_ai", "glossary")
    for module in (core, best_review):
        spy(module, "run_full_review", "review")
    for name in ("review_step", "openrouter_sender"):
        spy(review_dispatch, name, "review")
    for module in (providers, discovery, service, backends):
        spy(module, "discover_models", "discovery")
    for module in (providers, discovery, service, self_test):
        spy(module, "provider_health", "health")
    spy(self_test, "run_provider_transaction", "health")
    for module in (core, provider_http):
        spy(module, "json_http", "adapter")
    for module in (service, provider_http, free, cast_budget):
        spy(module, "json_get", "adapter")
    for name in (
        "register_job", "create_batch", "next_batch", "submit", "wait_for_submission",
        "set_job_state", "cancel_job", "cancel_registered_job", "cancel_batch",
    ):
        spy(AgentTranslationExchange, name, "exchange")

    # A cached, verified component is a local read. The acquisition callbacks
    # are bound at function definition, so rebinding the module names alone misses them.
    for function, option, name in (
        (components.download_component, "open_url", "_open_url"),
        (components.ensure_tesseract_runtime, "installer_runner", "_extract_windows_runtime"),
    ):
        spy(components, name, "ocr")
        patch.setitem(function.__kwdefaults__, option, getattr(components, name))


def _network_guard(patch, block):
    listeners = set()
    pair = threading.local()

    @contextmanager
    def test_listener():
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            endpoint = server.getsockname()
            listeners.add(endpoint)
            try:
                yield server
            finally:
                listeners.remove(endpoint)

    def check(address, label):
        if not isinstance(address, tuple) or address[:2] not in listeners:
            block("network." + label)

    # Windows implements socketpair with a private TCP listener. Only the
    # creating thread can connect to that specific endpoint during socketpair.
    original_pair = socket.socketpair
    listen = socket.socket.listen
    connect = socket.socket.connect

    def socketpair(*args, **kwargs):
        pair.endpoint = None
        pair.active = True
        try:
            return original_pair(*args, **kwargs)
        finally:
            pair.active = False
            pair.endpoint = None

    def listen_checked(sock, *args, **kwargs):
        listen(sock, *args, **kwargs)
        if getattr(pair, "active", False):
            endpoint = sock.getsockname()
            if endpoint[0] in ("127.0.0.1", "::1"):
                pair.endpoint = endpoint[:2]

    def connect_checked(sock, address):
        if not (getattr(pair, "active", False) and address == pair.endpoint):
            check(address, "connect")
        return connect(sock, address)

    patch.setattr(socket, "socketpair", socketpair)
    patch.setattr(socket.socket, "listen", listen_checked)
    patch.setattr(socket.socket, "connect", connect_checked)

    def protect(owner, method, endpoint):
        original = getattr(owner, method)

        def checked(*args, **kwargs):
            check(endpoint(*args, **kwargs), method)
            return original(*args, **kwargs)

        patch.setattr(owner, method, checked)

    patch.setattr(socket.socket, "sendto", lambda *a, **kw: block("network.sendto"))
    protect(socket.socket, "connect_ex", lambda sock, address: address)
    protect(socket, "create_connection", lambda address, *a, **kw: address)
    protect(socket, "getaddrinfo", lambda host, port, *a, **kw: (host, port))
    protect(http.client.HTTPConnection, "connect", lambda conn: (conn.host, conn.port))
    if sys.platform == "win32":
        # Proactor TCP uses ConnectEx without calling socket.connect.
        from asyncio.windows_events import IocpProactor
        protect(IocpProactor, "connect", lambda loop, conn, address: address)
    return test_listener


def _process_guard(patch, block):
    def deny(name):
        return lambda *args, **kwargs: block("process." + name)

    # Patch the class itself to catch previously imported Popen references too.
    patch.setattr(subprocess.Popen, "__init__", deny("Popen"))
    patch.setattr(BaseProcess, "start", deny("multiprocessing"))
    for name in dir(os):
        if name.startswith(("spawn", "posix_spawn", "exec")) or name in {
            "startfile", "system", "fork", "forkpty",
        }:
            patch.setattr(os, name, deny(name))


class EstimateGuard:
    def __init__(self, patch, block, stack):
        self.listener = _network_guard(patch, block)
        self._block = block
        self._stack = stack

    def manage_jobs(self, service):
        """Drain the GUI executor before dispatch and transport patches disappear."""
        self._stack.callback(service.shutdown)
        return service

    @contextmanager
    def fake_executable(self, argv, factory):
        """Substitute an in-process Popen double for one exact argument vector."""
        if not isinstance(argv, (list, tuple)) or not argv:
            raise ValueError("expected a nonempty command vector")
        expected = tuple(argv)

        def fake_popen(args, *positional, **kwargs):
            if (positional or kwargs.get("shell") or kwargs.get("executable") is not None
                    or not isinstance(args, (list, tuple)) or tuple(args) != expected):
                self._block("process.Popen")
            return factory(args, **kwargs)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(subprocess, "Popen", fake_popen)
            yield


@contextmanager
def _offline_guard(*, deny_dispatch):
    """Deny network I/O and child processes, even for swallowed errors."""
    attempts = []
    existing = set(threading.enumerate())

    def block(label):
        attempts.append(label)
        raise ForbiddenAttempt(label)

    with pytest.MonkeyPatch.context() as patch:
        if deny_dispatch:
            _dispatch_spies(patch, block)
        _process_guard(patch, block)
        try:
            with ExitStack() as stack:
                yield EstimateGuard(patch, block, stack)
        finally:
            # TestClient closes its loop after signalling AnyIO workers to
            # stop. Their threads can still be unwinding when the client exits.
            worker_type = getattr(sys.modules.get("anyio._backends._asyncio"), "WorkerThread", None)
            deadline = monotonic() + 2
            for thread in threading.enumerate():
                if thread in existing or not thread.is_alive():
                    continue
                finishing = (type(thread) is worker_type and thread.stopping
                             and thread.loop.is_closed())
                thread.join(timeout=max(0, deadline - monotonic()))
                # Unowned workers remain violations even if they exit in join.
                if not finishing or thread.is_alive():
                    attempts.append("thread.unfinished")
            if attempts:
                raise ForbiddenAttempt(", ".join(attempts)) from None


def estimate_guard():
    return _offline_guard(deny_dispatch=True)


@contextmanager
def record_provider_requests(reply):
    """Run real request builders, but deliver synthetic replies entirely in memory."""
    requests = []

    def respond(request, *, timeout):
        requests.append(request)
        return reply(request)

    with _offline_guard(deny_dispatch=False), pytest.MonkeyPatch.context() as patch:
        patch.setattr(provider_http, "open_provider_request", respond)
        yield requests
