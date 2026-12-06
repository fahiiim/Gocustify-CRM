"""Inventory HTTP boundaries are verified with an in-process transport."""
import asyncio
import socket

import httpx
import pytest

from app.core.exceptions import AppException
from app.services.smartflow import vehicle_inventory as inventory


def install_transport(monkeypatch, handler):
    original_client = httpx.AsyncClient
    monkeypatch.setattr(inventory.httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])


def test_inventory_connects_only_to_the_validated_ip_and_retains_tls_identity(monkeypatch):
    def respond(request):
        assert request.url.host == "93.184.216.34"
        assert request.headers["Host"] == "dealer.example"
        assert request.extensions["sni_hostname"] == "dealer.example"
        return httpx.Response(200, text='<script type="application/ld+json">{"@type":"Car","name":"Actual sedan"}</script>')
    install_transport(monkeypatch, respond)
    result = asyncio.run(inventory.read_website_inventory("https://dealer.example/inventory"))
    assert result[0]["name"] == "Actual sedan"
    assert result[0]["source_url"] == "https://dealer.example/inventory"


def test_inventory_redirect_cannot_reach_a_private_destination(monkeypatch):
    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(302, headers={"location": "http://169.254.169.254/inventory"})
    install_transport(monkeypatch, respond)
    with pytest.raises(AppException) as error:
        asyncio.run(inventory.read_website_inventory("https://dealer.example/"))
    assert error.value.code == "INVENTORY_UNAVAILABLE" and len(requests) == 1


def test_inventory_downloads_have_a_size_limit(monkeypatch):
    install_transport(monkeypatch, lambda request: httpx.Response(200, content=b"x" * (inventory.MAX_INVENTORY_BYTES + 1)))
    with pytest.raises(AppException) as error:
        asyncio.run(inventory.read_website_inventory("https://dealer.example/"))
    assert error.value.code == "INVENTORY_UNAVAILABLE"
