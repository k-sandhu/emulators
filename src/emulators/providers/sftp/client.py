"""Pure-Python async SSH-2.0 + SFTP v3 client for testing and consumer integration."""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import struct
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa, x25519

from .keys import (
    SshBuffer,
    parse_ssh_public_key_blob,
    public_key_to_ssh_blob,
    ssh_fingerprint_sha256,
    ssh_pack_bool,
    ssh_pack_mpint,
    ssh_pack_string,
    ssh_pack_uint32,
    ssh_pack_uint64,
    ssh_sign,
    ssh_verify,
)
from .sftp_proto import (
    SSH_FX_EOF,
    SSH_FX_OK,
    SSH_FXF_CREAT,
    SSH_FXF_READ,
    SSH_FXF_TRUNC,
    SSH_FXF_WRITE,
    SSH_FXP_ATTRS,
    SSH_FXP_CLOSE,
    SSH_FXP_DATA,
    SSH_FXP_EXTENDED,
    SSH_FXP_EXTENDED_REPLY,
    SSH_FXP_FSETSTAT,
    SSH_FXP_FSTAT,
    SSH_FXP_HANDLE,
    SSH_FXP_INIT,
    SSH_FXP_LSTAT,
    SSH_FXP_MKDIR,
    SSH_FXP_NAME,
    SSH_FXP_OPEN,
    SSH_FXP_OPENDIR,
    SSH_FXP_READ,
    SSH_FXP_READDIR,
    SSH_FXP_READLINK,
    SSH_FXP_REALPATH,
    SSH_FXP_REMOVE,
    SSH_FXP_RENAME,
    SSH_FXP_RMDIR,
    SSH_FXP_SETSTAT,
    SSH_FXP_STAT,
    SSH_FXP_STATUS,
    SSH_FXP_SYMLINK,
    SSH_FXP_VERSION,
    SSH_FXP_WRITE,
    SftpAttrs,
    frame_sftp_packet,
)
from .ssh import (
    CIPHER_SPECS,
    DH_GROUP14_G,
    DH_GROUP14_P,
    MAC_SPECS,
    SERVER_CIPHER_ALGS,
    SERVER_HOST_KEY_ALGS,
    SERVER_KEX_ALGS,
    SERVER_MAC_ALGS,
    SSH_DISCONNECT_BY_APPLICATION,
    SSH_MSG_CHANNEL_CLOSE,
    SSH_MSG_CHANNEL_DATA,
    SSH_MSG_CHANNEL_EOF,
    SSH_MSG_CHANNEL_OPEN,
    SSH_MSG_CHANNEL_OPEN_CONFIRMATION,
    SSH_MSG_CHANNEL_REQUEST,
    SSH_MSG_CHANNEL_SUCCESS,
    SSH_MSG_CHANNEL_WINDOW_ADJUST,
    SSH_MSG_DISCONNECT,
    SSH_MSG_KEXDH_INIT,
    SSH_MSG_KEXDH_REPLY,
    SSH_MSG_NEWKEYS,
    SSH_MSG_SERVICE_ACCEPT,
    SSH_MSG_SERVICE_REQUEST,
    SSH_MSG_USERAUTH_FAILURE,
    SSH_MSG_USERAUTH_PK_OK,
    SSH_MSG_USERAUTH_REQUEST,
    SSH_MSG_USERAUTH_SUCCESS,
    NegotiatedAlgorithms,
    SshAuthError,
    SshProtocolError,
    SshTransport,
    build_kexinit_payload,
    derive_ssh_key,
    negotiate_algorithms,
    parse_kexinit_payload,
    read_ssh_banner,
)

CLIENT_BANNER = b"SSH-2.0-EmulatorsSftpClient_1.0"


class SftpProtocolError(Exception):
    """Raised when the SFTP server returns a non-OK ``SSH_FXP_STATUS``."""

    def __init__(self, status: int, message: str = "") -> None:
        super().__init__(f"SFTP status {status}: {message}")
        self.status = status
        self.message = message


@dataclass(slots=True)
class SftpDirEntry:
    filename: str
    longname: str
    attrs: SftpAttrs


