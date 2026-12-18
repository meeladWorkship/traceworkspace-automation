"use strict";
const byId = id => document.getElementById("qa-" + id);
const login = byId("login"), editor = byId("edit"), list = byId("list"), detail = byId("detail");
const json = byId("json"), nameInput = byId("name"), status = byId("state");
const starter = {
    domains: () => ({url: "http://127.0.0.1:8765", authorization: "", expires: Math.floor(Date.now() / 1000) + 86400, active: true}),
    recipes: () => ({actions: [
        {op: "visible", selector: "main"},
        {op: "select", selector: "select[name=country]", value: "United Kingdom"},
        {op: "check", selector: "input[name=updates]"},
        {op: "verify", selector: "input[name=updates]", value: "checked"},
        {op: "uncheck", selector: "input[name=updates]"},
        {op: "wait", selector: "#result", value: "text:Loaded", timeout_ms: 5000},
        {op: "text", selector: "h1", value: "Example"},
        {op: "screenshot"},
        {op: "html"}]}),
    campaigns: () => ({url: "", actions: [{op: "visible", selector: "main"}], locale: "en-US", device: "desktop",
        browser: "chromium", proxy_region: null, start_at: null, repeat_seconds: null, timeout: 60, retries: 0}),
};
const headings = {overview: "Dashboard", campaigns: "Campaigns", domains: "Websites",
    recipes: "Automation Templates", jobs: "Run History", reports: "Reports",
    evidence: "Screenshots & Files", audit: "Activity Logs", assistant: "AI Models",
    proxy: "Proxy Settings", health: "System Status"};
const routeView = () => {
    const [section] = location.hash.slice(1).split("/");
    return Object.hasOwn(headings, section) ? section : "overview";
};
const isReview = section => section === "reports" || section === "evidence";
let token = "", connected = false, view = "", revision = 0, stream, historyTimer, campaignWizardDirty = false;

function nextSchedule(campaign) {
    if (!campaign.start_at) return "—";
    const next = campaign.repeat_seconds && campaign.start_at < Date.now() / 1000
        ? campaign.start_at + Math.ceil((Date.now() / 1000 - campaign.start_at) / campaign.repeat_seconds) * campaign.repeat_seconds
        : campaign.start_at;
    return next > Date.now() / 1000 ? new Date(next * 1000).toLocaleString() : "—";
}

