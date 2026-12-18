"""Deterministic recipe execution and persistent queue supervision."""
import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import resource
import signal
import socket
import sys
import tempfile
import time
import uuid
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout, async_playwright, expect
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .browser import SCROLL, scroll_result
from .contract import origin, read_link
from .events import ARM, submission
from .proxy_settings import profiles
from .extracted_dom import collect_structure
from .visual import compare_pngs, private_screenshot

Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")]
Text = Annotated[str, Field(min_length=1, max_length=200)]
Selector = Annotated[str, Field(min_length=1, max_length=500)]
CHALLENGE = re.compile(r"verify (you are|you're) human|checking your browser|complete the captcha", re.I)
LOGGER = logging.getLogger(__name__)
TERMINAL = {"completed", "failed", "cancelled", "timed_out", "interrupted"}
READ_ONLY_ACTIONS = {"open", "back", "forward", "reload", "click", "new", "close", "visible", "hidden",
                     "text", "extract", "scroll", "wait", "screenshot", "compare", "html"}
KEYS = ("Enter", "Escape", "Tab", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Space", "Home", "End", "Backspace")
WAIT_STATES = {"visible", "hidden", "attached", "detached", "enabled", "disabled", "stable"}
ASSERTION_OPS = {"text", "visible", "hidden", "verify"}
SAFE_RELATIVE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}(?:/[A-Za-z0-9][A-Za-z0-9_.-]{0,127}){0,7}$")
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
MAX_FIXTURE_BYTES = 5_000_000
FORM_INVALID = """el => {
    const form = el.form;
    if (!form) return [];
    const invalid = [];
    for (const field of form.elements) {
        if (!field.willValidate || field.checkValidity()) continue;
        const label = (field.labels && field.labels[0] ? field.labels[0].innerText : '')
            .split('\\n')[0].trim().slice(0, 80);
        invalid.push({
            field: String(field.name || field.id || field.localName).slice(0, 80),
            label,
            type: String(field.type || field.localName).slice(0, 30),
            message: String(field.validationMessage || 'Invalid value').slice(0, 200),
            value_missing: Boolean(field.validity && field.validity.valueMissing),
        });
    }
    return invalid;
}"""
CONTROL_INFO = """el => ({
    tag: el.localName,
    type: String(el.getAttribute('type') || '').toLowerCase(),
    disabled: Boolean(el.disabled),
    editable: Boolean(el.isContentEditable),
    value: 'value' in el ? String(el.value) : null,
    checked: typeof el.checked === 'boolean' ? el.checked : null,
    selected: el.localName === 'select' ? Array.from(el.selectedOptions || []).map(o => ({
        label: o.label, value: o.value, index: o.index, disabled: o.disabled
    })) : null,
    options: el.localName === 'select' ? Array.from(el.options || []).map((o, index) => ({
        label: o.label, value: o.value, index, disabled: o.disabled
    })) : null,
    files: el.localName === 'input' && el.type === 'file'
        ? Array.from(el.files || []).map(f => ({name: f.name, size: f.size})) : null,
})"""


class QAError(ValueError):
    """A controlled failure message that is safe to persist."""

    def __init__(self, message, *, category="action_error", expected=None, observed=None, details=None):
        super().__init__(message)
        self.category = category
        self.expected = expected
        self.observed = observed
        self.details = details or {}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


def site(url):
    value = origin(url)
    parsed = urlsplit(url)
    if value[2] in (8000, 11435, int(os.getenv("STUDIO_PORT", "8000"))) or parsed.query or parsed.fragment:
        raise ValueError("Use a QA URL without query, fragment or reserved port")
    return value


STATIC_TYPES = {"stylesheet", "script", "image", "font"}
CRITICAL_TYPES = {"stylesheet", "script", "font"}
RESOURCE_MEDIA = {
    "stylesheet": ("text/css",), "script": ("text/javascript", "application/javascript", "application/x-javascript"),
    "image": ("image/",), "font": ("font/", "application/font-woff", "application/octet-stream",
                                  "application/vnd.ms-fontobject", "application/x-font-ttf"),
    "media": ("audio/", "video/"), "fetch": ("application/json", "text/x-component"), "xhr": ("application/json", "text/x-component"),
}
SENSITIVE_KEY = re.compile(r"auth|token|secret|password|credential|signature|session|api.?key|nonce|code", re.I)
CACHE_KEYS = {"v", "ver", "version", "hash", "rev", "cb", "_", "dpl"}
PUBLIC_ASSET_REDIRECT_KEYS = {"url", "uri", "src", "redirect", "return", "next", "target", "path", "dest",
                              "location", "continue", "callback"}
STATIC_SUFFIXES = {
    "stylesheet": (".css",), "script": (".js", ".mjs"),
    "image": (".png", ".jpg", ".jpeg", ".webp", ".svg", ".ico", ".gif", ".avif"),
    "font": (".woff", ".woff2", ".ttf", ".otf"),
}


def static_query_allowed(url, kind, rule=None):
    if not url.query:
        return True
    versioned = url.path.lower().endswith(STATIC_SUFFIXES.get(kind, ()))
    keys = (CACHE_KEYS if versioned else set()) | set((rule or {}).get("query_keys", ()))
    try:
        pairs = parse_qsl(url.query, strict_parsing=True, max_num_fields=8, keep_blank_values=True)
    except ValueError:
        return False
    if kind == "image" and url.path.endswith("/image") and len(pairs) == 3:
        params = dict(pairs)
        source = params.get("url", "")
        if (params.keys() == {"url", "w", "q"}
                and re.fullmatch(r"/(?:[a-zA-Z0-9_.~-]+/)*[a-zA-Z0-9_.~-]+", source)
                and not any(part in (".", "..") for part in source.split("/"))
                and source.lower().endswith(STATIC_SUFFIXES["image"])
                and re.fullmatch(r"[1-9][0-9]{0,3}", params["w"])
                and re.fullmatch(r"[1-9][0-9]?|100", params["q"])):
            return True
    return bool(pairs) and len({key for key, _ in pairs}) == len(pairs) and all(
        key in keys and not SENSITIVE_KEY.search(key) and re.fullmatch(r"[a-zA-Z0-9._~-]{1,128}", value)
        for key, value in pairs
    )


def public_asset_query_allowed(url):
    if not url.query:
        return True
    try:
        pairs = parse_qsl(url.query, strict_parsing=True, max_num_fields=8, keep_blank_values=True)
    except ValueError:
        return False
    return bool(pairs) and len({key for key, _ in pairs}) == len(pairs) and all(
        key.lower() not in PUBLIC_ASSET_REDIRECT_KEYS
        and not SENSITIVE_KEY.search(key) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{0,39}", key)
        and len(value) <= (2048 if key.lower() == "modules" else 300 if key.lower() == "title" else 128)
        and (key.lower() != "action" or value.lower() == "raw")
        and "://" not in value and not value.startswith("/")
        and re.fullmatch(r"[a-zA-Z0-9._~+ :@,;/|%=-]+", value)
        for key, value in pairs
    )


