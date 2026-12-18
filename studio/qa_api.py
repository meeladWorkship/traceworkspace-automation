"""Authenticated campaign API. The interactive studio keeps its existing local interface."""
import asyncio
import re
import hmac
import hashlib
import secrets
import json
import os
import time
from urllib.parse import unquote, urlsplit
from tempfile import SpooledTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask
from pydantic import Field
from pydantic import ValidationError

from .core import DEFAULT, encode, infer
from .proxy_settings import profiles
from .qa_worker import Campaign, Consent, Input, Name, Recipe, TERMINAL, READ_ONLY_ACTIONS, approved, public_url, site, snapshot

router = APIRouter(prefix="/api/qa")
Kind = Literal["domains", "recipes", "campaigns"]


def identities():
    configured = json.loads(os.getenv("STUDIO_QA_TOKENS", "{}"))
    for identity, token in configured.items():
        workspace, separator, actor = identity.partition("/")
        if (not separator or not workspace or not actor or not isinstance(token, str)
                or len(token) < 32 or not token.isascii() or token.startswith("replace-with-")
                or list(configured.values()).count(token) != 1):
            raise ValueError("Invalid STUDIO_QA_TOKENS configuration")
    return configured


SESSION_COOKIE = "trace_qa_session"
SESSION_TTL = 7 * 24 * 60 * 60


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def session_db(request):
    db = request.app.state.qa_store.db
    db.execute("""
        CREATE TABLE IF NOT EXISTS qa_sessions (
            digest TEXT PRIMARY KEY,
            identity TEXT NOT NULL,
            token_digest TEXT NOT NULL,
            expires REAL NOT NULL
        )
    """)
    return db


def bearer_identity(request):
    scheme, _, token = request.headers.get(
        "authorization", ""
    ).partition(" ")

    if scheme.lower() == "bearer" and token.isascii():
        for identity, expected in request.app.state.qa_tokens.items():
            if hmac.compare_digest(token.encode(), expected.encode()):
                return identity
    return None