async function campaignWorkspace(request) {
    const [campaigns, recipes, jobs] = await Promise.all([
        data("/documents/campaigns"), data("/documents/recipes"), data("/jobs")
    ]);
    if (revision !== request) return;
    const toolbar = show(list, "div", ""); toolbar.className = "row toolbar campaign-toolbar";
    const tabs = show(toolbar, "nav", ""); tabs.className = "row campaign-tabs"; tabs.setAttribute("aria-label", "Campaign resources");
    for (const [label, target] of [["Campaigns", "campaigns"], ["Websites", "domains"], ["Automation Templates", "recipes"]]) {
        const link = button(tabs, label, () => { location.hash = target; }); link.classList.toggle("active", target === "campaigns");
    }
    const newButton = button(toolbar, "New Campaign", () => act(() => newCampaignEditor()));
    newButton.classList.add("primary");
    const controls = show(list, "div", ""); controls.className = "row toolbar campaign-controls";
    const search = show(controls, "input", ""); search.type = "search"; search.placeholder = "Search campaigns or websites"; search.setAttribute("aria-label", "Search campaigns");
    const state = show(controls, "select", ""); state.setAttribute("aria-label", "Filter campaign status");
    for (const [value, label] of [["", "All statuses"], ["never", "Never run"], ["queued", "Queued"], ["running", "Running"], ["completed", "Completed"], ["failed", "Failed"], ["cancelled", "Cancelled"], ["timed_out", "Timed out"], ["interrupted", "Interrupted"]]) show(state, "option", label).value = value;
    const device = show(controls, "select", ""); device.setAttribute("aria-label", "Filter device");
    for (const value of ["", "desktop", "mobile"]) show(device, "option", value || "All devices").value = value;
    const records = show(list, "div", ""); records.className = "campaign-table-wrap";
    const pager = show(list, "div", ""); pager.className = "row toolbar campaign-pager";
    const latest = new Map();
    for (const job of jobs) if (!latest.has(job.campaign)) latest.set(job.campaign, job);
    if (revision !== request) return;
    let page = 0;
    const renderPage = () => {
        records.replaceChildren(); pager.replaceChildren();
        const filtered = campaigns.filter(row => {
            const job = latest.get(row.name); const term = search.value.trim().toLowerCase();
            const matchesTerm = !term || [row.name, row.url].some(value => String(value || "").toLowerCase().includes(term));
            const matchesStatus = !state.value ? true : state.value === "never" ? !job : job?.status === state.value;
            return matchesTerm && matchesStatus && (!device.value || row.device === device.value);
        });
        const pages = Math.max(1, Math.ceil(filtered.length / 10)); page = Math.min(page, pages - 1);
        const table = show(records, "table", ""); table.className = "campaign-table";
        const columns = show(table, "colgroup", "");
        for (const width of ["14%", "18%", "11%", "10%", "11%", "12%", "12%", "12%"]) show(columns, "col", "").style.width = width;
        const head = show(table, "thead", ""), header = show(head, "tr", "");
        for (const label of ["Campaign", "Website", "Device / browser", "Status", "Verified actions", "Last run", "Next schedule", "Actions"]) show(header, "th", label);
        const body = show(table, "tbody", "");
        for (const row of filtered.slice(page * 10, (page + 1) * 10)) {
            const tr = show(body, "tr", ""), job = latest.get(row.name);
            const actions = job?.result?.actions || [];
            const verified = actions.filter(action => action.state === "passed").length;
            const expected = (recipes.find(recipe => recipe.name === row.recipe)?.actions || []).length;
            const cell = (label, text = "", className = "") => { const td = show(tr, "td", text); td.dataset.label = label; if (className) td.className = className; return td; };
            const campaignCell = cell("Campaign", "", "campaign-name-cell");
            const campaignLink = button(campaignCell, row.name, () => documentEditor(row)); campaignLink.className = "campaign-name"; campaignLink.title = "Edit " + row.name;
            const websiteCell = cell("Website", row.url, "campaign-url"); websiteCell.title = row.url;
            cell("Device / browser", row.device + " / " + row.browser, "campaign-device");
            const statusCell = cell("Status", "", "campaign-status-cell");
            const badge = show(statusCell, "span", job ? RunResults.status(job.status) : "Never run"); badge.className = "campaign-badge"; badge.dataset.status = job?.status || "never";
            const progressCell = cell("Verified actions", "", "campaign-progress-cell");
            if (expected > 0) {
                const progress = show(progressCell, "progress", ""); progress.max = expected; progress.value = Math.min(verified, expected); progress.setAttribute("aria-label", verified + " of " + expected + " verified actions");
                const count = show(progressCell, "span", verified + " / " + expected); count.className = "campaign-progress-count";
            } else show(progressCell, "span", "—");
            cell("Last run", job ? new Date((job.result?.started_at || job.created) * 1000).toLocaleString() : "—", "campaign-date");
            cell("Next schedule", nextSchedule(row), "campaign-date");
            const actionsCell = cell("Actions", "", "campaign-actions-cell");
            const buttons = show(actionsCell, "div", ""); buttons.className = "campaign-actions";
            const start = button(buttons, "Start", async () => { const {id} = await data("/campaigns/" + encodeURIComponent(row.name) + "/enqueue", "POST"); await render("jobs"); await openJob(id); });
            start.className = "primary campaign-start"; start.setAttribute("aria-label", "Start Automation");
            const menu = show(buttons, "details", ""); menu.className = "campaign-menu";
            menu.addEventListener("click", event => { if (event.target.closest("button")) menu.open = false; });
            const menuButton = show(menu, "summary", "⋯"); menuButton.setAttribute("aria-label", "More campaign actions"); menuButton.title = "More actions";
            const menuItems = show(menu, "div", ""); menuItems.className = "campaign-menu-items";
            button(menuItems, "Edit", () => documentEditor(row));
            button(menuItems, "Clone", () => act(() => newCampaignEditor(row)));
            button(menuItems, row.enabled ? "Disable" : "Enable", async () => {
                await data("/documents/campaigns/" + encodeURIComponent(row.name), "PUT", {...Object.fromEntries(Object.entries(row).filter(([k]) => !["name", "version"].includes(k))), enabled: !row.enabled});
                await render("campaigns");
            });
            const results = button(menuItems, "View Results", () => openJob(job.id)); results.disabled = !job; results.title = job ? "Open latest result" : "No run results yet";
            button(menuItems, "Export Reports", async () => download(pretty(await data("/campaigns/" + encodeURIComponent(row.name) + "/reports")), row.name + "-reports.json", "application/json"));
        }
        if (!filtered.length) show(records, "p", campaigns.length ? "No campaigns match these filters." : "No campaigns yet. Create a campaign to begin.");
        if (pages > 1) { button(pager, "Previous", () => { page--; renderPage(); }).disabled = page === 0; show(pager, "span", (page + 1) + " / " + pages); button(pager, "Next", () => { page++; renderPage(); }).disabled = page + 1 >= pages; }
    };
    search.oninput = state.onchange = device.onchange = () => { page = 0; renderPage(); };
    button(controls, "Refresh", () => render("campaigns"));
    renderPage();
    if (jobs.some(job => ["queued", "running"].includes(job.status))) historyTimer = setTimeout(() => { if (revision === request) render("campaigns"); }, 1200);
}

