"""P2 (#448) — ``GitIssueMirror``: versiona o espelho da issue nativa em git.

Exercita o decorator ``GitIssueMirror`` sobre um ``FsIssueMirror`` REAL (apontado p/ ``tmp_path``,
então a escrita em disco é real e inspecionável) + um ``FakeMirrorGit`` que grava as chamadas de
``commit_paths``/``push`` e pode ser configurado p/ falhar. Garante:
(a) ``write`` grava o arquivo E chama o git com EXATAMENTE o path do espelho + mensagem LIMPA;
(b) falha do git NÃO barra o ``write`` (best-effort, §8.3) e o arquivo segue em disco;
(c) falha do disco devolve ``Err`` e o git NÃO é chamado;
(d) ``push`` é OFF por default e só acontece com ``push=True`` (best-effort);
(e) o commit é ESCOPADO ao único path do espelho (nunca um blanket add). Sem rede e sem git real.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from roboto.issues.native_mirror import FsIssueMirror, GitIssueMirror
from roboto.orchestrator.model import Error
from roboto.result import Err, Ok, Result

REPO = "org/app"


class FakeMirrorGit:
    """``MirrorGit`` fake: grava cada ``commit_paths``/``push``. ``fail_commit``/``fail_push``
    simulam o git vermelho (o decorator deve ENGOLIR e seguir)."""

    def __init__(self, *, fail_commit: bool = False, fail_push: bool = False) -> None:
        self.commits: list[tuple[str, list[str], str]] = []
        self.pushes: list[str] = []
        self._fail_commit = fail_commit
        self._fail_push = fail_push

    async def commit_paths(
        self, repo_root: str, paths: list[str], message: str
    ) -> Result[None, Error]:
        self.commits.append((repo_root, paths, message))
        if self._fail_commit:
            return Err(Error(kind="effect", message="git commit explodiu"))
        return Ok(None)

    async def push(self, repo_root: str) -> Result[None, Error]:
        self.pushes.append(repo_root)
        if self._fail_push:
            return Err(Error(kind="effect", message="git push explodiu"))
        return Ok(None)


def _mirror(
    tmp_path: Path, *, push: bool = False, fail_commit: bool = False, fail_push: bool = False
) -> tuple[GitIssueMirror, FsIssueMirror, FakeMirrorGit]:
    fs = FsIssueMirror(root=str(tmp_path))
    git = FakeMirrorGit(fail_commit=fail_commit, fail_push=fail_push)
    return GitIssueMirror(fs, git, push=push), fs, git


@pytest.mark.asyncio
async def test_write_grava_disco_e_commita_path_do_espelho(tmp_path: Path) -> None:
    mirror, fs, git = _mirror(tmp_path)
    res = await mirror.write(REPO, 1, "conteúdo do espelho\n")
    assert isinstance(res, Ok)

    # disco: arquivo real gravado em <root>/<repo>/.roboto/issues/0001.md
    path = tmp_path / REPO / ".roboto" / "issues" / "0001.md"
    assert path.read_text(encoding="utf-8") == "conteúdo do espelho\n"

    # git: um commit, escopado ao repo_root e ao ÚNICO path do espelho
    assert len(git.commits) == 1
    repo_root, paths, message = git.commits[0]
    assert repo_root == str(tmp_path / REPO)
    assert paths == [".roboto/issues/0001.md"]
    # helpers batem com o que foi passado ao git
    assert repo_root == mirror.repo_root(REPO)
    assert paths == [mirror.rel_path(1)]

    # mensagem LIMPA: sem co-autor / rodapé de ferramenta
    assert message == "chore(issues): espelho da issue nativa #1"
    assert "Co-Authored-By" not in message
    assert "Generated with" not in message
    assert "🤖" not in message


@pytest.mark.asyncio
async def test_falha_do_commit_nao_barra_write(tmp_path: Path) -> None:
    mirror, _fs, git = _mirror(tmp_path, fail_commit=True)
    res = await mirror.write(REPO, 2, "x\n")
    # git vermelho → best-effort: ainda devolve Ok e o arquivo segue em disco
    assert isinstance(res, Ok)
    assert len(git.commits) == 1  # tentou commitar (e falhou)
    path = tmp_path / REPO / ".roboto" / "issues" / "0002.md"
    assert path.read_text(encoding="utf-8") == "x\n"


@pytest.mark.asyncio
async def test_falha_do_disco_devolve_err_e_nao_chama_git(tmp_path: Path) -> None:
    # grava um ARQUIVO onde o FsIssueMirror espera um diretório → mkdir falha (OSError)
    bloqueio = tmp_path / REPO / ".roboto"
    bloqueio.parent.mkdir(parents=True, exist_ok=True)
    bloqueio.write_text("sou um arquivo, não um diretório", encoding="utf-8")

    mirror, _fs, git = _mirror(tmp_path)
    res = await mirror.write(REPO, 3, "y\n")
    assert isinstance(res, Err)
    assert res.error.kind == "effect"
    # disco falhou → nada a commitar: git NÃO foi chamado
    assert git.commits == []
    assert git.pushes == []


@pytest.mark.asyncio
async def test_push_off_por_default(tmp_path: Path) -> None:
    mirror, _fs, git = _mirror(tmp_path)  # push=False default
    res = await mirror.write(REPO, 4, "z\n")
    assert isinstance(res, Ok)
    assert git.pushes == []  # nenhum push tentado


@pytest.mark.asyncio
async def test_push_true_empurra_depois_do_commit(tmp_path: Path) -> None:
    mirror, _fs, git = _mirror(tmp_path, push=True)
    res = await mirror.write(REPO, 5, "w\n")
    assert isinstance(res, Ok)
    assert len(git.commits) == 1
    assert git.pushes == [str(tmp_path / REPO)]  # push após o commit, no repo_root


@pytest.mark.asyncio
async def test_push_falho_e_best_effort(tmp_path: Path) -> None:
    mirror, _fs, git = _mirror(tmp_path, push=True, fail_push=True)
    res = await mirror.write(REPO, 6, "v\n")
    # push vermelho → engolido: write ainda devolve Ok
    assert isinstance(res, Ok)
    assert git.pushes == [str(tmp_path / REPO)]


@pytest.mark.asyncio
async def test_commit_escopado_a_um_unico_path(tmp_path: Path) -> None:
    mirror, _fs, git = _mirror(tmp_path)
    await mirror.write(REPO, 7, "a\n")
    _repo_root, paths, _message = git.commits[0]
    # exatamente UM path, o do espelho — nunca um blanket add
    assert len(paths) == 1
    assert paths == [".roboto/issues/0007.md"]
