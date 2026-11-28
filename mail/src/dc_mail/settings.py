"""Mail service settings (``DC_`` environment variables, ``smtp_password`` from a secret file)."""

import ipaddress
import json
import re
from pathlib import Path
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

from dc_core.platform_settings import check_host_pattern
from dc_core.settings import CoreSettings
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    EnvSettingsSource,
    NoDecode,
    PydanticBaseSettingsSource,
)


class _EnvWithoutSmtpPassword(EnvSettingsSource):
    """The environment source, minus the SMTP password: that one comes from a secret file only."""

    def __call__(self) -> dict[str, Any]:
        data = super().__call__()
        data.pop("smtp_password", None)
        return data


_HOST_CHARS = re.compile(r"[a-z0-9.-]+")


def is_internal_smtp_host(host: str) -> bool:
    """May plaintext SMTP (``DC_SMTP_TLS=none``) be used towards ``host``?

    True for ``localhost``, a loopback IP literal, a single-label name (a compose or Kubernetes
    service name such as ``mailpit``) and a cluster name ending in ``.svc`` or
    ``.svc.cluster.local``. Everything else is False: any other IP literal (private ones too),
    any other dotted name, a trailing-dot name. The check is on the name syntax, not on what the
    name resolves to: a single-label name relies on the resolver search list.
    """
    name = host.strip().lower()
    try:
        address = ipaddress.ip_address(name.strip("[]"))
    except ValueError:
        pass
    else:
        return address.is_loopback
    if not name or _HOST_CHARS.fullmatch(name) is None:
        return False
    if name.startswith((".", "-")) or name.endswith((".", "-")) or ".." in name:
        return False
    if name == "localhost" or "." not in name:
        return True
    return name.endswith((".svc", ".svc.cluster.local"))


MAX_CONFIG_STALE_S = 900.0
_TENANT_PLACEHOLDER = "{tenant_id}"
_MICROSOFT_SIGN_IN_URL = "https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"


def _json_list(name: str, value: object) -> object:
    """A list setting arrives as a JSON array in the environment (or already as a list)."""
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        raise ValueError(f"{name} must be a JSON array") from None