async function newCampaignEditor(source = null) {
    if (!canDiscard()) return;
    clearDetail(); editor.hidden = true; byId("panel").hidden = false;
    byId("title").textContent = source ? "Clone Campaign" : "New Campaign";
    campaignWizardDirty = false;
    const form = show(detail, "form", ""); form.className = "campaign-wizard";
    const field = (label, tag, aria) => { const wrap = show(form, "label", label); const node = show(wrap, tag, ""); node.setAttribute("aria-label", aria); return node; };
    const campaignName = field("Campaign Name", "input", "Campaign Name");
    campaignName.required = true; campaignName.pattern = "[a-zA-Z0-9][a-zA-Z0-9_.\\-]{0,63}";
    const config = field("Campaign JSON", "textarea", "Campaign JSON"); config.rows = 22; config.spellcheck = false;
    const validationError = show(form, "p", "");
    validationError.id = "qa-campaign-error";
    validationError.className = "campaign-validation";
    validationError.setAttribute("role", "alert");
    show(form, "p", 'Enter url and either actions or instructions. Public read-only browsing is supported. Restricted actions require documented website authorization.');
    const initial = source ? Object.fromEntries(Object.entries(source).filter(([k]) => !["name", "version"].includes(k))) : starter.campaigns();
    config.value = pretty(initial); campaignName.value = source ? source.name + "-copy" : "";
    let validatedSignature = "", savedSignature = "", savedName = "";
    const signature = () => campaignName.value + "\n" + config.value;
    const resolve = async () => {
        const value = configuration(config.value);
        if (value.instructions !== undefined) {
            if (typeof value.instructions !== "string" || !value.instructions.trim()) throw Error("Instructions must be non-empty text.");
            if (value.actions !== undefined) throw Error("Use either instructions or structured actions in Campaign JSON, not both.");
            status.textContent = "Drafting structured actions from your instructions…";
            const recipe = await campaignRequest("/assistant", "POST", {mode: "recipe", prompt:
                "Website: " + value.url + "\nInstructions: " + value.instructions}, 100000);
            value.actions = recipe.actions; value.keyword = value.keyword || value.instructions.slice(0, 200); delete value.instructions;
        }
        return value;
    };
    const validate = async () => {
        if (!form.reportValidity()) return false;
        const value = await resolve();
        if (!form.isConnected) return false;
        status.textContent = "Validating campaign…";
        const result = await campaignRequest("/campaigns/validate", "POST", value);
        if (!form.isConnected) return false;
        if (configuration(config.value).instructions !== undefined) {
            config.value = pretty(value); campaignWizardDirty = true;
        }
        validatedSignature = signature();
        status.textContent = "Campaign valid · " + result.actions + " actions · " + result.access + ".";
        return true;
    };
    const controls = show(form, "div", ""); controls.className = "row";
    const exclusive = async work => {
        if (!form.reportValidity()) return;
        validationError.textContent = "";
        validateButton.disabled = save.disabled = start.disabled = true;
        campaignName.readOnly = config.readOnly = true;
        try { await work(); }
        finally {
            validateButton.disabled = save.disabled = false;
            campaignName.readOnly = config.readOnly = false;
            start.disabled = !savedName || savedSignature !== signature();
        }
    };
    const validateButton = button(controls, "Validate", () => exclusive(validate));
    const save = button(controls, "Save Campaign", () => exclusive(async () => {
        if (!form.reportValidity()) return;
        if (validatedSignature !== signature() && !await validate()) return;
        if (!form.isConnected) return;
        await campaignRequest("/documents/campaigns/" + encodeURIComponent(campaignName.value), "PUT", configuration(config.value));
        savedName = campaignName.value; savedSignature = signature(); campaignWizardDirty = false;
        start.disabled = false; status.textContent = "Campaign saved. Start Automation is ready.";
    })); save.classList.add("primary");
    const start = button(controls, "Start Automation", async () => {
        if (!savedName || savedSignature !== signature()) throw Error("Save this campaign before starting it.");
        const {id} = await campaignRequest("/campaigns/" + encodeURIComponent(savedName) + "/enqueue", "POST");
        campaignWizardDirty = false; byId("panel").hidden = true; clearDetail(); await render("jobs"); await openJob(id);
    }); start.disabled = true;
    button(controls, "Cancel", async () => { if (!canDiscard()) return; campaignWizardDirty = false; clearDetail(); byId("panel").hidden = true; await render("campaigns"); });
    const edited = () => { campaignWizardDirty = true; start.disabled = savedSignature !== signature(); validationError.textContent = ""; };
    form.addEventListener("input", edited);
    form.addEventListener("change", edited);
}

