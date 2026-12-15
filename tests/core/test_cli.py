from __future__ import annotations

import pytest

from emulators.cli import DEFAULT_HTTPS_PORT, DEFAULT_PORT, build_parser


@pytest.mark.parametrize(
    "service_link",
    ["tcp://10.96.34.138:44080", "udp://10.96.34.138:8080", "sctp://10.96.34.138:8080"],
)
def test_serve_uses_default_ports_for_kubernetes_service_links(
    monkeypatch: pytest.MonkeyPatch, service_link: str
) -> None:
    monkeypatch.setenv("EMULATORS_PORT", service_link)
    monkeypatch.setenv("EMULATORS_HTTPS_PORT", service_link)

    args = build_parser().parse_args(["serve"])

    assert args.port == DEFAULT_PORT
    assert args.https_port == DEFAULT_HTTPS_PORT


def test_serve_uses_numeric_port_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMULATORS_PORT", "45000")
    monkeypatch.setenv("EMULATORS_HTTPS_PORT", "0")

    args = build_parser().parse_args(["serve"])

    assert args.port == 45000
    assert args.https_port == 0


def test_serve_port_flags_override_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMULATORS_PORT", "45000")
    monkeypatch.setenv("EMULATORS_HTTPS_PORT", "0")

    args = build_parser().parse_args(["serve", "--port", "45123", "--https-port", "45443"])

    assert args.port == 45123
    assert args.https_port == 45443


def test_serve_rejects_invalid_port_environment_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMULATORS_PORT", "invalid-port")

    with pytest.raises(ValueError, match="invalid-port"):
        build_parser()
