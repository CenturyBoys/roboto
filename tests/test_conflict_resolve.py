"""Auto-merge Nível 2 (#376): guards puros + orquestração da resolução de conflito pelo motor.

Invariantes: (1) NUNCA empurra com marcador restante → aborta+escala; (2) resolução SEMPRE vai pro
review (o laço não auto-mergeia). Testado com git/motor stub (sem rede/subprocesso).
"""

from __future__ import annotations

from roboto.app.conflict_resolve import (
    any_markers_left,
    has_conflict_markers,
    resolve_conflict,
)
from roboto.result import Err, Ok, Result

# --- guard puro (INVARIANTE 1) ---


def test_has_conflict_markers_detecta() -> None:
    txt = "linha\n<<<<<<< HEAD\na\n=======\nb\n>>>>>>> origin/develop\nfim\n"
    assert has_conflict_markers(txt) is True


def test_has_conflict_markers_limpo() -> None:
    assert has_conflict_markers("a\nb\nc\n") is False
    # markdown com '======' decorativo (não é marcador sozinho) NÃO dispara
    assert has_conflict_markers("titulo\n========\ntexto\n") is False


def test_any_markers_left_lista_os_que_sobraram() -> None:
    files = {"ok.md": "limpo\n", "ruim.ts": "x\n<<<<<<< HEAD\ny\n=======\nz\n>>>>>>> b\n"}
    assert any_markers_left(files) == ["ruim.ts"]


# --- orquestração (stubs) ---


class _Git:
    def __init__(self, conflicted: list[str]) -> None:
        self._conflicted = conflicted
        self.calls: list[str] = []
        self.pushed = False
        self.aborted = False
        self.committed = False

    async def checkout_remote(self, name: str) -> None:
        self.calls.append(f"checkout {name}")

    async def merge_base_into_head(self, base: str) -> list[str]:
        self.calls.append(f"merge {base}")
        return self._conflicted

    async def merge_abort(self) -> None:
        self.aborted = True

    async def commit_all(self, message: str) -> None:
        self.committed = True

    async def strip_coauthors(self, base: str) -> None:
        pass

    async def push(self, name: str) -> None:
        self.pushed = True


class _FileIO:
    def __init__(self, disk: dict[str, str]) -> None:
        self.disk = dict(disk)

    def read(self, path: str) -> str:
        return self.disk.get(path, "")

    def write(self, path: str, content: str) -> None:
        self.disk[path] = content


class _Resolver:
    def __init__(self, result: Result[dict[str, str], object]) -> None:
        self._result = result
        self.seen: dict[str, str] | None = None

    async def resolve(self, files: dict[str, str]) -> Result[dict[str, str], object]:
        self.seen = files
        return self._result


async def test_clean_merge_so_behind_empurra() -> None:
    # merge da base sem conflito (só-behind) → empurra, NÃO chama o motor
    git = _Git(conflicted=[])
    fio = _FileIO({})
    resolver = _Resolver(Ok({}))
    status, files = await resolve_conflict(
        git=git, fileio=fio, resolver=resolver, branch="roboto/run-9", base="develop"
    )
    assert status == "clean" and git.pushed and resolver.seen is None


async def test_motor_resolve_e_empurra_pro_review() -> None:
    git = _Git(conflicted=["docs/adr/README.md"])
    fio = _FileIO({"docs/adr/README.md": "x\n<<<<<<< HEAD\na\n=======\nb\n>>>>>>> develop\n"})
    resolver = _Resolver(Ok({"docs/adr/README.md": "x\na\nb\n"}))  # resolvido, sem marcador
    status, files = await resolve_conflict(
        git=git, fileio=fio, resolver=resolver, branch="roboto/run-9", base="develop"
    )
    assert status == "resolved" and git.committed and git.pushed and not git.aborted


async def test_marcador_restante_aborta_e_escala() -> None:
    # INVARIANTE 1: o motor "resolveu" mas deixou marcador → NÃO commita, aborta, escala
    git = _Git(conflicted=["a.ts"])
    fio = _FileIO({"a.ts": "<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> develop\n"})
    same = "<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> develop\n"
    resolver = _Resolver(Ok({"a.ts": same}))  # não mexeu
    status, files = await resolve_conflict(
        git=git, fileio=fio, resolver=resolver, branch="roboto/run-9", base="develop"
    )
    assert status == "escalate" and git.aborted and not git.pushed and not git.committed


async def test_motor_falhou_aborta_e_escala() -> None:
    git = _Git(conflicted=["a.ts"])
    fio = _FileIO({"a.ts": "<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> develop\n"})
    resolver = _Resolver(Err(object()))  # motor não deu conta
    status, files = await resolve_conflict(
        git=git, fileio=fio, resolver=resolver, branch="roboto/run-9", base="develop"
    )
    assert status == "escalate" and git.aborted and not git.pushed
