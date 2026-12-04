"""Composição: `Config` -> adapters prontos (o ponto onde a config vira sistema).

Puro wiring, sem rede: instancia gateway de modelo, STT, cliente GitHub App, canal Telegram e o
`RouterPublisher` do outbox (kind -> handler). O Store (Postgres) é criado à parte (é async e tem
ciclo de vida próprio). Trocar provedor/canal = trocar aqui, não no núcleo.
"""

from __future__ import annotations

from dataclasses import dataclass

from roboto.app.effects import (
    GithubIssuePublisher,
    GithubIssueUpdater,
    TelegramPublisher,
    TelegramQuestionPublisher,
)
from roboto.channels.telegram import TelegramChannel
from roboto.config import Config
from roboto.github.app import GithubAppClient
from roboto.llm.multi import MultiProviderGateway
from roboto.llm.providers import ProviderAccount, default_openrouter_account, merge_accounts
from roboto.llm.routing import build_routing
from roboto.llm.stt import WhisperTranscriber
from roboto.orchestrator.runner import Publisher, RouterPublisher
from roboto.orchestrator.store import Store


@dataclass(frozen=True)
class Adapters:
    gateway: MultiProviderGateway
    transcriber: WhisperTranscriber
    github: GithubAppClient
    channel: TelegramChannel
    router: RouterPublisher
    # registro id→conta compartilhado pelo gateway e pelos motores (multi-provedor, trilha O)
    accounts: dict[str, ProviderAccount]


def build_adapters(config: Config, store: Store | None = None) -> Adapters:
    # roteamento tier→modelo por config (trilha I): cada override vem com fallback pro baseline.
    # CHEAP_MODEL (refino/chat), JUDGE_MODEL (review/juiz), FRONTIER_MODEL (geração forte).
    routing = build_routing(
        cheap=config.cheap_model, judge=config.judge_model, frontier=config.frontier_model
    )
    # multi-provedor (trilha O): a conta OpenRouter default (do OPENROUTER_API_KEY) + contas extra
    # (API direta / assinatura). Um id de modelo "conta,modelo" escolhe a conta; sem prefixo cai na
    # default — compat total com o roteamento atual (qwen/... continua indo pela OpenRouter).
    accounts = merge_accounts(
        default_openrouter_account(config.models.openrouter_api_key),
        config.models.provider_accounts,
    )
    gateway = MultiProviderGateway(accounts, routing=routing, max_tokens=config.max_tokens)
    transcriber = WhisperTranscriber(
        config.models.stt_api_key, base_url=config.models.stt_base_url
    )
    github = GithubAppClient(
        app_id=config.github.app_id,
        private_key=config.github.private_key,
        installation_id=config.github.installation_id,
        token=config.github.api_token,  # modo PAT: usa o token direto, sem JWT
    )
    channel = TelegramChannel(
        config.telegram.bot_token,
        config.tenant,
        allowlist=set(config.telegram.allowlist),
    )
    handlers: dict[str, Publisher] = {
        "create_issue": GithubIssuePublisher(github),
        "update_issue": GithubIssueUpdater(github),
        "telegram_notify": TelegramPublisher(channel),
    }
    if store is not None:  # perguntas precisam guardar o message_id na interação (D24)
        handlers["telegram_question"] = TelegramQuestionPublisher(channel, store)
    router = RouterPublisher(handlers)
    return Adapters(
        gateway=gateway,
        transcriber=transcriber,
        github=github,
        channel=channel,
        router=router,
        accounts=accounts,
    )
