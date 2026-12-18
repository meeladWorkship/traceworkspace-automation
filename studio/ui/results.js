"use strict";
const RunResults = (() => {
    const add = (parent, tag, text = "") => {
        const item = document.createElement(tag);
        item.textContent = text;
        parent.append(item);
        return item;
    };
    const labels = {
        open: "Open website", navigate: "Open website", click: "Click", double: "Double-click", fill: "Fill field",
        type: "Enter text", select: "Choose an option", key: "Press key", back: "Go back", forward: "Go forward",
        reload: "Reload page", visible: "Check visibility", hidden: "Check that element is hidden",
        text: "Check page text", verify: "Verify result", extract: "Extract information", scroll: "Scroll page",
        wait: "Wait for condition", screenshot: "Capture screenshot", compare: "Compare screenshots",
        html: "Save page HTML", tab: "Switch tab", new: "Open tab", close: "Close tab", hover: "Hover",
        check: "Check option", uncheck: "Uncheck option", clear: "Clear field",
        upload: "Upload fixture file", download: "Download fixture file",
        inspect: "Inspect page", vision: "Inspect screenshot",
    };
    const failureLabels = {
        action_timeout: "Failure: action timed out",
        verification: "Failure: verification failed",
        browser_validation: "Failure: browser form validation blocked submission",
        campaign_timeout: "Failure: campaign time limit reached",
        action_error: "Failure: browser action could not complete",
        authorization: "Failure: request outside approved scope",
        protected_field: "Failure: protected field is unavailable",
        fixture_access: "Failure: fixture file access denied",
    };
    const displayValue = value => typeof value === "string" ? value :
        value == null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value);
    const states = {completed: "Completed", partial: "Partially Completed", failed: "Failed",
        cancelled: "Cancelled", queued: "Queued", running: "Running", paused: "Paused",
        timed_out: "Timed Out", interrupted: "Interrupted", rejected: "Failed"};
    const actionStates = {passed: "Passed", verified: "Passed", failed: "Failed", skipped: "Skipped",
        running: "Running", pending: "Pending", unresolved: "Pending", cancelled: "Cancelled", interrupted: "Interrupted"};
    const duration = ms => Number.isFinite(ms) ? (ms / 1000).toFixed(3) + " s" : "Unavailable";
    const details = (parent, label) => {
        const item = add(parent, "details");
        add(item, "summary", label);
        return item;
    };
    const safeUrl = value => {
        try { return /^https?:$/.test(new URL(value).protocol) ? value : null; } catch { return null; }
    };
    function content(parent, value) {
        if (value == null) return;
        if (Array.isArray(value)) {
            if (value.length && value.every(row => Array.isArray(row))) {
                const table = add(parent, "table");
                for (const row of value) {
                    const tr = add(table, "tr");
                    for (const cell of row) content(add(tr, "td"), cell);
                }
            } else {
                const items = add(parent, "ul");
                for (const entry of value) content(add(items, "li"), entry);
            }
        } else if (typeof value === "object") {
            const url = safeUrl(value.href || value.url);
            if (url) {
                const link = add(parent, "a", value.text || value.label || url);
                Object.assign(link, {href: url, target: "_blank", rel: "noopener noreferrer"});
            } else {
                for (const [key, entry] of Object.entries(value)) {
                    add(parent, "h4", key.replaceAll("_", " "));
                    content(parent, entry);
                }
            }
        } else {
            const url = typeof value === "string" && safeUrl(value);
            if (url) Object.assign(add(parent, "a", value), {href: url, target: "_blank", rel: "noopener noreferrer"});
            else add(parent, "p", String(value)).className = "result-text";
        }
    }
    const categoryLabels = {
        overview: "Website Overview", headings: "Main Headings and Descriptions", links: "Navigation Links",
        products: "Products and Services", features: "Key Features", pricing: "Pricing and Offers",
        forms: "Forms and Available Fields", industries: "Supported Industries", records: "Structured Records", other: "Other Relevant Information",
    };
    const categoryPatterns = {
        overview: /^(website overview|overview|about( us)?|who we are)$/i,
        links: /^(navigation( links)?|quick links|menu)$/i,
        products: /^(products?( and services)?|services|solutions|what we offer)$/i,
        features: /^(key features|features|benefits|highlights)$/i,
        pricing: /^(pricing( and offers)?|prices|plans( and pricing)?|offers|special offers)$/i,
        industries: /^(supported industries|industries|industries served)$/i,
        forms: /^(forms?( and available fields)?|available fields|(?:contact|registration|signup|sign-up|login|request) form)$/i,
    };

    function extractedContent(findings, campaign) {
        const groups = Object.fromEntries(Object.keys(categoryLabels).map(key => [key, []]));
        const seen = new Set();
        let atLimit = false;
        function append(key, text, kind = "text", value = text) {
            const fingerprint = kind === "table" ? JSON.stringify(value) : (kind === "link" ? value.href : text.toLowerCase());
            if (seen.has(fingerprint)) return;
            seen.add(fingerprint);
            groups[key].push({kind, value});
        }
        function appendProse(category, text) {
            const entries = text.length > 300 ? text.split(/(?<=[.!?])\s+(?=[\p{Lu}\p{N}])/u) : [text];
            for (const entry of entries) append(category, entry);
        }
        function addStructure(structure) {
            let overview = false;
            for (const group of structure.groups || []) {
                const {title, parent, level, descriptions, industries, tabPanel, sectionLabel, detailItems} = group;
                if (industries?.length) {
                    for (const label of industries) append("industries", label);
                    continue;
                }
                const context = [title, parent, sectionLabel].join(" ");
                let category = "headings";
                if (!overview && level === 1) {
                    overview = true;
                    category = "overview";
                } else if (/\b(pricing|offers?|free trial|discounts?)\b/i.test(context)) category = "pricing";
                else if (/\b(products?|services)\b/i.test(context)) category = "products";
                else if (tabPanel || /\b(features?|capabilities|benefits)\b/i.test(context)) category = "features";
                const lines = category === "overview" ? descriptions.slice(0, 1) : descriptions;
                const unique = text => {
                    const key = text.toLowerCase();
                    if (seen.has(key)) return false;
                    seen.add(key);
                    return true;
                };
                append(category, title, "group", {title, descriptions: lines.filter(unique),
                    details: (detailItems || []).filter(unique)});
            }
            for (const [label, url] of structure.navigation || []) {
                if (safeUrl(url)) append("links", "", "link", {text: label, href: url});
                else if (label) append("links", label);
            }
            const records = (structure.records || []).filter(record => record && Object.keys(record).length);
            if (records.length) {
                const columns = ["name", "price", "availability", "author", "quote", "tags", "description", "url"]
                    .filter(key => records.some(record => record[key] != null));
                const custom = [...new Set(records.flatMap(record => Object.keys(record.fields || {})))].filter(key =>
                    !/^(?:product|item|name|title|price|cost|status|availability|author|quote|tags|description|url)$/i.test(key.trim()));
                const fields = [...columns, ...custom];
                const source = structure.source?.url;
                if (fields.length) {
                    const headings = [...fields.map(key => ({name: "Name", price: "Price", availability: "Availability", url: "Record URL"})[key] || key), "Source URL"];
                    const rows = records.map(record => [...fields.map(key => record[key] ?? record.fields?.[key] ?? ""), source || ""]);
                    append("records", "", "table", [headings, ...rows]);
                }
            }
            for (const form of structure.forms || []) {
                for (const field of form.fields) append("forms", field);
            }
        }
        for (const item of findings) {
            const value = item?.result ?? item;
            if (item?.format === "links" && Array.isArray(value)) {
                atLimit ||= value.length >= 30;
                for (const entry of value) {
                    const {text, href} = Array.isArray(entry) ? {text: entry[0], href: entry[1]} : entry || {};
                    atLimit ||= (typeof text === "string" && text.length >= 100) || (typeof href === "string" && href.length >= 400);
                    if (safeUrl(href)) append("links", "", "link", {text: text || href, href});
                    else if (typeof text === "string" && text.trim()) append("links", text.trim());
                }
                continue;
            }
            if (item?.format === "tables" && Array.isArray(value)) {
                atLimit ||= value.length >= 3;
                for (const table of value) {
                    if (!Array.isArray(table) || !table.length) continue;
                    atLimit ||= table.length >= 15 || table.some(row => row.length >= 8 || row.some(cell => String(cell).length >= 60));
                    append("other", "", "table", table);
                }
                continue;
            }
            const blocks = Array.isArray(value) ? value : [value];
            atLimit ||= Boolean(item?.truncated) || (campaign && blocks.length >= 50);
            atLimit ||= blocks.some(block => typeof block === "string" && block.length >= (campaign ? 2000 : 5000));
            if (item?.structure) {
                atLimit ||= item.structure.truncated;
                addStructure(item.structure);
                continue;
            }
            for (const block of blocks) {
                if (typeof block !== "string") continue;
                let category = "other";
                const sourceLines = block.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
                for (const [index, source] of sourceLines.entries()) {
                    const heading = source.match(/^#{1,6}\s+(.+)$/);
                    const line = (heading?.[1] || source).trim().replace(/^(?:[-*•] |\d+[.)] )/, "").replace(/\s+/g, " ");
                    if (!line) continue;
                    const [, label, description] = line.match(/^([^:]{1,65}):\s*(.*)$/) || [];
                    const matched = Object.entries(categoryPatterns).find(([, pattern]) => pattern.test(label || line));
                    if (matched) {
                        category = matched[0];
                        if (description) appendProse(category, description);
                    } else if (/^(resources|navigation|quick links)$/i.test(label || line)) {
                        category = "other";
                    } else if (heading || (category === "other" && line === source &&
                        /^\p{Lu}[\p{L}\p{N}’' &–-]{3,64}$/u.test(line) &&
                        /^(?=.{45,}$).+[.!?]$/.test(sourceLines[index + 1] || ""))) {
                        category = "headings";
                        append(category, line, "heading");
                    } else {
                        appendProse(category, line);
                    }
                }
            }
        }
        if (!groups.overview.some(entry => entry.kind === "group") && groups.overview.length > 2) {
            groups.other.unshift(...groups.overview.splice(2));
        }
        return {groups, atLimit};
    }

    function renderFindings(parent, findings, campaign) {
        if (!findings.length) {
            add(parent, "p", "No information was extracted.");
            return "No information was extracted.";
        }
        const {groups, atLimit} = extractedContent(findings, campaign);
        const notice = atLimit
            ? "An extraction limit was reached. Some source content may be truncated or missing."
            : "This view covers the saved extraction and may omit other page content.";
        add(parent, "p", notice).className = "extraction-notice";
        const lines = [notice];
        for (const [key, entries] of Object.entries(groups)) {
            if (!entries.length) continue;
            const part = add(parent, "section");
            add(part, "h3", categoryLabels[key]);
            lines.push("", categoryLabels[key]);
            let list;
            for (const {kind, value} of entries) {
                if (kind === "heading" || kind === "table" || kind === "group") {
                    list = null;
                    if (kind === "heading") {
                        add(part, "h4", value);
                        lines.push(value);
                    } else if (kind === "group") {
                        add(part, "h4", value.title);
                        lines.push(value.title);
                        for (const text of value.descriptions) {
                            add(part, "p", text);
                            lines.push(text);
                        }
                        if (value.details.length) {
                            const sublist = add(part, "ul");
                            for (const detail of value.details) {
                                add(sublist, "li", detail);
                                lines.push("• " + detail);
                            }
                        }
                    } else {
                        content(part, value);
                        lines.push(...value.map(row => row.join(" | ")));
                    }
                } else {
                    list ||= add(part, "ul");
                    const row = add(list, "li");
                    if (kind === "text") row.textContent = value;
                    else content(row, value);
                    lines.push("• " + (kind === "link" ? value.text + " (" + value.href + ")" : value));
                }
            }
        }
        const original = details(parent, "Original Extracted Content");
        for (const item of findings) {
            const value = item?.result ?? item;
            const text = typeof value === "string" ? value :
                Array.isArray(value) && value.every(entry => typeof entry === "string") ? value.join("\n\n") :
                    JSON.stringify(value, null, 2);
            add(original, "pre", text);
        }
        return lines.join("\n");
    }

    function artifactTitle(name, runs, fallbackActions = []) {
        const [, attempt, suffix, extension] = name.match(/^(\d+)-(.+)\.(png|html)$/i) || [];
        if (!suffix) return name;
        const screenshot = extension.toLowerCase() === "png";
        const kind = screenshot ? "Screenshot" : "HTML";
        const terminal = {failure: "Failure", timeout: "Timeout", cancelled: "Cancellation", interrupted: "Interrupted", final: "Final"}[suffix];
        const attemptLabel = (runs || []).length > 1 ? " · Attempt " + attempt : "";
        if (terminal) return terminal + " " + kind + attemptLabel;
        const actions = (runs || []).find(run => run.attempt === Number(attempt))?.result?.actions ||
            (runs || []).find(run => run.attempt === Number(attempt))?.actions || fallbackActions;
        const step = Number(suffix);
        return (screenshot ? screenshotTitle(actions, step, kind + " · Step " + suffix) :
            "Saved Page HTML · Step " + suffix) + attemptLabel;
    }

    function screenshotTitle(actions, step, fallback) {
        const capture = actions.find(row => row.step === step && ["screenshot", "compare", "scroll"].includes(row.action || row.op));
        if (!capture || !["verified", "passed"].includes(capture.outcome || capture.state)) return fallback;
        const readOnly = ["screenshot", "compare", "verify", "extract", "inspect", "wait", "visible", "hidden", "text", "html"];
        const prior = actions.slice(0, actions.indexOf(capture)).reverse()
            .find(row => !readOnly.includes(row.action || row.op) && (row.state || row.outcome) !== "skipped");
        const context = (capture.action || capture.op) === "scroll" ? capture : prior;
        if ((context?.action || context?.op) !== "scroll" ||
            !["verified", "passed"].includes(context.outcome || context.state) ||
            (capture.url && context.url && capture.url !== context.url)) return fallback;
        const boundary = (context.position || context.result)?.boundary;
        return ({bottom: "Bottom of Page", top: "Top of Page"})[boundary] || fallback;
    }

    function render(parent, run, {campaign = false, evidence = [], exportJson, exportText, reportView = false} = {}) {
        const result = campaign ? (run.result || {}) : run;
        const report = run.execution_report || {};
        const plan = run.objectives || [];
        const actions = result.actions || (!campaign ? (run.evidence || []).map(item => ({...item, outcome: "verified"})) : []);
        const remaining = campaign ? (result.action_plan || []).slice(actions.length)
            .map(op => ({op, state: "pending"})) : plan.filter(item => ["skipped", "pending", "unresolved"].includes(item.status));
        const rows = [...actions, ...remaining];
        const state = String(run.status || "").replace(/[ -]/g, "_");
        const overall = state === "completed" && ["degraded", "failed"].includes(result.rendering) ? "Completed with Issues" :
            states[state] || "Unavailable";
        const completed = actions.filter(action => campaign ? action.state === "passed" : action.outcome === "verified").length;
        const total = campaign ? result.action_count : actions.length;
        const objectivesCompleted = plan.filter(item => ["verified", "completed"].includes(item.status)).length;
        const task = run.task || {};
        const site = result.website || run.website || result.source_url || task.url || task.start_url || actions[0]?.url;
        const elapsed = campaign ? result.browser_ms :
            Number.isFinite(run.end) && Number.isFinite(run.created) ? (run.end - run.created) * 1000 : null;
        const wrapper = add(parent, "div");
        wrapper.className = "run-results";
        const section = title => {
            if (reportView) {
                const disclosure = details(wrapper, title);
                disclosure.open = title === "Result Overview";
                return add(disclosure, "section");
            }
            const part = add(wrapper, "section");
            add(part, "h2", title);
            return part;
        };
        const overview = section("Result Overview");
        add(overview, "strong", overall).className = "result-status";
        const request = task.goal || task.instruction || task.instructions || task.task || task.tasks ||
            task.prompt || task.objective || task.objectives || result.description;
        const blocked = Object.values(result.blocked_resources || {}).reduce((sum, count) => sum + count, 0);
        const display = result.rendering === "degraded" ? "Website Display Issues" :
            result.rendering === "failed" ? "Critical rendering failure" :
            result.rendering === "normal" ? "Rendering checks passed" : "Rendering quality not recorded";
        const website = safeUrl(site) ? new URL(site).hostname : site;
        const metrics = [
            ["Website", website || "Unavailable"], ...(campaign ? [["Campaign", run.campaign]] : []),
            ["Task description", Array.isArray(request) ? request.filter(value => typeof value === "string").join(" · ") || "Unavailable" :
                typeof request === "string" && request || "Unavailable"],
            ["Completed actions", total == null ? String(completed) : completed + " / " + total],
            ...(!campaign && plan.length ? [["Verified objectives", objectivesCompleted + " / " + plan.length]] : []),
            ["Total execution time", duration(elapsed)],
            ["AI processing time", duration(campaign ? result.inference_ms : result.model_ms)],
            ["Saved evidence files", String(reportView ? (run.artifacts || []).length : evidence.length)], ["Website rendering quality", display],
        ];
        const info = add(overview, "dl");
        for (const [label, value] of metrics) {
            const metric = add(info, "div");
            add(metric, "dt", label);
            add(metric, "dd", value);
        }
        add(overview, "p", result.error || run.review?.summary ||
            ({queued: "Waiting for the automation engine.", paused: "Waiting for approval.",
                timed_out: "The campaign time limit was reached before all actions completed.",
                interrupted: "Execution was interrupted before it could finish."})[state] ||
            (state === "completed" ? "The automation reached the end of the run." : overall + "."));
        if (result.rendering === "failed") add(overview, "p", "Visual QA failed. Critical website dependencies did not load or settle.");
        if (result.rendering === "degraded") add(overview, "p",
            blocked + " unavailable resources. Some content or functionality may look different.");
        const steps = section("Task-by-Task Results");
        const list = add(steps, "ol");
        for (const row of rows) {
            const kind = row.action || row.op;
            const label = row.instruction || [labels[kind] || kind || "Action", row.name].filter(Boolean).join(" · ");
            const outcome = row.outcome || row.state || row.status;
            const item = add(list, "li");
            add(item, "strong", label + " · " + (actionStates[outcome] || "Pending"));
            const ratio = row.changed_pixel_ratio ?? row.result?.changed_pixel_ratio;
            const failed = outcome === "failed";
            const failedAction = failed && result.failed_action?.step === row.step ? result.failed_action : null;
            const category = row.failure_category || failedAction?.category;
            const expected = row.expected ?? failedAction?.expected;
            const observed = row.observed ?? failedAction?.observed;
            const outcomeText = row.error || row.skip_reason || row.reason ||
                (outcome === "skipped" ? "The condition was not met." : failed ? result.error || "The action could not be verified." : null) ||
                (Number.isFinite(ratio) ? (ratio * 100).toFixed(2) + "% changed pixels" :
                    typeof row.text === "string" ? row.text : typeof row.result === "string" ? row.result : row.position?.boundary);
            if (outcomeText) add(item, "p", outcomeText);
            const submission = row.submission || row.result?.submission;
            if (submission?.submitted) {
                add(item, "p", submission.verified ? "Submission confirmed" : "Submission observed; some fields remain unverified");
                for (const [key, label] of [["verified_fields", "Confirmed fields"], ["unverified_fields", "Unverified fields"], ["mismatched_fields", "Mismatched fields"]]) {
                    if (submission[key]?.length) add(item, "p", label + " · " + submission[key].join(", "));
                }
            }
            for (const kind of ["upload", "download"]) {
                const file = row[kind] || row.result?.[kind];
                if (file?.filename) {
                    const filename = String(file.filename).split(/[\\/]/).at(-1);
                    add(item, "p", (kind === "upload" ? "Uploaded" : "Downloaded") + " · " + filename +
                        (Number.isFinite(file.bytes) ? " · " + file.bytes + " bytes" : ""));
                    if (file.sha256) add(item, "p", "SHA-256 · " + file.sha256);
                }
            }
            if (failed) {
                if (category && failureLabels[category]) add(item, "p", failureLabels[category]);
                if (expected != null) add(item, "p", "Expected: " + displayValue(expected));
                if (observed != null) add(item, "p", "Observed: " + displayValue(observed));
            }
        }
        if (!rows.length) add(steps, "p", "No actions recorded yet.");
        for (const pending of report.unresolved_requirements || []) add(steps, "p", "Unresolved · " + pending);
        const extracted = section("Extracted Information");
        const findings = campaign ? actions.filter(row => row.op === "extract" && row.text).map(row => ({result: row.text, structure: row.structure})) :
            report.extracted_information || actions.filter(row => row.action === "extract" && row.outcome !== "failed");
        const findingsText = renderFindings(extracted, findings, campaign);
        if (reportView) {
            const qa = section("Website QA Findings");
            add(qa, "p", display);
            if (Number.isFinite(result.render_wait_ms)) add(qa, "p", "Rendering settlement time · " + duration(result.render_wait_ms));
            const checks = result.rendering_checks || {};
            const measurements = {
                applied_stylesheets: "Applied stylesheets", loaded_web_fonts: "Loaded web fonts",
                decoded_images: "Decoded images", broken_visible_images: "Broken visible images",
            };
            const readings = add(qa, "ul");
            for (const [key, label] of Object.entries(measurements)) {
                if (Number.isFinite(checks[key])) add(readings, "li", label + " · " + checks[key]);
            }
            if (blocked) {
                add(qa, "h3", "Blocked requests");
                const resources = add(qa, "ul");
                for (const [type, count] of Object.entries(result.blocked_resources)) {
                    add(resources, "li", type + " · " + count);
                }
            }
            add(details(wrapper, "Advanced Technical Details"), "pre", JSON.stringify(run, null, 2));
            return;
        }
        const files = section("Screenshots, Evidence & Reports");
        const gallery = add(files, "div");
        gallery.className = "result-gallery";
        if (!evidence.length) add(gallery, "p", "No evidence files saved yet.");
        for (const file of evidence) {
            const tile = add(gallery, "figure");
            add(tile, "figcaption", file.title);
            file.render(tile, add);
        }
        if (exportText) {
            const download = add(files, "button", "Download QA report");
            download.type = "button";
            download.onclick = () => exportText([overview.innerText, steps.innerText, "Extracted Information\n" + findingsText].join("\n\n") +
                "\n\nSaved evidence\n" + evidence.map(file => file.title).join("\n"));
        }
        const advanced = details(wrapper, "Advanced Technical Details");
        add(advanced, "pre", JSON.stringify(run, null, 2));
        if (exportJson) exportJson(advanced);
    }
    function downloadText(text, filename) {
        const url = URL.createObjectURL(new Blob([text], {type: "text/plain;charset=utf-8"}));
        Object.assign(document.createElement("a"), {href: url, download: filename}).click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
    function screenshot(tile, src, title, name) {
        const link = add(tile, "a");
        Object.assign(link, {href: src, target: "_blank", rel: "noopener", title: "Open full-size screenshot"});
        Object.assign(add(link, "img"), {src, alt: title, loading: "lazy"});
        Object.assign(add(tile, "a", "Download screenshot"), {href: src, download: name});
    }
    return {render, screenshot, screenshotTitle, artifactTitle, downloadText, status: value => states[value.replace(/[ -]/g, "_")] || "Unavailable"};
})();
