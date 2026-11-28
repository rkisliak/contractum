"""A reusable in-process SMTP server with real TLS, and a throwaway certificate authority.

Not a test module. The sink speaks EHLO, STARTTLS (through ``StreamWriter.start_tls``), implicit
TLS, AUTH PLAIN and AUTH LOGIN against one configured password (535 on any other), and records
the peer address of every connection and every delivered message. It runs on its own thread and
event loop, so it works under any test loop scope. The authority and the leaf certificate are
generated at fixture time with ``cryptography``; nothing here is a real credential.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import ssl
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_ONE_DAY = datetime.timedelta(days=1)


@dataclass(frozen=True)
class TestCa:
    """A throwaway CA and a server certificate for one DNS name signed by it."""

    __test__ = False  # not a pytest class

    ca_pem: bytes
    leaf_pem: bytes
    leaf_key_pem: bytes

    def write_ca(self, directory: Path) -> Path:
        """The CA certificate as a file, to be trusted through ``SSL_CERT_FILE``."""
        path = directory / "test-ca.pem"
        path.write_bytes(self.ca_pem)
        return path

    def server_context(self, directory: Path) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cert, key = directory / "leaf.pem", directory / "leaf.key"
        cert.write_bytes(self.leaf_pem)
        key.write_bytes(self.leaf_key_pem)
        context.load_cert_chain(cert, key)
        return context


def make_test_ca(san: str) -> TestCa:
    """Generate a CA (``keyCertSign``) and a leaf for the DNS name ``san`` with the extensions
    OpenSSL's strict verification wants (key identifiers, critical basic constraints)."""
    now = datetime.datetime.now(datetime.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test mail CA")])
    ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _ONE_DAY)
        .not_valid_after(now + _ONE_DAY)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(ca_ski, critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, san)]))
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _ONE_DAY)
        .not_valid_after(now + _ONE_DAY)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(san)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski),
            critical=False,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    return TestCa(
        ca_pem=ca_cert.public_bytes(pem),
        leaf_pem=leaf_cert.public_bytes(pem),
        leaf_key_pem=leaf_key.private_bytes(
            pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
    )


class _Wire:
    """One connection's line I/O. The reader and writer are re-read after STARTTLS."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer

    async def say(self, *lines: str) -> None:
        self.writer.write(b"".join(line.encode() + b"\r\n" for line in lines))
        await self.writer.drain()

    async def read(self) -> str:
        return (await self.reader.readline()).decode().rstrip("\r\n")

    async def ask(self, challenge: str) -> str:
        await self.say(f"334 {challenge}".rstrip())
        return await self.read()


@dataclass
class TlsSmtpSink:
    """Serve SMTP on 127.0.0.1 in one mode: ``starttls``, ``implicit`` or ``plain``."""

    mode: Literal["starttls", "implicit", "plain"] = "starttls"
    server_context: ssl.SSLContext | None = None
    username: str = "dc"
    password: str = ""
    offer_starttls: bool = True
    drop_connections: bool = False
    port: int = 0
    peers: list[str] = field(default_factory=list)
    ehlo_names: list[str] = field(default_factory=list)
    messages: list[tuple[str, list[str], bytes]] = field(default_factory=list)
    _loop: asyncio.AbstractEventLoop | None = None
    _thread: threading.Thread | None = None
    _server: asyncio.Server | None = None

    def start(self) -> None:
        """Serve from a thread with its own loop (callable from inside a running test loop)."""
        loop = asyncio.new_event_loop()
        self._loop = loop
        self._thread = threading.Thread(target=loop.run_forever, daemon=True)
        self._thread.start()
        ssl_context = self.server_context if self.mode == "implicit" else None

        async def _listen() -> asyncio.Server:
            return await asyncio.start_server(self._handle, "127.0.0.1", 0, ssl=ssl_context)

        self._server = asyncio.run_coroutine_threadsafe(_listen(), loop).result(timeout=5)
        self.port = self._server.sockets[0].getsockname()[1]

    def stop(self) -> None:
        if self._loop is None or self._thread is None or self._server is None:
            return
        server = self._server

        async def _close() -> None:
            server.close()
            await server.wait_closed()

        asyncio.run_coroutine_threadsafe(_close(), self._loop).result(timeout=5)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()
        self._loop = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.peers.append(str(writer.get_extra_info("peername")[0]))
        if self.drop_connections:
            writer.close()
            return
        try:
            await self._session(_Wire(reader, writer))
        except ConnectionError, ssl.SSLError, asyncio.IncompleteReadError:
            pass  # the client went away or failed its handshake: nothing to record
        finally:
            writer.close()

    def _login_ok(self, user: str, password: str) -> bool:
        return bool(self.password) and user == self.username and password == self.password

    async def _auth(self, wire: _Wire, line: str) -> bool:
        parts = line.split()
        if parts[1].upper() == "PLAIN":
            blob = parts[2] if len(parts) > 2 else await wire.ask("")
            _, user, password = base64.b64decode(blob).decode().split("\x00")
        else:
            user = base64.b64decode(await wire.ask("VXNlcm5hbWU6")).decode()
            password = base64.b64decode(await wire.ask("UGFzc3dvcmQ6")).decode()
        return self._login_ok(user, password)

    async def _session(self, wire: _Wire) -> None:
        secure = self.mode == "implicit"
        sender = ""
        rcpts: list[str] = []
        await wire.say("220 sink ESMTP")
        while line := await wire.read():
            verb = line.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                self.ehlo_names.append(line.partition(" ")[2])
                features = ["250-sink"]
                if self.mode == "starttls" and not secure and self.offer_starttls:
                    features.append("250-STARTTLS")
                if secure or self.mode == "plain":
                    features.append("250-AUTH PLAIN LOGIN")
                await wire.say(*features, "250 8BITMIME")
            elif verb == "STARTTLS" and self.mode == "starttls" and self.offer_starttls:
                assert self.server_context is not None
                await wire.say("220 go ahead")
                await wire.writer.start_tls(self.server_context)
                secure = True
            elif verb == "AUTH":
                if await self._auth(wire, line):
                    await wire.say("235 authenticated")
                else:
                    await wire.say("535 bad credentials")
            elif verb == "MAIL":
                sender = line.partition(":")[2].strip().strip("<>")
                rcpts = []
                await wire.say("250 ok")
            elif verb == "RCPT":
                rcpts.append(line.partition(":")[2].strip().strip("<>"))
                await wire.say("250 ok")
            elif verb == "DATA":
                await wire.say("354 end with <CRLF>.<CRLF>")
                data = b""
                while (chunk := await wire.reader.readline()) != b".\r\n":
                    data += chunk
                self.messages.append((sender, rcpts, data))
                await wire.say("250 queued")
            elif verb == "QUIT":
                await wire.say("221 bye")
                return
            else:
                await wire.say("250 ok")
