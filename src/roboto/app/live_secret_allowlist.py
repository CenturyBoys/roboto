"""Allowlist do secret-scan ao vivo (trilha H — segurança): marca valor/arquivo PÚBLICO como seguro.

PROBLEMA: o secret-scan (``secret_scan.py``) é de ALTA PRECISÃO, mas alguns formatos canônicos
casam com valores que são PÚBLICOS por design — o caso-mãe é a **Firebase Web API key** (``AIza…``),
que a Google documenta como NÃO-secreta e vive client-side (``apps/web/src/lib/firebase/config.ts``,
``public/firebase-messaging-sw.js``). Todo push desses repos era barrado pelo falso-positivo.

FIX (determinismo + humano-no-laço): uma allowlist EXPLÍCITA, gerida pelo humano no cockpit. O
humano decide o que é público; o harness só obedece — nada de LLM nem heurística de entropia. Cada
entrada libera um ``value`` EXATO (em qualquer arquivo) e/ou um ``path`` glob (só NAQUELE arquivo).

Fonte única = ``app_config`` (chave ``SECRET_SCAN_ALLOWLIST``, JSON list), igual ao LiveAccounts.
Determinístico e testável: sem I/O além do ``store`` injetado. Guardar um valor PÚBLICO em claro no
app_config é aceitável (é o ponto); a UI/log SEMPRE o mostram redigido (reusa ``_redact``).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import datetime
from fnmatch import fnmatch

from roboto.app.secret_scan import _redact
from roboto.orchestrator.model import Error
from roboto.orchestrator.store import Store
from roboto.result import Err, Ok, Result

_CONFIG_KEY = "SECRET_SCAN_ALLOWLIST"


def _entry_id(value: str, path: str) -> str:
    """id curto e determinístico da entrada (p/ remover): hash de value+path. Estável entre reloads
    e idempotente — a MESMA regra tem sempre o mesmo id, então re-adicionar não duplica."""
    raw = f"{value}\x00{path}".encode()
    return hashlib.sha256(raw).hexdigest()[:12]


class LiveSecretAllowlist:
    """Allowlist viva do secret-scan: CRUD gerido pelo humano + consulta pura ``allows`` pro scan.

    Cada entrada: ``{"id", "value", "path", "note"}`` — ao menos um de ``value``/``path`` presente.
    ``value`` libera o literal EXATO em qualquer arquivo; ``path`` (glob ``fnmatch``) libera QUALQ.
    finding NAQUELE arquivo. ``note`` é a razão humana (ex.: "Firebase Web API key — pública")."""

    def __init__(
        self,
        store: Store,
        now: Callable[[], datetime],
        entries: list[dict[str, str]],
    ) -> None:
        self._store = store
        self._now = now
        # normaliza/deduplica por id na carga (robusto a app_config legado/manual)
        self._entries: dict[str, dict[str, str]] = {}
        for raw in entries:
            e = self._coerce(raw)
            if e is not None:
                self._entries[e["id"]] = e

    @staticmethod
    def _coerce(raw: dict[str, str]) -> dict[str, str] | None:
        """Normaliza uma entrada bruta (do app_config). Descarta a inválida (sem value nem path)."""
        value = str(raw.get("value", "")).strip()
        path = str(raw.get("path", "")).strip()
        note = str(raw.get("note", "")).strip()
        if not value and not path:
            return None
        return {"id": _entry_id(value, path), "value": value, "path": path, "note": note}

    @classmethod
    def from_config(
        cls, store: Store, now: Callable[[], datetime], config: dict[str, str]
    ) -> LiveSecretAllowlist:
        """Constrói a partir do ``app_config`` (chave ``SECRET_SCAN_ALLOWLIST``, JSON list). Ausente
        ou malformado → allowlist vazia (byte-idêntico ao de hoje: nada é liberado)."""
        raw = config.get(_CONFIG_KEY, "")
        entries: list[dict[str, str]] = []
        if raw.strip():
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = []
            if isinstance(parsed, list):
                entries = [item for item in parsed if isinstance(item, dict)]
        return cls(store, now, entries)

    def snapshot(self) -> list[dict[str, object]]:
        """Entradas em forma pública p/ a UI. O ``value`` NUNCA sai inteiro — vai REDIGIDO (mesma
        redação do secret-scan), então a tela/log jamais renderizam o literal. Inclui um flag
        ``has_value`` p/ a UI saber que há um valor (ainda que redigido) sem o original."""
        out: list[dict[str, object]] = []
        for e in self._entries.values():
            out.append({
                "id": e["id"],
                "value_redacted": _redact(e["value"]) if e["value"] else "",
                "has_value": bool(e["value"]),
                "path": e["path"],
                "note": e["note"],
            })
        return out

    async def _persist(self) -> None:
        payload = [
            {"value": e["value"], "path": e["path"], "note": e["note"]}
            for e in self._entries.values()
        ]
        await self._store.set_app_config(
            {_CONFIG_KEY: json.dumps(payload, ensure_ascii=False)}, self._now()
        )

    async def add(self, spec: dict[str, str]) -> Result[list[dict[str, object]], Error]:
        """Adiciona uma entrada. Exige ao menos um de ``value``/``path`` (senão liberaria tudo).
        Persiste + recarrega. Idempotente: a MESMA regra (value+path) não duplica."""
        e = self._coerce({
            "value": spec.get("value", ""),
            "path": spec.get("path", ""),
            "note": spec.get("note", ""),
        })
        if e is None:
            return Err(Error("config", "informe um valor OU um caminho (glob) para liberar"))
        self._entries[e["id"]] = e
        await self._persist()
        return Ok(self.snapshot())

    async def remove(self, entry_id: str) -> Result[list[dict[str, object]], Error]:
        if entry_id not in self._entries:
            return Err(Error("config", f"entrada '{entry_id}' não existe"))
        del self._entries[entry_id]
        await self._persist()
        return Ok(self.snapshot())

    def allows(self, finding_value: str, path: str) -> bool:
        """PURO (sem I/O): o finding do secret-scan está liberado? ``True`` se o valor EXATO casar
        com um ``value`` (em qualquer arquivo) OU se o ``path`` do finding casar c/ um glob ``path``
        de uma entrada (allow por-arquivo). Um path-allow só vale NAQUELE arquivo; um value-allow
        vale em qualquer lugar. Nunca libera por vazio — entrada sem value nem path é descartada."""
        for e in self._entries.values():
            if e["value"] and finding_value == e["value"]:
                return True
            if e["path"] and path and fnmatch(path, e["path"]):
                return True
        return False
