"""URL extraction and cleaning driven by ``assets/links.jsonc``."""

import asyncio
import base64
import fnmatch
import html
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urljoin, urlparse, urlunparse

import aiohttp
from aiogram.types import Message
from nio import AsyncClient

from config import config

REDIRECTS = {301, 302, 303, 307, 308}
URL_RE = re.compile(r"https?://[^\s<>\"']+")
DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/136 Safari/537.36"


def _load_rules():
    text = (Path(__file__).parents[1] / "assets" / "links.jsonc").read_text(encoding="utf-8")
    output, quoted, escaped, index = [], False, False, 0
    while index < len(text):
        char = text[index]
        if char == '"' and not escaped:
            quoted = not quoted
        if not quoted and char == "/" and index + 1 < len(text) and text[index + 1] == "/":
            index = text.find("\n", index)
            if index < 0:
                break
            continue
        output.append(char)
        escaped = char == "\\" and not escaped
        if char != "\\":
            escaped = False
        index += 1
    return json.loads("".join(output))


RULES = _load_rules()


def _host(url):
    return (urlparse(url).hostname or "").lower().rstrip(".")


def _matches(rule, url):
    host, domain = _host(url), rule.get("domain")
    if rule.get("url_pattern"):
        return bool(re.search(rule["url_pattern"], url, re.I))
    if rule.get("url"):
        return fnmatch.fnmatch(url, rule["url"])
    domains = [domain] if isinstance(domain, str) else domain or []
    if domain == "*" or any(host == item.lstrip("*.") or host.endswith("." + item.lstrip("*.")) for item in domains):
        return True
    return False


def _rules(kind, url):
    return [rule for rule in RULES.get(kind, []) if _matches(rule, url)]


def _apply_replacements(url, *, hosts=False):
    """Apply configured literal URL replacements in declaration order."""
    for rule in _rules("others", url):
        if rule.get("type") != "replace" or not rule.get("from"):
            continue
        if (rule.get("scope") == "host") != hosts:
            continue
        if hosts:
            parsed = urlparse(url)
            if parsed.hostname == rule["from"]:
                url = urlunparse(parsed._replace(netloc=rule.get("to", "") + (f":{parsed.port}" if parsed.port else "")))
        elif rule.get("scope") == "path_to_query":
            parsed = urlparse(url)
            if parsed.path.startswith(rule["from"]):
                value = parsed.path[len(rule["from"]):].split("/", 1)[0]
                if value:
                    query = [(rule["query_key"], value)] + parse_qsl(parsed.query, keep_blank_values=True)
                    url = urlunparse(parsed._replace(netloc=rule.get("host_to", parsed.netloc), path=rule.get("to", ""), query=urlencode(query)))
        else:
            url = url.replace(rule["from"], rule.get("to", ""), int(rule.get("times", 1)))
    return url


def _skip_redirect(url):
    return any(rule.get("type") == "redirect" and rule.get("skip_if_no_query") and not urlparse(url).query for rule in _rules("others", url))


def _query(url, values):
    return urlunparse(urlparse(url)._replace(query=urlencode(values, doseq=True)))


def _clean_params(url):
    pairs = parse_qsl(urlparse(url).query, keep_blank_values=True)
    matched = _rules("whitelists", url)
    if matched:
        rule = max(enumerate(matched), key=lambda pair: (bool(pair[1].get("url") or pair[1].get("url_pattern")), pair[0]))[1]
        keep = rule.get("keep", [])
        pairs = [(key, value) for key, value in pairs if key in keep]
    for rule in _rules("blacklists", url):
        patterns = rule.get("remove", [])
        regexes = rule.get("remove_regex", [])
        pairs = [(key, value) for key, value in pairs if not any(fnmatch.fnmatch(key, pattern) for pattern in patterns) and not any(re.fullmatch(pattern, key) for pattern in regexes)]
    return _query(url, pairs)


def extract_tb_url_from_html(content):
    match = re.search(r"var url = ['\"]([^'\"]+)['\"]", content)
    return html.unescape(match.group(1)) if match else None


def check_meta_refresh(content):
    match = re.search(r"<meta[^>]+http-equiv=['\"]refresh['\"][^>]+content=['\"][^;]+;\s*url=([^'\">]+)", content, re.I)
    return html.unescape(match.group(1).strip()) if match else None


async def extend_short_urls(url):
    headers = {"User-Agent": RULES.get("defaults", {}).get("user_agent") or DEFAULT_UA}
    async with aiohttp.ClientSession(headers=headers) as session:
        for _ in range(5):
            target, should_continue = await _redirect_once(url, session)
            if target == url or not should_continue or not RULES.get("defaults", {}).get("follow_redirects", True):
                return target
            url = target
    return url


async def _redirect_once(url, session):
    redirect_rule = next((rule for rule in _rules("others", url) if rule.get("type") == "redirect" and not rule.get("skip_if_no_query")), None)
    method = redirect_rule.get("method", "HEAD").upper() if redirect_rule else "GET"
    async with session.request(method, url, allow_redirects=False) as response:
        content = await response.text(errors="ignore")
        for rule in _rules("others", url):
            target = None
            if rule.get("type") == "extract_from_response":
                match = re.search(rule["regex"], content)
                target = html.unescape(match.group(1)) if match else None
            elif rule.get("type") == "html_meta":
                target = check_meta_refresh(content)
            elif rule.get("type") == "redirect" and response.status in REDIRECTS:
                target = response.headers.get("Location")
            if target:
                return urljoin(url, target), rule.get("continue", True)
        if response.status in REDIRECTS | {304} and response.headers.get("Location"):
            target = urljoin(url, response.headers["Location"])
            return (url if target.rstrip("/") == url.rstrip("/") else target), True
        if response.status == 200 and (target := check_meta_refresh(content)):
            return urljoin(url, target), True
    return url, False


async def process_url(url):
    original = url
    if _skip_redirect(url):
        return None
    url = _apply_replacements(url)
    for rule in _rules("others", url):
        if rule.get("type") == "target" and (value := parse_qs(urlparse(url).query).get(rule.get("from", "target"), [None])[0]):
            if rule.get("is_base64"):
                value = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()
            url = unquote(value)
            break
    if not _rules("whitelists", url) or _host(url) in {"mobile.yangkeduo.com", "www.iesdouyin.com"}:
        url = await extend_short_urls(url)
    url = _apply_replacements(url)
    url = _clean_params(url)
    url = _apply_replacements(url, hosts=True)
    return url if url != original else None


async def clean_link_in_text(text):
    urls = [url.rstrip(".,!?;:)") for url in URL_RE.findall(text)]
    if not urls:
        return None
    return [url for url in await asyncio.gather(*(process_url(url) for url in urls)) if url]


async def handle_tg_links(message: Message):
    if not await config.is_feature_enabled("link", message.chat.id):
        return
    if (text := (message.text or message.caption)) and (urls := await clean_link_in_text(text)):
        await message.reply(f"Cleaned URL: <blockquote expandable>{'\n\n'.join(urls)}</blockquote>\n", disable_web_page_preview=True)


async def handle_matrix_links(room, event, client: AsyncClient):
    if not await config.is_feature_enabled("link", room.room_id):
        return None
    if event.body and (urls := await clean_link_in_text(event.body)):
        await client.room_send(room_id=room.room_id, message_type="m.room.message", content={"msgtype": "m.text", "body": "Cleaned URL: \n\n" + "\n".join(urls), "m.relates_to": {"m.in_reply_to": {"event_id": event.event_id}}})
