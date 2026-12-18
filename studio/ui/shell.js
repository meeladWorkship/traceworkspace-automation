(() => {
    const root = document.documentElement;
    const preference = key => { try { return localStorage.getItem("trace." + key); } catch { return null; } };
    const save = (key, value) => { try { localStorage.setItem("trace." + key, value); } catch { /* private browsing */ } };
    root.dataset.theme = preference("theme") === "dark" ? "dark" : "light";
    const sidebar = document.getElementById("shell-sidebar");
    if (!sidebar) return;
    const campaign = document.body.dataset.surface === "campaign";
    const sections = [
        ["Workspace", [
            ["overview", "Dashboard", "◫"], ["browser", "AI Assistant", "⌘"],
            ["campaigns", "Campaigns", "▤"], ["jobs", "Run History", "◷"],
        ]],
        ["Results", [
            ["reports", "Reports", "▥"], ["evidence", "Screenshots & Files", "▧"],
        ]],
        ["Settings", [
            ["assistant", "AI Models", "✦"], ["proxy", "Proxy Settings", "◈"],
            ["health", "System Status", "⊞"], ["audit", "Activity Logs", "▦"],
        ]],
    ];
    function node(parent, type, content, className) {
        const element = document.createElement(type);
        element.textContent = content;
        if (className) element.className = className;
        parent.append(element);
        return element;
    }
    const identity = node(sidebar, "a", "", "shell-brand");
    identity.href = "/";
    node(identity, "span", "⌁", "shell-mark").setAttribute("aria-hidden", "true");
    node(identity, "span", "TraceWorkspace", "shell-label");
    const nav = node(sidebar, "nav", "", "shell-nav");
    nav.setAttribute("aria-label", "Product navigation");
    for (const [group, entries] of sections) {
        const section = node(nav, "details", "", "shell-section");
        section.open = true;
        node(section, "summary", group, "shell-group");
        for (const [id, label, icon] of entries) {
            const item = node(section, campaign && id !== "browser" ? "button" : "a", "", "shell-link");
            item.title = label;
            item.setAttribute("aria-label", label);
            if (item.tagName === "BUTTON") {
                item.type = "button";
                item.dataset.view = id;
            } else {
                item.href = id === "browser" ? "/" : "/campaigns.html#" + id;
                if (id === "browser" && !campaign) item.setAttribute("aria-current", "page");
            }
            node(item, "span", icon, "shell-icon").setAttribute("aria-hidden", "true");
            node(item, "span", label, "shell-label");
        }
    }
    const account = node(sidebar, "footer", "", "shell-account");
    const label = node(account, "p", "", "shell-label");
    label.id = "qa-account";
    const logout = document.getElementById("qa-disconnect");
    if (logout) account.append(logout);
    else {
        fetch("/api/qa/session", {headers: {"X-Studio": "1"}}).then(response => response.ok ? response.json() : null)
            .then(session => {
                if (!session) return;
                const signOut = node(account, "button", "Logout");
                signOut.type = "button";
                signOut.onclick = async () => {
                    const response = await fetch("/api/qa/session/logout", {method: "POST", headers: {"X-Studio": "1"}});
                    if (response.ok || response.status === 401) location.reload();
                };
            }).catch(() => {});
    }
    const toggle = document.getElementById("shell-toggle");
    function collapse(value) {
        if (value) nav.querySelectorAll("details").forEach(group => { group.open = true; });
        root.dataset.sidebar = value ? "compact" : "expanded";
        toggle.setAttribute("aria-expanded", String(!value));
    }
    const saved = preference("sidebar");
    collapse(saved ? saved === "compact" : matchMedia("(max-width: 820px)").matches);
    toggle.addEventListener("click", () => {
        const compact = root.dataset.sidebar !== "compact";
        collapse(compact);
        save("sidebar", root.dataset.sidebar);
    });
    const theme = document.getElementById("shell-theme");
    function themeLabel() {
        const dark = root.dataset.theme === "dark";
        theme.setAttribute("aria-pressed", String(dark));
        theme.textContent = dark ? "☀ Light theme" : "◐ Dark theme";
    }
    themeLabel();
    theme.addEventListener("click", () => {
        root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
        save("theme", root.dataset.theme);
        themeLabel();
    });
})();
