"""HTTP client for talking to a node.

Without a token you are an ordinary outsider: you may send payments, blocks and
chains, and the node checks them. With the network token you are trusted to
operate the node or, if you also give a peer name, to act as another bank.
"""

import requests

from .errors import ValidationError


class NodeOffline(Exception):
    pass


class NodeClient:
    def __init__(self, url: str, token: str | None = None, peer_name: str | None = None):
        self.url = url.rstrip("/")
        self.headers = {}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        if peer_name:
            self.headers["X-Peer"] = peer_name

    def _call(self, method: str, path: str, **kwargs):
        try:
            with requests.Session() as session:
                session.trust_env = False  # ignore system proxies
                response = session.request(
                    method, self.url + path, timeout=(1, 30), headers=self.headers, allow_redirects=False, **kwargs
                )
            body = response.json()
        except requests.RequestException as error:
            raise NodeOffline(f"Node {self.url} is not reachable") from error
        if response.status_code == 503:
            raise NodeOffline(body.get("message", "Node is disconnected"))
        if not response.ok:
            raise ValidationError(body.get("code", "error"), body.get("message", "Request failed"))
        return body

    def get(self, path: str):
        return self._call("GET", path)

    def post(self, path: str, data=None):
        return self._call("POST", path, json=data if data is not None else {})