def session_identity(request):
    session = request.cookies.get(SESSION_COOKIE, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", session):
        return None

    db = session_db(request)
    row = db.execute(
        "SELECT identity, token_digest, expires FROM qa_sessions "
        "WHERE digest=?",
        (fingerprint(session),)
    ).fetchone()

    if row is None:
        return None

    identity, token_digest, expires = row
    expected = request.app.state.qa_tokens.get(identity)

    if (
        expires <= time.time()
        or expected is None
        or not hmac.compare_digest(
            fingerprint(expected), token_digest
        )
    ):
        with db:
            db.execute(
                "DELETE FROM qa_sessions WHERE digest=?",
                (fingerprint(session),)
            )
        return None

    return identity


async def access(request: Request):
    if request.headers.get("authorization"):
        identity = bearer_identity(request)
    else:
        identity = session_identity(request)

    if identity:
        workspace, actor = identity.split("/", 1)
        return request.app.state.qa_store, workspace, actor

    raise HTTPException(
        401, "Campaign workspace credentials required"
    )


@router.post("/session/login")
async def login_session(request: Request):
    identity = bearer_identity(request)
    if not identity:
        raise HTTPException(
            401, "Campaign workspace credentials required"
        )

    session = secrets.token_urlsafe(32)
    db = session_db(request)
    previous = request.cookies.get(SESSION_COOKIE)

    with request.app.state.qa_store.transaction():
        db.execute(
            "DELETE FROM qa_sessions WHERE expires<=?",
            (time.time(),)
        )
        if previous:
            db.execute(
                "DELETE FROM qa_sessions WHERE digest=?",
                (fingerprint(previous),)
            )
        db.execute(
            "INSERT INTO qa_sessions VALUES (?, ?, ?, ?)",
            (
                fingerprint(session),
                identity,
                fingerprint(
                    request.app.state.qa_tokens[identity]
                ),
                time.time() + SESSION_TTL
            )
        )

    response = JSONResponse({"authenticated": True})
    response.set_cookie(
        SESSION_COOKIE,
        session,
        max_age=SESSION_TTL,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
        path="/api/qa"
    )
    return response


@router.get("/session")
async def current_session(scope=Depends(access)):
    return {
        "authenticated": True,
        "workspace": scope[1],
        "actor": scope[2]
    }


@router.post("/session/logout")
async def logout_session(request: Request):
    session = request.cookies.get(SESSION_COOKIE)

    if session:
        db = session_db(request)
        with db:
            db.execute(
                "DELETE FROM qa_sessions WHERE digest=?",
                (fingerprint(session),)
            )

    response = JSONResponse({"authenticated": False})
    response.delete_cookie(
        SESSION_COOKIE,
        path="/api/qa",
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https"
    )
    return response


class AssistantRequest(Input):
    mode: Literal["recipe", "keywords", "report"]
    prompt: str = Field("", max_length=2000)
    job: Name | None = None
    num_ctx: int | None = Field(None, ge=2048, le=16384)
    num_predict: int | None = Field(None, ge=128, le=2048)
    keep_alive: str | None = Field(None, pattern=r"^(0|[1-9][0-9]?[sm])$")


class Analysis(Input):
    findings: list[str] = Field(max_length=30)
    gaps: list[str] = Field(max_length=30)


def normalize_recipe_draft(value, prompt=""):
    """Canonicalize only common prose artifacts in model output; Recipe still validates every action."""
    if not isinstance(value, dict) or not isinstance(value.get("actions"), list):
        return value
    normalized = dict(value)
    normalized["actions"] = [dict(action) if isinstance(action, dict) else action for action in value["actions"]]
    start_match = re.search(r"https?://[^\s]+", prompt)
    start_url = start_match.group(0).rstrip(".,;") if start_match else ""
    scroll_targets = re.findall(r"\bscroll(?:ing)?\s+(?:to\s+)?(?:the\s+)?(top|bottom|up|down)\b", prompt, re.I)
    scroll_index = 0
    for action in normalized["actions"]:
        if not isinstance(action, dict):
            continue
        if action.get("op") in {"open", "new", "click", "screenshot", "compare"}:
            action.setdefault("timeout_ms", 12000)
        if (action.get("op") == "click" and isinstance(action.get("value"), str)
                and action["value"].strip().lower() in {"open/new", "open in a new tab", "open in new tab", "new tab"}):
            action.pop("value")
        if action.get("op") == "extract":
            action.pop("value", None)
        if action.get("op") == "click" and isinstance(action.get("selector"), str):
            href_match = re.search(r"href\s*[*^$|~]?=\s*['\"]([^'\"]+)", action["selector"], re.I)
            if href_match:
                link = urlsplit(href_match.group(1))
                label = unquote(link.fragment or link.path.rstrip("/").split("/")[-1]).replace("_", " ").replace("-", " ")
                label = re.sub(r"\.[a-z0-9]+$", "", label, flags=re.I).strip()
                if label and re.search(r"\b" + re.escape(label) + r"\b", prompt, re.I):
                    if re.search(r"\b" + re.escape(label) + r"\s+section\b", prompt, re.I):
                        if link.fragment:
                            if start_url:
                                base = start_url
                                action["op"] = "open"
                                action["value"] = base.split("#", 1)[0] + "#" + link.fragment
                                action.pop("selector", None)
                                continue
                        action["selector"] = re.sub(
                            r"href\s*[*^$|~]?=\s*(['\"])[^'\"]+\1",
                            'href="#' + label.replace(" ", "_") + '"', action["selector"], count=1, flags=re.I)
        if action.get("op") == "open" and isinstance(action.get("value"), str) and "#" in action["value"]:
            target = urlsplit(action["value"])
            label = unquote(target.fragment).replace("_", " ").replace("-", " ").strip()
            if (start_url and label and re.search(r"\b" + re.escape(label) + r"\s+section\b", prompt, re.I)
                    and (target.scheme, target.netloc) == (urlsplit(start_url).scheme, urlsplit(start_url).netloc)):
                action["value"] = start_url.split("#", 1)[0] + "#" + target.fragment
        if action.get("op") == "scroll" and isinstance(action.get("value"), str):
            action.pop("selector", None)
            direction = re.sub(r"^(?:scroll|go)\s+(?:to\s+)?", "", action["value"].strip().lower())
            direction = re.sub(r"^(?:to\s+)?the\s+", "", direction)
            direction = re.sub(r"\s+of (?:the )?page$", "", direction)
            if direction in {"top", "bottom", "up", "down"}:
                action["value"] = direction
            elif scroll_index < len(scroll_targets):
                action["value"] = scroll_targets[scroll_index].lower()
            scroll_index += 1
    actions = normalized["actions"]
    if (len(actions) > 1 and isinstance(actions[0], dict) and actions[0].get("op") == "open"
            and actions[0].get("value") == start_url
            and not any(actions[0].get(key) is not None for key in ("when_visible", "when_hidden"))
            and not any(isinstance(action, dict) and action.get("op") == "compare" for action in actions)):
        # The worker has already opened this exact URL before the first action.
        actions.pop(0)
    return normalized


@router.post("/validate")
async def validate_recipe(recipe: Recipe, scope=Depends(access)):
    return recipe


@router.get("/documents/{kind}")
async def documents(kind: Kind, scope=Depends(access)):
    store, workspace, _ = scope
    return store.documents(workspace, kind)


@router.get("/documents/{kind}/{name}")
async def document(kind: Kind, name: Name, version: int | None = None, scope=Depends(access)):
    store, workspace, _ = scope
    data = store.document(workspace, kind, name, version)
    if data is None:
        raise HTTPException(404, "Document version unavailable")
    return data


def save(scope, kind, name, model):
    store, workspace, actor = scope
    return {"version": store.save(workspace, actor, kind, name, model.model_dump(mode="json"))}


def prepare_campaign(scope, raw):
    if not isinstance(raw, dict):
        raise ValueError("Campaign configuration must be a JSON object")
    store, workspace, _ = scope
    if "actions" not in raw and not raw.get("instructions") and "website_authorization" not in raw:
        model = Campaign.model_validate(raw)
        if model.enabled:
            snapshot(store, workspace, model.model_dump(mode="json"))
        return model, None, None, None

    body = dict(raw)
    actions = body.pop("actions", None)
    instructions = body.pop("instructions", None)
    authorization = body.pop("website_authorization", None)
    body.pop("read_only", None)
    body.pop("consent", None)
    body.pop("recipe", None)
    body.pop("recipe_version", None)
    if instructions and not isinstance(instructions, str):
        raise ValueError("Instructions must be text")
    if actions is None:
        raise ValueError("Validate natural-language instructions in the editor to draft supported actions")
    recipe_model = Recipe.model_validate({"actions": actions})
    recipe_body = recipe_model.model_dump(mode="json")
    url = body.get("url")
    allowed = site(url)
    domain_rows = store.documents(workspace, "domains")
    matching = []
    for item in domain_rows:
        try:
            if site(item["url"]) == allowed:
                matching.append(item)
        except (ValueError, KeyError, TypeError):
            continue
    consent_name, consent_record, consent_draft = None, None, None
    explicit_name = raw.get("consent")
    if explicit_name:
        consent_record = store.document(workspace, "domains", explicit_name)
        if not consent_record or site(consent_record["url"]) != allowed:
            raise ValueError("Selected website authorization does not match this URL")
        consent_name = explicit_name
    else:
        consent_record = next((item for item in matching if item["active"] and item["expires"] > time.time()), None)
        if consent_record:
            consent_name = consent_record["name"]

    if authorization is not None:
        if not approved(url):
            raise ValueError("Restricted actions require an operator-approved origin")
        if not isinstance(authorization, dict):
            raise ValueError("website_authorization must contain documented authorization JSON")
        evidence = {key: value for key, value in authorization.items() if key != "name"}
        consent_body = Consent.model_validate({"url": allowed[0] + "://" + allowed[1] + (":" + str(allowed[2]) if allowed[2] else ""), **evidence}).model_dump(mode="json")
        consent_name = authorization.get("name") or "site-" + hashlib.sha256(str(allowed).encode()).hexdigest()[:16]
        consent_record = consent_body
        consent_draft = (consent_name, consent_body)

    read_only = False
    if consent_record is None:
        if matching and authorization is None:
            raise ValueError("Website authorization is revoked or expired; provide current documented authorization")
        if authorization is None and all(action.op in READ_ONLY_ACTIONS for action in recipe_model.actions):
            if not approved(url) and not public_url(url):
                raise ValueError("Public read-only browsing requires a publicly routable website")
            read_only = True
        else:
            raise ValueError("Restricted actions require existing or JSON-provided website authorization")
    elif not approved(url):
        raise ValueError("Authorized websites must be on the operator-approved origin list")

    recipe_record = next((item for item in store.documents(workspace, "recipes")
                          if item.get("actions") == recipe_body["actions"]), None)
    recipe_name = recipe_record["name"] if recipe_record else "auto-" + hashlib.sha256(
        json.dumps(recipe_body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:20]
    recipe_version = recipe_record["version"] if recipe_record else 1
    recipe_draft = None if recipe_record else (recipe_name, recipe_body)
    body.pop("instructions", None)
    body.pop("website_authorization", None)
    body.pop("authorization", None)
    body["keyword"] = body.get("keyword") or (instructions[:200] if instructions else "QA campaign")
    body.update(consent=consent_name, recipe=recipe_name, recipe_version=recipe_version, read_only=read_only)
    model = Campaign.model_validate(body)
    snapshot(store, workspace, model.model_dump(mode="json"), consent_override=consent_record,
             recipe_override={"name": recipe_name, "version": recipe_version, **recipe_body})
    return model, consent_draft, recipe_draft, consent_name


@router.put("/documents/domains/{name}")
async def consent(name: Name, model: Consent, scope=Depends(access)):
    store, workspace, actor = scope
    body = model.model_dump(mode="json")
    previous = store.document(workspace, "domains", name)
    body["approved_at"] = time.time() if model.active else (previous or {}).get("approved_at")
    return {"version": store.save(workspace, actor, "domains", name, body)}


@router.delete("/documents/domains/{name}")
async def revoke(name: Name, scope=Depends(access)):
    domain = scope[0].document(scope[1], "domains", name)
    if domain is None:
        raise HTTPException(404, "Consent record unavailable")
    model = Consent.model_validate(
        {key: val for key, val in {**domain, "active": False}.items() if key not in {"version", "approved_at"}}
    )
    return await consent(name, model, scope)


@router.put("/documents/recipes/{name}")
async def recipe(name: Name, model: Recipe, scope=Depends(access)):
    return save(scope, "recipes", name, model)


@router.post("/campaigns/validate")
async def validate_campaign(body: dict, scope=Depends(access)):
    try:
        model, _, _, _ = prepare_campaign(scope, body)
    except (ValueError, TypeError) as error:
        raise HTTPException(422, str(error)) from error
    return {"valid": True, "url": model.url, "access": "public read-only" if model.read_only else "authorized",
            "actions": len(scope[0].document(scope[1], "recipes", model.recipe, model.recipe_version)["actions"])
            if not ("actions" in body) else len(body["actions"])}


@router.put("/documents/campaigns/{name}")
async def campaign(name: Name, body: dict, scope=Depends(access)):
    try:
        model, consent_draft, recipe_draft, _ = prepare_campaign(scope, body)
        store, workspace, actor = scope
        if consent_draft:
            consent_name, consent_body = consent_draft
            consent_model = Consent.model_validate(consent_body)
            saved_consent = consent_model.model_dump(mode="json")
            previous = store.document(workspace, "domains", consent_name)
            saved_consent["approved_at"] = time.time() if consent_model.active else (previous or {}).get("approved_at")
            store.save(workspace, actor, "domains", consent_name, saved_consent)
        if recipe_draft:
            recipe_name, recipe_body = recipe_draft
            recipe_version = store.save(workspace, actor, "recipes", recipe_name, recipe_body)
            model.recipe_version = recipe_version
        if model.enabled:
            snapshot(store, workspace, model.model_dump(mode="json"))
    except (ValueError, TypeError) as error:
        raise HTTPException(422, str(error)) from error
    return save(scope, "campaigns", name, model)


@router.post("/campaigns/{name}/enqueue", status_code=202)
async def enqueue(name: Name, scope=Depends(access)):
    store, workspace, actor = scope
    with store.transaction():
        campaign = store.document(workspace, "campaigns", name)
        if not campaign or not campaign["enabled"]:
            raise HTTPException(404, "Active campaign unavailable")
        if store.queue_full(workspace):
            raise HTTPException(429, "Workspace queue is full")
        try:
            data = snapshot(store, workspace, campaign)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return {"id": store.enqueue(workspace, actor, name, data, time.time())}


@router.get("/campaigns/{name}/reports")
async def campaign_reports(name: Name, scope=Depends(access)):
    store, workspace, _ = scope
    if not store.document(workspace, "campaigns", name):
        raise HTTPException(404, "Campaign unavailable")
    return [job(row["id"], scope) for row in store.db.execute(
        "SELECT id FROM qa_jobs WHERE workspace=? AND campaign=? ORDER BY created DESC LIMIT 100",
        (workspace, name),
    )]


@router.get("/jobs")
async def jobs(status: str | None = None, scope=Depends(access)):
    store, workspace, _ = scope
    return [store.public_job(row) for row in store.db.execute(
        """SELECT * FROM qa_jobs WHERE workspace=? AND (? IS NULL OR status=?)
           ORDER BY created DESC LIMIT 150""", (workspace, status, status))]


@router.get("/review")
async def review(
    mode: Literal["reports", "evidence"] = "reports",
    start: int | None = None,
    end: int | None = None,
    search: str = Query("", max_length=200),
    website: str = Query("", max_length=200),
    campaign: str = Query("", max_length=200),
    status: Literal["queued", "running", "completed", "failed", "cancelled", "timed_out", "interrupted"] | None = None,
    rendering: Literal["normal", "degraded", "failed", "unknown"] | None = None,
    file_type: Literal["image/png", "text/plain"] | None = None,
    page: int = Query(1, ge=1, le=1000000),
    scope=Depends(access),
):
    if start is not None and end is not None and start >= end:
        raise HTTPException(422, "Choose an end date on or after the start date")
    store, workspace, _ = scope
    db = store.db
    filters = {
        "workspace": workspace, "start": start, "end": end, "search": search,
        "website": website, "campaign": campaign, "status": status, "rendering": rendering,
        "file_type": file_type, "offset": (page - 1) * 12,
    }
    base = """SELECT id,campaign,status,created,attempt,
                     json_extract(body,'$.campaign.url') AS website,
                     COALESCE(json_extract(result,'$.started_at'),created) AS execution_date,
                     json_extract(result,'$.rendering') AS rendering,
                     json_extract(result,'$.browser_ms') AS browser_ms,
                     json_extract(result,'$.inference_ms') AS inference_ms
              FROM qa_jobs WHERE workspace=:workspace AND (:status IS NULL OR status=:status)"""
    cte = f"""WITH jobs AS ({base}), selected AS (
        SELECT * FROM jobs WHERE (:start IS NULL OR execution_date>=:start)
         AND (:end IS NULL OR execution_date<:end)
         AND (:rendering IS NULL OR COALESCE(rendering,'unknown')=:rendering)
         AND instr(lower(campaign),lower(:campaign))>0
         AND instr(lower(COALESCE(website,'')),lower(:website))>0
         AND instr(lower(campaign || ' ' || COALESCE(website,'') || ' ' || id),lower(:search))>0
    )"""
    with store.transaction(immediate=False):
        if mode == "evidence":
            cte += """, files AS (
                SELECT a.job,COUNT(*) AS files,SUM(a.media='image/png') AS screenshots,
                       SUM(a.name LIKE '%.html') AS html
                FROM qa_artifacts a JOIN selected s ON s.id=a.job
                WHERE (:file_type IS NULL OR (
                    (:file_type='image/png' AND a.media='image/png') OR
                    (:file_type='text/plain' AND a.name LIKE '%.html'))) GROUP BY a.job
            )"""
            summary = dict(db.execute(cte + """
                SELECT COUNT(*) AS total,COALESCE(SUM(files),0) AS files,
                       COALESCE(SUM(screenshots),0) AS screenshots,COALESCE(SUM(html),0) AS html
                FROM files
            """, filters).fetchone())
            rows = db.execute(cte + """
                SELECT s.* FROM selected s JOIN files f ON f.job=s.id
                ORDER BY s.execution_date DESC,s.id DESC LIMIT 12 OFFSET :offset
            """, filters).fetchall()
            items = [dict(row) for row in rows]
            attach_evidence(db, items)
            return {"summary": summary, "rows": items, "page_size": 12}

        summary = dict(db.execute(cte + """
            SELECT COUNT(*) AS total,COUNT(*) FILTER(WHERE status='completed') AS completed,
                   COUNT(*) FILTER(WHERE status='failed') AS failed,
                   COUNT(*) FILTER(WHERE status NOT IN ('queued','running')) AS finished,
                   AVG(browser_ms) FILTER(WHERE status NOT IN ('queued','running')) AS mean_ms,
                   SUM(inference_ms) FILTER(WHERE status NOT IN ('queued','running')) AS inference_ms
            FROM selected
        """, filters).fetchone())
        outcomes = [dict(row) for row in db.execute(cte + """
            SELECT status,COUNT(*) AS count FROM selected GROUP BY status
        """, filters)]
        campaigns = [dict(row) for row in db.execute(cte + """
            SELECT campaign,COUNT(*) AS count,COUNT(*) FILTER(WHERE status='completed') AS completed,
                   COUNT(*) FILTER(WHERE status NOT IN ('queued','running')) AS finished
            FROM selected GROUP BY campaign ORDER BY count DESC,campaign LIMIT 12
        """, filters)]
        span = (end - start) if start is not None and end is not None else None
        bucket = "%Y-%m-%d" if span is not None and span <= 31 * 86400 else "%Y-%m" if span is None or span > 180 * 86400 else "%Y-W%W"
        trend = [dict(row) for row in db.execute(cte + """
            SELECT strftime(:bucket,execution_date,'unixepoch') AS period,COUNT(*) AS count,
                   COUNT(*) FILTER(WHERE status='completed') AS completed,
                   AVG(browser_ms) FILTER(WHERE status NOT IN ('queued','running')) AS mean_ms
            FROM selected GROUP BY period ORDER BY period DESC LIMIT 36
        """, {**filters, "bucket": bucket})]
        rows = db.execute(cte + """
            SELECT * FROM selected ORDER BY execution_date DESC,id DESC LIMIT 12 OFFSET :offset
        """, filters).fetchall()
    return {"summary": summary, "rows": [dict(row) for row in rows], "page_size": 12,
            "outcomes": outcomes, "campaigns": campaigns, "trend": trend[::-1]}


def attach_evidence(db, items):
    jobs = {row["id"]: row for row in items}
    if not jobs:
        return
    placeholders = ",".join("?" for _ in jobs)
    for row in items:
        row.update(files=[], runs=[])
    for job_id, name, media, size in db.execute(
        f"SELECT job,name,media,length(data) FROM qa_artifacts WHERE job IN ({placeholders}) ORDER BY name", tuple(jobs)
    ):
        jobs[job_id]["files"].append({"name": name, "media": media, "size": size})
    for job_id, attempt, actions in db.execute(
        f"SELECT job,attempt,json_extract(result,'$.actions') FROM qa_runs WHERE job IN ({placeholders}) ORDER BY attempt",
        tuple(jobs),
    ):
        jobs[job_id]["runs"].append({"attempt": attempt, "actions": [
            {key: value for key, value in action.items() if key in ("step", "op", "state", "url", "position")}
            for action in json.loads(actions or "[]")
        ]})


@router.get("/jobs/{key}/evidence")
async def evidence_metadata(key: Name, scope=Depends(access)):
    data = detail(scope, key)
    db = scope[0].db
    data["website"] = db.execute("SELECT json_extract(body,'$.campaign.url') FROM qa_jobs WHERE id=?", (key,)).fetchone()[0]
    attach_evidence(db, [data])
    result = data.pop("result", None) or {}
    data["execution_date"] = result.get("started_at", data["created"])
    return data


@router.get("/jobs/{key}/evidence.zip")
async def evidence_archive(key: Name, scope=Depends(access)):
    detail(scope, key)
    rows = scope[0].db.execute("SELECT name,media,data FROM qa_artifacts WHERE job=? ORDER BY name", (key,))
    first = rows.fetchone()
    if not first:
        raise HTTPException(404, "No evidence files")
    archive = SpooledTemporaryFile(max_size=4 * 1024 * 1024)
    try:
        with ZipFile(archive, "w") as output:
            row = first
            while row is not None:
                name = row["name"].replace("\\", "/").split("/")[-1]
                output.writestr(name, row["data"], compress_type=ZIP_DEFLATED if row["media"] == "text/plain" else None)
                row = rows.fetchone()
        archive.seek(0)
    except BaseException:
        archive.close()
        raise
    return StreamingResponse(iter(lambda: archive.read(65536), b""), media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{key}-evidence.zip"'},
        background=BackgroundTask(archive.close))


def detail(scope, key):
    store, workspace, _ = scope
    data = store.job(workspace, key)
    if not data:
        raise HTTPException(404, "Unknown campaign job")
    return data


@router.get("/jobs/{key}")
async def job_endpoint(key: Name, scope=Depends(access)):
    return job(key, scope)


def job(key, scope):
    data = detail(scope, key)
    db = scope[0].db
    data["runs"] = [dict(attempt=a, status=s, result=json.loads(r)) for a, s, r in db.execute(
        "SELECT attempt,status,result FROM qa_runs WHERE job=? ORDER BY attempt", (key,))]
    data["website"] = db.execute("SELECT json_extract(body,'$.campaign.url') FROM qa_jobs WHERE id=?", (key,)).fetchone()[0]
    data["artifacts"] = [name for (name,) in db.execute(
        "SELECT name FROM qa_artifacts WHERE job=? ORDER BY name", (key,))]
    return data


@router.get("/jobs/{key}/events")
async def events(key: Name, req: Request, scope=Depends(access)):
    detail(scope, key)

    async def stream():
        previous = None
        while not await req.is_disconnected():
            try:
                current = await access(req)
            except HTTPException:
                return
            if current[1:] != scope[1:]:
                return
            data = job(key, scope)
            if data != previous:
                yield "data: " + json.dumps(data) + "\n\n"
                previous = data
            if data["status"] in TERMINAL:
                return
            await asyncio.sleep(0.5)
    return StreamingResponse(stream(), media_type="text/event-stream")


@router.post("/jobs/{key}/cancel")
async def cancel(key: Name, scope=Depends(access)):
    detail(scope, key)
    if not scope[0].cancel(scope[1], scope[2], key):
        raise HTTPException(409, "Job cannot be cancelled")
    return {"requested": True}


@router.get("/jobs/{key}/artifacts/{name}")
async def artifact(key: Name, name: Name, scope=Depends(access)):
    detail(scope, key)
    row = scope[0].db.execute("SELECT data,media FROM qa_artifacts WHERE job=? AND name=?", (key, name)).fetchone()
    if not row:
        raise HTTPException(404, "Artifact unavailable")
    return Response(row["data"], media_type=row["media"], headers={"X-Content-Type-Options": "nosniff"})


@router.get("/audit")
async def audit(before: int = 2**63 - 1, scope=Depends(access)):
    return [dict(row) for row in scope[0].db.execute(
        "SELECT * FROM qa_audit WHERE workspace=? AND id<? ORDER BY id DESC LIMIT 150", (scope[1], before)
    )]


@router.get("/health")
async def health(scope=Depends(access)):
    workers = scope[0].db.execute("SELECT COUNT(*) FROM qa_workers WHERE seen>?",
                                 (time.time() - 5,)).fetchone()[0]
    return JSONResponse({"database": "ready", "workers_online": workers, "ready": bool(workers)},
                        status_code=200 if workers else 503)


@router.get("/settings")
async def settings(scope=Depends(access)):
    try:
        names = [name for name in profiles() if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", name)]
    except ValueError as error:
        raise HTTPException(503, str(error)) from error
    return {
        "proxy_profiles": names,
        "approved_origin_count": len([part for part in os.getenv("STUDIO_QA_ALLOWED_ORIGINS", "").split(",") if part.strip()]),
        "execution": {
            "concurrency": max(1, min(8, int(os.getenv("STUDIO_QA_CONCURRENCY", "1")))),
            "worker_memory_limit_mib": int(os.getenv("STUDIO_QA_MAX_RSS_MB", "2048")),
            "campaign_job_interval_seconds": float(os.getenv("STUDIO_QA_JOB_GAP", "10")),
            "origin_request_interval_seconds": float(os.getenv("STUDIO_QA_REQUEST_GAP", "0.05")),
            "embedded_worker": os.getenv("STUDIO_QA_EMBED_WORKER", "0") == "1",
        },
        "assistant_model": DEFAULT,
    }


@router.get("/overview")
async def overview(scope=Depends(access)):
    db, workspace = scope[0].db, scope[1]
    attempts = dict(db.execute("""SELECT r.status,COUNT(*) FROM qa_runs r JOIN qa_jobs j ON j.id=r.job
                                  WHERE j.workspace=? GROUP BY r.status""", (workspace,)))
    attempt_count = sum(attempts.values())
    return {
        "jobs": dict(db.execute("SELECT status,COUNT(*) FROM qa_jobs WHERE workspace=? GROUP BY status", (workspace,))),
        "attempts": attempts,
        "success_rate": attempts.get("completed", 0) / attempt_count if attempt_count else None,
        "mean_browser_ms": db.execute("""SELECT AVG(json_extract(r.result,'$.browser_ms'))
                                         FROM qa_runs r JOIN qa_jobs j ON j.id=r.job WHERE j.workspace=?""",
                                     (workspace,)).fetchone()[0],
        "configured_concurrency": os.getenv("STUDIO_QA_CONCURRENCY", "1"),
        "workers_online": db.execute("SELECT COUNT(*) FROM qa_workers WHERE seen>?",
                                     (time.time() - 5,)).fetchone()[0],
        "recent_worker_peak_rss_bytes": (db.execute(
            """SELECT json_extract(r.result,'$.worker_peak_rss_bytes') FROM qa_runs r
               JOIN qa_jobs j ON j.id=r.job WHERE j.workspace=?
               ORDER BY json_extract(r.result,'$.finished_at') DESC LIMIT 1""", (workspace,)
        ).fetchone() or (None,))[0],
        "proxy_measurements": None,
    }


inference_slot = asyncio.Semaphore(1)


@router.post("/assistant")
async def assistant(body: AssistantRequest, scope=Depends(access)):
    if inference_slot.locked():
        raise HTTPException(429, "Campaign assistant is busy")
    if body.mode == "report":
        if body.job is None:
            raise HTTPException(422, "Choose a job")
        report = job(body.job, scope)
        if report["status"] not in TERMINAL:
            raise HTTPException(409, "Wait for the job to finish")
        evidence = {"status": report["status"], "attempts": [
            {**{key: value for key, value in run.items() if key != "result"},
             "result": {key: value for key, value in run["result"].items() if key != "actions"}}
            for run in report["runs"]
        ]}
        current = report["result"] or {}
        remaining = 6500
        evidence["actions"] = []
        for action in current.get("actions", []):
            item = {**action}
            if "text" in item:
                item["text"] = [text[:200] for text in item["text"][:3]]
            remaining -= len(json.dumps(item))
            if remaining < 0:
                evidence["omitted_action_details"] = True
                break
            evidence["actions"].append(item)
        system = "Summarize verified QA results and distinguish findings from gaps. Cite step numbers."
    elif body.mode == "keywords":
        evidence = None
        system = "Group keywords by localization QA coverage for a controlled test site."
    else:
        evidence = None
        system = ("Output one compact JSON object with an actions array. The browser already opens the Website URL. "
                  "Use the fewest steps that cover every instruction in order. Only use supported operations. "
                  'Examples of exact action shapes: {"op":"extract","selector":"title"}, '
                  '{"op":"extract","selector":"body"}, {"op":"scroll","value":"bottom"}, '
                  '{"op":"screenshot"}, {"op":"visible","selector":"h1"}. '
                  "Extract reads real text from a CSS selector; use selector title for the document title. Never put findings in value. "
                  "Use body for general page content and a specific selector only when justified. "
                  "When a destination URL is supplied, always use open with that exact URL as value. "
                  "For other informational links use click with a CSS anchor selector or exact link label. "
                  "Use new then close for explicitly requested tabs. Reports are produced automatically. "
                  "Omit unused and default properties. Do not invent selectors or destinations.")
    async with inference_slot:
        try:
            async with asyncio.timeout(90):
                inputs = {"prompt": body.prompt, "evidence": evidence}
                schema = Recipe if body.mode == "recipe" else Analysis
                settings = body.model_dump(include={"num_ctx", "num_predict", "keep_alive"}, exclude_none=True)
                if body.mode == "recipe":
                    settings.setdefault("num_predict", 4096)
                try:
                    output = await infer(DEFAULT, system, inputs, schema,
                                         body=encode(DEFAULT, system, inputs, schema, settings=settings),
                                         normalize=(lambda value: normalize_recipe_draft(value, body.prompt))
                                         if body.mode == "recipe" else None)
                except ValidationError as invalid:
                    if body.mode != "recipe":
                        raise
                    errors = invalid.errors(include_input=True)[:8]
                    issues = "; ".join(f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                                        for item in errors)
                    rejected = []
                    for item in errors:
                        candidate = item.get("input")
                        if (len(item["loc"]) >= 2 and item["loc"][0] == "actions"
                                and isinstance(candidate, dict)):
                            rejected.append(json.dumps(candidate, ensure_ascii=False)[:500])
                    retry = {"prompt": body.prompt + "\n\nYour previous draft was incomplete or invalid. "
                             "Return one complete corrected recipe. Fix these schema issues: " + issues +
                             (". Rejected action JSON: " + " | ".join(rejected[:6]) if rejected else "") +
                             ". Use only op-specific fields: click/extract/visible/hidden need selector; "
                             "text needs selector and expected text value; scroll value is top, bottom, up, down, "
                             "or signed pixels; open/new needs a same-origin URL; other ops omit selector/value "
                             "unless their schema requires them.",
                             "evidence": None}
                    output = await infer(DEFAULT, system, retry, schema,
                                         body=encode(DEFAULT, system, retry, schema, settings=settings),
                                         normalize=lambda value: normalize_recipe_draft(value, retry["prompt"]))
        except TimeoutError as error:
            raise HTTPException(504, "Campaign assistant timed out after 90 seconds. Retry or provide structured actions.") from error
        except ValidationError as error:
            raise HTTPException(502, "Campaign assistant produced an invalid action recipe. Retry or provide structured actions.") from error
        except Exception as error:
            raise HTTPException(502, "Campaign assistant unavailable. Check the model connection and retry.") from error
    store, workspace, actor = scope
    store.audit(workspace, actor, body.job or body.mode, "assistant.generate", {"mode": body.mode}, "completed")
    return output
