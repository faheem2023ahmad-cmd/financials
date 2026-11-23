"use strict";

const el = id => document.getElementById(id);
const money = value => value == null ? "Unavailable" : new Intl.NumberFormat("en-US", {
    style: "currency", currency: "USD"
}).format(value);
const percent = value => value == null ? "Unavailable" : value.toFixed(2) + "%";
let workspace = {state: {}, mode: "", analyst: false};
let currentAnalysis;
const newsDate = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"});

function node(name, text, className) {
    const element = document.createElement(name);
    if (text != null) element.textContent = text;
    if (className) element.className = className;
    return element;
}

function notice(text, error = false) {
    el("message").textContent = text;
    el("message").className = error ? "error" : "";
}

async function api(path, body) {
    const response = await fetch("/api/" + path, body === undefined ? {} : {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw Error(typeof data.detail === "string" ? data.detail : "Check the form values and try again.");
    return data;
}

function show(tab) {
    for (const section of document.querySelectorAll("main > section")) section.hidden = section.id !== tab;
    for (const button of document.querySelectorAll("nav button")) {
        if (button.dataset.tab === tab) button.setAttribute("aria-current", "page");
        else button.removeAttribute("aria-current");
    }
}

function action(text, callback) {
    const button = node("button", text);
    button.type = "button";
    button.addEventListener("click", async () => {
        button.disabled = true;
        notice("");
        try { await callback(); } catch (error) { notice(error.message, true); }
        finally { button.disabled = false; }
    });
    return button;
}

function list(container, rows, fallback) {
    el(container).replaceChildren(...(rows.length ? rows : [node("p", fallback, "meta")]));
}

function row(title, detail) {
    const line = node("div", null, "row");
    line.append(node("strong", title));
    if (detail) line.append(node("p", detail, "meta"));
    return line;
}

function linkFor(source) {
    if (!source.url) return node("span", source.title);
    const url = new URL(source.url);
    if (url.protocol !== "https:") return node("span", source.title);
    const link = node("a", source.title);
    link.href = url.href;
    link.rel = "noopener noreferrer";
    link.target = "_blank";
    return link;
}

function renderNews(name, {articles, message}) {
    const body = el(name + "-news");
    body.replaceChildren(...articles.map(article => {
        const line = node("tr");
        const headline = node("td");
        headline.append(linkFor(article));
        line.append(headline);
        if (name === "portfolio") line.append(node("td", article.symbols.join(", ")));
        const published = node("time", newsDate.format(new Date(article.published)));
        published.dateTime = article.published;
        const dateCell = node("td");
        dateCell.append(published);
        line.append(node("td", article.source), dateCell);
        return line;
    }));
    body.closest("table").hidden = !articles.length;
    const status = el(name + "-news-status");
    status.textContent = message;
    status.hidden = !message;
}

async function refreshNews() {
    const button = el("refresh-news");
    if (button.disabled) return;
    button.disabled = true;
    try {
        const feeds = await api("news");
        renderNews("market", feeds.market);
        renderNews("portfolio", feeds.portfolio);
    } catch (error) {
        const unavailable = {articles: [], message: error.message};
        renderNews("market", unavailable);
        renderNews("portfolio", unavailable);
    } finally {
        button.disabled = false;
    }
}

function fields(form, data) {
    for (const [key, value] of Object.entries(data)) {
        const input = form.elements.namedItem(key);
        if (!input) continue;
        if (input.type === "checkbox") input.checked = Boolean(value);
        else input.value = value ?? "";
    }
}

async function refresh() {
    workspace = await api("workspace");
    const state = workspace.state;
    el("mode").textContent = workspace.mode === "demo" ? "Demo · Sample data" : "Connected · Daily closes";
    list("watchlist", (state.watchlist || []).map(symbol => {
        const item = row(symbol);
        item.append(action("Analyze", () => openAnalysis(symbol)), action("Remove", async () => {
            await api("watchlist", {symbol, remove: true});
            await refresh();
        }));
        return item;
    }), "Add a ticker to follow.");
    const alerts = Object.values(state.alerts || {}).slice(-15).reverse().map(item => {
        const entry = row(item.symbol + " · " + item.rule.label,
            String(item.rule.threshold) + " · Data date " + item.as_of + " · Checked " + item.at);
        entry.append(action("Review", () => openAnalysis(item.symbol, item.horizon)));
        return entry;
    });
    if (state.alert_status && workspace.mode === "connected") {
        alerts.push(row("Last check " + state.alert_status.at,
            Object.entries(state.alert_status.plans).map(([key, value]) => key + " " + value).join(" · ")));
    }
    list("alerts", workspace.mode === "demo" ? [] : alerts,
        workspace.mode === "demo" ? "Rule monitoring runs in connected mode." : "No rule alerts yet.");
    list("saved-plans", Object.values(state.plans || {}).map(plan => {
        const entry = row(plan.symbol + " · " + plan.horizon, plan.thesis);
        entry.append(action("Edit", () => fields(el("plan-form"), plan)),
            action("Analyze", () => openAnalysis(plan.symbol, plan.horizon)));
        return entry;
    }), "No saved plans.");
    list("paper", Object.entries(state.paper || {}).filter(([, count]) => count > 0)
        .map(([symbol, count]) => row(symbol, count + " simulated shares")), "No open paper positions.");
    list("decisions", [...(state.journal || [])].reverse().slice(0, 50).map(decision => {
        const detail = [decision.at, decision.reason, decision.mode, decision.snapshot && "Close " + decision.snapshot.as_of,
            ...decision.checks.map(check => check.label + " · " + check.status),
            decision.fill && decision.shares + " shares at " + money(decision.fill)].filter(Boolean).join(" · ");
        return row(decision.symbol + " · " + decision.action.replace("_", " "), detail);
    }), "No decisions recorded.");
    const decisions = (state.journal || []).filter(item => item.horizon === "trade");
    const week = decisions.filter(item => Date.now() - Date.parse(item.at) < 7 * 86400000);
    const entries = week.filter(item => item.action === "paper_buy");
    const evaluated = entries.filter(item => item.checks.some(check => !check.label.startsWith("Exit")) &&
        item.checks.filter(check => !check.label.startsWith("Exit")).every(check => check.status !== "Data unavailable"));
    const outside = evaluated.filter(item => item.checks.some(check => !check.label.startsWith("Exit") && check.status === "Pending"));
    list("weekly", [row(week.length + " decisions", entries.length + " paper entries · " + evaluated.length +
        " had evaluable entry rules · " + outside.length + " entered with a pending condition."),
        row(week.filter(item => item.action === "wait" || item.action === "skip").length + " waits or skips")]);
    el("cash-form").elements.amount.value = state.cash ?? "";
    if (!el("portfolio").hidden || !el("reviews").hidden) await refreshPortfolio();
}

function chart(series) {
    const canvas = el("chart");
    const ctx = canvas.getContext("2d");
    const width = canvas.width;
    const height = canvas.height;
    const values = series.map(item => item.close);
    const min = Math.min(...values);
    const max = Math.max(...values);
    const pad = 18;
    ctx.clearRect(0, 0, width, height);
    ctx.strokeStyle = "#17634e";
    ctx.lineWidth = 3;
    ctx.beginPath();
    values.forEach((value, index) => {
        const x = pad + (width - pad * 2) * index / Math.max(1, values.length - 1);
        const y = height - pad - (height - pad * 2) * (max === min ? 0.5 : (value - min) / (max - min));
        if (index) ctx.lineTo(x, y);
        else ctx.moveTo(x, y);
    });
    if (values.length === 1) ctx.lineTo(pad + 2, height / 2);
    ctx.stroke();
    canvas.setAttribute("aria-label", "Daily closes from " + series[0].date + " through " +
        series.at(-1).date + ", low " + money(min) + ", high " + money(max));
}

async function openAnalysis(symbol, horizon = "trade") {
    show("analyze");
    fields(el("analyze-form"), {symbol, horizon});
    el("analysis-result").hidden = true;
    currentAnalysis = null;
    const result = await api("analysis/" + encodeURIComponent(symbol) + "?horizon=" + encodeURIComponent(horizon));
    currentAnalysis = result;
    el("analysis-result").hidden = false;
    el("symbol-title").textContent = result.symbol + " · " + (horizon === "trade" ? "Short-term trade" : "Long-term investment");
    el("quote").textContent = money(result.price) + " · Close " + result.as_of +
        (result.stale ? " (stale)" : "") + " · Daily move " + percent(result.change_pct) +
        " · SPY " + percent(result.spy_pct) + " · MA20 " + money(result.ma20) + " · MA50 " +
        money(result.ma50) + " · Volume " + (result.prices.at(-1).volume ?? "Unavailable") +
        (result.price_source ? " · " + result.price_source : "");
    chart(result.prices);
    const checks = result.checks.map(check => row(check.label + " " + check.threshold, check.status));
    if (result.plan) checks.unshift(row("Thesis", result.plan.thesis));
    checks.push(action(result.plan ? "Edit plan" : "Create plan", () => {
        el("plan-form").reset();
        fields(el("plan-form"), result.plan || {symbol: result.symbol, horizon});
        show("plans");
    }));
    list("checks", checks);
    list("evidence", [
        ...result.gaps.map(gap => row("Coverage gap", gap)),
        ...result.evidence.map(source => {
            const line = row(source.id + " · " + source.type + " · " + source.date);
            line.append(linkFor(source));
            const detail = typeof source.detail === "string" ? source.detail :
                Object.entries(source.detail).filter(([, value]) => value != null).map(([key, value]) => key + " " + value).join(" · ");
            if (detail) line.append(node("p", detail, "meta"));
            return line;
        }),
    ], "No supporting evidence was returned.");
    el("ask-button").disabled = !workspace.analyst;
    el("answer").textContent = workspace.analyst ? "" : "Configure OPENAI_API_KEY to enable questions.";
}

async function refreshPortfolio() {
    const result = await api("portfolio");
    const rows = result.rows;
    const table = node("table");
    const head = table.createTHead().insertRow();
    for (const label of ["Holding", "Shares", "Avg. cost", "Price / date", "Value", "Unrealized P/L", "Updated", "Actions"]) {
        head.append(node("th", label));
    }
    const body = table.createTBody();
    for (const item of rows) {
        const line = body.insertRow();
        for (const value of [item.symbol, item.shares, money(item.cost),
            item.price == null ? "Unavailable" : money(item.price) + " · " + item.as_of + (item.stale ? " (stale)" : ""),
            money(item.value), money(item.pnl) + " · " + percent(item.pnl_pct), item.updated_at]) line.insertCell().textContent = value;
        line.insertCell().append(action("Edit", () => fields(el("holding-form"), item)),
            action("Analyze", () => openAnalysis(item.symbol)),
            action("Scenario", () => fields(el("scenario-form"), {shares: item.shares, entry: item.price})),
            action("Add preview", () => fields(el("allocation-form"), {symbol: item.symbol, price: item.price})));
    }
    const complete = rows.length > 0 && rows.every(item => item.value != null && !item.stale);
    const total = rows.reduce((sum, item) => sum + (item.value ?? 0), 0);
    const pnl = rows.reduce((sum, item) => sum + (item.pnl ?? 0), 0);
    const wrap = node("div", null, "table-wrap");
    wrap.append(table);
    el("holdings").replaceChildren(node("p", complete ?
        "Tracked holdings " + money(total) + " · Unrealized P/L " + money(pnl) +
        (result.cash == null ? "" : " · Tracked value including cash " + money(total + result.cash)) :
        rows.length ? "Totals unavailable while a position has a missing or stale quote." : "No positions recorded."),
        node("p", result.mode === "demo" ? "Valuations use fictional prices in demo mode." : "Values use provider daily closes.", "meta"),
        wrap);
    const plans = Object.values(workspace.state.plans || {}).filter(plan => plan.horizon === "invest");
    const today = new Date().toISOString().slice(0, 10);
    list("monthly", [
        ...plans.map(plan => row(plan.symbol + " · " + (plan.review_date && plan.review_date <= today ? "Review due" : "Review"),
            (plan.review_date || "No review date") + " · " + plan.thesis +
            (plan.invalidation ? " · Revisit if " + plan.invalidation : ""))),
        ...((complete && total > 0) ? [...rows].sort((a, b) => b.value - a.value)
            .map(item => row(item.symbol, percent(item.value / total * 100) + " of tracked holdings, excluding cash")) :
            [row("Concentration unavailable", "Add positions with usable prices.")]),
    ]);
}

function bind(id, callback, numeric = []) {
    const form = el(id);
    form.addEventListener("submit", async event => {
        event.preventDefault();
        const button = form.querySelector("button");
        button.disabled = true;
        notice("");
        const data = Object.fromEntries(new FormData(form));
        for (const field of numeric) data[field] = data[field] === "" ? null : Number(data[field]);
        try { await callback(data, form); }
        catch (error) { notice(error.message, true); }
        finally { button.disabled = false; }
    });
}

function save(path) {
    return async data => {
        await api(path, data);
        notice("Saved.");
        await refresh();
    };
}

bind("watch-form", save("watchlist"));
bind("holding-form", save("holdings"), ["shares", "cost"]);
bind("cash-form", save("cash"), ["amount"]);
bind("plan-form", data => save("plans")({...data, monitor: data.monitor === "on",
    earnings_after: data.earnings_after || null, review_date: data.review_date || null}), ["entry", "exit"]);
bind("journal-form", async (data, form) => { await save("journal")(data); form.elements.reason.value = ""; }, ["shares", "fill"]);
bind("analyze-form", data => openAnalysis(data.symbol, data.horizon));
bind("scenario-form", async data => {
    const result = await api("scenario", data);
    el("scenario-result").textContent = "Position value " + money(result.value) +
        " · Change " + money(result.pnl) + " (" + percent(result.pnl_pct) + ") before costs.";
}, ["shares", "entry", "exit"]);
bind("allocation-form", async data => {
    if (!Number.isFinite(data.shares) || data.shares <= 0 || !Number.isFinite(data.price) || data.price <= 0) {
        throw Error("Enter positive values for additional shares and assumed price.");
    }
    const result = await api("portfolio");
    if (result.rows.some(item => item.value == null || item.stale)) {
        throw Error("Concentration preview requires a usable mark for every tracked holding.");
    }
    const symbol = data.symbol.trim().toUpperCase();
    if (!/^[A-Z][A-Z0-9.-]{0,11}$/.test(symbol)) throw Error("Enter a valid ticker.");
    const added = data.shares * data.price;
    if (!Number.isFinite(added)) throw Error("Enter a smaller scenario.");
    const total = result.rows.reduce((sum, item) => sum + item.value, 0);
    const existing = result.rows.find(item => item.symbol === symbol);
    const current = existing?.value || 0;
    el("allocation-result").textContent = symbol + " would have " + ((existing?.shares || 0) + data.shares) +
        " shares. Its tracked allocation would move from " + percent(total > 0 ? current / total * 100 : 0) +
        " to " + percent((current + added) / (total + added) * 100) +
        " using current marks for existing shares and the assumed price for the proposed purchase. Cash is excluded.";
}, ["shares", "price"]);

el("brief-button").addEventListener("click", async () => {
    const button = el("brief-button");
    button.disabled = true;
    notice("");
    try {
        const items = await api("briefing");
        list("briefing", items.map(item => {
            const line = row(item.symbol, item.error || money(item.close) + " · " + percent(item.change_pct) +
                " · Close " + item.as_of + (item.stale ? " (stale)" : "") +
                (item.earnings ? " · Earnings scheduled " + item.earnings.date : " · Next earnings date unavailable"));
            line.append(action("Analyze", () => openAnalysis(item.symbol)));
            return line;
        }), "Add a ticker to the watchlist. The briefing shows up to five symbols.");
    } catch (error) { notice(error.message, true); }
    finally { button.disabled = false; }
});

bind("ask-form", async data => {
    if (!currentAnalysis) return;
    const snapshot = currentAnalysis;
    const result = await api("analyst", {symbol: snapshot.symbol, horizon: snapshot.horizon, ...data});
    if (currentAnalysis !== snapshot) return;
    const references = result.evidence.filter(source => result.source_ids.includes(source.id));
    el("answer").replaceChildren(node("p", result.summary), node("p", result.uncertainty, "meta"),
        ...references.map(source => { const line = node("p"); line.append(linkFor(source)); return line; }));
});

for (const button of document.querySelectorAll("nav button")) {
    button.addEventListener("click", async () => {
        show(button.dataset.tab);
        notice("");
        if (button.dataset.tab === "today") void refreshNews();
        try { await refresh(); } catch (error) { notice(error.message, true); }
    });
}
show("today");
el("refresh-news").addEventListener("click", refreshNews);
void refreshNews();
setInterval(() => {
    if (!document.hidden && !el("today").hidden) void refreshNews();
}, 60_000);
refresh().catch(error => notice(error.message, true));
