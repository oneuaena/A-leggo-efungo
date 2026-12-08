"""Small HTTP/CONNECT proxy for one isolated desktop bridge.

All addresses are checked locally and connect() receives the checked sockaddr.
This process is the only workload connected to both Docker networks.
"""

import http.client
import ipaddress
import os
import select
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

PORT = 3128
TIMEOUT = 12
MAX_TUNNEL_SECONDS = 300
_HOPS = {"connection", "proxy-connection", "keep-alive", "transfer-encoding", "te", "trailer",
         "upgrade", "proxy-authorization", "proxy-authenticate"}
_TRANSITION_NETWORKS = tuple(ipaddress.ip_network(net) for net in ("64:ff9b::/96", "64:ff9b:1::/48", "2001::/32", "2002::/16"))


class BlockedAddress(ValueError):
    pass


def is_public(address):
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return (ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_loopback
            and not ip.is_link_local and not ip.is_unspecified
            and not any(ip in network for network in _TRANSITION_NETWORKS))


def _connect_via_docker_proxy(ip, port):
    # An owner can opt into the Docker client's managed HTTP proxy. Send the
    # already-checked numeric address so the upstream cannot re-resolve the
    # untrusted browser hostname. TLS is still end-to-end from the browser.
    setting = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or ""
    proxy = urlsplit(setting)
    if proxy.scheme != "http" or not proxy.hostname or proxy.username is not None or proxy.password is not None:
        raise OSError("Configured Docker HTTP proxy unavailable")
    connection = http.client.HTTPConnection(proxy.hostname, proxy.port or 80, timeout=TIMEOUT)
    connection.set_tunnel(f"[{ip}]" if ":" in ip else ip, port)
    try:
        connection.connect()
        stream = connection.sock
        connection.sock = None
        return stream
    finally:
        connection.close()


def connect_public(host, port):
    if not host or "%" in host or port not in {80, 443}:
        raise BlockedAddress("Destination is outside the public browser policy")
    addresses = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    if not addresses or any(not is_public(address[4][0]) for address in addresses):
        raise BlockedAddress("Private and non-global destinations are blocked")
    use_docker_proxy = os.environ.get("ALEGGO_EGRESS_USE_DOCKER_PROXY") == "1"
    for family, kind, protocol, _, sockaddr in addresses:
        if use_docker_proxy:
            try:
                return _connect_via_docker_proxy(sockaddr[0], port)
            except (OSError, ValueError):
                continue
        connection = socket.socket(family, kind, protocol)
        try:
            connection.settimeout(TIMEOUT)
            connection.connect(sockaddr)
            return connection
        except OSError:
            connection.close()
    raise OSError("Public destination unavailable")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        self.request.settimeout(TIMEOUT)
        super().setup()

    def log_message(self, format, *args):
        # Browsing destinations, path fragments and credentials stay out of logs.
        return

    def do_CONNECT(self):
        try:
            url = urlsplit("//" + self.path)
            if url.username is not None or url.password is not None or url.path or url.query or url.fragment:
                raise BlockedAddress("Invalid CONNECT target")
            upstream = connect_public(url.hostname, url.port)
        except ValueError:
            self.send_error(403, "Destination blocked")
            return
        except OSError:
            self.send_error(502, "Destination unavailable")
            return
        with upstream:
            self.send_response_only(200, "Connection Established")
            self.end_headers()
            self.close_connection = True
            end = time.monotonic() + MAX_TUNNEL_SECONDS
            try:
                while time.monotonic() < end:
                    ready, _, _ = select.select([self.connection, upstream], [], [], TIMEOUT)
                    if not ready:
                        break
                    for source in ready:
                        chunk = source.recv(65536)
                        if not chunk:
                            return
                        destination = upstream if source is self.connection else self.connection
                        destination.sendall(chunk)
            except OSError:
                return

    def _http_request(self):
        try:
            url = urlsplit(self.path)
            if url.scheme != "http" or url.username is not None or url.password is not None:
                raise BlockedAddress("Absolute plain HTTP URL required")
            upstream = connect_public(url.hostname, url.port or 80)
        except ValueError:
            self.send_error(403, "Destination blocked")
            return
        except OSError:
            self.send_error(502, "Destination unavailable")
            return
        self.close_connection = True
        with upstream:
            client = http.client.HTTPConnection(url.hostname, url.port or 80, timeout=TIMEOUT)
            client.sock = upstream
            path = (url.path or "/") + (("?" + url.query) if url.query else "")
            connection_tokens = {part.strip().lower() for part in self.headers.get("Connection", "").split(",")}
            headers = {name: value for name, value in self.headers.items()
                       if name.lower() not in _HOPS | connection_tokens | {"host", "content-length"}}
            headers["Host"] = url.netloc
            headers["Connection"] = "close"
            try:
                client.request(self.command, path, headers=headers)
                response = client.getresponse()
            except (OSError, http.client.HTTPException, ValueError):
                self.send_error(502, "Destination unavailable")
                return
            self.send_response(response.status)
            tokens = {part.strip().lower() for part in response.getheader("Connection", "").split(",")}
            for name, value in response.getheaders():
                if name.lower() not in _HOPS | tokens | {"content-length"}:
                    self.send_header(name, value)
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                if self.command == "GET":
                    while chunk := response.read(65536):
                        self.wfile.write(chunk)
            except (OSError, http.client.HTTPException):
                return

    do_GET = _http_request
    do_HEAD = _http_request


class Proxy(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, network):
        self.network = network
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(("0.0.0.0", PORT), Handler)

    def verify_request(self, request, client_address):
        return ipaddress.ip_address(client_address[0]) in self.network

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


if __name__ == "__main__":
    network = ipaddress.ip_network(os.environ["ALEGGO_DESKTOP_SUBNET"])
    Proxy(network).serve_forever()