def _is_port(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 65535


def _graph_url_is_safe(url: str) -> bool:
    """https always; plain http only for a single-label or cluster ``.svc`` host (a test fake)."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    if not host or parts.username or parts.password or parts.query or parts.fragment:
        return False
    if parts.scheme == "https":
        return True
    return parts.scheme == "http" and (
        "." not in host or host.endswith((".svc", ".svc.cluster.local"))
    )


class MailSettings(CoreSettings):
    """SMTP connection settings. The mail service has no database and no queue."""

    service: str = "mail"
    smtp_host: str | None = None
    smtp_port: Annotated[int, Field(ge=1, le=65535)] = 25
    smtp_tls: Literal["none", "starttls", "implicit"] = "starttls"
    smtp_username: str | None = None
    # Read only from /run/secrets/smtp_password: never from the environment, never a default.
    smtp_password: SecretStr | None = None
    smtp_from: str = "contractum@localhost"
    smtp_timeout_s: Annotated[float, Field(gt=0)] = 10.0
    # How long the stored sender (platform settings, section ``notifications``) is cached before
    # identity is asked again (quick 261120-0yd, D-26). DC_SETTINGS_TTL_S.
    settings_ttl_s: Annotated[float, Field(gt=0)] = 30.0
    # Where the mail private keys (``mail_secret_private*.pem``) are mounted; the admin's stored
    # SMTP password is opened with one of them. DC_MAIL_SECRET_KEY_DIR.
    mail_secret_key_dir: Path = Path("/run/secrets")
    # How the operator runs mail. Both are flags the chart renders; neither is secret.
    # DC_MAIL_MANAGED_BY_HELM: the Helm values fix the mail setup, the admin cannot change it.
    # DC_MAIL_MAILPIT_EVALUATION: mail goes to the bundled Mailpit catcher and is never delivered.
    mail_managed_by_helm: bool = False
    mail_mailpit_evaluation: bool = False
    # Hosts a stored SMTP setup may name (``host`` or ``*.domain``). Unset, empty or ``[]`` means
    # any host: the opposite of the webhook list, where an empty list allows none.
    mail_allowed_hosts: Annotated[list[str] | None, NoDecode] = None
    # Ports a stored SMTP setup may name. Never empty.
    mail_allowed_ports: Annotated[list[int], NoDecode] = [25, 465, 587, 2525]
    # How long mail keeps serving its last good copy of the stored setup while identity cannot be
    # reached. The ceiling is the 15 minutes the product promises.
    mail_config_max_stale_s: Annotated[float, Field(gt=0, le=MAX_CONFIG_STALE_S)] = 900.0
    # Microsoft Graph endpoints. Helm-only: they exist so a test can point at a fake and are never
    # an admin setting.
    mail_graph_base_url: str = "https://graph.microsoft.com/v1.0"
    mail_graph_token_url_template: str = _MICROSOFT_SIGN_IN_URL
    mail_graph_timeout_s: Annotated[float, Field(gt=0)] = 10.0

    @property
    def mail_mode(self) -> Literal["mailpit", "helm", "open"]:
        """Which rules apply: Mailpit evaluation wins over Helm management; neither is open."""
        if self.mail_mailpit_evaluation:
            return "mailpit"
        return "helm" if self.mail_managed_by_helm else "open"

    @field_validator("mail_allowed_hosts", mode="before")
    @classmethod
    def _hosts(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        value = _json_list("DC_MAIL_ALLOWED_HOSTS", value)
        if value is None:
            return None
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError("DC_MAIL_ALLOWED_HOSTS must be a list of host names")
        patterns: set[str] = set()
        for item in value:
            try:
                patterns.add(check_host_pattern(item.strip().lower()))
            except ValueError:
                raise ValueError(
                    "DC_MAIL_ALLOWED_HOSTS entries must be lowercase host names such as "
                    "relay.example.com or *.example.com (no address, port or scheme)"
                ) from None
        return sorted(patterns) or None

    @field_validator("mail_allowed_ports", mode="before")
    @classmethod
    def _ports(cls, value: object) -> object:
        value = _json_list("DC_MAIL_ALLOWED_PORTS", value)
        if not isinstance(value, list) or not value or not all(_is_port(p) for p in value):
            raise ValueError("DC_MAIL_ALLOWED_PORTS must be a non-empty list of ports 1 to 65535")
        return sorted(set(value))

    @field_validator("mail_graph_base_url")
    @classmethod
    def _graph_base(cls, value: str) -> str:
        if not _graph_url_is_safe(value):
            raise ValueError(
                "DC_MAIL_GRAPH_BASE_URL must be an https URL (plain http only for an internal host)"
            )
        return value.rstrip("/")

    @field_validator("mail_graph_token_url_template")
    @classmethod
    def _graph_token(cls, value: str) -> str:
        rest = value.replace(_TENANT_PLACEHOLDER, "tenant")
        if (
            value.count(_TENANT_PLACEHOLDER) != 1
            or "{" in rest
            or "}" in rest
            or not _graph_url_is_safe(rest)
        ):
            raise ValueError(
                "DC_MAIL_GRAPH_TOKEN_URL_TEMPLATE must be an https URL with one {tenant_id} "
                "(plain http only for an internal host)"
            )
        return value

    @model_validator(mode="after")
    def _login_is_all_or_nothing(self) -> Self:
        """A half-configured login would silently send unauthenticated: refuse it at startup."""
        has_user = bool(self.smtp_username)
        has_password = self.smtp_password is not None and bool(
            self.smtp_password.get_secret_value()
        )
        if has_user != has_password:
            raise ValueError(
                "smtp_username and smtp_password must be set together "
                "(the password is read from /run/secrets/smtp_password)"
            )
        return self

    @model_validator(mode="after")
    def _plaintext_only_for_internal_hosts(self) -> Self:
        """Plaintext SMTP is a dev mode (Mailpit): not towards a named relay, not with a login."""
        if self.smtp_tls != "none":
            return self
        if self.smtp_username:
            raise ValueError("SMTP credentials are never sent without TLS")
        if self.smtp_host and not is_internal_smtp_host(self.smtp_host):
            raise ValueError(
                "DC_SMTP_TLS=none is allowed only for a loopback, single-label or cluster .svc "
                "SMTP host; use starttls or implicit"
            )
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources = super().settings_customise_sources(
            settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
        )
        return tuple(
            _EnvWithoutSmtpPassword(settings_cls) if source is env_settings else source
            for source in sources
        )
