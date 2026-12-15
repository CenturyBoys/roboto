"""Controle do VS Code web (code-server) via docker injetável: status/start/stop + degrade."""

from __future__ import annotations

from roboto.app import vscode_control
from roboto.app.vscode_control import start, status, stop
from roboto.result import Err, Ok


def _fake_docker(responses: dict[str, tuple[int, str]], *, default=(0, "")):
    """docker falso: casa pelo PRIMEIRO arg (subcomando). Registra as chamadas em `calls`."""
    calls: list[list[str]] = []

    def run(args: list[str]) -> tuple[int, str]:
        calls.append(args)
        return responses.get(args[0], default)

    return run, calls


def test_status_parseia_running_true() -> None:
    run, _ = _fake_docker({"inspect": (0, "true\n")})
    s = status(docker=run)
    assert s["running"] is True
    assert s["url"]  # sempre devolve a url


def test_status_running_false_quando_parado() -> None:
    run, _ = _fake_docker({"inspect": (0, "false\n")})
    assert status(docker=run)["running"] is False


def test_status_running_false_quando_container_ausente() -> None:
    # inspect rc!=0 (container não existe) → running false, ainda devolve a url.
    run, _ = _fake_docker({"inspect": (1, "Error: No such object")})
    s = status(docker=run)
    assert s["running"] is False and s["url"]


def test_start_container_ausente_faz_run_com_args_certos_sem_vazar_senha(monkeypatch) -> None:
    monkeypatch.setenv("VSCODE_PASSWORD", "super-secret-pwd")
    # inspect rc!=0 (não existe) p/ existência; run 0 ; status inspect devolve true depois.
    seq = iter([(1, ""), (0, ""), (0, "true\n")])

    calls: list[list[str]] = []

    def run(args: list[str]) -> tuple[int, str]:
        calls.append(args)
        return next(seq)

    res = start(docker=run)
    assert isinstance(res, Ok)
    # o 2º comando é o `run` (o 1º é o inspect de existência)
    run_cmd = next(c for c in calls if c[0] == "run")
    joined = " ".join(run_cmd)
    assert "--name continuous_development-vscode-1" in joined
    assert "-p 8089:8080" in joined
    assert "continuous_development_work:/work" in joined
    assert "codercom/code-server:latest" in joined
    # a senha NUNCA aparece no Result (nem no running/url devolvido)
    assert "super-secret-pwd" not in str(res.value)


def test_start_container_existente_faz_start_nao_run() -> None:
    # inspect rc==0 (existe) → usa `docker start`, nunca `docker run`.
    responses = {"inspect": (0, "true\n"), "start": (0, "")}
    run, calls = _fake_docker(responses)
    res = start(docker=run)
    assert isinstance(res, Ok)
    subcmds = [c[0] for c in calls]
    assert "start" in subcmds and "run" not in subcmds


def test_start_docker_erro_devolve_err_com_motivo() -> None:
    # existe, mas o `start` falha → Err com a saída do docker.
    responses = {"inspect": (0, ""), "start": (1, "Error response from daemon: boom")}
    run, _ = _fake_docker(responses)
    res = start(docker=run)
    assert isinstance(res, Err)
    assert "boom" in res.error.message


def test_stop_faz_docker_stop() -> None:
    run, calls = _fake_docker({"stop": (0, "")})
    res = stop(docker=run)
    assert isinstance(res, Ok)
    assert any(c[0] == "stop" for c in calls)


def test_stop_erro_devolve_err() -> None:
    run, _ = _fake_docker({"stop": (1, "no such container")})
    res = stop(docker=run)
    assert isinstance(res, Err)
    assert "no such container" in res.error.message


def test_filenotfound_degrada_para_err(monkeypatch) -> None:
    # sem docker no container: o _docker real degrada (rc 127) → start/stop viram Err legível.
    def boom(*_a: object, **_k: object) -> tuple[int, str]:
        raise FileNotFoundError

    monkeypatch.setattr(vscode_control.subprocess, "run", boom)
    res = start()  # usa o _docker real (default), que captura o FileNotFoundError
    assert isinstance(res, Err)
    assert "docker" in res.error.message.lower()
    res2 = stop()
    assert isinstance(res2, Err)
