"use strict";
const ReviewPages = (() => {
    const states = ["completed", "failed", "timed_out", "interrupted", "cancelled", "queued", "running"];
    const stateLabel = value => ({timed_out: "Timed Out", interrupted: "Interrupted", queued: "Queued"})[value] || RunResults.status(value);
    const renderLabels = {normal: "Rendering checks passed", degraded: "Degraded rendering", failed: "Critical rendering failure", unknown: "Not recorded"};
    const fileLabels = {"image/png": "Screenshot", "text/plain": "HTML evidence"};
    const filters = new Map();
    const ms = value => Number.isFinite(value) ? (value / 1000).toLocaleString(undefined, {maximumFractionDigits: 3}) + " s" : "Unavailable";
    const date = value => Number.isFinite(value) ? new Date(value * 1000).toLocaleString() : "Unavailable";
    const dateField = value => value.toISOString().slice(0, 10);
    const site = value => {
        try { return new URL(value).hostname; } catch { return "Unavailable"; }
    };
    const path = run => "/jobs/" + encodeURIComponent(run.id);
    const hash = (mode, run) => "#" + mode + (run ? "/" + encodeURIComponent(run.id) : "");
    const ratio = (value, total) => total ? (100 * value / total).toFixed(1) + "%" : "Unavailable";
    const bytes = size => size < 1024 ? size + " B" : size < 1048576 ? (size / 1024).toFixed(1) + " KiB" : (size / 1048576).toFixed(1) + " MiB";
    const region = (parent, title) => {
        const section = show(parent, "section", "");
        section.className = "review-panel";
        show(section, "h2", title);
        return section;
    };
    function link(parent, label, href, filename) {
        const element = show(parent, "a", label);
        element.href = href;
        if (filename) element.download = filename;
        element.className = "review-link";
        return element;
    }
    function toolbar(parent) {
        const node = show(parent, "div", "");
        node.className = "row review-toolbar";
        return node;
    }
    function pill(parent, value) {
        const node = show(parent, "span", stateLabel(value));
        node.className = "review-status";
        node.dataset.outcome = value;
        return node;
    }
    function cards(parent, values) {
        const grid = show(parent, "dl", "");
        grid.className = "review-metrics";
        for (const [label, value] of values) {
            const item = show(grid, "div", "");
            show(item, "dt", label);
            show(item, "dd", String(value));
        }
    }

    function chart(parent, title, rows, value, label, formatted, note) {
        const card = region(parent, title);
        if (note) show(card, "p", note).className = "review-muted";
        if (!rows.length) { show(card, "p", "No data for these filters."); return; }
        const max = Math.max(1, ...rows.map(value));
        const plot = show(card, "ul", "");
        plot.className = "review-bars";
        for (const row of rows) {
            const item = show(plot, "li", "");
            show(item, "span", label(row));
            const track = show(item, "span", "");
            track.className = "review-track";
            track.setAttribute("aria-hidden", "true");
            show(track, "span", "").style.width = (100 * value(row) / max) + "%";
            show(item, "strong", formatted(row));
        }
    }

    function reports(parent, result) {
        const {summary, rows, outcomes, trend, campaigns} = result;
        cards(parent, [["Total runs", summary.total], ["Completed runs", summary.completed],
            ["Failed runs", summary.failed], ["Success rate", ratio(summary.completed, summary.finished)],
            ["Average execution time", ms(summary.mean_ms)], ["AI processing time", ms(summary.inference_ms)]]);
        show(parent, "p", "One row per campaign run. Success rate is completed divided by terminal runs, including cancelled, interrupted and timed-out runs. Failed runs counts the Failed status. Timings use recorded final-attempt values for terminal runs, averaged for execution time and summed for AI processing.").className = "review-muted";
        const charts = show(parent, "div", "");
        charts.className = "review-charts";
        chart(charts, "Execution Trend", trend, row => row.count, row => row.period,
            row => row.count + " runs · " + ms(row.mean_ms) + " avg", "UTC buckets with recorded runs. Up to 36 latest buckets.");
        chart(charts, "Outcome Distribution", outcomes, row => row.count, row => stateLabel(row.status), row => row.count);
        chart(charts, "Campaign Performance", campaigns, row => row.finished ? row.completed / row.finished : 0,
            row => row.campaign, row => ratio(row.completed, row.finished) + " · " + row.completed + "/" + row.finished,
            "Success rate across terminal runs. Up to 12 campaigns by run volume.");
        const panel = region(parent, "Campaign Reports");
        if (!rows.length) { show(panel, "p", "No reports match these filters."); return; }
        const scroll = show(panel, "div", "");
        scroll.className = "review-table-scroll";
        const table = show(scroll, "table", "");
        table.className = "review-table";
        const heading = show(show(table, "thead", ""), "tr", "");
        for (const title of ["Campaign", "Website", "Execution Date", "Status", "Rendering", "Duration", "Report"]) {
            show(heading, "th", title).scope = "col";
        }
        const body = show(table, "tbody", "");
        for (const run of rows) {
            const row = show(body, "tr", "");
            for (const text of [run.campaign, site(run.website), date(run.execution_date)]) show(row, "td", text);
            pill(show(row, "td", ""), run.status);
            show(row, "td", renderLabels[run.rendering || "unknown"]);
            show(row, "td", ms(run.browser_ms));
            link(show(row, "td", ""), "View Report", hash("reports", run)).setAttribute("aria-label", "View Report for " + run.campaign);
        }
    }

    function exportCsv(run) {
        const cell = value => {
            const text = String(value ?? "");
            return '"' + (/^[\s\u0000-\u001f]*[=+@-]|^[\t\r\n]/.test(text) ? "'" : "") + text.replaceAll('"', '""') + '"';
        };
        const result = run.result || {};
        const rows = [["Campaign", "Website", "Execution date (UTC)", "Run status", "Rendering quality", "Duration (ms)",
            "AI time (ms)", "Attempt", "Step", "Action", "Outcome", "Observed result"],
            [run.campaign, run.website || result.website, new Date((result.started_at || run.created) * 1000).toISOString(),
                run.status, result.rendering, result.browser_ms, result.inference_ms, run.attempt]];
        for (const attempt of run.runs || []) for (const action of attempt.result?.actions || []) {
            rows.push([run.campaign, run.website, new Date((attempt.result.started_at || run.created) * 1000).toISOString(),
                run.status, attempt.result.rendering, action.ms, attempt.result.inference_ms, attempt.attempt,
                action.step, action.op, action.state, action.error || action.text?.join?.(" · ") || action.position?.boundary ||
                    action.changed_pixel_ratio]);
        }
        download(rows.map(row => row.map(cell).join(",")).join("\r\n"), run.campaign + "-report.csv", "text/csv;charset=utf-8");
    }

    function printReport(body, run) {
        const printable = show(document.body, "article", "");
        printable.id = "qa-print";
        show(printable, "h1", run.campaign + " · QA Report");
        show(printable, "p", date(run.result?.started_at ?? run.created));
        const clone = body.cloneNode(true);
        for (const disclosure of clone.querySelectorAll("details")) {
            if (disclosure.querySelector("summary")?.textContent === "Advanced Technical Details" ||
                disclosure.querySelector("summary")?.textContent === "Original Extracted Content") disclosure.remove();
            else disclosure.open = true;
        }
        printable.append(clone);
        try { window.print(); } finally { printable.remove(); }
    }

    function reportDetail(parent, run) {
        const tools = toolbar(parent);
        link(tools, "Back to Reports", hash("reports"));
        link(tools, "View Evidence", hash("evidence", run));
        show(parent, "h2", run.campaign + " · QA Report");
        const exports = toolbar(parent);
        button(exports, "Save as PDF / Print", () => printReport(body, run));
        button(exports, "Export CSV", () => exportCsv(run));
        button(exports, "Export JSON", () => download(pretty(run), run.campaign + "-report.json", "application/json"));
        const body = show(parent, "div", "");
        RunResults.render(body, run, {campaign: true, reportView: true});
    }

    function assetTitle(run, file) {
        return RunResults.artifactTitle(file.name, run.runs);

    }

    function preview(parent, run, files, start) {
        const modal = show(parent, "dialog", "");
        modal.className = "evidence-dialog";
        modal.setAttribute("aria-label", "Evidence preview");
        const top = toolbar(modal);
        const title = show(modal, "h2", "");
        const metadata = show(modal, "p", "");
        const viewport = show(modal, "div", "");
        viewport.className = "evidence-viewport";
        let index = start, zoom = 1, image;
        const close = button(top, "Close", () => modal.close());
        const previous = show(top, "button", "Previous");
        const next = show(top, "button", "Next");
        const zoomOut = button(top, "Zoom out", () => scale(-0.25));
        const zoomIn = button(top, "Zoom in", () => scale(0.25));
        const downloadFile = link(top, "Download", "#");
        const scale = delta => {
            zoom = Math.min(4, Math.max(0.5, zoom + delta));
            if (image) image.style.width = (zoom * 100) + "%";
        };
        async function update(position) {
            index = position;
            previous.disabled = index === 0;
            next.disabled = index === files.length - 1;
            const file = files[position];
            const url = path(run) + "/artifacts/" + encodeURIComponent(file.name);
            title.textContent = assetTitle(run, file);
            metadata.textContent = file.name + " · " + bytes(file.size) + " · " + (position + 1) + " / " + files.length;
            downloadFile.href = "/api/qa" + url;
            downloadFile.download = file.name;
            viewport.replaceChildren();
            image = null;
            zoom = 1;
            const screenshot = file.media === "image/png";
            zoomOut.hidden = zoomIn.hidden = !screenshot;
            if (screenshot) {
                image = show(viewport, "img", "");
                Object.assign(image, {src: "/api/qa" + url, alt: title.textContent});
            } else {
                const content = show(viewport, "pre", "Loading HTML…");
                try { content.textContent = await (await api(url)).text(); }
                catch (error) { content.textContent = error.message; }
            }
        }
        const shift = delta => { if (files[index + delta]) update(index + delta); };
        previous.onclick = () => shift(-1);
        next.onclick = () => shift(1);
        modal.addEventListener("keydown", event => {
            if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
                event.preventDefault();
                shift(event.key === "ArrowLeft" ? -1 : 1);
            }
        });
        modal.addEventListener("close", () => modal.remove(), {once: true});
        modal.showModal();
        close.focus();
        update(index);
    }

    function renderEvidence(parent, runs, mode, type) {
        for (const run of runs) {
            const card = region(parent, run.campaign);
            show(card, "p", site(run.website) + " · " + date(run.execution_date)).className = "review-muted";
            const tools = toolbar(card);
            pill(tools, run.status);
            link(tools, "View Full Report", hash("reports", run));
            if (run.files.length) link(tools, "Download All Evidence", "/api/qa" + path(run) + "/evidence.zip", run.id + "-evidence.zip");
            const order = name => {
                const [, attempt, step] = name.match(/^(\d+)-(\d+)/) || name.match(/^(\d+)-/) || [];
                return [Number(attempt || 0), Number(step || Number.MAX_SAFE_INTEGER)];
            };
            const files = run.files.filter(file => !type ||
                (type === "text/plain" ? /\.html$/i.test(file.name) : type === file.media)).sort((a, b) => {
                const [attemptA, stepA] = order(a.name), [attemptB, stepB] = order(b.name);
                return attemptA - attemptB || stepA - stepB || a.name.localeCompare(b.name);
            });
            if (!files.length) { show(card, "p", "No saved evidence for this run."); continue; }
            const grid = show(card, "div", "");
            grid.className = mode === "gallery" ? "review-gallery" : "review-file-list";
            for (const [position, file] of files.entries()) {
                const tile = show(grid, "article", "");
                const title = assetTitle(run, file);
                const open = button(tile, title, () => preview(parent, run, files, position));
                open.className = "review-preview-button";
                if (mode === "gallery" && file.media === "image/png") {
                    const image = show(open, "img", "");
                    Object.assign(image, {loading: "lazy", alt: "", src: "/api/qa" + path(run) + "/artifacts/" + encodeURIComponent(file.name)});
                }
                show(tile, "p", file.name + " · " + (fileLabels[file.media] || file.media) + " · " + bytes(file.size));
                link(tile, "Download file", "/api/qa" + path(run) + "/artifacts/" + encodeURIComponent(file.name), file.name);
            }
        }
    }

    function controls(parent, kind, state, refresh) {
        const form = show(parent, "form", "");
        form.className = "review-filters qa-fields";
        const field = label => {
            const wrapper = show(form, "label", "");
            show(wrapper, "span", label);
            return wrapper;
        };
        const input = (label, key, type = "search") => {
            const element = show(field(label), "input", "");
            Object.assign(element, {name: key, type, value: state[key] || "", maxLength: 200});
            return element;
        };
        const select = (label, key, choices) => {
            const element = show(field(label), "select", "");
            element.name = key;
            for (const [value, label] of choices) show(element, "option", label).value = value;
            element.value = state[key];
            return element;
        };
        input("Search runs", "search");
        input("Website", "website");
        input("Campaign", "campaign");
        const range = select("Date range (UTC)", "range", [["all","All dates"], ["day","Daily"], ["week","Weekly"],
            ["month","Monthly"], ["custom","Custom range"]]);
        const start = input("Start date (UTC)", "from", "date");
        const end = input("End date (UTC)", "to", "date");
        const dates = () => { start.parentElement.hidden = end.parentElement.hidden = range.value !== "custom"; };
        range.onchange = dates;
        dates();
        select("Execution status", "status", [["","All statuses"], ...states.map(value => [value, stateLabel(value)])]);
        if (kind === "reports") select("Rendering quality", "rendering", [["","All rendering states"], ...Object.entries(renderLabels)]);
        else select("File type", "file_type", [["","All file types"], ...Object.entries(fileLabels)]);
        const submit = show(form, "button", "Apply filters");
        submit.type = "submit";
        submit.className = "primary";
        form.onsubmit = event => {
            event.preventDefault();
            Object.assign(state, Object.fromEntries(new FormData(form)), {page: 1});
            refresh();
        };
    }

    function query(kind, state) {
        const params = new URLSearchParams({mode: kind, page: state.page});
        for (const key of ["search", "website", "campaign", "status", "rendering", "file_type"]) {
            if (state[key]) params.set(key, state[key].trim());
        }
        if (state.range === "custom") {
            if (!state.from || !state.to || state.from > state.to) throw Error("Choose a valid start and end date.");
            params.set("start", Date.parse(state.from) / 1000);
            params.set("end", Date.parse(state.to) / 1000 + 86400);
        } else if (state.range !== "all") {
            const today = new Date(dateField(new Date()) + "T00:00:00Z");
            const start = new Date(today);
            if (state.range === "week") start.setUTCDate(today.getUTCDate() - (today.getUTCDay() + 6) % 7);
            if (state.range === "month") start.setUTCDate(1);
            params.set("start", start.getTime() / 1000);
            params.set("end", today.getTime() / 1000 + 86400);
        }
        return "/review?" + params.toString();
    }

    async function open(parent, kind, id) {
        const shell = show(parent, "div", "");
        shell.className = "review-page";
        const state = filters.get(kind) || {page: 1, range: "all", status: "", rendering: "", file_type: "", mode: "gallery"};
        filters.set(kind, state);
        let request = 0;
        const loading = show(shell, "p", "Loading…");
        loading.setAttribute("role", "status");
        function displayError(error) { loading.textContent = error.message; loading.setAttribute("role", "alert"); }
        if (id) {
            try {
                const run = await data("/jobs/" + encodeURIComponent(id) + (kind === "evidence" ? "/evidence" : ""));
                if (!shell.isConnected) return;
                loading.remove();
                if (kind === "reports") reportDetail(shell, run);
                else {
                    link(shell, "Back to Screenshots & Files", hash("evidence"));
                    evidenceBody(shell, [run], {
                        files: run.files.length, screenshots: run.files.filter(file => file.media === "image/png").length,
                        html: run.files.filter(file => /\.html$/i.test(file.name)).length,
                    }, state, "");
                }
            } catch (error) { displayError(error); }
            return;
        }
        const results = show(shell, "div", "");
        const refresh = async () => {
            const current = ++request;
            results.replaceChildren();
            loading.textContent = "Loading…";
            loading.setAttribute("role", "status");
            try {
                const result = await data(query(kind, state));
                if (!shell.isConnected || current !== request) return;
                loading.textContent = "";
                if (kind === "reports") reports(results, result);
                else evidenceBody(results, result.rows, result.summary, state, state.file_type);
                const pages = Math.max(1, Math.ceil(result.summary.total / result.page_size));
                const pager = toolbar(results);
                button(pager, "Previous page", () => { state.page--; return refresh(); }).disabled = state.page <= 1;
                show(pager, "span", "Page " + state.page + " of " + pages);
                button(pager, "Next page", () => { state.page++; return refresh(); }).disabled = state.page >= pages;
            } catch (error) { if (current === request) displayError(error); }
        };
        controls(shell, kind, state, refresh);
        shell.append(results);
        await refresh();
    }

    function evidenceBody(parent, rows, summary, state, type) {
        cards(parent, [["Screenshots", summary.screenshots], ["HTML files", summary.html], ["Total saved files", summary.files]]);
        show(parent, "p", "Run timestamps are shown. Individual capture timestamps are unavailable for saved files.").className = "review-muted";
        const tools = toolbar(parent);
        const list = show(parent, "div", "");
        list.className = "review-page";
        const galleryButton = button(tools, "Gallery view", () => setMode("gallery"));
        const listButton = button(tools, "List view", () => setMode("list"));
        function setMode(mode) {
            state.mode = mode;
            galleryButton.setAttribute("aria-pressed", String(mode === "gallery"));
            listButton.setAttribute("aria-pressed", String(mode === "list"));
            list.replaceChildren();
            if (!rows.length) show(list, "p", "No saved evidence matches these filters.");
            else renderEvidence(list, rows, mode, type);
        }
        setMode(state.mode);
    }

    return {open, reset: () => filters.clear()};
})();
