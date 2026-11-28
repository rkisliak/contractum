"""The Microsoft Graph transport slot of the dispatch.

The sending itself is added here later; until then a Graph send is refused with the closed code
``graph-error``, so a stored Graph setup never falls back to SMTP.
"""

from __future__ import annotations

import httpx
from dc_core.mail import MailGraphConfig, MailSendOut

from dc_mail.settings import MailSettings
from dc_mail.transport import DeliveryFailed, MailMessage


class GraphTransport:
    """Sends through Microsoft Graph as the stored mailbox, with the stored client secret."""

    def __init__(self, settings: MailSettings, http: httpx.AsyncClient) -> None:
        self._settings = settings
        self._http = http

    async def send(self, target: MailGraphConfig, secret: str, message: MailMessage) -> MailSendOut:
        raise DeliveryFailed("graph-error")
