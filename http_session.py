"""
HTTP session management module.
Provides HTTP/1.1 session with TCP_NODELAY, connection pooling,
keep-alive pre-warming, and warm RTT probing.
"""

import socket
import threading
import time
from typing import Dict, Optional

import urllib3
from urllib3.connection import HTTPConnection


class HTTP11Session:
    """HTTP/1.1 session with connection pooling and TCP_NODELAY for minimal latency."""

    def __init__(self) -> None:
        """Initialize the HTTP session with connection pool and TCP_NODELAY."""
        socket_options = list(HTTPConnection.default_socket_options) + [
            (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        ]
        self.http = urllib3.PoolManager(
            maxsize=100,
            retries=False,
            timeout=urllib3.Timeout(connect=3.0, read=15.0),
            headers={},
            socket_options=socket_options,
        )

    def make_request(
        self,
        method: str,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        body: Optional[bytes] = None,
    ) -> Optional[urllib3.HTTPResponse]:
        """
        Make an HTTP request.

        Args:
            method: HTTP method (GET, POST, etc.)
            url: The request URL.
            headers: Optional request headers.
            body: Optional request body.

        Returns:
            HTTPResponse if successful, None if failed.
        """
        try:
            request_headers = {}
            if headers:
                request_headers.update(headers)
                request_headers['Content-Type'] = 'application/json; charset=utf-8'

            if method == 'POST':
                if body is None:
                    body = '{"is_retry":true}'.encode('utf-8')
                request_headers['Content-Length'] = str(len(body))
                request_headers['Accept-Encoding'] = 'gzip, deflate, br'
                request_headers['User-Agent'] = 'okhttp/4.12.0'
                request_headers['Connection'] = 'keep-alive'

            response = self.http.request(
                method,
                url,
                headers=request_headers,
                body=body,
                preload_content=False,
            )
            return response
        except urllib3.exceptions.HTTPError:
            return None
        except Exception:
            return None

    def prewarm_pool(self, url: str, count: int = 30, timeout: float = 2.2) -> int:
        """
        Pre-establish keep-alive TLS connections using unauthenticated GET requests.

        Args:
            url: Target URL to warm connections against.
            count: Number of parallel connections to open.
            timeout: Read timeout in seconds per probe so stalled sockets never delay burst.

        Returns:
            int: Count of connections that succeeded.
        """
        probe_headers = {
            "User-Agent": "okhttp/4.12.0",
            "Connection": "keep-alive",
        }
        req_timeout = urllib3.Timeout(connect=1.8, read=timeout)
        lock = threading.Lock()
        success_count = 0

        def _warm_one() -> None:
            nonlocal success_count
            try:
                response = self.http.request(
                    "GET",
                    url,
                    headers=probe_headers,
                    timeout=req_timeout,
                    preload_content=False,
                )
                _ = response.data
                response.release_conn()
                with lock:
                    success_count += 1
            except Exception:
                pass

        threads = [threading.Thread(target=_warm_one) for _ in range(count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        return success_count

    def measure_warm_rtt(self, url: str, samples: int = 1, timeout: float = 1.5) -> Optional[float]:
        """
        Measure warm HTTPS round-trip time in milliseconds reusing a pooled connection.

        Args:
            url: Target URL to probe.
            samples: Number of sequential probes.
            timeout: Read timeout in seconds per probe.

        Returns:
            Optional[float]: Minimum observed RTT in ms, or None if all probes failed.
        """
        probe_headers = {
            "User-Agent": "okhttp/4.12.0",
            "Connection": "keep-alive",
        }
        req_timeout = urllib3.Timeout(connect=1.0, read=timeout)
        rtts: list[float] = []

        for _ in range(samples):
            try:
                t0 = time.perf_counter()
                response = self.http.request(
                    "GET",
                    url,
                    headers=probe_headers,
                    timeout=req_timeout,
                    preload_content=False,
                )
                _ = response.data
                response.release_conn()
                rtts.append((time.perf_counter() - t0) * 1000.0)
            except Exception:
                pass

        return min(rtts) if rtts else None