@dataclass(slots=True)
class SftpStatVfs:
    bsize: int
    frsize: int
    blocks: int
    bfree: int
    bavail: int
    files: int
    ffree: int
    favail: int
    fsid: int
    flag: int
    namemax: int


class SftpClient:
    """Async RFC 4251–4254 SSH2 + SFTP v3 client."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.transport = SshTransport(reader, writer)
        self.server_banner: bytes = b""
        self.negotiated: NegotiatedAlgorithms | None = None
        self.server_host_key_blob: bytes = b""
        self.server_host_key_fingerprint: str = ""
        self.session_id: bytes = b""
        self.sftp_version: int = 0
        self.sftp_extensions: dict[str, str] = {}
        self.pk_query_accepted: bool = False
        self._local_channel = 0
        self._remote_channel = 0
        self._remote_max_packet = 32768
        self._rx_buf = bytearray()
        self._req_id = 0
        self._closed = False

    @classmethod
    async def connect(
        cls,
        host: str,
        port: int,
        *,
        username: str,
        password: str | None = None,
        private_key: ed25519.Ed25519PrivateKey | rsa.RSAPrivateKey | None = None,
        key_algorithm: str | None = None,
        query_pubkey: bool = True,
        kex_algorithms: list[str] | tuple[str, ...] = SERVER_KEX_ALGS,
        host_key_algorithms: list[str] | tuple[str, ...] = SERVER_HOST_KEY_ALGS,
        ciphers: list[str] | tuple[str, ...] = SERVER_CIPHER_ALGS,
        macs: list[str] | tuple[str, ...] = SERVER_MAC_ALGS,
    ) -> SftpClient:
        """Establish an encrypted SSH2 session, authenticate, and start the SFTP v3 subsystem."""
        reader, writer = await asyncio.open_connection(host, port, limit=4 * 1024 * 1024)
        client = cls(reader, writer)
        try:
            await client._handshake(
                kex_algorithms=kex_algorithms,
                host_key_algorithms=host_key_algorithms,
                ciphers=ciphers,
                macs=macs,
            )
            await client._start_userauth()
            if private_key is not None:
                await client.auth_publickey(
                    username,
                    private_key,
                    algorithm=key_algorithm,
                    query_first=query_pubkey,
                )
            elif password is not None:
                await client.auth_password(username, password)
            else:
                methods = await client.auth_none(username)
                raise SshAuthError(f"Authentication required; server accepts: {methods}")
            await client._open_sftp_subsystem()
            return client
        except Exception:
            await client.close_connection()
            raise

    async def __aenter__(self) -> SftpClient:
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close_connection()

    async def close_connection(self) -> None:
        if self._closed:
            return
        self._closed = True
        with suppress(Exception):
            await self.transport.send_disconnect(SSH_DISCONNECT_BY_APPLICATION, "Client closing")
        self.writer.close()
        with suppress(Exception):
            await self.writer.wait_closed()

    # -- SSH2 handshake & auth -------------------------------------------------

    async def _handshake(
        self,
        *,
        kex_algorithms: list[str] | tuple[str, ...],
        host_key_algorithms: list[str] | tuple[str, ...],
        ciphers: list[str] | tuple[str, ...],
        macs: list[str] | tuple[str, ...],
    ) -> None:
        self.writer.write(CLIENT_BANNER + b"\r\n")
        await self.writer.drain()
        self.server_banner = await read_ssh_banner(self.reader)

        client_kexinit = build_kexinit_payload(
            kex_algs=kex_algorithms,
            host_key_algs=host_key_algorithms,
            cipher_algs=ciphers,
            mac_algs=macs,
        )
        await self.transport.send_packet(client_kexinit)
        server_kexinit = await self.transport.recv_packet()

        client_algs = parse_kexinit_payload(client_kexinit)
        server_algs = parse_kexinit_payload(server_kexinit)
        neg = negotiate_algorithms(client_algs, server_algs)
        self.negotiated = neg

        if neg.kex in ("curve25519-sha256", "curve25519-sha256@libssh.org"):
            client_eph = x25519.X25519PrivateKey.generate()
            client_pub = client_eph.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw
            )
            await self.transport.send_packet(bytes([SSH_MSG_KEXDH_INIT]) + ssh_pack_string(client_pub))
            reply_pkt = await self.transport.recv_packet()
            rbuf = SshBuffer(reply_pkt)
            if rbuf.read_byte() != SSH_MSG_KEXDH_REPLY:
                raise SshProtocolError("Expected SSH_MSG_KEX_ECDH_REPLY.")
            host_blob = rbuf.read_string()
            server_pub = rbuf.read_string()
            sig_blob = rbuf.read_string()
            shared_raw = client_eph.exchange(x25519.X25519PublicKey.from_public_bytes(server_pub))
            shared_int = int.from_bytes(shared_raw, "big")
            k_mpint = ssh_pack_mpint(shared_int)
            exchange_hash = hashlib.sha256(
                b"".join(
                    [
                        ssh_pack_string(CLIENT_BANNER),
                        ssh_pack_string(self.server_banner),
                        ssh_pack_string(client_kexinit),
                        ssh_pack_string(server_kexinit),
                        ssh_pack_string(host_blob),
                        ssh_pack_string(client_pub),
                        ssh_pack_string(server_pub),
                        k_mpint,
                    ]
                )
            ).digest()
        elif neg.kex == "diffie-hellman-group14-sha256":
            x = secrets.randbits(256) | (1 << 255)
            client_e = pow(DH_GROUP14_G, x, DH_GROUP14_P)
            await self.transport.send_packet(bytes([SSH_MSG_KEXDH_INIT]) + ssh_pack_mpint(client_e))
            reply_pkt = await self.transport.recv_packet()
            rbuf = SshBuffer(reply_pkt)
            if rbuf.read_byte() != SSH_MSG_KEXDH_REPLY:
                raise SshProtocolError("Expected SSH_MSG_KEXDH_REPLY.")
            host_blob = rbuf.read_string()
            server_f = rbuf.read_mpint()
            sig_blob = rbuf.read_string()
            if not (1 < server_f < DH_GROUP14_P - 1):
                raise SshProtocolError("Invalid DH server public value f.")
            shared_int = pow(server_f, x, DH_GROUP14_P)
            k_mpint = ssh_pack_mpint(shared_int)
            exchange_hash = hashlib.sha256(
                b"".join(
                    [
                        ssh_pack_string(CLIENT_BANNER),
                        ssh_pack_string(self.server_banner),
                        ssh_pack_string(client_kexinit),
                        ssh_pack_string(server_kexinit),
                        ssh_pack_string(host_blob),
                        ssh_pack_mpint(client_e),
                        ssh_pack_mpint(server_f),
                        k_mpint,
                    ]
                )
            ).digest()
        else:
            raise SshProtocolError(f"Unsupported KEX '{neg.kex}'.")

        _, host_pub = parse_ssh_public_key_blob(host_blob)
        if not ssh_verify(host_pub, sig_blob, exchange_hash, expected_algorithm=neg.host_key):
            raise SshProtocolError("Server host key signature verification failed.")

        self.server_host_key_blob = host_blob
        self.server_host_key_fingerprint = ssh_fingerprint_sha256(host_blob)
        self.session_id = exchange_hash

        await self.transport.send_packet(bytes([SSH_MSG_NEWKEYS]))
        server_newkeys = await self.transport.recv_packet()
        if server_newkeys[0] != SSH_MSG_NEWKEYS:
            raise SshProtocolError("Expected SSH_MSG_NEWKEYS from server.")

        c2s_key_len, c2s_iv_len = CIPHER_SPECS[neg.cipher_c2s]
        s2c_key_len, s2c_iv_len = CIPHER_SPECS[neg.cipher_s2c]
        _, c2s_mac_len = MAC_SPECS[neg.mac_c2s]
        _, s2c_mac_len = MAC_SPECS[neg.mac_s2c]

        iv_c2s = derive_ssh_key(k_mpint, exchange_hash, b"A", self.session_id, c2s_iv_len)
        iv_s2c = derive_ssh_key(k_mpint, exchange_hash, b"B", self.session_id, s2c_iv_len)
        key_c2s = derive_ssh_key(k_mpint, exchange_hash, b"C", self.session_id, c2s_key_len)
        key_s2c = derive_ssh_key(k_mpint, exchange_hash, b"D", self.session_id, s2c_key_len)
        mac_c2s = derive_ssh_key(k_mpint, exchange_hash, b"E", self.session_id, c2s_mac_len)
        mac_s2c = derive_ssh_key(k_mpint, exchange_hash, b"F", self.session_id, s2c_mac_len)

        self.transport.activate_send_keys(neg.cipher_c2s, key_c2s, iv_c2s, neg.mac_c2s, mac_c2s)
        self.transport.activate_recv_keys(neg.cipher_s2c, key_s2c, iv_s2c, neg.mac_s2c, mac_s2c)

    async def _start_userauth(self) -> None:
        await self.transport.send_packet(bytes([SSH_MSG_SERVICE_REQUEST]) + ssh_pack_string("ssh-userauth"))
        pkt = await self.transport.recv_packet()
        buf = SshBuffer(pkt)
        if buf.read_byte() != SSH_MSG_SERVICE_ACCEPT or buf.read_utf8() != "ssh-userauth":
            raise SshProtocolError("Server rejected ssh-userauth service request.")

    async def auth_none(self, username: str) -> list[str]:
        pkt = (
            bytes([SSH_MSG_USERAUTH_REQUEST])
            + ssh_pack_string(username)
            + ssh_pack_string("ssh-connection")
            + ssh_pack_string("none")
        )
        await self.transport.send_packet(pkt)
        resp = await self.transport.recv_packet()
        if resp[0] == SSH_MSG_USERAUTH_SUCCESS:
            return []
        if resp[0] == SSH_MSG_USERAUTH_FAILURE:
            buf = SshBuffer(resp)
            buf.read_byte()
            return buf.read_namelist()
        raise SshProtocolError(f"Unexpected userauth response {resp[0]}.")

    async def auth_password(self, username: str, password: str) -> None:
        pkt = (
            bytes([SSH_MSG_USERAUTH_REQUEST])
            + ssh_pack_string(username)
            + ssh_pack_string("ssh-connection")
            + ssh_pack_string("password")
            + ssh_pack_bool(False)
            + ssh_pack_string(password)
        )
        await self.transport.send_packet(pkt)
        resp = await self.transport.recv_packet()
        if resp[0] == SSH_MSG_USERAUTH_SUCCESS:
            return
        if resp[0] == SSH_MSG_USERAUTH_FAILURE:
            raise SshAuthError(f"Password authentication failed for '{username}'.")
        raise SshProtocolError(f"Unexpected password auth response {resp[0]}.")

    async def auth_publickey(
        self,
        username: str,
        private_key: ed25519.Ed25519PrivateKey | rsa.RSAPrivateKey,
        *,
        algorithm: str | None = None,
        query_first: bool = True,
    ) -> None:
        key_type, key_blob = public_key_to_ssh_blob(private_key.public_key())
        alg = algorithm or ("ssh-ed25519" if key_type == "ssh-ed25519" else "rsa-sha2-256")

        if query_first:
            query_pkt = (
                bytes([SSH_MSG_USERAUTH_REQUEST])
                + ssh_pack_string(username)
                + ssh_pack_string("ssh-connection")
                + ssh_pack_string("publickey")
                + ssh_pack_bool(False)
                + ssh_pack_string(alg)
                + ssh_pack_string(key_blob)
            )
            await self.transport.send_packet(query_pkt)
            resp = await self.transport.recv_packet()
            if resp[0] == SSH_MSG_USERAUTH_FAILURE:
                raise SshAuthError(f"Public key rejected during query for '{username}'.")
            if resp[0] != SSH_MSG_USERAUTH_PK_OK:
                raise SshProtocolError(f"Expected SSH_MSG_USERAUTH_PK_OK (60), got {resp[0]}.")
            self.pk_query_accepted = True

        signed_data = b"".join(
            [
                ssh_pack_string(self.session_id),
                bytes([SSH_MSG_USERAUTH_REQUEST]),
                ssh_pack_string(username),
                ssh_pack_string("ssh-connection"),
                ssh_pack_string("publickey"),
                ssh_pack_bool(True),
                ssh_pack_string(alg),
                ssh_pack_string(key_blob),
            ]
        )
        sig_blob = ssh_sign(private_key, alg, signed_data)
        auth_pkt = (
            bytes([SSH_MSG_USERAUTH_REQUEST])
            + ssh_pack_string(username)
            + ssh_pack_string("ssh-connection")
            + ssh_pack_string("publickey")
            + ssh_pack_bool(True)
            + ssh_pack_string(alg)
            + ssh_pack_string(key_blob)
            + ssh_pack_string(sig_blob)
        )
        await self.transport.send_packet(auth_pkt)
        resp = await self.transport.recv_packet()
        if resp[0] == SSH_MSG_USERAUTH_SUCCESS:
            return
        if resp[0] == SSH_MSG_USERAUTH_FAILURE:
            raise SshAuthError(f"Public key authentication failed for '{username}'.")
        raise SshProtocolError(f"Unexpected publickey auth response {resp[0]}.")

    async def _open_sftp_subsystem(self) -> None:
        open_pkt = (
            bytes([SSH_MSG_CHANNEL_OPEN])
            + ssh_pack_string("session")
            + ssh_pack_uint32(self._local_channel)
            + ssh_pack_uint32(2 * 1024 * 1024)
            + ssh_pack_uint32(32768)
        )
        await self.transport.send_packet(open_pkt)
        confirm = await self.transport.recv_packet()
        cbuf = SshBuffer(confirm)
        if cbuf.read_byte() != SSH_MSG_CHANNEL_OPEN_CONFIRMATION:
            raise SshProtocolError("Server failed to open SSH session channel.")
        _recipient = cbuf.read_uint32()
        self._remote_channel = cbuf.read_uint32()
        _remote_win = cbuf.read_uint32()
        self._remote_max_packet = cbuf.read_uint32()

        req_pkt = (
            bytes([SSH_MSG_CHANNEL_REQUEST])
            + ssh_pack_uint32(self._remote_channel)
            + ssh_pack_string("subsystem")
            + ssh_pack_bool(True)
            + ssh_pack_string("sftp")
        )
        await self.transport.send_packet(req_pkt)
        resp = await self.transport.recv_packet()
        if resp[0] != SSH_MSG_CHANNEL_SUCCESS:
            raise SshProtocolError("Server rejected 'sftp' subsystem request.")

        # SFTP v3 INIT -> VERSION
        await self._send_channel_data(frame_sftp_packet(SSH_FXP_INIT, ssh_pack_uint32(3)))
        pkt_type, body = await self._recv_sftp_packet()
        if pkt_type != SSH_FXP_VERSION:
            raise SshProtocolError(f"Expected SSH_FXP_VERSION (2), got {pkt_type}.")
        vbuf = SshBuffer(body)
        self.sftp_version = vbuf.read_uint32()
        while vbuf.remaining() > 0:
            ext_k = vbuf.read_utf8()
            ext_v = vbuf.read_utf8()
            self.sftp_extensions[ext_k] = ext_v

    # -- SFTP framing over SSH channel -----------------------------------------

    def _next_req_id(self) -> int:
        self._req_id += 1
        return self._req_id

    async def _send_channel_data(self, data: bytes) -> None:
        chunk_max = max(1024, min(self._remote_max_packet, 32768))
        pos = 0
        while pos < len(data):
            piece = data[pos : pos + chunk_max]
            pos += len(piece)
            pkt = (
                bytes([SSH_MSG_CHANNEL_DATA]) + ssh_pack_uint32(self._remote_channel) + ssh_pack_string(piece)
            )
            await self.transport.send_packet(pkt)

    async def _recv_sftp_packet(self) -> tuple[int, bytes]:
        while True:
            if len(self._rx_buf) >= 4:
                pkt_len = int(struct.unpack("!I", self._rx_buf[:4])[0])
                if len(self._rx_buf) >= 4 + pkt_len:
                    body = bytes(self._rx_buf[4 : 4 + pkt_len])
                    del self._rx_buf[: 4 + pkt_len]
                    return body[0], body[1:]
            ssh_pkt = await self.transport.recv_packet()
            buf = SshBuffer(ssh_pkt)
            msg = buf.read_byte()
            if msg == SSH_MSG_CHANNEL_DATA:
                _chan = buf.read_uint32()
                self._rx_buf.extend(buf.read_string())
            elif msg == SSH_MSG_CHANNEL_WINDOW_ADJUST:
                continue
            elif msg in (SSH_MSG_DISCONNECT, SSH_MSG_CHANNEL_EOF, SSH_MSG_CHANNEL_CLOSE):
                raise ConnectionResetError("SSH channel closed by server.")

    async def _request(self, pkt_type: int, payload: bytes) -> tuple[int, SshBuffer]:
        req_id = self._next_req_id()
        await self._send_channel_data(frame_sftp_packet(pkt_type, ssh_pack_uint32(req_id) + payload))
        resp_type, resp_body = await self._recv_sftp_packet()
        buf = SshBuffer(resp_body)
        resp_id = buf.read_uint32()
        if resp_id != req_id:
            raise SshProtocolError(f"Mismatched SFTP request id (expected {req_id}, got {resp_id}).")
        return resp_type, buf

    @staticmethod
    def _expect_ok(resp_type: int, buf: SshBuffer) -> None:
        if resp_type != SSH_FXP_STATUS:
            raise SshProtocolError(f"Expected SSH_FXP_STATUS, got {resp_type}.")
        code = buf.read_uint32()
        msg = buf.read_utf8()
        if code != SSH_FX_OK:
            raise SftpProtocolError(code, msg)

    @staticmethod
    def _raise_if_status(resp_type: int, buf: SshBuffer) -> None:
        if resp_type == SSH_FXP_STATUS:
            code = buf.read_uint32()
            msg = buf.read_utf8()
            raise SftpProtocolError(code, msg)

    # -- SFTP v3 operations ----------------------------------------------------

    async def realpath(self, path: str) -> str:
        resp_type, buf = await self._request(SSH_FXP_REALPATH, ssh_pack_string(path))
        self._raise_if_status(resp_type, buf)
        if resp_type != SSH_FXP_NAME:
            raise SshProtocolError(f"Expected SSH_FXP_NAME, got {resp_type}.")
        count = buf.read_uint32()
        if count < 1:
            raise SshProtocolError("Empty REALPATH response.")
        return buf.read_utf8()

    async def stat(self, path: str) -> SftpAttrs:
        resp_type, buf = await self._request(SSH_FXP_STAT, ssh_pack_string(path))
        self._raise_if_status(resp_type, buf)
        if resp_type != SSH_FXP_ATTRS:
            raise SshProtocolError(f"Expected SSH_FXP_ATTRS, got {resp_type}.")
        return SftpAttrs.decode(buf)

    async def lstat(self, path: str) -> SftpAttrs:
        resp_type, buf = await self._request(SSH_FXP_LSTAT, ssh_pack_string(path))
        self._raise_if_status(resp_type, buf)
        if resp_type != SSH_FXP_ATTRS:
            raise SshProtocolError(f"Expected SSH_FXP_ATTRS, got {resp_type}.")
        return SftpAttrs.decode(buf)

    async def fstat(self, handle: bytes) -> SftpAttrs:
        resp_type, buf = await self._request(SSH_FXP_FSTAT, ssh_pack_string(handle))
        self._raise_if_status(resp_type, buf)
        if resp_type != SSH_FXP_ATTRS:
            raise SshProtocolError(f"Expected SSH_FXP_ATTRS, got {resp_type}.")
        return SftpAttrs.decode(buf)

    async def setstat(
        self,
        path: str,
        *,
        size: int | None = None,
        uid: int | None = None,
        gid: int | None = None,
        permissions: int | None = None,
        atime: int | None = None,
        mtime: int | None = None,
    ) -> None:
        attrs = SftpAttrs(size=size, uid=uid, gid=gid, permissions=permissions, atime=atime, mtime=mtime)
        resp_type, buf = await self._request(SSH_FXP_SETSTAT, ssh_pack_string(path) + attrs.encode())
        self._expect_ok(resp_type, buf)

    async def fsetstat(
        self,
        handle: bytes,
        *,
        size: int | None = None,
        uid: int | None = None,
        gid: int | None = None,
        permissions: int | None = None,
        atime: int | None = None,
        mtime: int | None = None,
    ) -> None:
        attrs = SftpAttrs(size=size, uid=uid, gid=gid, permissions=permissions, atime=atime, mtime=mtime)
        resp_type, buf = await self._request(SSH_FXP_FSETSTAT, ssh_pack_string(handle) + attrs.encode())
        self._expect_ok(resp_type, buf)

    async def opendir(self, path: str) -> bytes:
        resp_type, buf = await self._request(SSH_FXP_OPENDIR, ssh_pack_string(path))
        self._raise_if_status(resp_type, buf)
        if resp_type != SSH_FXP_HANDLE:
            raise SshProtocolError(f"Expected SSH_FXP_HANDLE, got {resp_type}.")
        return buf.read_string()

    async def readdir(self, handle: bytes) -> list[SftpDirEntry] | None:
        resp_type, buf = await self._request(SSH_FXP_READDIR, ssh_pack_string(handle))
        if resp_type == SSH_FXP_STATUS:
            code = buf.read_uint32()
            msg = buf.read_utf8()
            if code == SSH_FX_EOF:
                return None
            raise SftpProtocolError(code, msg)
        if resp_type != SSH_FXP_NAME:
            raise SshProtocolError(f"Expected SSH_FXP_NAME, got {resp_type}.")
        count = buf.read_uint32()
        entries: list[SftpDirEntry] = []
        for _ in range(count):
            fname = buf.read_utf8()
            longname = buf.read_utf8()
            attrs = SftpAttrs.decode(buf)
            entries.append(SftpDirEntry(filename=fname, longname=longname, attrs=attrs))
        return entries

    async def listdir(self, path: str = "/") -> list[SftpDirEntry]:
        handle = await self.opendir(path)
        try:
            all_entries: list[SftpDirEntry] = []
            while True:
                batch = await self.readdir(handle)
                if batch is None:
                    break
                all_entries.extend(batch)
            return all_entries
        finally:
            await self.close(handle)

    async def open(self, path: str, pflags: int, *, attrs: SftpAttrs | None = None) -> bytes:
        payload = ssh_pack_string(path) + ssh_pack_uint32(pflags) + (attrs or SftpAttrs()).encode()
        resp_type, buf = await self._request(SSH_FXP_OPEN, payload)
        self._raise_if_status(resp_type, buf)
        if resp_type != SSH_FXP_HANDLE:
            raise SshProtocolError(f"Expected SSH_FXP_HANDLE, got {resp_type}.")
        return buf.read_string()

    async def read(self, handle: bytes, offset: int, length: int) -> bytes:
        payload = ssh_pack_string(handle) + ssh_pack_uint64(offset) + ssh_pack_uint32(length)
        resp_type, buf = await self._request(SSH_FXP_READ, payload)
        if resp_type == SSH_FXP_STATUS:
            code = buf.read_uint32()
            msg = buf.read_utf8()
            if code == SSH_FX_EOF:
                return b""
            raise SftpProtocolError(code, msg)
        if resp_type != SSH_FXP_DATA:
            raise SshProtocolError(f"Expected SSH_FXP_DATA, got {resp_type}.")
        return buf.read_string()

    async def write(self, handle: bytes, offset: int, data: bytes) -> None:
        payload = ssh_pack_string(handle) + ssh_pack_uint64(offset) + ssh_pack_string(data)
        resp_type, buf = await self._request(SSH_FXP_WRITE, payload)
        self._expect_ok(resp_type, buf)

    async def close(self, handle: bytes) -> None:
        resp_type, buf = await self._request(SSH_FXP_CLOSE, ssh_pack_string(handle))
        self._expect_ok(resp_type, buf)

    async def read_file(self, path: str, *, chunk_size: int = 32768) -> bytes:
        handle = await self.open(path, SSH_FXF_READ)
        try:
            out = bytearray()
            offset = 0
            while True:
                chunk = await self.read(handle, offset, chunk_size)
                if not chunk:
                    break
                out.extend(chunk)
                offset += len(chunk)
            return bytes(out)
        finally:
            await self.close(handle)

    async def write_file(
        self,
        path: str,
        data: bytes,
        *,
        chunk_size: int = 32768,
        permissions: int | None = None,
    ) -> None:
        attrs = SftpAttrs(permissions=permissions) if permissions is not None else SftpAttrs()
        handle = await self.open(path, SSH_FXF_WRITE | SSH_FXF_CREAT | SSH_FXF_TRUNC, attrs=attrs)
        try:
            offset = 0
            while offset < len(data):
                piece = data[offset : offset + chunk_size]
                await self.write(handle, offset, piece)
                offset += len(piece)
        finally:
            await self.close(handle)

    async def remove(self, path: str) -> None:
        resp_type, buf = await self._request(SSH_FXP_REMOVE, ssh_pack_string(path))
        self._expect_ok(resp_type, buf)

    async def mkdir(self, path: str, *, permissions: int | None = None) -> None:
        attrs = SftpAttrs(permissions=permissions) if permissions is not None else SftpAttrs()
        resp_type, buf = await self._request(SSH_FXP_MKDIR, ssh_pack_string(path) + attrs.encode())
        self._expect_ok(resp_type, buf)

    async def rmdir(self, path: str) -> None:
        resp_type, buf = await self._request(SSH_FXP_RMDIR, ssh_pack_string(path))
        self._expect_ok(resp_type, buf)

    async def rename(self, old_path: str, new_path: str) -> None:
        resp_type, buf = await self._request(
            SSH_FXP_RENAME, ssh_pack_string(old_path) + ssh_pack_string(new_path)
        )
        self._expect_ok(resp_type, buf)

    async def posix_rename(self, old_path: str, new_path: str) -> None:
        payload = (
            ssh_pack_string("posix-rename@openssh.com")
            + ssh_pack_string(old_path)
            + ssh_pack_string(new_path)
        )
        resp_type, buf = await self._request(SSH_FXP_EXTENDED, payload)
        self._expect_ok(resp_type, buf)

    async def symlink(self, target_path: str, link_path: str) -> None:
        resp_type, buf = await self._request(
            SSH_FXP_SYMLINK, ssh_pack_string(target_path) + ssh_pack_string(link_path)
        )
        self._expect_ok(resp_type, buf)

    async def readlink(self, path: str) -> str:
        resp_type, buf = await self._request(SSH_FXP_READLINK, ssh_pack_string(path))
        self._raise_if_status(resp_type, buf)
        if resp_type != SSH_FXP_NAME:
            raise SshProtocolError(f"Expected SSH_FXP_NAME, got {resp_type}.")
        count = buf.read_uint32()
        if count < 1:
            raise SshProtocolError("Empty READLINK response.")
        return buf.read_utf8()

    async def statvfs(self, path: str = "/") -> SftpStatVfs:
        payload = ssh_pack_string("statvfs@openssh.com") + ssh_pack_string(path)
        resp_type, buf = await self._request(SSH_FXP_EXTENDED, payload)
        self._raise_if_status(resp_type, buf)
        if resp_type != SSH_FXP_EXTENDED_REPLY:
            raise SshProtocolError(f"Expected SSH_FXP_EXTENDED_REPLY, got {resp_type}.")
        return SftpStatVfs(
            bsize=buf.read_uint64(),
            frsize=buf.read_uint64(),
            blocks=buf.read_uint64(),
            bfree=buf.read_uint64(),
            bavail=buf.read_uint64(),
            files=buf.read_uint64(),
            ffree=buf.read_uint64(),
            favail=buf.read_uint64(),
            fsid=buf.read_uint64(),
            flag=buf.read_uint64(),
            namemax=buf.read_uint64(),
        )