class ResourceRule(Input):
    origin: str = Field(max_length=1000)
    path_prefix: str = Field(pattern=r"^/(?:[a-zA-Z0-9_.~-]+/)*[a-zA-Z0-9_.~-]*$", max_length=300)
    exact_path: bool = False
    kinds: list[Literal["stylesheet", "script", "image", "font", "media", "fetch", "xhr"]] = Field(min_length=1, max_length=7)
    query_keys: list[str] = Field(default_factory=list, max_length=12)
    required: bool = False

    @model_validator(mode="after")
    def validate_scope(self):
        site(self.origin)
        if urlsplit(self.origin).path not in ("", "/") or not approved(self.origin):
            raise ValueError("Dependency rules require an exact operator-approved origin")
        if any(part in (".", "..") for part in self.path_prefix.split("/")):
            raise ValueError("Dependency path must be canonical")
        if self.path_prefix == "/" and not self.exact_path and (self.query_keys or {"fetch", "xhr"}.intersection(self.kinds)):
            raise ValueError("A named path is required for query overrides and data dependencies")
        if any(not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", key) or SENSITIVE_KEY.search(key) for key in self.query_keys):
            raise ValueError("Dependency query keys must be bounded and non-sensitive")
        return self


def resource_rule(consent, destination, path, kind):
    if "%" in path or "\\" in path or any(part in (".", "..") for part in path.split("/")):
        return None
    matches = [rule for rule in consent.get("resource_rules", ())
               if site(rule["origin"]) == destination and kind in rule["kinds"]
               and (path == rule["path_prefix"] if rule.get("exact_path") else
                    path == rule["path_prefix"].rstrip("/") or path.startswith(rule["path_prefix"].rstrip("/") + "/"))]
    return max(matches, key=lambda rule: (len(rule["path_prefix"]), rule.get("exact_path", False)), default=None)


class Consent(Input):
    url: str = Field(max_length=1000)
    optional_scripts: list[str] = Field(default_factory=list, max_length=20)
    resource_rules: list[ResourceRule] = Field(default_factory=list, max_length=40)
    resource_origins: list[str] = Field(default_factory=list, max_length=20)
    authorization: Text
    owner_email: str | None = Field(None, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$", max_length=254)
    consent_document_url: str | None = Field(None, max_length=1000)
    expires: float = Field(gt=0)
    active: bool = True

    @model_validator(mode="after")
    def validate_origin(self):
        site(self.url)
        for script in self.optional_scripts:
            site(script)
            if urlsplit(script).path in ("", "/"):
                raise ValueError("Optional scripts require an exact URL path")
        for resource in self.resource_origins:
            site(resource)
            if urlsplit(resource).path not in ("", "/") or not approved(resource):
                raise ValueError("Resource origins require an exact operator-approved origin")
        if self.consent_document_url:
            site(self.consent_document_url)
        if urlsplit(self.url).path not in ("", "/"):
            raise ValueError("Consent must specify an origin")
        return self


class Action(Input):
    op: Literal["open", "back", "forward", "reload", "click", "fill", "visible", "hidden",
                "text", "extract", "scroll", "wait", "screenshot", "compare", "html", "tab",
                "select", "check", "uncheck", "key", "clear", "verify", "upload", "download",
                "new", "close"]
    selector: Selector | None = None
    value: str | None = Field(None, max_length=1000)
    when_visible: Selector | None = None
    when_hidden: Selector | None = None
    max_changed_ratio: float | None = Field(None, ge=0, le=1)
    timeout_ms: int = Field(4000, ge=100, le=15000)

    @model_validator(mode="after")
    def parameters(self):
        selector_required = {"click", "fill", "visible", "hidden", "text", "extract", "select",
                             "check", "uncheck", "clear", "verify", "upload", "download"}
        selector_optional = {"key", "wait"}
        if self.op in selector_required and self.selector is None:
            raise ValueError("This action requires a selector")
        if self.op not in selector_required | selector_optional and self.selector is not None:
            raise ValueError("Invalid selector for action")
        value_required = {"open", "fill", "text", "scroll", "wait", "tab", "compare", "select",
                          "key", "verify", "upload"}
        if self.op in value_required and self.value is None:
            raise ValueError("This action requires a value")
        if self.op not in value_required:
            if self.value is not None and self.op not in {"download", "new"}:
                raise ValueError("Invalid value for action")
        if self.when_visible and self.when_hidden:
            raise ValueError("Choose one visibility condition")
        if self.op == "compare":
            if not re.fullmatch(r"[1-9]\d?", self.value):
                raise ValueError("Comparison requires an earlier screenshot step number")
        elif self.max_changed_ratio is not None:
            raise ValueError("Pixel tolerance applies only to comparison")
        if self.op == "open":
            parsed = urlsplit(self.value)
            if parsed.fragment:
                if not re.fullmatch(r"[A-Za-z0-9_.:%-]{1,160}", parsed.fragment):
                    raise ValueError("Invalid in-page section fragment")
                site(self.value.split("#", 1)[0])
            else:
                site(self.value)
        elif self.op == "new" and self.value is not None:
            site(self.value)
        if self.op == "text" and not self.value:
            raise ValueError("Expected displayed text is empty")
        if self.op == "scroll" and not re.fullmatch(r"top|bottom|up|down|[+-]?\d{1,5}", self.value):
            raise ValueError("Invalid scroll value")
        if self.op == "tab":
            if not re.fullmatch(r"[0-9]{1,5}", self.value) or not 0 <= int(self.value) <= 19:
                raise ValueError("Invalid tab index")
        if self.op == "wait":
            if not self.value:
                raise ValueError("Wait condition is empty")
            if self.selector is not None:
                if self.value not in WAIT_STATES and not (self.value.startswith("text:") and self.value[5:].strip()):
                    raise ValueError("Element waits require a supported state or text: value")
            elif re.fullmatch(r"[0-9]{1,5}", self.value):
                if not 0 <= int(self.value) <= 10000:
                    raise ValueError("Invalid wait duration")
            elif self.value.startswith("condition:"):
                if self.value[10:] not in {"load", "domcontentloaded", "networkidle", "content"}:
                    raise ValueError("Unknown page wait condition")
            elif not (self.value.startswith("text:") and self.value[5:].strip()):
                raise ValueError("Invalid wait condition")
        if self.op == "select" and not self.value.strip():
            raise ValueError("Selection value is empty")
        if self.op == "key":
            key = next((item for item in KEYS if item.lower() == self.value.strip().lower()), None)
            if key is None:
                raise ValueError("Unsupported key")
            self.value = key
        if self.op == "verify" and self.selector is None:
            raise ValueError("Verification requires a selector")
        if self.op in {"upload", "download"} and self.value is not None:
            if not SAFE_RELATIVE.fullmatch(self.value):
                raise ValueError("Invalid fixture path")
        return self


class Recipe(Input):
    actions: list[Action] = Field(min_length=1, max_length=80)

    @model_validator(mode="after")
    def validate_comparisons(self):
        for step, action in enumerate(self.actions, 1):
            if action.op == "compare":
                baseline = int(action.value)
                if baseline >= step or self.actions[baseline - 1].op != "screenshot":
                    raise ValueError("Comparison baseline must be an earlier screenshot")
        return self


class Campaign(Input):
    keyword: Text = "QA campaign"
    locale: str = Field("en-US", pattern=r"^[a-zA-Z]{2,3}(-[a-zA-Z0-9]{2,8}){0,3}$")
    device: Literal["desktop", "mobile"] = "desktop"
    browser: Literal["chromium", "firefox"] = "chromium"
    consent: Name | None = None
    proxy_region: Name | None = None
    recipe: Name
    recipe_version: int | None = Field(None, ge=1)
    url: str = Field(max_length=1000)
    start_at: float | None = Field(None, gt=0)
    repeat_seconds: int | None = Field(None, ge=60, le=2678400)
    enabled: bool = True
    timeout: int = Field(60, ge=2, le=300)
    retries: int = Field(0, ge=0, le=3)
    read_only: bool = False

    @model_validator(mode="after")
    def validate_url(self):
        site(self.url)
        if self.repeat_seconds and self.start_at is None:
            raise ValueError("Recurring campaigns require a start time")
        return self


def approved(url):
    configured = os.getenv("STUDIO_QA_ALLOWED_ORIGINS", "")
    return site(url) in {site(item.strip()) for item in configured.split(",") if item.strip()}


def public_host(host):
    """Only permit implicit read-only browsing to globally routable hosts."""
    if not host or host.lower().endswith((".localhost", ".local")):
        return False
    try:
        addresses = {ipaddress.ip_address(host.split("%", 1)[0])}
    except ValueError:
        try:
            addresses = {ipaddress.ip_address(item[4][0]) for item in
                         socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
        except (OSError, ValueError):
            return False
    return bool(addresses) and all(address.is_global for address in addresses)


def public_url(url):
    return public_host(urlsplit(url).hostname or "")


def proxy_profile(region, allowed):
    if region is None:
        return None
    profile = profiles().get(region)
    if not isinstance(profile, dict):
        raise ValueError("Regional proxy profile unavailable")
    server = urlsplit(profile.get("server", ""))
    if (server.scheme not in {"http", "https"} or not server.hostname or not server.port
            or server.username is not None or server.path not in {"", "/"} or server.query or server.fragment
            or not isinstance(profile.get("username"), str) or not isinstance(profile.get("password"), str)
            or not re.fullmatch("[A-Z]{2}", profile.get("country", ""))
            or site(profile.get("check_url", "")) != allowed):
        raise ValueError("Invalid regional proxy profile or controlled check URL")
    return profile


def snapshot(store, workspace, campaign, *, consent_override=None, recipe_override=None):
    consent = consent_override if consent_override is not None else (
        store.document(workspace, "domains", campaign["consent"]) if campaign.get("consent") else None)
    recipe = recipe_override if recipe_override is not None else (
        store.document(workspace, "recipes", campaign["recipe"], campaign["recipe_version"])
        if campaign.get("recipe") else None)
    if not recipe:
        raise ValueError("An automation recipe is required")
    read_only = bool(campaign.get("read_only"))
    if not consent and read_only:
        allowed = site(campaign["url"])
        if not approved(campaign["url"]) and not public_url(campaign["url"]):
            raise ValueError("Public read-only browsing requires a publicly routable website")
        domains = [item for item in store.documents(workspace, "domains") if site(item["url"]) == allowed]
        if any(not item["active"] or item["expires"] <= time.time() for item in domains):
            raise ValueError("Website authorization has been revoked or expired")
        if any(action.op not in READ_ONLY_ACTIONS for action in Recipe.model_validate(
                {"actions": recipe["actions"]}).actions):
            raise ValueError("Without website authorization, only public read-only actions are allowed")
    else:
        if not consent or not consent["active"] or consent["expires"] <= time.time():
            raise ValueError("An active consent record is required for restricted actions")
        allowed = site(consent["url"])
        if not approved(consent["url"]):
            raise ValueError("Origin is outside the operator allowlist")
        if allowed != site(campaign["url"]):
            raise ValueError("Campaign URL is outside the authorized website")
    proxy_profile(campaign.get("proxy_region"), allowed)
    targets = [campaign["url"]]
    for action in recipe["actions"]:
        if action["op"] in {"open", "new"} and action.get("value") is not None:
            target = action["value"]
            if action["op"] == "open" and "#" in target:
                target = target.split("#", 1)[0]
            targets.append(target)
    if any(site(url) != allowed for url in targets):
        raise ValueError("Recipe URLs must belong to the approved origin")
    return {"campaign": campaign, "recipe": recipe, "origin": allowed}


def schedule(store):
    now = time.time()
    with store.transaction():
        workspaces = store.db.execute("SELECT DISTINCT workspace FROM qa_documents WHERE kind='campaigns'").fetchall()
        for (workspace,) in workspaces:
            for campaign in store.documents(workspace, "campaigns"):
                if not campaign["enabled"] or campaign["start_at"] is None:
                    continue
                name, version = campaign["name"], campaign["version"]
                cursor = store.db.execute("SELECT version,due FROM qa_cursors WHERE workspace=? AND campaign=?",
                                          (workspace, name)).fetchone()
                due = cursor["due"] if cursor and cursor["version"] == version else campaign["start_at"]
                if due > now or store.queue_full(workspace):
                    continue
                if store.db.execute("""SELECT 1 FROM qa_jobs WHERE workspace=? AND campaign=?
                                      AND status IN ('queued','running') LIMIT 1""", (workspace, name)).fetchone():
                    continue
                try:
                    data = snapshot(store, workspace, campaign)
                except ValueError:
                    store.audit(workspace, "scheduler", name, "campaign.schedule",
                                {"version": version}, "authorization_or_recipe_unavailable")
                else:
                    store.enqueue(workspace, "scheduler", name, data, due)
                interval = campaign["repeat_seconds"]
                next_due = due + (int((now - due) // interval) + 1) * interval if interval else float("inf")
                store.db.execute("INSERT OR REPLACE INTO qa_cursors VALUES(?,?,?,?)",
                                 (workspace, name, version, next_due))


@asynccontextmanager
async def playwright_session():
    # A cancellation during Playwright's context entry can start the driver
    # before Playwright has assigned the client that its exit method closes.
    manager = async_playwright()
    startup = asyncio.create_task(manager.start())
    try:
        yield await asyncio.shield(startup)
    finally:
        if not startup.done():
            await asyncio.gather(startup, return_exceptions=True)
        if not startup.cancelled() and startup.exception() is None:
            await startup.result().stop()


def bounded(value, limit=500):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + "…"
    if isinstance(value, list):
        return [bounded(item, min(limit, 160)) for item in value[:20]]
    if isinstance(value, dict):
        return {str(key)[:80]: bounded(item, min(limit, 200)) for key, item in list(value.items())[:20]}
    return bounded(str(value), limit)


def safe_browser_error(error):
    text = str(error).lower()
    if "strict mode violation" in text:
        return "Selector matched more than one element"
    if "not attached" in text or "detached" in text:
        return "Target element detached or unavailable"
    if "intercepts pointer events" in text:
        return "Target is covered or not actionable"
    if "not visible" in text or "outside of the viewport" in text:
        return "Target is not visible"
    if "disabled" in text:
        return "Target is disabled"
    if "not an <input>" in text or "not an input" in text:
        return "Target is not a compatible input"
    if any(marker in text for marker in ("unknown engine", "unexpected token", "not a valid selector", "malformed selector")):
        return "Invalid target selector"
    return "Browser action failed"


def timeout_error(action, *, observed=None):
    budget = action.timeout_ms
    if action.op in ASSERTION_OPS:
        expected = {
            "text": action.value,
            "verify": action.value if action.selector else None,
            "visible": f"{action.selector} visible",
            "hidden": f"{action.selector} hidden",
        }.get(action.op)
        message = "Expected text was not observed before the timeout" if action.op == "text" else \
            "Expected verification condition was not met before the timeout"
        return QAError(message, category="verification", expected=expected,
                       observed=observed or f"Not observed within {budget} ms")
    detail = f" ({action.selector})" if action.selector else ""
    return QAError(f"Action timed out after {budget} ms: {action.op}{detail}", category="action_timeout",
                   expected=observed[0] if isinstance(observed, (list, tuple)) and observed else action.op,
                   observed=observed[1] if isinstance(observed, (list, tuple)) and len(observed) > 1
                   else observed or f"Did not complete within {budget} ms")


def fixture_root():
    raw = os.getenv("STUDIO_QA_FIXTURE_DIR")
    default = Path(__file__).resolve().parent.parent / "fixtures"
    root = Path(raw).expanduser() if raw else default
    try:
        resolved = root.resolve(strict=True)
    except OSError as error:
        raise QAError("Fixture directory is unavailable", category="fixture_access") from error
    if not resolved.is_dir():
        raise QAError("Fixture directory is unavailable", category="fixture_access")
    return resolved


def resolve_fixture_file(root, relative):
    current = root
    for part in relative.split("/"):
        if part in {"", ".", ".."} or current.is_symlink():
            raise QAError("Fixture path is outside the authorized directory", category="fixture_access")
        current = current / part
        if current.is_symlink():
            raise QAError("Fixture paths must not use symbolic links", category="fixture_access")
    try:
        resolved = current.resolve(strict=True)
    except OSError as error:
        raise QAError("Fixture file is unavailable", category="fixture_access",
                      expected=relative, observed="File not found in the authorized fixture directory") from error
    if resolved != root and root not in resolved.parents:
        raise QAError("Fixture path is outside the authorized directory", category="fixture_access")
    if not resolved.is_file():
        raise QAError("Fixture path is not a regular file", category="fixture_access")
    if resolved.stat().st_size > MAX_FIXTURE_BYTES:
        raise QAError("Fixture file exceeds the size limit", category="fixture_access",
                      expected=f"At most {MAX_FIXTURE_BYTES} bytes", observed=f"{resolved.stat().st_size} bytes")
    return resolved


def download_root():
    raw = os.getenv("STUDIO_QA_DOWNLOAD_DIR")
    root = Path(raw).expanduser() if raw else Path(os.getenv("STUDIO_DATA", ".studio")) / "downloads"
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        resolved = root.resolve(strict=True)
    except OSError as error:
        raise QAError("Download directory is unavailable", category="fixture_access") from error
    if not resolved.is_dir():
        raise QAError("Download directory is unavailable", category="fixture_access")
    return resolved


def download_destination(root, relative):
    if not SAFE_RELATIVE.fullmatch(relative):
        raise QAError("Invalid download destination path", category="fixture_access")
    parts = relative.split("/")
    current = root
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise QAError("Download paths must not use symbolic links", category="fixture_access")
        if current.exists() and not current.is_dir():
            raise QAError("Download destination parent is not a directory", category="fixture_access")
        if not current.exists():
            current.mkdir(mode=0o700)
        resolved = current.resolve(strict=True)
        if resolved != root and root not in resolved.parents:
            raise QAError("Download destination is outside the authorized directory", category="fixture_access")
    destination = current / parts[-1]
    if destination.is_symlink():
        raise QAError("Download destination must not be a symbolic link", category="fixture_access")
    if destination.exists() and not destination.is_file():
        raise QAError("Download destination is not a regular file", category="fixture_access")
    return destination


def suggested_download_name(value):
    name = str(value or "").replace("\\", "/").split("/")[-1].strip()
    if not name or name in {".", ".."}:
        raise QAError("Download filename is unsafe", category="fixture_access")
    if not SAFE_NAME.fullmatch(name):
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", name).lstrip(".-")[:128]
        if not name or not SAFE_NAME.fullmatch(name):
            name = "download"
    return name


def validation_error(invalid):
    invalid = [item for item in (invalid or []) if isinstance(item, dict)]
    summary = "; ".join(
        f"{item.get('label') or item.get('field') or 'field'}: {item.get('message') or 'Invalid value'}"
        for item in invalid
    )
    return QAError(f"Browser form validation failed: {summary}", category="browser_validation",
                   expected="The form passes browser validation and submits",
                   observed=summary,
                   details={"validation_errors": bounded(invalid)})


async def verify_submission(page, probe, event, action, entry):
    fields = [tuple(pair) for pair in event.get("fields", [])
              if isinstance(pair, (list, tuple)) and len(pair) == 2]
    before = probe.get("text", "") if isinstance(probe, dict) else ""
    text = await page.locator("body").inner_text()
    field_types = event.get("fieldTypes", {})
    proof = submission(fields, before, text, field_types)
    missing_required = [name for name in proof["unverified_fields"] if field_types.get(name) != "checkbox"]
    if fields and missing_required and not proof["mismatched_fields"]:
        wait_ms = min(1500, max(50, action.timeout_ms - 250))
        with suppress(PlaywrightTimeout):
            await page.wait_for_function(
                "values => values.every(v => document.body.innerText.includes(v))",
                arg=[value for name, value in fields if name in missing_required], timeout=wait_ms)
            text = await page.locator("body").inner_text()
            proof = submission(fields, before, text, field_types)
    entry["submission"] = {"submitted": True, "verified": proof["verified"],
                           "fields": [name for name, _ in fields],
                           "values": [{"name": field["name"], "status": field["status"]} for field in proof["values"]],
                           "verified_fields": proof["verified_fields"],
                           "unverified_fields": proof["unverified_fields"],
                           "mismatched_fields": proof["mismatched_fields"]}
    if proof["mismatched_fields"] or (fields and not proof["verified_fields"] and
                                    any(field_types.get(name) != "checkbox" for name, _ in fields)):
        raise QAError("Submitted form values did not match or could not be verified", category="verification",
                      expected={"submitted_fields": [name for name, _ in fields]},
                      observed=proof["marker"] or "No matching submitted output was found",
                      details={"submission": entry["submission"]})
    return proof


async def apply(page, action, step, entry, artifacts, *, context=None, allowed=None, runtime=None):
    op, value = action.op, action.value
    target = page.locator(action.selector) if action.selector else None
    if op in {"screenshot", "compare", "html"} and len(artifacts) >= (20 if step in ("final", "failure") else 18):
        raise QAError("Artifact count limit exceeded")
    if op in {"open", "back", "forward", "reload"}:
        navigate = {"open": page.goto, "back": page.go_back, "forward": page.go_forward, "reload": page.reload}
        previous = page.url
        response = await navigate[op](*([value] if op == "open" else []), wait_until="domcontentloaded")
        if (response and response.status >= 400
                or response is None and (op == "reload" or page.url == previous)):
            raise QAError("Navigation failed")
    elif op == "click":
        if runtime and runtime.get("public_read_only"):
            matches = []
            if action.selector and re.fullmatch(r"[\w][\w .&'()/-]{0,100}", action.selector):
                try:
                    matched = await target.count()
                except PlaywrightError:
                    matched = 0
                if not matched:
                    target = page.get_by_role("link", name=action.selector, exact=True)
            href_match = re.search(r"href\s*[*^$|~]?=\s*(['\"])([^'\"]+)\1", action.selector or "", re.I)
            expected_label = ""
            if href_match:
                parsed_link = urlsplit(href_match.group(2))
                expected_label = unquote(parsed_link.fragment or parsed_link.path.rstrip("/").split("/")[-1])
                expected_label = expected_label.replace("_", " ").replace("-", " ").strip().casefold()
            # Generated href selectors may differ from the observed URL's case.
            # Preserve their scope and only recover to visible, authorized anchors.
            recovered_selector = re.sub(
                r"(\[href\s*[*^$|~]?=\s*(['\"])[^'\"]+\2)\s*\]",
                r"\1 i]", action.selector or "", flags=re.I)
            for attempt in range(3):
                if attempt == 1 and recovered_selector != action.selector:
                    target = page.locator(recovered_selector)
                if attempt == 2:
                    await asyncio.sleep(0.2)
                for index in range(min(await target.count(), 50)):
                    candidate = target.nth(index)
                    if not await candidate.is_visible():
                        continue
                    link = await candidate.evaluate("""el => ({
                    tag: el.tagName.toLowerCase(), role: el.getAttribute('role'), href: el.href || '',
                    label: el.innerText || el.getAttribute('aria-label') || '', disabled: !!el.disabled,
                    private: el.type === 'password' || el.type === 'hidden', download: el.hasAttribute('download'),
                    handler: !!el.onclick || el.hasAttribute('onclick') || !!el.closest('form')
                })""")
                    try:
                        if (read_link(link) and origin(link["href"]) == allowed
                                and (not expected_label or link["label"].strip().casefold() == expected_label)):
                            matches.append((link["href"], candidate))
                    except ValueError:
                        pass
                if matches:
                    break
            destinations = {href for href, _ in matches}
            if len(destinations) != 1:
                raise QAError("Public read-only clicks require one unambiguous safe same-origin link",
                              category="authorization", expected="One safe link destination",
                              observed=f"{len(destinations)} distinct destinations")
            href, target = matches[0]
            entry["safe_link"] = href
            if (await target.get_attribute("target")) in (None, "", "_self"):
                # Follow the verified href directly so SPA event handlers cannot
                # trigger competing navigation or mutation requests.
                await page.wait_for_load_state("load")
                response = await page.goto(href, wait_until="domcontentloaded")
                if response is not None and response.status >= 400:
                    raise QAError("Navigation failed")
                return page
        prior_pages = list(context.pages) if context is not None else []
        try:
            blank_target = await target.get_attribute("target")
        except Exception:
            blank_target = None
        probe = await target.evaluate(ARM, {"kind": "click", "key": ""})
        if runtime is not None:
            with suppress(Exception):
                runtime["content_baseline"] = (page, page.url, await page.locator("body").inner_text())
        old_url = page.url
        await target.click()
        if page.url == old_url:
            try:
                event = await page.evaluate("() => window.__traceEvent")
            except Exception:
                event = None
            if isinstance(event, dict) and not event.get("fired"):
                raise QAError("Requested interaction was not delivered to the intended control",
                              category="action_error", expected="Trusted click delivered to target",
                              observed="No trusted click event observed")
            if isinstance(event, dict):
                entry["delivered"] = True
            if isinstance(probe, dict) and probe.get("form") and probe.get("submit"):
                if isinstance(event, dict) and event.get("submitted"):
                    await verify_submission(page, probe, event, action, entry)
                else:
                    invalid = await target.evaluate(FORM_INVALID)
                    if invalid:
                        raise validation_error(invalid)
                    raise QAError("The form submit event was not observed after activating the submit control",
                                  category="verification", expected="Form submit event",
                                  observed="No submit event was observed")
            elif isinstance(event, dict) and event.get("submitted"):
                await verify_submission(page, probe, event, action, entry)
        if context is not None:
            opened = [item for item in context.pages if item not in prior_pages]
            if not opened and blank_target in {"_blank", "_new"}:
                deadline = time.monotonic() + min(0.75, max(0.05, action.timeout_ms / 1000 - 0.1))
                while not opened and time.monotonic() < deadline:
                    await asyncio.sleep(0.02)
                    opened = [item for item in context.pages if item not in prior_pages]
            for new_page in opened:
                with suppress(Exception):
                    await new_page.wait_for_load_state("domcontentloaded")
            if opened:
                entry["new_tabs"] = bounded([{"index": context.pages.index(item), "url": item.url}
                                             for item in opened if item in context.pages])
    elif op == "fill":
        info = await target.evaluate(CONTROL_INFO)
        if info["type"] in {"password", "file", "hidden"}:
            raise QAError("Private fields are unavailable to recipes", category="protected_field")
        if info["tag"] in {"input", "textarea"}:
            if info["type"] in {"checkbox", "radio", "submit", "button", "reset", "image"}:
                raise QAError("Choose an editable input or textarea", category="action_error")
            if info["disabled"]:
                raise QAError("Field is disabled", category="action_error")
            await target.fill(value)
            actual = await target.input_value()
            if actual != value:
                raise QAError("Input did not retain the requested value", category="verification",
                              expected=bounded(value), observed=bounded(actual))
        elif info["editable"]:
            await target.fill(value)
            actual = await target.inner_text()
            if actual.strip() != value.strip():
                raise QAError("Editable element did not retain the requested value", category="verification",
                              expected=bounded(value), observed=bounded(actual))
        else:
            raise QAError("Choose an editable input or textarea", category="action_error")
    elif op == "clear":
        info = await target.evaluate(CONTROL_INFO)
        if info["type"] in {"password", "file", "hidden"}:
            raise QAError("Private fields are unavailable to recipes", category="protected_field")
        if info["tag"] not in {"input", "textarea"} or info["type"] in {
                "checkbox", "radio", "submit", "button", "reset", "image"} or info["disabled"]:
            raise QAError("Clear requires an editable input or textarea", category="action_error")
        await target.fill("")
        actual = await target.input_value()
        if actual != "":
            raise QAError("Input was not cleared", category="verification", expected="", observed=bounded(actual))
        entry["cleared"] = True
    elif op == "select":
        info = await target.evaluate(CONTROL_INFO)
        if info["tag"] != "select":
            raise QAError("Select requires a native select element", category="action_error",
                          expected="select element", observed=info["tag"])
        if info["disabled"]:
            raise QAError("Select element is disabled", category="action_error")
        options = info.get("options") or []
        wanted = value.strip()
        matches = {option["index"]: option for option in options if not option["disabled"]
                   and (option["label"].strip() == wanted or option["value"].strip() == wanted)}
        if len(matches) != 1:
            observed = [option["label"] for option in options if not option["disabled"]]
            if not matches:
                raise QAError("Requested option is not available", category="action_error",
                              expected=bounded(value), observed=bounded(observed))
            raise QAError("Requested option is ambiguous", category="action_error",
                          expected=bounded(value), observed=bounded([item["label"] for item in matches.values()]))
        chosen = next(iter(matches.values()))
        await target.select_option(index=chosen["index"])
        selected = (await target.evaluate(CONTROL_INFO)).get("selected") or []
        if not selected or selected[0]["index"] != chosen["index"] or selected[0]["value"] != chosen["value"]:
            raise QAError("Selected option did not match the requested option", category="verification",
                          expected=bounded(chosen["label"]),
                          observed=bounded(selected[0] if selected else None))
        entry["selected"] = bounded({"label": chosen["label"], "value": chosen["value"]})
    elif op in {"check", "uncheck"}:
        info = await target.evaluate(CONTROL_INFO)
        if info["tag"] != "input" or info["type"] not in {"checkbox", "radio"}:
            raise QAError("Check actions require a checkbox or radio input", category="action_error",
                          expected="checkbox or radio input", observed=f"{info['tag']}[type={info['type']}]")
        if info["disabled"]:
            raise QAError("Control is disabled", category="action_error")
        desired = op == "check"
        if op == "uncheck" and info["type"] == "radio":
            raise QAError("Radio options cannot be unchecked; choose another option with check",
                          category="action_error", expected="Checkbox", observed="Radio input")
        if desired:
            await target.check()
        else:
            await target.uncheck()
        actual = await target.is_checked()
        if actual != desired:
            raise QAError("Checked state did not match the requested state", category="verification",
                          expected=desired, observed=actual)
        entry["checked"] = desired
        entry["expected"] = desired
        entry["observed"] = actual
    elif op == "key":
        prior_pages = list(context.pages) if context is not None else []
        old_url = page.url
        probe = None
        if target is not None:
            info = await target.evaluate(CONTROL_INFO)
            if info["type"] in {"password", "file", "hidden"}:
                raise QAError("Private fields are unavailable to recipes", category="protected_field")
            probe = await target.evaluate(ARM, {"kind": "key", "key": value})
            if runtime is not None:
                with suppress(Exception):
                    runtime["content_baseline"] = (page, page.url, await page.locator("body").inner_text())
            await target.press(value)
        else:
            await page.keyboard.press(value)
        if page.url == old_url:
            try:
                event = await page.evaluate("() => window.__traceEvent") if probe is not None else None
            except Exception:
                event = None
            if probe is not None and isinstance(event, dict) and not event.get("fired"):
                raise QAError("Requested key was not delivered to the intended control",
                              category="action_error", expected=value, observed="No trusted key event observed")
            if isinstance(event, dict) and event.get("fired"):
                entry["delivered"] = True
            if value == "Enter" and isinstance(probe, dict) and probe.get("form"):
                if isinstance(event, dict) and event.get("submitted"):
                    await verify_submission(page, probe, event, action, entry)
                elif target is not None:
                    invalid = await target.evaluate(FORM_INVALID)
                    if invalid:
                        raise validation_error(invalid)
            elif isinstance(event, dict) and event.get("submitted"):
                await verify_submission(page, probe, event, action, entry)
        if context is not None:
            opened = [item for item in context.pages if item not in prior_pages]
            for new_page in opened:
                with suppress(Exception):
                    await new_page.wait_for_load_state("domcontentloaded")
            if opened:
                entry["new_tabs"] = bounded([{"index": context.pages.index(item), "url": item.url}
                                             for item in opened if item in context.pages])
    elif op == "visible" or op == "hidden":
        await target.wait_for(state=op)
        entry["expected"] = op
        entry["observed"] = op
    elif op == "text":
        await target.wait_for(state="visible")
        actual = " ".join((await target.inner_text()).split())
        expected = " ".join(value.split())
        entry["expected"] = bounded(value)
        entry["observed"] = bounded(actual)
        if expected not in actual:
            raise QAError("Expected text was absent", category="verification",
                          expected=bounded(value), observed=bounded(actual) or "<empty>")
    elif op == "verify":
        info = await target.evaluate(CONTROL_INFO)
        if info["type"] in {"password", "file", "hidden"}:
            raise QAError("Private fields are unavailable to recipes", category="protected_field")
        if info["tag"] == "input" and info["type"] in {"checkbox", "radio"}:
            state = value.strip().lower()
            if state in {"checked", "true"}:
                desired = True
            elif state in {"unchecked", "false"}:
                desired = False
            else:
                raise QAError("Verify expects checked or unchecked for a checkbox or radio",
                              category="action_error", expected=bounded(value))
            await target.wait_for(state="visible")
            actual = await target.is_checked()
            entry["expected"] = desired
            entry["observed"] = actual
            if actual != desired:
                raise QAError("Checked state did not match the expected state", category="verification",
                              expected=desired, observed=actual)
        elif info["tag"] == "select":
            await target.wait_for(state="visible")
            selected = info.get("selected") or []
            wanted = value.strip()
            matched = [option for option in selected
                       if option["label"].strip() == wanted or option["value"].strip() == wanted]
            observed = selected[0] if len(selected) == 1 else selected
            entry["expected"] = bounded(value)
            entry["observed"] = bounded(observed)
            if not matched:
                raise QAError("Selected option did not match the expected value", category="verification",
                              expected=bounded(value), observed=bounded(observed))
        elif info["tag"] in {"input", "textarea"}:
            await target.wait_for(state="visible")
            actual = await target.input_value()
            entry["expected"] = bounded(value)
            entry["observed"] = bounded(actual)
            if actual != value:
                raise QAError("Input value did not match the expected value", category="verification",
                              expected=bounded(value), observed=bounded(actual))
        else:
            raise QAError("Verification requires a form control", category="action_error",
                          expected="input, textarea, select, checkbox or radio",
                          observed=f"{info['tag']}[type={info['type']}]")
    elif op == "upload":
        root = fixture_root()
        source = resolve_fixture_file(root, value)
        info = await target.evaluate(CONTROL_INFO)
        if info["tag"] != "input" or info["type"] != "file":
            raise QAError("Upload requires a file input", category="action_error",
                          expected="input[type=file]", observed=f"{info['tag']}[type={info['type']}]")
        if info["disabled"]:
            raise QAError("File input is disabled", category="action_error")
        await target.set_input_files(str(source))
        files = (await target.evaluate(CONTROL_INFO)).get("files") or []
        size = source.stat().st_size
        if not any(item["name"] == source.name and item["size"] == size for item in files):
            raise QAError("Uploaded file was not retained by the input", category="verification",
                          expected={"filename": source.name, "bytes": size}, observed=bounded(files))
        entry["upload"] = bounded({"filename": source.name, "bytes": size})
    elif op == "download":
        root = download_root()
        prior_pages = list(context.pages) if context is not None else []
        async with page.expect_download() as download_info:
            await target.click()
        download = await download_info.value
        try:
            url = download.url
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"}:
                await download.cancel()
                raise QAError("Download URL scheme is not approved", category="authorization")
            try:
                destination = origin(url)
            except ValueError as error:
                await download.cancel()
                raise QAError("Download URL is outside the approved scope", category="authorization") from error
            if (allowed is not None and destination != tuple(allowed)) or parsed.query or parsed.fragment:
                await download.cancel()
                raise QAError("Download URL is outside the approved scope", category="authorization",
                              expected="Approved-origin URL without query", observed=bounded(f"{parsed.scheme}://{parsed.hostname}{parsed.path}"))
            failure = await download.failure()
            if failure:
                raise QAError("Browser download failed", category="action_error")
            relative = value if value is not None else suggested_download_name(download.suggested_filename)
            path = download_destination(root, relative)
            source_path = await download.path()
            if not source_path:
                raise QAError("Downloaded content is unavailable", category="action_error")
            digest = hashlib.sha256()
            total = 0
            temp_name = None
            fd = None
            try:
                fd, temp_name = tempfile.mkstemp(prefix=".download-", dir=str(path.parent))
                with open(source_path, "rb") as source, os.fdopen(fd, "wb") as sink:
                    fd = None
                    while chunk := source.read(65536):
                        total += len(chunk)
                        if total > MAX_FIXTURE_BYTES:
                            raise QAError("Download exceeds the size limit", category="fixture_access",
                                          expected=f"At most {MAX_FIXTURE_BYTES} bytes", observed="More data")
                        digest.update(chunk)
                        sink.write(chunk)
                if path.is_symlink():
                    raise QAError("Download destination must not be a symbolic link", category="fixture_access")
                os.replace(temp_name, path)
                temp_name = None
                os.chmod(path, 0o600)
            except BaseException:
                if fd is not None:
                    with suppress(OSError):
                        os.close(fd)
                if temp_name:
                    with suppress(OSError):
                        os.unlink(temp_name)
                raise
            entry["download"] = bounded({"filename": relative, "bytes": total, "sha256": digest.hexdigest()})
            if context is not None:
                opened = [item for item in context.pages if item not in prior_pages]
                if opened:
                    entry["new_tabs"] = bounded([{"index": context.pages.index(item), "url": item.url}
                                                 for item in opened if item in context.pages])
        finally:
            with suppress(Exception):
                await download.delete()
    elif op == "new":
        if context is None:
            raise QAError("New tab requires a browser context", category="action_error")
        if len(context.pages) >= 6:
            raise QAError("Tab limit reached", category="action_error",
                          expected="Fewer than 6 open tabs", observed=f"{len(context.pages)} open tabs")
        new_page = await context.new_page()
        if value is not None:
            response = await new_page.goto(value, wait_until="domcontentloaded")
            if response is None or response.status >= 400:
                raise QAError("Navigation failed")
        entry["new_tab"] = bounded({"index": context.pages.index(new_page), "url": new_page.url})
        return new_page
    elif op == "tab":
        if context is None:
            raise QAError("Tab switching requires a browser context", category="action_error")
        index = int(value)
        deadline = time.monotonic() + max(0.05, action.timeout_ms / 1000 - 0.15)
        while len(context.pages) <= index:
            if time.monotonic() >= deadline:
                raise QAError(f"Tab index {index} was not available", category="action_timeout",
                              expected=f"Tab index {index}", observed=f"{len(context.pages)} open tab(s)")
            await asyncio.sleep(0.03)
        page = context.pages[index]
        if page.is_closed() or context.pages.index(page) != index:
            raise QAError("Tab switch failed", category="action_error",
                          expected=f"Open tab index {index}", observed="Requested tab was closed or moved")
        await page.bring_to_front()
        await page.wait_for_load_state("domcontentloaded")
        entry["active_tab"] = index
        entry["tab_count"] = len(context.pages)
        return page
    elif op == "close":
        if context is None:
            raise QAError("Closing a tab requires a browser context", category="action_error")
        if len(context.pages) < 2:
            raise QAError("Keep at least one tab open", category="action_error",
                          expected="At least two open tabs", observed=f"{len(context.pages)} open tab(s)")
        index = context.pages.index(page)
        await page.close()
        if not page.is_closed() or page in context.pages:
            raise QAError("Tab did not close", category="action_error")
        remaining = context.pages
        if not remaining:
            raise QAError("No remaining tab is available", category="action_error")
        page = remaining[max(0, index - 1)]
        await page.bring_to_front()
        entry["closed_tab"] = index
        entry["active_tab"] = remaining.index(page)
        entry["tab_count"] = len(remaining)
        return page
    elif op == "extract":
        if action.selector == "title":
            title = (await page.title()).strip()
            if not title:
                raise QAError("No document title found", category="verification")
            entry["text"] = [title[:2000]]
            return page
        try:
            entry["text"] = [text[:2000] for text in await target.evaluate_all(
                "els => els.filter(e => e.getClientRects().length && getComputedStyle(e).visibility === 'visible')"
                ".slice(0,50).map(e => e.innerText || '')")]
        except PlaywrightError:
            if not (runtime and runtime.get("public_read_only") and action.selector != "body"):
                raise
            entry["text"] = []
        entry["text"] = [text for text in entry["text"] if text.strip()]
        if not entry["text"]:
            if runtime and runtime.get("public_read_only") and action.selector != "body":
                target = page.locator("body")
                entry["text"] = [text[:2000] for text in await target.evaluate_all(
                    "els => els.filter(e => e.getClientRects().length && getComputedStyle(e).visibility === 'visible')"
                    ".slice(0,50).map(e => e.innerText || '')")]
                entry["text"] = [text for text in entry["text"] if text.strip()]
                if entry["text"]:
                    entry["fallback_selector"] = "body"
            if not entry["text"]:
                raise QAError("No visible findings", category="verification",
                              expected="Visible content to extract", observed="No visible text was found")
        entry["structure"] = await collect_structure(target)
    elif op == "wait":
        if action.selector is not None:
            if value == "visible" or value == "hidden" or value == "attached" or value == "detached":
                try:
                    await target.wait_for(state=value, timeout=max(50, action.timeout_ms - 150))
                except PlaywrightTimeout as error:
                    raise QAError("Wait condition was not met before the timeout", category="action_timeout",
                                  expected=f"{action.selector} {value}", observed="Condition remained false") from error
                entry["expected"] = f"{action.selector} {value}"
                entry["observed"] = value
            elif value in {"enabled", "disabled"}:
                try:
                    if value == "enabled":
                        await expect(target).to_be_enabled(timeout=max(50, action.timeout_ms - 150))
                    else:
                        await expect(target).to_be_disabled(timeout=max(50, action.timeout_ms - 150))
                except PlaywrightTimeout as error:
                    raise QAError("Wait condition was not met before the timeout", category="action_timeout",
                                  expected=f"{action.selector} {value}",
                                  observed=f"Element is not {value}") from error
            elif value == "stable":
                await target.wait_for(state="visible")
                deadline = time.monotonic() + max(0.05, action.timeout_ms / 1000 - 0.15)
                previous = await target.bounding_box()
                while True:
                    await asyncio.sleep(0.05)
                    current = await target.bounding_box()
                    if current is not None and previous is not None and current == previous:
                        break
                    if time.monotonic() >= deadline:
                        raise QAError("Element did not become stable before the timeout", category="action_timeout",
                                      expected=f"{action.selector} stable", observed="Element bounding box kept changing")
                    previous = current
            elif value.startswith("text:"):
                literal = value[5:]
                deadline = time.monotonic() + max(0.05, action.timeout_ms / 1000 - 0.15)
                actual = ""
                while True:
                    with suppress(Exception):
                        actual = await target.inner_text(timeout=min(200, max(50, int((deadline - time.monotonic()) * 1000))))
                    if " ".join(literal.split()) in " ".join(actual.split()):
                        entry["observed"] = bounded(actual)
                        break
                    if time.monotonic() >= deadline:
                        raise QAError("Wait condition text was not present before the timeout", category="action_timeout",
                                      expected=bounded(literal), observed=bounded(actual) or "<no text>")
                    await asyncio.sleep(0.04)
        elif re.fullmatch(r"[0-9]{1,5}", value) and not value.startswith("condition:"):
            await asyncio.sleep(int(value) / 1000)
        elif value.startswith("condition:"):
            condition = value[10:]
            if condition == "content":
                baseline = (runtime or {}).get("content_baseline")
                if not baseline or baseline[0] is not page or baseline[1] != page.url:
                    raise QAError("No triggering action was observed on this page for content waiting",
                                  category="action_error", expected="A preceding click or key action on the same page",
                                  observed="No matching content baseline")
                previous = set(baseline[2].splitlines())
                deadline = time.monotonic() + max(0.05, action.timeout_ms / 1000 - 0.15)
                added = []
                while True:
                    current = await page.locator("body").inner_text()
                    added = [line.strip() for line in current.splitlines()
                             if line.strip() and line not in previous]
                    if added:
                        break
                    if time.monotonic() >= deadline:
                        raise QAError("No new visible content appeared before the timeout", category="action_timeout",
                                      expected="New visible page content", observed="Page content did not change")
                    await asyncio.sleep(0.05)
                entry["text"] = bounded("\n".join(added))
                if runtime is not None:
                    runtime.pop("content_baseline", None)
            else:
                try:
                    await page.wait_for_load_state(condition, timeout=max(50, action.timeout_ms - 150))
                except PlaywrightTimeout as error:
                    raise QAError("Page wait condition was not met before the timeout", category="action_timeout",
                                  expected=f"Page load state {condition}", observed="Page condition remained unmet") from error
                entry["expected"] = f"Page {condition}"
                entry["observed"] = condition
        elif value.startswith("text:"):
            literal = value[5:]
            deadline = time.monotonic() + max(0.05, action.timeout_ms / 1000 - 0.15)
            actual = ""
            while True:
                with suppress(Exception):
                    actual = await page.locator("body").inner_text()
                if " ".join(literal.split()) in " ".join(actual.split()):
                    entry["observed"] = bounded(actual)
                    break
                if time.monotonic() >= deadline:
                    raise QAError("Wait condition text was not present before the timeout", category="action_timeout",
                                  expected=bounded(literal), observed=bounded(actual) or "<empty page>")
                await asyncio.sleep(0.05)
    elif op == "scroll":
        await page.wait_for_load_state("domcontentloaded")
        if value in {"top", "bottom"}:
            for attempt in range(3):
                position = await page.evaluate(SCROLL, value)
                if abs(position["after"] - position["goal"]) <= 1:
                    break
                if attempt < 2:
                    await asyncio.sleep(0.15)
            entry["position"] = scroll_result(position)
        else:
            entry["position"] = scroll_result(await page.evaluate(SCROLL,
                value if value in {"up", "down"} else int(value)))
    elif op in {"screenshot", "compare"}:
        image = await private_screenshot(page, animations="disabled", caret="hide", scale="css", timeout=3500)
        if len(image) > 5_000_000:
            raise QAError("Screenshot size limit exceeded")
        artifacts.append((f"{step}.png", "image/png", image))
        if op == "compare":
            baseline = next((data for name, _, data in artifacts if name == f"{value}.png"), None)
            if baseline is None:
                raise QAError("Comparison baseline was skipped")
            ratio = await compare_pngs(page.context, baseline, image)
            entry["changed_pixel_ratio"] = ratio
            tolerance = action.max_changed_ratio or 0
            if ratio > tolerance:
                raise QAError("Screenshot difference exceeds tolerance", category="verification",
                              expected=f"Changed pixel ratio <= {tolerance}", observed=round(ratio, 6))
    elif op == "html":
        html = await page.evaluate("""() => {
            const clone = document.documentElement.cloneNode(true);
            clone.querySelectorAll('script,style,input,textarea,select,[contenteditable],meta,iframe').forEach(n=>n.remove());
            clone.querySelectorAll('*').forEach(n=>Array.from(n.attributes).forEach(a=>n.removeAttribute(a.name)));
            return clone.outerHTML.slice(0, 1000000);
        }""")
        artifacts.append((f"{step}.html", "text/plain", html.encode()))
    return page


async def perform(store, row, result, artifacts, deadline=None):
    body = json.loads(row["body"])
    campaign = body["campaign"]
    recipe = Recipe.model_validate({"actions": body["recipe"]["actions"]})
    result["action_count"] = len(recipe.actions)
    result["website"] = campaign["url"]
    result["description"] = campaign["keyword"]
    result["action_plan"] = [action.op for action in recipe.actions]
    allowed = tuple(body["origin"])
    denied = asyncio.Event()
    request_count = 0
    pending_render = set()
    revision = 0
    gap = float(os.getenv("STUDIO_QA_REQUEST_GAP", "0.05"))

    def current_consent():
        if campaign.get("read_only") and not campaign.get("consent"):
            matching = [item for item in store.documents(row["workspace"], "domains")
                        if site(item["url"]) == allowed]
            if any(not item["active"] or item["expires"] <= time.time() for item in matching):
                return None
            return {"url": campaign["url"], "active": True, "expires": float("inf"),
                    "optional_scripts": [], "resource_rules": [], "resource_origins": [],
                    "public_read_only": not approved(campaign["url"])}
        consent = store.document(row["workspace"], "domains", campaign["consent"])
        return (consent and consent["active"] and consent["expires"] > time.time()
                and site(consent["url"]) == allowed and approved(consent["url"]) and consent)

    def authorized():
        return bool(current_consent())

    async def guard(route):
        nonlocal request_count, revision
        request_count += 1
        request = route.request
        kind = request.resource_type
        optional = kind != "document" and not request.is_navigation_request()
        static = optional and kind in STATIC_TYPES
        critical = optional and kind in CRITICAL_TYPES
        tracked = optional and kind in RESOURCE_MEDIA
        if tracked:
            pending_render.add(request)
            revision += 1
        reason = "policy"
        destination = None
        try:
            consent = current_consent()
            url = urlsplit(request.url)
            destination = origin(request.url)
            external = destination != allowed
            if consent.get("public_read_only") and not await asyncio.to_thread(public_url, request.url):
                denied.set()
                reason = "non-public address"
                raise ValueError
            public_dependency = bool(consent.get("public_read_only") and external and static
                                     and request.method == "GET")
            if kind == "script" and any(destination == site(value) and url.path == urlsplit(value).path
                                        for value in (consent or {}).get("optional_scripts", ())):
                critical = False
            if request_count > 300 or denied.is_set() or not consent:
                denied.set()
                raise ValueError
            if request.method not in {"GET", "HEAD"}:
                raise ValueError
            rule = resource_rule(consent, destination, url.path, kind) if optional else None
            critical |= bool(rule and rule.get("required"))
            if external and not public_dependency and (not approved(url._replace(query="", fragment="").geturl())
                             or not (rule or static and destination in {
                                 site(value) for value in consent.get("resource_origins", [])
                             })):
                reason = "origin approval"
                raise ValueError
            if url.query and (not (static or rule) or not (public_asset_query_allowed(url)
                    if consent.get("public_read_only") and static else static_query_allowed(url, kind, rule))):
                reason = "query policy"
                raise ValueError
            key = json.dumps(destination)
            with store.transaction():
                prior = store.db.execute("SELECT next FROM qa_rate WHERE host=?", (key,)).fetchone()
                start = max(time.time(), prior[0]) if prior else time.time()
                store.db.execute("INSERT OR REPLACE INTO qa_rate VALUES(?,?)", (key, start + gap))
            await asyncio.sleep(max(0, start - time.time()))
            if current_consent() != consent or denied.is_set():
                denied.set()
                raise ValueError
            options = {}
            if external:
                options["headers"] = {name: value for name, value in (await request.all_headers()).items()
                                      if name in {"accept", "accept-language", "origin", "user-agent"}}
                options["headers"]["cookie"] = ""
            reason = "response"
            current_url = request.url
            response = await route.fetch(max_redirects=0, timeout=10000, **options)
            response_external = external
            seen_redirects = {current_url}
            for _ in range(5):
                if response.status not in {301, 302, 303, 307, 308}:
                    break
                if not optional or not static:
                    reason = "redirect policy"
                    raise ValueError
                location = response.headers.get("location")
                if not location:
                    reason = "redirect policy"
                    raise ValueError
                target = urljoin(current_url, location)
                target_url = urlsplit(target)
                target = target_url._replace(fragment="").geturl()
                if target in seen_redirects:
                    reason = "redirect policy"
                    raise ValueError
                seen_redirects.add(target)
                target_origin = origin(target)
                target_external = target_origin != allowed
                target_public_dependency = bool(consent.get("public_read_only") and target_external
                                                and static and request.method == "GET")
                if consent.get("public_read_only") and not await asyncio.to_thread(public_url, target):
                    reason = "redirect policy"
                    raise ValueError
                target_rule = resource_rule(consent, target_origin, target_url.path, kind) if optional else None
                if target_external and not target_public_dependency and not (
                        approved(target_url._replace(query="", fragment="").geturl())
                        and (target_rule or static and target_origin in {
                            site(value) for value in consent.get("resource_origins", [])} )):
                    reason = "redirect policy"
                    raise ValueError
                if target_url.query and (not (static or target_rule) or not (
                        public_asset_query_allowed(target_url) if consent.get("public_read_only") and static
                        else static_query_allowed(target_url, kind, target_rule))):
                    reason = "redirect policy"
                    raise ValueError
                await response.dispose()
                current_url = target
                response_external = target_external
                target_options = {}
                if target_external:
                    target_options["headers"] = {name: value for name, value in (await request.all_headers()).items()
                                                  if name in {"accept", "accept-language", "origin", "user-agent"}}
                    target_options["headers"]["cookie"] = ""
                response = await route.fetch(url=target, max_redirects=0, timeout=10000, **target_options)
            else:
                reason = "redirect limit"
                raise ValueError
            try:
                if not 200 <= response.status < 300:
                    reason = f"HTTP {response.status}"
                    raise ValueError
                if (response_external or critical or rule) and optional:
                    media = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    if not any(media.startswith(value) if value.endswith("/") else media == value
                               for value in RESOURCE_MEDIA.get(kind, ())):
                        reason = "content type"
                        raise ValueError
                if response_external:
                    headers = {name: value for name, value in response.headers.items() if name != "set-cookie"}
                    await route.fulfill(response=response, headers=headers)
                else:
                    await route.fulfill(response=response)
            finally:
                await response.dispose()
        except Exception as error:
            if reason == "response" and not isinstance(error, ValueError):
                reason = "upstream timeout" if "timeout" in str(error).lower() else "upstream request error"
            if optional and not denied.is_set():
                if critical:
                    result["rendering"] = "failed"
                    failures = result.setdefault("critical_resources", {})
                    failures[kind] = failures.get(kind, 0) + 1
                elif result["rendering"] == "normal":
                    result["rendering"] = "degraded"
                blocked = result.setdefault("blocked_resources", {})
                blocked[kind] = blocked.get(kind, 0) + 1
                diagnostics = result.setdefault("resource_issues", [])
                issue = {"type": kind, "origin": destination, "reason": reason, "critical": critical}
                if len(diagnostics) < 30 and issue not in diagnostics:
                    diagnostics.append(issue)
            else:
                denied.set()
            await route.abort()
        finally:
            if tracked:
                pending_render.discard(request)
                revision += 1

    async def settle_rendering(page):
        started = time.monotonic()
        try:
            async with asyncio.timeout(8):
                await page.wait_for_load_state("load")
                while True:
                    observed = revision
                    broken = await page.evaluate("""async () => {
                        const images = [...document.images].filter(image => {
                            const rect = image.getBoundingClientRect();
                            return rect.width && rect.height && rect.bottom > 0 && rect.right > 0
                                && rect.top < innerHeight && rect.left < innerWidth;
                        });
                        await Promise.allSettled([document.fonts.ready, ...images.map(image => image.decode())]);
                        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                        return [...document.fonts].some(font => font.status === 'error')
                            || [...document.querySelectorAll('link[rel~="stylesheet"]')].some(link =>
                                !link.disabled && (!link.media || matchMedia(link.media).matches) && !link.sheet);
                    }""")
                    await asyncio.sleep(0.15)
                    if not pending_render and observed == revision:
                        if broken:
                            result["rendering"] = "failed"
                            raise QAError("Browser could not apply a stylesheet or font")
                        break
        except TimeoutError as error:
            result["rendering"] = "failed"
            raise QAError("Rendering dependencies did not settle before capture") from error
        finally:
            result["render_wait_ms"] = result.get("render_wait_ms", 0) + round((time.monotonic()-started)*1000)
        await check_page(page)
        if result["rendering"] == "failed":
            raise QAError("Critical rendering dependencies failed")
        result["rendering_checks"] = await page.evaluate("""() => ({
            applied_stylesheets: document.styleSheets.length,
            loaded_web_fonts: [...document.fonts].filter(font => font.status === 'loaded').length,
            decoded_images: [...document.images].filter(image => image.complete && image.naturalWidth > 0).length,
            broken_visible_images: [...document.images].filter(image => {
                const box = image.getBoundingClientRect();
                return (image.currentSrc || image.getAttribute('src')) && box.width && box.height
                    && box.bottom > 0 && box.top < innerHeight && box.right > 0 && box.left < innerWidth
                    && (!image.complete || !image.naturalWidth);
            }).length
        })""")
        if result["rendering_checks"]["broken_visible_images"] and result["rendering"] == "normal":
            result["rendering"] = "degraded"

    def publish():
        store.db.execute("UPDATE qa_jobs SET result=? WHERE id=? AND owner=? AND attempt=? AND cancelled=0",
                         (json.dumps(result), row["id"], row["owner"], row["attempt"]))

    async def check_page(page):
        if denied.is_set() or not authorized():
            raise QAError("Consent, request, redirect or access check failed")
        if page.url == "about:blank":
            pass
        elif origin(page.url) != allowed or urlsplit(page.url).query:
            raise QAError("Page URL outside the approved scope")
        if (await page.locator('iframe[src*="captcha"], iframe[src*="challenges.cloudflare"]').count()
                or CHALLENGE.search((await page.locator("body").inner_text(timeout=2000))[:10000])):
            raise QAError("Access challenge detected")

    if not authorized():
        raise QAError("Consent unavailable")
    profile = proxy_profile(campaign.get("proxy_region"), allowed)
    proxy = {key: profile[key] for key in ("server", "username", "password")} if profile else None
    async with playwright_session() as pw:
        browser_type = getattr(pw, campaign["browser"])
        args = ({"firefox_user_prefs": {"media.peerconnection.enabled": False}}
                if campaign["browser"] == "firefox"
                else {"args": ["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]})
        browser = await browser_type.launch(**args)
        try:
            mobile = campaign["device"] == "mobile"
            context = await browser.new_context(locale=campaign["locale"],
                viewport={"width": 390 if mobile else 1440, "height": 844 if mobile else 900},
                has_touch=mobile, service_workers="block", accept_downloads=True, proxy=proxy)
            async with context:
                await context.route("**/*", guard)
                await context.route_web_socket("**/*", lambda ws: ws.close())
                page = await context.new_page()
                if profile:
                    response = await page.goto(profile["check_url"], wait_until="domcontentloaded")
                    if (denied.is_set() or not response or not response.ok
                            or len(text := await page.locator("body").inner_text()) > 1000
                            or json.loads(text).get("country") != profile["country"]):
                        raise QAError("Regional proxy validation failed")
                    result["proxy"] = {"region": campaign["proxy_region"], "country": profile["country"],
                                       "usage_bytes": None, "cost": None}
                response = await page.goto(campaign["url"], wait_until="domcontentloaded")
                if response is None or response.status >= 400:
                    raise QAError("Initial page failed to load")
                await check_page(page)
                result["localization"] = await page.evaluate(
                    "() => ({locale: navigator.language, document_language: document.documentElement.lang,"
                    " viewport: [innerWidth, innerHeight]})")
                result["actions"] = []
                result["source_url"] = page.url
                runtime = {"public_read_only": bool(campaign.get("read_only"))}
                publish()

                def fail(entry, error):
                    entry.update(state="failed", error=str(error), failure_category=error.category)
                    if error.expected is not None:
                        entry["expected"] = bounded(error.expected)
                    if error.observed is not None:
                        entry["observed"] = bounded(error.observed)
                    if error.details:
                        entry["details"] = bounded(error.details)

                def record_failure(step, action, entry, error):
                    result["failed_action"] = {
                        "step": step, "op": action.op, "selector": action.selector,
                        "category": error.category, "reason": str(error),
                        "expected": bounded(error.expected) if error.expected is not None else None,
                        "observed": bounded(error.observed) if error.observed is not None else None,
                    }
                    result["failure_category"] = error.category
                    result["error"] = f"Step {step} ({action.op}): {error}"

                try:
                    for step, action in enumerate(recipe.actions, 1):
                        started = time.monotonic()
                        entry = {"step": step, "op": action.op, "state": "failed"}
                        if action.selector is not None:
                            entry["selector"] = action.selector
                        result["actions"].append(entry)
                        entry["state"] = "running"
                        publish()
                        try:
                            async with asyncio.timeout(action.timeout_ms / 1000):
                                await check_page(page)
                                if ((action.when_visible and not await page.locator(action.when_visible).is_visible())
                                        or (action.when_hidden and await page.locator(action.when_hidden).is_visible())):
                                    entry.update(state="skipped", reason="The visibility condition was not met.")
                                    publish()
                                    continue
                                if action.op in {"screenshot", "compare"}:
                                    await settle_rendering(page)
                                page = await apply(page, action, step, entry, artifacts, context=context,
                                                   allowed=allowed, runtime=runtime)
                                await check_page(page)
                            entry.update(state="passed", url=page.url, ms=round(1000 * (time.monotonic() - started)))
                            publish()
                        except QAError as error:
                            fail(entry, error)
                            record_failure(step, action, entry, error)
                            publish()
                            raise QAError(result["error"], category=error.category,
                                          expected=error.expected, observed=error.observed,
                                          details=error.details) from error
                        except (TimeoutError, PlaywrightTimeout) as error:
                            failure = timeout_error(action, observed=entry.get("observed"))
                            fail(entry, failure)
                            record_failure(step, action, entry, failure)
                            publish()
                            raise QAError(result["error"], category=failure.category,
                                          expected=failure.expected, observed=failure.observed) from error
                        except Exception as error:
                            detail = safe_browser_error(error)
                            failure = QAError(detail, category="action_error",
                                              expected=f"{action.op} to complete", observed=detail)
                            fail(entry, failure)
                            record_failure(step, action, entry, failure)
                            publish()
                            raise QAError(result["error"], category=failure.category,
                                          expected=failure.expected, observed=failure.observed) from error
                    await settle_rendering(page)
                    await apply(page, Action(op="screenshot"), "final", {}, artifacts, context=context,
                                allowed=allowed, runtime=runtime)
                    await apply(page, Action(op="html"), "final", {}, artifacts, context=context,
                                allowed=allowed, runtime=runtime)
                except (Exception, asyncio.CancelledError) as error:
                    if not denied.is_set() and authorized():
                        partial = []
                        label = result.get("capture_reason", "failure")
                        remaining = 2 if deadline is None else min(2, deadline - asyncio.get_running_loop().time())
                        if remaining > 0:
                            with suppress(Exception):
                                async with asyncio.timeout(remaining):
                                    await check_page(page)
                                    # Capture HTML first so a slow screenshot cannot consume all evidence time.
                                    await apply(page, Action(op="html"), label, {}, partial,
                                                context=context, allowed=allowed, runtime=runtime)
                                    await apply(page, Action(op="screenshot"), label, {}, partial,
                                                context=context, allowed=allowed, runtime=runtime)
                            with suppress(ValueError):
                                if not denied.is_set() and authorized() and site(page.url) == allowed:
                                    artifacts.extend(partial)
                    raise
        finally:
            await browser.close()


async def execute(store, row):
    started = time.monotonic()
    result = {"inference_ms": 0, "started_at": time.time(), "rendering": "normal"}
    artifacts = []
    campaign = json.loads(row["body"])["campaign"]
    deadline = asyncio.get_running_loop().time() + campaign["timeout"]
    reserve = min(0.65, campaign["timeout"] * 0.25)
    task = asyncio.create_task(perform(store, row, result, artifacts, deadline))
    outcome = "failed"
    try:
        async with asyncio.timeout_at(deadline - reserve):
            while not task.done():
                current = store.db.execute("SELECT cancelled,owner,attempt FROM qa_jobs WHERE id=?",
                                           (row["id"],)).fetchone()
                if current["owner"] != row["owner"] or current["attempt"] != row["attempt"] or current["cancelled"]:
                    outcome = "cancelled"
                    break
                store.db.execute("UPDATE qa_jobs SET lease=? WHERE id=? AND owner=? AND attempt=?",
                                 (time.time() + 30, row["id"], row["owner"], row["attempt"]))
                await asyncio.wait({task}, timeout=0.25)
            else:
                task.result()
                outcome = "completed"
    except TimeoutError:
        outcome = "timed_out"
        result.setdefault("failure_category", "campaign_timeout")
        result["capture_reason"] = "timeout"
        running = next((entry for entry in reversed(result.get("actions", []))
                        if entry.get("state") == "running"), None)
        if running:
            running.update(state="failed", failure_category="campaign_timeout",
                           error=f"Campaign time limit of {campaign['timeout']}s was reached before this action completed",
                           expected=f"Action completed within the {campaign['timeout']}s campaign time limit",
                           observed=f"Campaign time limit of {campaign['timeout']}s exceeded")
            result["failed_action"] = {
                "step": running["step"], "op": running["op"], "selector": running.get("selector"),
                "category": "campaign_timeout",
                "reason": running["error"],
                "expected": running["expected"], "observed": running["observed"],
            }
        result["error"] = f"Campaign timed out after {campaign['timeout']} seconds" + (
            f" while running step {running['step']} ({running['op']})" if running else "")
    except asyncio.CancelledError:
        outcome = "interrupted"
    except QAError as error:
        result["error"] = result.get("error") or str(error)
        result.setdefault("failure_category", error.category)
    except Exception:
        result["error"] = result.get("error") or "Browser action or request failed"
        result.setdefault("failure_category", "action_error")
    finally:
        if outcome in {"cancelled", "interrupted"}:
            result["capture_reason"] = outcome
            running = next((entry for entry in reversed(result.get("actions", [])) if entry.get("state") == "running"), None)
            if running:
                running.update(state=outcome, reason="Execution was " + outcome + " before this action completed")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        result.pop("capture_reason", None)
        result["finished_at"] = time.time()
        result["browser_ms"] = round((time.monotonic() - started) * 1000)
        result["worker_peak_rss_bytes"] = worker_peak_rss()
        if not artifacts:
            result["artifacts_unavailable"] = "No approved capture was completed"
        with store.transaction():
            store.finish(row, outcome, result, artifacts)
        if outcome in {"failed", "timed_out", "interrupted"}:
            LOGGER.warning("QA job %s attempt %d ended with %s", row["id"], row["attempt"], outcome)


async def worker(store):
    owner = uuid.uuid4().hex
    limit = max(1, min(8, int(os.getenv("STUDIO_QA_CONCURRENCY", "1"))))
    active = set()
    max_rss = int(os.getenv("STUDIO_QA_MAX_RSS_MB", "2048")) * 1024**2
    next_schedule = 0
    try:
        while True:
            for task in list(active):
                if task.done():
                    active.remove(task)
                    task.result()
            if time.monotonic() >= next_schedule:
                store.db.execute("INSERT OR REPLACE INTO qa_workers VALUES(?,?)", (owner, time.time()))
                store.db.execute("DELETE FROM qa_workers WHERE seen<?", (time.time() - 60,))
                schedule(store)
                next_schedule = time.monotonic() + 1
            if max_rss and worker_peak_rss() >= max_rss:
                if not active:
                    raise RuntimeError("Worker peak RSS reached the restart threshold")
            elif len(active) < limit:
                while len(active) < limit and (job := store.claim(owner, limit)):
                    active.add(asyncio.create_task(execute(store, job)))
            await asyncio.sleep(0.2)
    finally:
        for task in active:
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)
        store.db.execute("DELETE FROM qa_workers WHERE id=?", (owner,))


def worker_peak_rss():
    multiplier = 1 if sys.platform == "darwin" else 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * multiplier


if __name__ == "__main__":
    from pathlib import Path
    from .qa_store import Store

    root = Path(os.getenv("STUDIO_DATA", ".studio"))
    root.mkdir(mode=0o700, exist_ok=True)
    with_store = Store(root / "campaigns.db")
    try:
        if "--migrate" not in sys.argv:
            async def supervise():
                task = asyncio.create_task(worker(with_store))
                asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            asyncio.run(supervise())
    finally:
        with_store.db.close()
