"""Adapter de git por subprocess (IO real; não exercitado no CI). Implementa a porta GitOps.

Usado no container do runner, com cwd = checkout do repo. Commit/push como identidade do fleet.
"""

from __future__ import annotations

import asyncio

# filtro de mensagem p/ `filter-branch --msg-filter`: lê a mensagem no stdin e escreve LIMPA no
# stdout (sem co-autor de IA / rodapé de ferramenta — mesma regra do commit_hygiene). `|| true`
# cobre a mensagem que ficaria vazia (grep -v retorna 1 quando TODAS as linhas casaram).
_MSG_STRIP_FILTER = (
    "grep -viE '^[[:space:]]*co-authored-by:.*(claude|noreply@anthropic\\.com)"
    "|generated with .*claude|🤖 generated with' || true"
)


class GitError(RuntimeError):
    """Falha de um comando git que NÃO pode ser engolida (ex.: push) — o ciclo precisa saber."""


class SubprocessGit:
    def __init__(self, workdir: str) -> None:
        self._cwd = workdir

    async def _git(self, *args: str) -> int:
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=self._cwd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        await proc.communicate()
        return proc.returncode or 0

    async def _git_checked(self, *args: str) -> None:
        """Roda o git e LEVANTA GitError se falhar — não mascara a falha. Inclui stdout+stderr no
        motivo (hooks como pre-commit costumam imprimir no stdout)."""
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=self._cwd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate()
        if (proc.returncode or 0) != 0:
            saida = (err.decode(errors="replace") + out.decode(errors="replace")).strip()
            raise GitError(f"git {args[0]} falhou (code {proc.returncode}): {saida[:400]}")

    async def _git_out(self, *args: str) -> str:
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=self._cwd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, _ = await proc.communicate()
        return out.decode(errors="replace") if (proc.returncode or 0) == 0 else ""

    async def prepare_branch(self, name: str) -> None:
        # checked: se o checkout falhar, commit/push iriam pra branch errada em silêncio
        await self._git_checked("checkout", "-B", name)

    async def reset_to_base(self, base: str) -> None:
        """Limpa o /work para a BASE — chamar ANTES do motor editar (isolamento por run, #225).

        /work é compartilhado entre runs (lock é por (tenant, issue)); sem isto um run HERDA a
        árvore suja do anterior → PR contaminado (ex.: PR #250 saiu com o ADR do run do #243).
        `reset --hard` zera o tracked p/ a base; `clean -fd` remove o untracked (arquivos novos do
        run anterior). NÃO chamar depois do motor (apagaria as edições dele)."""
        await self._git_checked("fetch", "origin", base)
        await self._git_checked("reset", "--hard", f"origin/{base}")
        await self._git_checked("clean", "-fd")

    async def checkout_remote(self, name: str) -> None:
        """Traz a branch REMOTA e entra NELA — p/ corrigir um PR já aberto (B). NÃO reseta p/ a
        base: o motor edita sobre o estado atual do PR. Sem isto, um `checkout -B` sobre um clone
        novo (em `develop`) + force-push SOBRESCREVERIA o PR. CHECKED: falha aqui é perigosa
        (force-push no alvo errado), então levanta em vez de seguir no estado errado."""
        await self._git_checked("fetch", "origin", name)
        # /work é COMPARTILHADO entre runs: o anterior pode ter deixado untracked (ex.: o
        # `.claude/settings.json` que o motor/CLI cria) ou tracked local que BLOQUEIAM o checkout
        # ("would be overwritten by checkout… Aborting") — causa real do conflict/correct travado.
        # Limpa só a ÁRVORE LOCAL (não a branch remota do PR) antes de trocar. Best-effort: a
        # limpeza não pode mascarar a falha do checkout em si (esse segue checked).
        await self._git("reset", "--hard", "HEAD")  # descarta tracked local do run anterior
        await self._git("clean", "-fd")  # remove untracked (o lixo que bloqueia o checkout)
        await self._git_checked("checkout", "-B", name, f"origin/{name}")

    async def merge_base_into_head(self, base: str) -> list[str]:
        """Faz `git merge origin/{base}` na branch ATUAL (resolver fila/conflito, #376). Devolve os
        arquivos em CONFLITO (vazio = merge limpo). Não levanta: o chamador decide (resolver/abort).
        Pré-condição: estar NA branch do PR (checkout_remote antes)."""
        await self._git_checked("fetch", "origin", base)
        rc = await self._git("merge", "--no-edit", "--no-ff", f"origin/{base}")
        if rc == 0:
            return []  # merge limpo (ex.: só-behind)
        out = await self._git_out("diff", "--name-only", "--diff-filter=U")
        conflitos = [ln.strip() for ln in out.splitlines() if ln.strip()]
        if not conflitos:
            # rc!=0 SEM arquivos em conflito = erro REAL do merge (árvore suja, índice travado,
            # MERGE_HEAD pendente, hook) — NÃO é "só-behind limpo" (#382 M5). Levanta p/ o chamador
            # abortar/escalar, em vez de empurrar um estado que não é o merge pretendido.
            raise GitError(f"git merge origin/{base} falhou (code {rc}) sem conflito de arquivo")
        return conflitos

    async def merge_abort(self) -> None:
        """Aborta um merge em curso (volta ao estado pré-merge). Best-effort — usar quando a
        resolução falha (marcador restante), p/ não deixar a árvore num merge pela metade."""
        await self._git("merge", "--abort")

    async def commit_all(self, message: str) -> None:
        await self._git_checked("add", "-A")  # add falho não pode ser engolido
        # "nada staged" (diff --cached --quiet == 0) é o ÚNICO caso tolerado — aí não há o que
        # commitar e a checagem de diff-vazio do ciclo decide. Se HÁ algo staged, o commit PRECISA
        # passar: um pre-commit hook que barra (prettier/lint/testes) agora LEVANTA com o motivo,
        # em vez de ficar staged-não-commitado e virar o enganoso "motor não editou nada".
        if await self._git("diff", "--cached", "--quiet") == 0:
            return
        await self._git_checked(
            "-c", "user.email=fleet@roboto.dev", "-c", "user.name=roboto",
            "commit", "-m", message,
        )

    async def precommit_baseline(self) -> str:
        """Prova o pre-commit na BASE limpa (commit --allow-empty): se já falha SEM a mudança do
        fleet, é dívida PRÉ-EXISTENTE do repo (o hook varre o codebase todo) — o fleet não deve ser
        culpado. Devolve a saída do hook vermelho, ou '' se a base está verde. Best-effort."""
        try:
            await self._git_checked(
                "-c", "user.email=fleet@roboto.dev", "-c", "user.name=roboto",
                "commit", "--allow-empty", "-m", "roboto baseline probe",
            )
        except GitError as exc:
            return str(exc)  # pre-commit VERMELHO na base (pré-existente)
        await self._git("reset", "--hard", "HEAD~1")  # passou → desfaz o commit-probe
        return ""

    async def strip_coauthors(self, base: str) -> None:
        """GARANTIA do harness (determinística): reescreve os commits de ``origin/base..HEAD``
        removendo trailers de co-autor de IA / rodapé de ferramenta, ANTES do push. Não depende do
        ``core.hooksPath`` do alvo (que o repo sobrescreve com `.githooks`) nem do hook (que
        `--no-verify` burla) — fecha a regra 'sem co-autor'. No-op se não há commit à frente."""
        ahead = await self._git_out("rev-list", "--count", f"origin/{base}..HEAD")
        if not ahead.strip().isdigit() or int(ahead.strip()) == 0:
            return
        # msg-filter só reescreve a MENSAGEM (não toca a árvore). O aviso de deprecação do
        # filter-branch vai p/ stderr e o rc é 0 (não quebra o _git_checked).
        await self._git_checked(
            "filter-branch", "-f", "--msg-filter", _MSG_STRIP_FILTER, f"origin/{base}..HEAD",
        )

    async def push(self, name: str) -> None:
        # push NÃO pode falhar em silêncio: branch que não sobe vira 422 confuso no open_pr.
        await self._git_checked("push", "-u", "origin", name, "--force")

    async def log_since(self, base: str) -> str:
        # mensagem COMPLETA (assunto+corpo) de cada commit da branch vs base — o motor escreve um
        # corpo explicativo, que vira a "história da implementação" no PR (não só o assunto).
        return await self._git_out(
            "log", f"origin/{base}..HEAD", "--no-merges", "--pretty=format:### %s%n%n%b"
        )

    async def changed_files(self, base: str) -> list[str]:
        """Arquivos alterados na branch vs a base (p/ o verify determinístico focar só neles)."""
        out = await self._git_out("diff", "--name-only", f"origin/{base}...HEAD")
        return [ln for ln in out.splitlines() if ln.strip()]

    async def working_changes(self) -> list[str]:
        """Arquivos alterados na ÁRVORE DE TRABALHO, INCLUINDO untracked (`git status --porcelain`).
        Usar ANTES do 1º commit — `changed_files` (diff commitado) vem vazio aí (#226)."""
        out = await self._git_out("status", "--porcelain")
        files: list[str] = []
        for ln in out.splitlines():
            p = ln[3:].strip()  # "XY path"
            if "->" in p:  # rename: "antigo -> novo"
                p = p.split("->")[-1].strip()
            if p:
                files.append(p.strip('"'))
        return files

    async def show(self, ref: str, path: str) -> str:
        """Conteúdo do arquivo num ref (ex.: a base); "" se não existe lá (arquivo novo)."""
        return await self._git_out("show", f"{ref}:{path}")

    async def diff(self, base: str) -> str:
        """Diff unificado da branch vs a base — alimenta o secret-scan antes do push (H)."""
        return await self._git_out("diff", f"origin/{base}...HEAD")

    async def revert_range(self, base: str, source_branch: str, revert_branch: str) -> bool:
        """Cria `revert_branch` a partir de origin/base e REVERTE os commits de `source_branch`
        (recuperação git-first, H). Retorna False se o revert falhar (ex.: conflito) — o chamador
        trata e NÃO empurra nada quebrado."""
        await self._git("fetch", "origin", base, source_branch)
        if await self._git("checkout", "-B", revert_branch, f"origin/{base}") != 0:
            return False
        code = await self._git(
            "-c", "user.email=fleet@roboto.dev", "-c", "user.name=roboto",
            "revert", "--no-edit", f"origin/{base}..origin/{source_branch}",
        )
        return code == 0
