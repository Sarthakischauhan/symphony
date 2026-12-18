from __future__ import annotations

import urllib.request
from typing import Optional

import httpcore
import httpx

LIMITS = httpx.Limits(max_connections=100, max_keepalive_connections=100)


class ConnectionPool(httpcore.AsyncConnectionPool):
    def _assign_requests_to_connections(self) -> list[httpcore.AsyncConnectionInterface]:
        closing: list[httpcore.AsyncConnectionInterface] = []
        reserved = {request.connection for request in self._requests if request.connection is not None}
        idle = sum(1 for connection in self._connections if connection.is_idle())

        for connection in list(self._connections):
            if connection.is_closed():
                self._connections.remove(connection)
            elif connection in reserved:
                continue
            elif connection.has_expired():
                self._connections.remove(connection)
                closing.append(connection)
                idle -= connection.is_idle()
            elif not connection.is_idle():
                self._connections.remove(connection)
                closing.append(connection)
            elif idle > self._max_keepalive_connections:
                self._connections.remove(connection)
                closing.append(connection)
                idle -= 1

        available = [
            connection
            for connection in self._connections
            if connection.is_available() and connection not in reserved
        ]
        for pool_request in [request for request in self._requests if request.is_queued()]:
            origin = pool_request.request.url.origin
            connection = next(
                (candidate for candidate in available if candidate.can_handle_request(origin)),
                None,
            )
            if connection is not None:
                available.remove(connection)
            elif len(self._connections) < self._max_connections:
                connection = self.create_connection(origin)
                self._connections.append(connection)
            elif available:
                stale = available.pop(0)
                self._connections.remove(stale)
                closing.append(stale)
                connection = self.create_connection(origin)
                self._connections.append(connection)
            else:
                continue
            pool_request.assign_to_connection(connection)
        return closing


class PooledTransport(httpx.AsyncHTTPTransport):
    def __init__(self, limits: httpx.Limits = LIMITS) -> None:
        self._pool = ConnectionPool(
            ssl_context=httpx.create_ssl_context(),
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
        )


def provider_client(transport: Optional[httpx.AsyncBaseTransport] = None) -> httpx.AsyncClient:
    if transport is None and not urllib.request.getproxies():
        transport = PooledTransport()
    return httpx.AsyncClient(transport=transport)
