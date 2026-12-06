"""Bounded retrieval of actual structured vehicle listings from public websites."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

from app.core.exceptions import AppException

MAX_INVENTORY_BYTES = 2 * 1024 * 1024


def validate_website_url(value: str | None) -> str | None:
    value = (value or "").strip()
    if not value:
        return None
    parsed = urlsplit(value)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Enter a public http or https website URL without credentials.")
    if parsed.hostname.lower() == "localhost" or parsed.port not in {None, 80, 443}:
        raise ValueError("Enter a public website on the standard http/https port.")
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise ValueError("Private or local website addresses are not allowed.")
    return value


def assert_public_destination(url: str) -> list[str]:
    validate_website_url(url)
    host = urlsplit(url).hostname
    addresses = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError("Website must resolve only to public addresses.")
    return list(dict.fromkeys(item[4][0] for item in addresses))


class InventoryParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self._script = None
        self.documents = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("type", "").lower() == "application/ld+json":
            self._script = []
        if tag == "a" and attrs.get("href"):
            href = attrs["href"]
            if any(word in href.lower() for word in ("inventory", "vehicles", "used-cars", "new-cars")):
                self.links.append(href)

    def handle_data(self, data):
        if self._script is not None:
            self._script.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._script is not None:
            try:
                self.documents.append(json.loads("".join(self._script)))
            except ValueError:
                pass
            self._script = None


def extract_vehicles(documents: list, base_url: str) -> list[dict]:
    rows = []

    def visit(node):
        if isinstance(node, list):
            for item in node:
                visit(item)
        elif isinstance(node, dict):
            kinds = node.get("@type") or []
            kinds = [kinds] if isinstance(kinds, str) else kinds
            if any(kind in {"Car", "Vehicle", "Product"} for kind in kinds):
                name = str(node.get("name") or "").strip()
                model = node.get("model") or ""
                if isinstance(model, dict):
                    model = model.get("name") or ""
                brand = node.get("brand") or node.get("manufacturer") or ""
                if isinstance(brand, dict):
                    brand = brand.get("name") or ""
                offers = node.get("offers") or {}
                if isinstance(offers, list):
                    offers = next((item for item in offers if isinstance(item, dict)), {})
                if not isinstance(offers, dict):
                    offers = {}
                availability = str(offers.get("availability") or "")
                if any(status in availability for status in ("OutOfStock", "SoldOut", "Discontinued")):
                    return
                image = node.get("image")
                if isinstance(image, list):
                    image = image[0] if image else None
                if isinstance(image, dict):
                    image = image.get("url") or image.get("contentUrl")
                mileage = node.get("mileageFromOdometer")
                if isinstance(mileage, dict):
                    mileage = " ".join(str(mileage.get(key) or "") for key in ("value", "unitText")).strip()
                if name or model:
                    rows.append({"name": name, "make": str(brand), "model": str(model),
                        "year": node.get("vehicleModelDate") or node.get("productionDate"),
                        "trim": node.get("vehicleConfiguration"), "vin": node.get("vehicleIdentificationNumber"),
                        "price": offers.get("price"), "currency": offers.get("priceCurrency"),
                        "mileage": mileage, "status": availability.rsplit("/", 1)[-1] or "Listed; verify availability",
                        "image_url": urljoin(base_url, image) if isinstance(image, str) else None,
                        "details_url": urljoin(base_url, str(node.get("url") or offers.get("url") or base_url)),
                        "source": "business_website", "source_url": base_url})
            for key in ("@graph", "itemListElement", "item", "mainEntity"):
                if key in node:
                    visit(node[key])

    visit(documents)
    return rows[:100]


async def _fetch_page(url: str) -> tuple[str, str]:
    for _ in range(4):
        addresses = await asyncio.to_thread(assert_public_destination, url)
        original = httpx.URL(url)
        # Connect to the checked IP, while retaining the website's Host and TLS
        # identity. A second DNS lookup must not bypass the private-address check.
        address = next((address for address in addresses if ":" not in address), addresses[0])
        destination = original.copy_with(host=address)
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", destination,
                headers={"User-Agent": "GoCustify-Inventory/1.0", "Host": original.netloc.decode("ascii")},
                extensions={"sni_hostname": original.host}) as response:
                if response.is_redirect and response.headers.get("location"):
                    url = urljoin(url, response.headers["location"])
                    continue
                response.raise_for_status()
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > MAX_INVENTORY_BYTES:
                        raise ValueError("Inventory page exceeds the download limit.")
                return content.decode("utf-8", errors="replace"), url
    raise ValueError("Too many inventory redirects.")


async def read_website_inventory(url: str) -> list[dict]:
    try:
        async with asyncio.timeout(12):
            html, final_url = await _fetch_page(url)
            parser = InventoryParser()
            parser.feed(html)
            rows = extract_vehicles(parser.documents, final_url)
            if rows:
                return rows
            # A homepage may link to inventory. Read at most two same-origin pages.
            links = list(dict.fromkeys(urljoin(final_url, href) for href in parser.links))
            for link in [link for link in links if urlsplit(link).netloc == urlsplit(final_url).netloc][:2]:
                page, page_url = await _fetch_page(link)
                listing = InventoryParser()
                listing.feed(page)
                rows.extend(extract_vehicles(listing.documents, page_url))
            return rows[:100]
    except (ValueError, OSError, httpx.HTTPError, TimeoutError) as exc:
        raise AppException(502, "INVENTORY_UNAVAILABLE", "Live vehicle inventory could not be verified. The sales team should confirm availability.") from exc