function clearDetail() {
    detail.replaceChildren();
}

async function api(path, method = "GET", body, signal) {
    const response = await fetch("/api/qa" + path, {
        method, signal, credentials: "same-origin",
        headers: {
            ...(token ? {"Authorization": "Bearer " + token} : {}),
            "X-Studio": "1",
            "Content-Type": "application/json"
        },
        body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (response.status === 401) {
        showLogin();
    }
    if (!response.ok) {
        const error = (await response.json().catch(() => null))?.detail;
        throw Error(Array.isArray(error) ? error.map(item => item.loc.join(".") + " " + item.msg).join(" / ")
            : error || "Request failed (" + response.status + ")");
    }
    return response;
}

const data = async (...args) => (await api(...args)).json();
async function campaignRequest(path, method, body, timeout = 15000) {
    try { return await data(path, method, body, AbortSignal.timeout(timeout)); }
    catch (error) {
        if (error.name === "TimeoutError") throw Error("Campaign request timed out. Your configuration is retained; try again.");
        throw error;
    }
}
const pretty = value => JSON.stringify(value, null, 2);
const show = (parent, tag, text) => {
    const node = document.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
};

async function act(work) {
    try { await work(); }
    catch (error) {
        if (error.name !== "AbortError") {
            status.textContent = error.message;
            const inline = byId("campaign-error");
            if (inline) inline.textContent = error.message;
        }
    }
}

function button(parent, label, work) {
    const node = show(parent, "button", label);
    node.type = "button";
    node.onclick = () => act(async () => {
        node.disabled = true;
        try { await work(); }
        finally { node.disabled = false; }
    });
    return node;
}

let savedEditor = "";
const editorState = () => JSON.stringify([nameInput.value, json.value]);
const dirty = () => !editor.hidden && editorState() !== savedEditor;
const canDiscard = () => {
    if (dirty()) return window.confirm("Discard unsaved changes?");
    if (!campaignWizardDirty) return true;
    if (!window.confirm("Discard unsaved changes?")) return false;
    campaignWizardDirty = false;
    return true;
};
window.addEventListener("beforeunload", event => {
    if (dirty()) { event.preventDefault(); event.returnValue = ""; }
});

const documentLabels = {domains: "Website Permission", recipes: "Automation", campaigns: "Campaign"};
function closeEditor() {
    editor.hidden = true;
    byId("panel").hidden = Boolean(starter[view]) || isReview(view);
    byId("title").textContent = "Details";
}

function configuration(source = json.value) {
    let value;
    try { value = JSON.parse(source); }
    catch (error) { throw Error("Invalid configuration JSON. " + error.message); }
    if (value === null || typeof value !== "object" || Array.isArray(value)) {
        throw Error("Configuration JSON must be an object.");
    }
    return value;
}

function documentEditor(item) {
    if (!canDiscard()) return;
    const {name, version, ...values} = item;
    if (view === "domains") delete values.approved_at;
    nameInput.value = name || "";
    json.value = pretty(values);
    byId("title").textContent = version ? name + " · version " + version : "New " + documentLabels[view];
    byId("panel").hidden = false;
    editor.hidden = false;
    savedEditor = editorState();
    nameInput.focus();
}

byId("cancel-edit").onclick = () => {
    if (canDiscard()) closeEditor();
};

async function openJob(id) {
    stream?.abort();
    const controller = new AbortController();
    stream = controller;
    const signal = controller.signal;
    const response = await api("/jobs/" + id + "/events", "GET", undefined, signal);
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    try {
        while (true) {
            const {value, done} = await reader.read();
            if (done || signal.aborted) return;
            buffer += value;
            const messages = buffer.split("\n\n");
            buffer = messages.pop();
            for (const message of messages) renderJob(JSON.parse(message.slice(6)));
        }
    } finally {
        await reader.cancel().catch(() => {});
    }
}

function renderJob(job) {
    clearDetail();
    const record = list.querySelector('[data-job-id="' + job.id + '"]');
    if (record) record.textContent = job.campaign + " · " + RunResults.status(job.status);
    byId("title").textContent = job.campaign + " · " + RunResults.status(job.status);
    if (["running", "queued"].includes(job.status)) {
        button(detail, "Cancel job", async () => {
            await data("/jobs/" + job.id + "/cancel", "POST");
            status.textContent = "Cancellation requested.";
        });
    }
    RunResults.render(detail, job, {
        campaign: true,
        exportText: text => RunResults.downloadText(text, job.campaign + "-qa-report.txt"),
        exportJson: target => button(target, "Export run report", () => download(pretty(job), job.id + ".json", "application/json")),
        evidence: (job.artifacts || []).map(name => {
            const screenshot = /\.png$/i.test(name);
            const title = RunResults.artifactTitle(name, job.runs, job.result?.actions || []);
            const path = "/jobs/" + encodeURIComponent(job.id) + "/artifacts/" + encodeURIComponent(name);
            return {title, render(tile) {
                if (screenshot) RunResults.screenshot(tile, "/api/qa" + path, title, name);
                else {
                    button(tile, "Download HTML", async () => {
                        const response = await api(path);
                        download(await response.text(), name, "text/html");
                    });
                    const preview = show(tile, "details", "");
                    show(preview, "summary", "View saved HTML");
                    preview.ontoggle = () => act(async () => {
                        if (preview.open && !preview.querySelector("pre")) show(preview, "pre", await (await api(path)).text());
                    });
                }
            }};
        })
    });
}

function download(content, filename, type) {
    const url = URL.createObjectURL(new Blob([content], {type}));
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function render(next, filter = "", before = "") {
    if (!canDiscard()) {
        history.replaceState(null, "", "#" + view);
        return;
    }
    const request = ++revision;
    clearTimeout(historyTimer);
    stream?.abort();
    view = next;
    byId("heading").textContent = headings[view];
    for (const tab of document.querySelectorAll("[data-view]")) {
        const active = tab.dataset.view === view;
        tab.classList.toggle("active", active);
        if (active) tab.setAttribute("aria-current", "page");
        else tab.removeAttribute("aria-current");
    }
    list.replaceChildren();
    clearDetail();
    closeEditor();
    byId("validate").hidden = view !== "recipes";
    status.textContent = "Loading…";
    if (isReview(view)) {
        await ReviewPages.open(list, view, location.hash.slice(1).split("/")[1]);
        if (revision === request) status.textContent = "";
        return;
    }
    if (view === "assistant") {
        const settings = await data("/settings");
        if (revision !== request) return;
        show(list, "h2", settings.assistant_model);
        const form = show(list, "form", "");
        form.className = "stack-form";
        const mode = show(form, "select", "");
        mode.setAttribute("aria-label", "Assistant mode");
        for (const value of ["recipe", "keywords", "report"]) show(mode, "option", value);
        const job = show(form, "input", "");
        job.placeholder = "Job ID for report";
        job.setAttribute("aria-label", "Job ID");
        const prompt = show(form, "textarea", "");
        prompt.setAttribute("aria-label", "Assistant request");
        const advanced = show(form, "details", "");
        show(advanced, "summary", "Model settings for this request");
        const numeric = (label, min, max) => {
            const field = show(advanced, "label", label);
            const input = show(field, "input", "");
            Object.assign(input, {type: "number", min, max, placeholder: "Server default"});
            return input;
        };
        const context = numeric("Context tokens", 2048, 16384);
        const generation = numeric("Maximum generated tokens", 128, 2048);
        const lifetime = show(show(advanced, "label", "Model lifetime"), "select", "");
        for (const [value, label] of [["", "Server default"], ["0", "Unload after request"], ["1m", "1 minute"], ["5m", "5 minutes"]]) {
            show(lifetime, "option", label).value = value;
        }
        const generate = button(form, "Generate draft", async () => {
            if (!form.reportValidity()) return;
            status.textContent = "Generating…";
            const result = await data("/assistant", "POST", {mode: mode.value, prompt: prompt.value, job: job.value || null,
                num_ctx: context.value ? Number(context.value) : null,
                num_predict: generation.value ? Number(generation.value) : null, keep_alive: lifetime.value || null});
            if (revision === request) {
                detail.replaceChildren();
                show(detail, "pre", pretty(result));
                status.textContent = "Draft generated.";
            }
        });
        form.onsubmit = event => { event.preventDefault(); generate.click(); };
    } else if (view === "proxy" || view === "health") {
        const result = await data("/settings");
        const overview = view === "health" ? await data("/overview") : null;
        if (revision !== request) return;
        if (view === "proxy") {
            show(list, "h2", "Configured profiles");
            for (const profile of result.proxy_profiles) show(list, "p", profile);
            if (!result.proxy_profiles.length) show(list, "p", "No profiles configured.");
            show(detail, "p", "Configure credentials on the host through the operator environment. This page shows profile names.");
            show(detail, "p", "Provider usage and billing measurements are unavailable.");
        } else {
            show(list, "h2", "Automation Engine Status");
            show(list, "p", "Database available");
            show(list, "p", "Workers online · " + overview.workers_online);
            show(list, "p", "Assistant model · " + result.assistant_model);
            show(list, "p", "Approved origins · " + result.approved_origin_count);
            show(detail, "pre", pretty(result.execution));
        }
        button(list, "Refresh", () => render(view));
    } else if (view === "overview") {
        const result = await data("/overview");
        if (revision !== request) return;
        show(list, "h2", "Job status");
        for (const [key, count] of Object.entries(result.jobs)) {
            const metric = show(list, "div", key);
            metric.className = "stat";
            show(metric, "strong", String(count));
        }
        if (!Object.keys(result.jobs).length) show(list, "p", "No jobs yet.");
        const passed = result.attempts.completed || 0;
        const total = Object.values(result.attempts).reduce((sum, value) => sum + value, 0);
        show(detail, "p", total ? "Successful attempts · " + passed + " / " + total : "No browser attempts yet.");
        if (result.mean_browser_ms !== null) show(detail, "p", "Mean browser duration · " + Math.round(result.mean_browser_ms) + " ms");
        show(detail, "p", "Configured concurrency · " + result.configured_concurrency);
        show(detail, "p", "Workers online · " + result.workers_online);
        if (result.recent_worker_peak_rss_bytes !== null) {
            show(detail, "p", "Recent worker peak RSS · " + Math.round(result.recent_worker_peak_rss_bytes / 1048576) + " MiB");
        }
        show(detail, "p", "Provider billing measurements unavailable.");
    } else if (view === "campaigns") {
        await campaignWorkspace(request);
    } else {
        const runsView = view === "jobs";
        const path = starter[view] ? "/documents/" + view : runsView ? "/jobs" : "/" + view;
        const query = runsView && filter ? "?status=" + encodeURIComponent(filter) : before ? "?before=" + before : "";
        let rows = await data(path + query);
        if (revision !== request) return;
        if (starter[view]) {
            button(list, "New", () => documentEditor(starter[view]()));
            const tabs = show(list, "nav", ""); tabs.className = "row campaign-tabs"; tabs.setAttribute("aria-label", "Campaign resources");
            for (const [label, target] of [["Campaigns", "campaigns"], ["Websites", "domains"], ["Automation Templates", "recipes"]]) {
                const tab = button(tabs, label, () => { location.hash = target; }); tab.classList.toggle("active", target === view);
            }
        }
        const toolbar = show(list, "div", "");
        toolbar.className = "row toolbar";
        if (runsView) {
            const select = show(toolbar, "select", "");
            select.setAttribute("aria-label", "Filter job status");
            for (const value of ["", "queued", "running", "completed", "failed", "cancelled", "timed_out", "interrupted"]) {
                show(select, "option", value || "All states").value = value;
            }
            select.value = filter;
            select.onchange = () => act(() => render(view, select.value));
            button(toolbar, "Refresh", () => render(view, select.value));
        }
        const search = show(toolbar, "input", "");
        search.type = "search";
        search.placeholder = "Search loaded records";
        search.setAttribute("aria-label", "Search records");
        const records = show(list, "div", "");
        const pager = show(list, "div", "");
        pager.className = "row toolbar";
        let pageIndex = 0;
        const renderPage = () => {
            records.replaceChildren();
            pager.replaceChildren();
            const term = search.value.trim().toLowerCase();
            const filtered = rows.filter(row => [row.name, row.campaign, row.status, row.actor, row.target, row.action, row.id]
                .some(value => typeof value === "string" && value.toLowerCase().includes(term)) || !term);
            const total = Math.ceil(filtered.length / 12);
            for (const row of filtered.slice(pageIndex * 12, (pageIndex + 1) * 12)) {
            const record = show(records, "div", "");
            record.className = "record row";
            if (starter[view]) {
                button(record, row.name + " · v" + row.version, () => documentEditor(row));
                if (view === "domains" && row.active) {
                    button(record, "Revoke", async () => {
                        if (!window.confirm("Revoke website permission for " + row.name + "?")) return;
                        await data("/documents/domains/" + encodeURIComponent(row.name), "DELETE");
                        await render("domains");
                        status.textContent = "Website permission revoked.";
                    });
                }
                if (view === "campaigns") {
                    button(record, "Export Reports", async () => download(pretty(await data(
                        "/campaigns/" + encodeURIComponent(row.name) + "/reports"
                    )), row.name + "-reports.json", "application/json"));
                }
                if (view === "campaigns" && row.enabled) {
                    button(record, "Start Automation", async () => {
                        if (!canDiscard()) return;
                        const {id} = await data("/campaigns/" + encodeURIComponent(row.name) + "/enqueue", "POST");
                        closeEditor();
                        await render("jobs");
                        await openJob(id);
                    });
                }
            } else if (runsView) {
                button(record, row.campaign + " · " + RunResults.status(row.status), () => openJob(row.id)).dataset.jobId = row.id;
                show(record, "time", new Date(row.created * 1000).toLocaleString());
            } else {
                show(record, "time", new Date(row.timestamp * 1000).toLocaleString());
                button(record, row.action + " · " + row.outcome, () => {
                    clearDetail();
                    show(detail, "pre", pretty(row));
                });
            }
        }
            if (!filtered.length) show(records, "p", term ? "No matching records." : "No records.");
            if (total > 1) {
                button(pager, "Previous page", () => { pageIndex--; renderPage(); }).disabled = pageIndex === 0;
                show(pager, "span", (pageIndex + 1) + " / " + total);
                button(pager, "Next page", () => { pageIndex++; renderPage(); }).disabled = pageIndex + 1 >= total;
            }
        };
        search.oninput = () => { pageIndex = 0; renderPage(); };
        renderPage();
        const running = () => rows.some(row => ["queued", "running"].includes(row.status));
        const monitor = async () => {
            if (request !== revision) return;
            try {
                const fresh = await data(path + query);
                if (request !== revision) return;
                rows = fresh;
                pageIndex = Math.min(pageIndex, Math.max(0, Math.ceil(rows.length / 12) - 1));
                renderPage();
                if (running()) historyTimer = setTimeout(monitor, 1000);
            } catch (error) {
                if (request === revision) status.textContent = error.message;
            }
        };
        if (runsView && running()) historyTimer = setTimeout(monitor, 1000);
        if (view === "audit" && rows.length === 150) button(list, "Older records", () => render("audit", "", rows.at(-1).id));
    }
    status.textContent = "";
}

function showLogin() {
    revision++;
    clearTimeout(historyTimer);
    ReviewPages.reset();
    token = "";
    connected = false;
    stream?.abort();
    clearDetail();
    list.replaceChildren();
    closeEditor();
    json.value = "";
    nameInput.value = "";
    byId("disconnect").hidden = true;
    byId("account").textContent = "";
    byId("workspace").hidden = true;
    login.hidden = false;
}

function showWorkspace(session) {
    byId("account").textContent = session.actor + " · " + session.workspace;
    connected = true;
    token = "";
    byId("token").value = "";
    login.hidden = true;
    byId("workspace").hidden = false;
    byId("disconnect").hidden = false;
}

login.onsubmit = event => {
    event.preventDefault();
    act(async () => {
        token = byId("token").value;
        try {
            await data("/session/login", "POST");
            token = "";
            const session = await data("/session");
            await render(routeView());
            showWorkspace(session);
        } catch (error) {
            showLogin();
            throw error;
        }
    });
};

byId("disconnect").onclick = () => act(async () => {
    if (!canDiscard()) return;
    await data("/session/logout", "POST");
    showLogin();
    status.textContent = "";
});

async function restoreSession() {
    login.hidden = true;
    status.textContent = "Checking session...";
    try {
        const session = await data("/session");
        await render(routeView());
        showWorkspace(session);
    } catch {
        showLogin();
        status.textContent = "";
    }
}

document.querySelectorAll("[data-view]").forEach(button => {
    button.onclick = () => {
        const next = button.dataset.view;
        history.replaceState(null, "", "#" + next);
        if (connected) act(() => render(next));
        else {
            byId("heading").textContent = headings[next];
            byId("token").focus();
        }
    };
});
byId("heading").textContent = headings[routeView()];
window.addEventListener("hashchange", () => {
    if (connected) act(() => render(routeView()));
    else byId("heading").textContent = headings[routeView()];
});
editor.onsubmit = event => {
    event.preventDefault();
    act(async () => {
        const target = view;
        await data("/documents/" + target + "/" + encodeURIComponent(nameInput.value), "PUT", configuration());
        if (view !== target) return;
        closeEditor();
        await render(target);
        status.textContent = "Version saved.";
    });
};
byId("validate").onclick = () => act(async () => {
    await data("/validate", "POST", configuration());
    status.textContent = "Recipe is valid.";
});
byId("import").onclick = () => byId("file").click();
byId("file").onchange = () => act(async () => {
    const file = byId("file").files[0];
    byId("file").value = "";
    if (file) {
        if (file.size > 200000) throw Error("JSON file exceeds 200 KB.");
        json.value = pretty(configuration(await file.text()));
    }
});
byId("export").onclick = () => act(() => download(pretty(configuration()), (nameInput.value || view) + ".json", "application/json"));

restoreSession();
