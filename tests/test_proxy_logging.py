"""The proxies' log lines: the whole status line, never words from an error message.

Talos on FELIX PR #2323 (2026-12-28): log_message printed args[0] only, so status and size
were lost. An error message can quote piper's output or an exception, which may hold the words
being spoken, so an error line names its code alone.
"""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PROXIES = [("piper-proxy.py", "PiperProxyHandler", "[piper-proxy]"),
           ("whisper-proxy.py", "WhisperProxyHandler", "[whisper-proxy]")]


def _handler(filename, classname):
    spec = importlib.util.spec_from_file_location(filename.replace("-", "_")[:-3], ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cls = getattr(module, classname)
    handler = object.__new__(cls)
    handler.requestline = "POST /v1/audio/speech HTTP/1.1"
    handler.client_address = ("127.0.0.1", 1)
    return handler


@pytest.mark.parametrize("filename,classname,tag", PROXIES)
def test_a_request_line_keeps_its_status_and_size(filename, classname, tag, capsys):
    _handler(filename, classname).log_request(200, 1234)
    assert capsys.readouterr().out == f'{tag} "POST /v1/audio/speech HTTP/1.1" 200 1234\n'


@pytest.mark.parametrize("filename,classname,tag", PROXIES)
def test_an_error_line_names_the_code_and_no_message(filename, classname, tag, capsys):
    _handler(filename, classname).log_error("code %d, message %s", 500, "piper failed: Guten Tag Robert")
    assert capsys.readouterr().out == f"{tag} code 500\n"


@pytest.mark.parametrize("filename,classname,tag", PROXIES)
def test_control_characters_do_not_reach_the_log(filename, classname, tag, capsys):
    handler = _handler(filename, classname)
    handler.requestline = "GET /\x1b[2J\r\nforged HTTP/1.1"
    handler.log_request(404)
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\r" not in out and out.count("\n") == 1
