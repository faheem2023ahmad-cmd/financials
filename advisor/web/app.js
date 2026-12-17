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
    for (const button of document.querySelectorAll("nav button[data-tab]")) {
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
    el("admin-nav").hidden = !workspace.user?.admin;
    el("extended-model").textContent = "Extended analysis uses " + workspace.extended_model + " with high reasoning. Extra API costs may apply.";
    const state = workspace.state;
    const existingTickers = new Set([...(state.watchlist || []), ...Object.keys(state.holdings || {})]);
    for (const candidate of el("watch-suggestions").children) {
        if (existingTickers.has(candidate.dataset.symbol)) candidate.remove();
    }
    el("mode").textContent = workspace.mode === "demo" ? "Demo · Sample data" : "Connected · Daily closes";
    list("watchlist", (state.watchlist || []).map(symbol => {
        const item = row(symbol);
        item.append(action("Details", () => openTickerDetails(symbol)), action("Analyze", () => openAnalysis(symbol)), action("Remove", async () => {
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
    el("intelligence-status").textContent = "";
    el("intelligence-chart-area").hidden = true;
    el("intelligence-result").replaceChildren();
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

function intelligenceChart(bars) {
    const scale = el("intelligence-bar");
    const canvas = el("intelligence-chart");
    const ctx = canvas.getContext("2d");
    const view = bars.slice(-240);
    el("intelligence-chart-area").hidden = !view.length;
    if (!view.length) return;
    const width = canvas.width - 56;
    const low = Math.min(...view.map(bar => bar.low));
    const high = Math.max(...view.map(bar => bar.high));
    const maximumVolume = Math.max(...view.map(bar => bar.volume), 1);
    const x = index => 28 + index * width / Math.max(1, view.length - 1);
    const y = price => 15 + (high - price) * 150 / (high - low || 1);
    const draw = () => {
        const selected = Number(scale.value);
        const point = view[selected];
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        ctx.fillStyle = "#7893ad";
        for (const [i, bar] of view.entries()) {
            const height = 60 * bar.volume / maximumVolume;
            ctx.fillRect(x(i), 235 - height, Math.max(1, width / view.length - 1), height);
        }
        for (const [period, color] of [[1, "#3e8bc1"], [20, "#138a64"], [50, "#a24c21"]]) {
            ctx.strokeStyle = color;
            ctx.lineWidth = period === 1 ? 2 : 1;
            ctx.beginPath();
            let started = false;
            for (let i = 0; i < view.length; i++) {
                const end = bars.length - view.length + i + 1;
                if (end < period) continue;
                const average = bars.slice(end - period, end).reduce((sum, bar) => sum + bar.close, 0) / period;
                if (started) ctx.lineTo(x(i), y(average));
                else ctx.moveTo(x(i), y(average));
                started = true;
            }
            ctx.stroke();
        }
        ctx.strokeStyle = "#526475";
        ctx.beginPath();
        ctx.moveTo(x(selected), 8);
        ctx.lineTo(x(selected), 235);
        ctx.stroke();
        el("intelligence-bar-values").textContent = point.at + " · Open " + money(point.open) + " · High " + money(point.high) +
            " · Low " + money(point.low) + " · Close " + money(point.close) + " · Volume " + reportNumber.format(point.volume) +
            " · Lines show close, SMA20 and SMA50";
    };
    scale.max = view.length - 1;
    scale.value = view.length - 1;
    scale.oninput = draw;
    draw();
}

function intelligenceRows(title, rows) {
    const details = node("details");
    details.append(node("summary", title));
    details.append(...rows);
    return details;
}

el("load-backtests").addEventListener("click", async event => {
    const target = el("backtest-results");
    const button = event.currentTarget;
    button.disabled = true;
    target.textContent = "Loading saved replays…";
    try {
        const data = await api("backtests");
        target.replaceChildren(...data.results.map(result => intelligenceRows(
            new Date(result.created).toLocaleString() + " · " + result.configuration.policy,
            Object.entries(result.metrics.holding_sessions || result.metrics).map(([days, metrics]) => row(days + " trading sessions",
                metrics.scored_signals + " scored · Accuracy " +
                (metrics.directional_accuracy == null ? "Unavailable" : percent(100 * metrics.directional_accuracy)) +
                " · False signals " + metrics.false_signals + " · Mean net Buy return " +
                (metrics.mean_buy_return == null ? "Unavailable" : percent(100 * metrics.mean_buy_return)))),
        )));
        if (!data.results.length) target.textContent = data.gaps?.join(" · ") ||
            (data.enabled ? "No saved replays." : "Historical replay reporting is disabled.");
    } catch (error) {
        target.textContent = error.message;
    } finally {
        button.disabled = false;
    }
});

el("provider-health").addEventListener("click", async event => {
    const target = el("provider-health-results");
    const button = event.currentTarget;
    button.disabled = true;
    target.textContent = "Loading provider configuration…";
    try {
        const data = await api("admin/intelligence-health");
        target.replaceChildren(
            row("Market intelligence", data.enabled ? data.modules.join(", ") || "Modules disabled" : "Disabled"),
            ...Object.entries(data.configured).map(([provider, configured]) => row(provider.replaceAll("_", " "),
                configured ? "Configured" : "Credentials or feed absent")),
            ...data.http_attempts_since_startup.map(item => row(item.host + " · " + item.status,
                item.count + " HTTP attempts since startup")),
        );
    } catch (error) {
        target.textContent = error.message;
    } finally {
        button.disabled = false;
    }
});

el("intelligence-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (!currentAnalysis) return;
    const target = currentAnalysis;
    const result = el("intelligence-result");
    const status = el("intelligence-status");
    const submit = event.currentTarget.querySelector("button");
    submit.disabled = true;
    status.textContent = "Loading market history and evidence…";
    result.replaceChildren();
    el("intelligence-chart-area").hidden = true;
    const params = new URLSearchParams(new FormData(event.currentTarget));
    try {
        const data = await api("intelligence/" + encodeURIComponent(target.symbol) + "?" + params);
        if (target !== currentAnalysis) return;
        if (!data.enabled) {
            status.textContent = "Market intelligence is disabled for this workspace mode.";
            return;
        }
        status.textContent = [data.price_data.provider, data.price_data.feed, data.price_data.adjustment,
            data.price_data.checked_through, data.indicator_version].filter(Boolean).join(" · ");
        intelligenceChart(data.bars);
        result.append(
            intelligenceRows("Technical indicators", Object.entries(data.indicators).map(([label, value]) =>
                row(label.replaceAll("_", " "), value == null ? "Unavailable" : typeof value === "object" ?
                    Object.entries(value).map(([key, item]) => key + " " + (item == null ? "—" : typeof item === "number" ?
                        reportNumber.format(item) : item)).join(" · ") : typeof value === "number" ? reportNumber.format(value) : String(value)))),
            intelligenceRows("Financial trends and valuation", [
                ...(data.fundamentals.quarters || []).map(item => row(item.end,
                    "Revenue " + money(item.metrics.revenue) + " · EPS " + money(item.metrics.eps) +
                    " · Free cash flow " + money(item.metrics.free_cash_flow))),
                ...Object.entries(data.fundamentals.valuation || {}).map(([label, value]) =>
                    row(label.replaceAll("_", " "), value == null ? "Unavailable" : reportNumber.format(value))),
            ]),
            intelligenceRows("Benchmarks and peers", Object.entries(data.comparisons).map(([symbol, value]) =>
                row(symbol, Object.entries(value.relative).filter(([, item]) => item).map(([days, item]) =>
                    days + " sessions " + reportNumber.format(item.relative_return_points) + " pp").join(" · ") || "Unavailable"))),
            intelligenceRows("Upcoming earnings and economic releases", data.event_risks.map(event =>
                row(event.date + " · " + event.title, event.source))),
            intelligenceRows("Company news and provenance", data.news.map(event => {
                const line = row(event.category + " · " + event.verification, event.source_credibility);
                line.append(linkFor(event));
                return line;
            })),
            intelligenceRows("Ownership disclosures", (data.ownership.filings || []).map(filing => {
                const line = row(filing.form + " · " + (filing.filing_date || "Date unavailable"),
                    (filing.report_date || "Reporting date unavailable") + " · " + filing.transactions.length + " parsed transactions");
                line.append(linkFor({...filing, title: "SEC filing"}));
                return line;
            })),
            intelligenceRows("Options evidence", (data.options.expirations || []).map(option =>
                row(option.expiration + " · " + data.options.data_type,
                    option.atm_straddle_mid_pct == null ? "Straddle pricing unavailable" :
                        "At-the-money straddle " + percent(option.atm_straddle_mid_pct) + " of spot"))),
            intelligenceRows("Industry coverage", data.industry_criteria.map(item => {
                const line = row(item.criterion, item.note || "Coverage unavailable");
                if (item.url) line.append(linkFor({...item, title: "Source"}));
                return line;
            })),
            intelligenceRows("Data coverage", data.gaps.map(gap => row("Coverage gap", gap))),
        );
    } catch (error) {
        if (target === currentAnalysis) status.textContent = error.message;
    } finally {
        submit.disabled = false;
    }
});

let editingHolding = null;

function setHoldingEditor(holding = null) {
    editingHolding = holding;
    const form = el("holding-form");
    form.reset();
    el("holding-title").textContent = holding ? "Edit " + holding.symbol : "Add a holding";
    el("save-holding").textContent = holding ? "Save changes" : "Add holding";
    el("cancel-holding-edit").hidden = !holding;
    if (holding) {
        fields(form, holding);
        form.elements.symbol.focus();
    }
}

async function deleteHolding(item) {
    if (!window.confirm("Delete " + item.symbol + " from My Portfolio?")) return;
    await api("holdings/delete", {symbol: item.symbol, original_updated_at: item.updated_at});
    if (editingHolding?.symbol === item.symbol) setHoldingEditor();
    notice(item.symbol + " removed from My Portfolio.");
    await refresh();
}

let portfolioRequest = 0;

const tradeForm = el("trade-form");
let tradePortfolio;
function previewTrade() {
    const {side, symbol, price, shares} = tradeForm.elements;
    const selling = side.value === "sell";
    const button = tradeForm.querySelector("button");
    button.textContent = selling ? "Record sell" : "Record buy";
    if (!tradePortfolio) { button.disabled = true; return; }
    const held = tradePortfolio.rows.find(item => item.symbol === symbol.value.trim().toUpperCase())?.shares || 0;
    const value = Number(price.value) * Number(shares.value);
    const cash = tradePortfolio.cash ?? 0;
    const after = cash + (selling ? value : -value);
    const invalid = selling ? Number(shares.value) > held : after < -1e-8;
    button.disabled = invalid || !(value > 0);
    el("trade-preview").textContent = "Shares held: " + held + " | Trade value: " + money(value) +
        " | Buying power after trade: " + money(after) + (invalid ? (selling ? " | Insufficient shares" : " | Insufficient cash") : "");
}
tradeForm.addEventListener("input", previewTrade);
function prepareTrade(item, side) {
    fields(tradeForm, {side, symbol: item.symbol, shares: "", price: item.stale || !item.price_feed ? "" : item.price});
    previewTrade();
    tradeForm.elements.shares.focus();
}
bind("trade-form", async data => {
    const saved = await api("portfolio/trade", {...data, revision: tradePortfolio.revision});
    tradeForm.reset();
    tradePortfolio = null;
    setHoldingEditor();
    el("trade-preview").textContent = "Trade saved. Buying power: " + money(saved.cash);
    notice("Recorded " + data.side + " of " + data.shares + " " + saved.symbol + " for " + money(saved.value));
    await refresh();
});
let historyRequest = 0;
let oldestTrade;
async function loadTrades(before = null) {
    const request = ++historyRequest;
    const more = el("older-trades");
    const body = el("trade-history");
    more.disabled = true;
    if (!before) {
        body.replaceChildren();
        more.hidden = true;
        el("trade-realized").textContent = "";
    }
    el("trade-status").textContent = "Loading transactions...";
    try {
        const data = await api("portfolio/transactions" + (before ? "?before=" + before : ""));
        if (request !== historyRequest) return;
        el("trade-realized").textContent = "Realized profit / loss on recorded sales: " + money(Number(data.realized));
        for (const t of data.transactions) {
            const line = body.insertRow();
            const price = Number(t.price).toLocaleString("en-US", {style: "currency", currency: "USD", maximumFractionDigits: 8});
            for (const value of [easternTime.format(new Date(t.time)), t.symbol, t.side.toUpperCase(),
                Number(t.shares), price, money(t.total), t.realized == null ? "-" : money(t.realized),
                money(t.cash_before), money(t.cash_after)]) line.insertCell().textContent = value;
            oldestTrade = t.id;
        }
        more.hidden = !data.has_more;
        el("trade-status").textContent = body.rows.length ? "" : "No trades recorded yet.";
    } catch (error) {
        if (request === historyRequest) el("trade-status").textContent = "Transaction history unavailable. " + error.message;
    } finally {
        if (request === historyRequest) more.disabled = false;
    }
}
el("older-trades").addEventListener("click", () => loadTrades(oldestTrade));

async function refreshPortfolio() {
    const request = ++portfolioRequest;
    if (!el("portfolio").hidden) void loadTrades();
    const result = await api("portfolio");
    if (request !== portfolioRequest) return;
    tradePortfolio = result;
    previewTrade();
    const rows = result.rows;
    const table = node("table");
    const head = table.createTHead().insertRow();
    for (const label of ["Holding", "Shares", "Avg. cost", "Price / time (ET)", "Value", "Unrealized P/L", "Updated", "Actions"]) {
        head.append(node("th", label));
    }
    const body = table.createTBody();
    for (const item of rows) {
        const line = body.insertRow();
        const priceTime = item.price_feed ? easternTime.format(new Date(item.as_of)) : item.as_of;
        const price = item.price == null ? "Unavailable" : [
            money(item.price), priceTime, item.price_feed?.replace("_", " ").toUpperCase(),
            item.stale ? "Stale" : null,
        ].filter(Boolean).join(" · ");
        for (const value of [item.symbol, item.shares, money(item.cost),
            price,
            money(item.value), money(item.pnl) + " · " + percent(item.pnl_pct), item.updated_at]) line.insertCell().textContent = value;
        const remove = action("Delete", () => deleteHolding(item));
        remove.className = "holding-delete";
        remove.setAttribute("aria-label", "Delete " + item.symbol);
        const edit = action("Edit", () => setHoldingEditor(item));
        edit.setAttribute("aria-label", "Edit " + item.symbol);
        const actions = line.insertCell();
        actions.className = "holding-actions";
        actions.append(action("Buy", () => prepareTrade(item, "buy")),
            action("Sell", () => prepareTrade(item, "sell")), edit, remove,
            action("Analyze", () => openAnalysis(item.symbol)),
            action("Scenario", () => fields(el("scenario-form"), {shares: item.shares, entry: item.price})),
            action("Add preview", () => fields(el("allocation-form"), {symbol: item.symbol, price: item.price})));
    }
    const complete = rows.length > 0 && rows.every(item => item.value != null && !item.stale);
    const invested = rows.reduce((sum, item) => sum + item.basis, 0);
    const total = rows.reduce((sum, item) => sum + (item.value ?? 0), 0);
    const pnl = rows.reduce((sum, item) => sum + (item.pnl ?? 0), 0);
    const missing = rows.filter(item => item.value == null || item.stale).map(item => item.symbol);
    const worth = complete ? total : rows.length ? null : 0;
    const metrics = [
        ["Buying power", result.cash ?? 0],
        ["Total invested", invested],
        ["Current holdings value", worth],
        ["Unrealized profit / loss", complete || !rows.length ? pnl : null, true],
    ];
    metrics.push(["Total value including cash", worth == null ? null : worth + (result.cash ?? 0)]);
    el("portfolio-summary").replaceChildren(...metrics.map(([label, value, isPnl]) => {
        const tile = node("div");
        const sign = isPnl && value > 0 ? "+" : "";
        const tone = isPnl && value ? (value > 0 ? "portfolio-gain" : "portfolio-loss") : "";
        tile.append(node("span", label, "meta"), node("strong", sign + money(value), tone));
        if (isPnl && value != null && invested > 0) {
            tile.append(node("span", sign + percent(100 * value / invested), "meta " + tone));
        }
        return tile;
    }));
    el("portfolio-prices-status").textContent = !rows.length ? "Add a holding to see its market value." :
        missing.length ? "Full totals are unavailable until these holdings have usable prices: " + missing.join(", ") :
        result.mode === "demo" ? "Demo prices are fictional." : "Latest available trades from Alpaca, including extended hours when available.";
    const wrap = node("div", null, "table-wrap");
    wrap.append(table);
    el("holdings").replaceChildren(rows.length ? wrap : node("p", "No positions recorded.", "meta"));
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

el("refresh-portfolio-prices").addEventListener("click", async event => {
    const button = event.currentTarget;
    button.disabled = true;
    el("portfolio-prices-status").textContent = "Refreshing prices…";
    try {
        await refreshPortfolio();
    } catch (error) {
        el("portfolio-prices-status").textContent = "Refresh failed. " + error.message;
    } finally {
        button.disabled = false;
    }
});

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
        finally { button.disabled = false; if (form === tradeForm) previewTrade(); }
    });
}

function save(path) {
    return async data => {
        await api(path, data);
        notice("Saved.");
        await refresh();
    };
}

const easternTime = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", year: "numeric", month: "short", day: "numeric",
    hour: "numeric", minute: "2-digit", second: "2-digit", timeZoneName: "short",
});
const reportNumber = new Intl.NumberFormat("en-US", {maximumSignificantDigits: 12});
let reviewPage = 1;
let reviewFilters = {};
let reviewRequest = 0;

function reviewLabel(value) {
    return value ? value[0].toUpperCase() + value.slice(1).replaceAll("_", " ") : "—";
}

function reviewPill(value) {
    return node("span", reviewLabel(value), "report-pill " + (value || ""));
}

function tradeCheckDetails(evidence) {
    const technical = evidence.technical;
    if (!technical) return null;
    const setup = technical.setup;
    const exposure = evidence.portfolio_exposure || {};
    const details = node("details");
    const checks = node("ul");
    const add = (label, value) => {
        if (value != null) checks.append(node("li", label + " · " + value));
    };
    details.append(node("summary", "Market, risk and portfolio checks"), checks);
    if (technical.change_since_daily_close_pct != null) add("Move from last daily close", percent(technical.change_since_daily_close_pct));
    if (technical.daily_volatility_20_pct != null) add("Daily volatility (20 sessions)", percent(technical.daily_volatility_20_pct));
    if (technical.last_daily_volume_ratio != null) add("Daily volume vs. recent average", technical.last_daily_volume_ratio + "×");
    if (technical.average_daily_dollar_volume_proxy != null) add("Average daily dollar volume", money(technical.average_daily_dollar_volume_proxy));
    for (const comparison of [evidence.market_comparison, evidence.sector_comparison]) {
        if (comparison) add(comparison.symbol + " five-session comparison",
            percent(comparison.stock_return_pct) + " stock · " + percent(comparison.benchmark_return_pct) + " benchmark");
    }
    if (exposure.holding_weight_pct != null) add("Holding weight", percent(exposure.holding_weight_pct));
    if (exposure.identified_sector_weight_pct != null) add("Identified sector weight", percent(exposure.identified_sector_weight_pct));
    if (exposure.positions_without_sector) add("Holdings without a sector mapping", exposure.positions_without_sector);
    if (setup.saved_entry_ceiling != null) add("Saved entry ceiling", money(setup.saved_entry_ceiling));
    if (setup.upside_level != null) add("Reference upside level", money(setup.upside_level) + " · " + setup.upside_source);
    if (setup.downside_level != null) add("Reference downside level", money(setup.downside_level) + " · " + setup.downside_source);
    if (setup.reward_to_risk != null) add("Reward to planned downside", setup.reward_to_risk + ":1");
    if (setup.planned_downside_per_share != null) add("Planned downside per share", money(setup.planned_downside_per_share));
    if (evidence.max_planned_loss_usd != null) add("Configured planned loss limit", money(evidence.max_planned_loss_usd));
    add("Saved invalidation", setup.saved_invalidation);
    for (const event of [...(evidence.upcoming_earnings || []), ...(evidence.economic_events || [])]) {
        const line = node("li");
        line.append(linkFor(event), node("span", " · " + event.date, "meta"));
        checks.append(line);
    }
    for (const constraint of evidence.buy_constraints || []) add("Buy check", constraint);
    for (const gap of evidence.gaps || []) add("Coverage gap", gap);
    return details;
}

let comparisonPage = 1;
let comparisonRuns = [];
let comparisonLoaded = false;


async function refreshCredit() {
    if (!workspace?.user?.admin) return;
    const cards = document.querySelectorAll(".api-credit");
    for (const card of cards) {
        card.hidden = false;
        card.querySelector("button").disabled = true;
    }
    let data;
    try { data = await api("openai-credit"); }
    catch (error) { data = {usd: null, status: error.message}; }
    for (const card of cards) {
        card.querySelector("strong").textContent = money(data.usd);
        card.querySelector("p").textContent = data.status;
        card.querySelector("button").disabled = false;
    }
}
for (const card of document.querySelectorAll(".api-credit")) {
    card.querySelector("button").addEventListener("click", refreshCredit);
}

function openaiCost({cost, reused}) {
    if (reused) return "Saved result reused \u00b7 $0.00 (no new call)";
    if (!cost) return "Cost unavailable";
    const price = cost.usd == null ? "Price unavailable" : "Est. $" + cost.usd.toFixed(6);
    return price + " \u00b7 " + cost.input + " input (" + cost.cached + " cached) \u00b7 " + cost.output + " output tokens";
}

function renderComparison(run) {
    const output = el("comparison-results");
    output.replaceChildren();
    if (!run) {
        output.textContent = "No comparisons saved.";
        return;
    }
    for (const call of [...run.opinions, run.final]) {
        if (call && (call.reused || "cost" in call) && ["openai", "final"].includes(call.provider)) {
            output.append(row(call.provider === "final" ? "OpenAI final opinion" : "OpenAI review", openaiCost(call)));
        }
    }
    if (!run.stocks.length) {
        output.append(...run.opinions.map(opinion =>
            row(opinion.label, opinion.message || "No tickers reviewed.")));
        return;
    }

    const opinions = run.opinions.map(opinion => ({
        ...opinion,
        bySymbol: new Map((opinion.decisions || []).map(decision => [decision.symbol, decision])),
    }));
    const finalDecisions = new Map((run.final?.decisions || []).map(decision => [decision.symbol, decision]));
    if (run.final && run.final.status !== "completed") {
        output.append(row("Final conclusion", run.final.message || "The OpenAI synthesis was unavailable."));
    }
    for (const stock of run.stocks) {
        const card = node("section", null, "comparison-stock");
        const heading = node("div", null, "comparison-stock-heading");
        const quote = node("div");
        quote.append(node("h3", stock.symbol), node("p",
            [money(stock.price), stock.price_date, stock.price != null && !stock.price_usable ? "Older trade" : null]
                .filter(Boolean).join(" ? "), "meta"));
        const actions = opinions.map(opinion => opinion.bySymbol.get(stock.symbol)?.decision).filter(Boolean);
        heading.append(quote);
        if (actions.length > 1) {
            const agree = new Set(actions).size === 1;
            heading.append(node("span", agree ? actions.length + " models agree" : "Models disagree",
                "comparison-agreement " + (agree ? "comparison-agree" : "comparison-disagree")));
        }
        card.append(heading);

        const final = finalDecisions.get(stock.symbol);
        if (final) {
            const conclusion = node("div", null, "comparison-opinion comparison-final");
            conclusion.append(node("h4", "Final conclusion · OpenAI synthesis"), reviewPill(final.decision));
            if (final.suggested_shares != null) {
                conclusion.append(node("p", "Suggested shares · " + reportNumber.format(final.suggested_shares), "comparison-conclusion"),
                    node("p", final.sizing_note, "meta"));
            }
            conclusion.append(node("p", final.reason, "comparison-conclusion"),
                node("p", "Vote weights · " + Object.entries(run.final.weights).map(([provider, weight]) =>
                    opinions.find(opinion => opinion.provider === provider).label + " " + weight + "%").join(" · "), "meta"));
            card.append(conclusion);
        }

        const grid = node("div", null, "comparison-opinion-grid");
        grid.dataset.count = opinions.length;
        const citations = [];
        for (const opinion of opinions) {
            const cell = node("div", null, "comparison-opinion");
            const title = node("h4", opinion.label);
            title.title = opinion.model + (opinion.reused ? " ? Saved result reused" : "");
            cell.append(title);
            const decision = opinion.bySymbol.get(stock.symbol);
            if (decision) {
                cell.append(reviewPill(decision.decision), node("p", decision.reason, "comparison-conclusion"));
                if (decision.suggested_shares != null) {
                    cell.append(node("p", "Suggested shares · " + reportNumber.format(decision.suggested_shares), "meta"));
                    cell.append(node("p", decision.sizing_note, "meta"));
                }
                citations.push({
                    label: opinion.label,
                    sources: stock.sources.filter(source => decision.source_ids.includes(source.id)),
                });
            } else {
                cell.append(reviewPill("unavailable"), node("p", opinion.message || "No decision returned.", "comparison-conclusion"));
            }
            grid.append(cell);
        }
        if (final) citations.push({
            label: "Final conclusion",
            sources: stock.sources.filter(source => final.source_ids.includes(source.id)),
        });
        card.append(grid);

        if (citations.length) {
            const details = node("details", null, "comparison-evidence");
            const uniqueSources = new Set(citations.flatMap(group => group.sources.map(source => source.id)));
            const label = uniqueSources.size ? "Cited evidence (" + uniqueSources.size + ")" : "Cited evidence";
            const summary = node("summary", label);
            summary.setAttribute("aria-label", stock.symbol + " " + label);
            details.append(summary);
            const groups = node("div", null, "comparison-opinion-grid comparison-source-groups");
            groups.dataset.count = citations.length;
            for (const {label, sources} of citations) {
                const group = node("div");
                group.append(node("h4", label));
                if (sources.length) {
                    const links = node("ul");
                    for (const source of sources) {
                        const item = node("li");
                        item.append(linkFor(source));
                        links.append(item);
                    }
                    group.append(links);
                } else {
                    group.append(node("p", "No sources cited.", "meta"));
                }
                groups.append(group);
            }
            details.append(groups);
            card.append(details);
        }
        output.append(card);
    }
}

async function loadComparisons(page = comparisonPage, selectedId = null) {
    const status = el("comparison-status");
    const picker = el("comparison-run");
    try {
        const data = await api("model-comparisons?page=" + page);
        const previous = new Set([...el("comparison-providers").querySelectorAll(":checked")].map(input => input.value));
        el("comparison-providers").replaceChildren(...data.providers.map(provider => {
            const label = node("label", null, "check");
            const input = node("input");
            input.type = "checkbox";
            input.name = "providers";
            input.value = provider.id;
            input.disabled = !provider.configured;
            input.checked = provider.configured && (!comparisonLoaded || previous.has(provider.id));
            label.append(input, document.createTextNode(provider.label + " · " + provider.model +
                (provider.gateway ? " · " + provider.gateway + " free" : "") +
                (provider.configured ? "" : " · Key missing")));
            return label;
        }));
        comparisonLoaded = true;
        comparisonPage = page;
        comparisonRuns = data.runs;
        picker.replaceChildren(...data.runs.map(run => {
            const option = node("option", easternTime.format(new Date(run.time)) + " · " + run.opinions.length + " selected");
            option.value = run.id;
            return option;
        }));
        picker.disabled = !data.runs.length;
        if (selectedId && data.runs.some(run => run.id === selectedId)) picker.value = selectedId;
        el("comparison-pages").hidden = page === 1 && !data.has_next;
        el("comparison-prev").disabled = page === 1;
        el("comparison-next").disabled = !data.has_next;
        el("run-comparison").disabled = !data.providers.some(provider => provider.configured);
        renderComparison(data.runs.find(run => run.id === picker.value));
        return true;
    } catch (error) {
        status.textContent = error.message;
        return false;
    }
}

el("comparison-run").addEventListener("change", event =>
    renderComparison(comparisonRuns.find(run => run.id === event.target.value)));
el("comparison-prev").addEventListener("click", () => void loadComparisons(comparisonPage - 1));
el("comparison-next").addEventListener("click", () => void loadComparisons(comparisonPage + 1));
el("compare-models").addEventListener("submit", async event => {
    event.preventDefault();
    const status = el("comparison-status");
    const providers = new FormData(event.currentTarget).getAll("providers");
    if (!providers.length) {
        status.textContent = "Select at least one configured model.";
        return;
    }
    const button = el("run-comparison");
    button.disabled = true;
    status.textContent = providers.length === 4
        ? "Running four models and preparing the OpenAI final conclusion…"
        : "Collecting shared evidence and running the selected models…";
    try {
        const data = await api("model-comparisons/run", {providers});
        if (await loadComparisons(1, data.id)) {
            void refreshCredit();
            status.textContent = "Comparison saved.";
            if (providers.includes("openai")) reviewPage = 1;
        }
    } catch (error) {
        status.textContent = error.message;
    } finally {
        button.disabled = false;
    }
});

function renderReviewChanges(run) {
    const panel = el("review-changes");
    panel.hidden = !run;
    if (!run) return;
    const changed = run.decisions.filter(item => item.decision_changed);
    const time = easternTime.format(new Date(run.time));
    const description = run.status !== "completed" ? "No completed decisions to compare."
        : changed.length ? changed.length + (changed.length === 1 ? " ticker changed." : " tickers changed.")
        : "No decision changes found for this run.";
    el("review-changes-meta").textContent = time + " · " + description;
    el("review-changes-list").replaceChildren(...changed.map(item => {
        const entry = node("li");
        entry.append(node("strong", item.symbol), document.createTextNode(" · "),
            reviewPill(item.previous_decision), document.createTextNode(" → "), reviewPill(item.decision));
        entry.append(node("p", item.evidence.decision_change?.reason ||
            "This historical run did not record a verified reason for the change.", "meta"));
        return entry;
    }));
}

function openReview(run) {
    renderReviewChanges(run);
    el("review-detail").hidden = false;
    el("review-detail-meta").textContent = easternTime.format(new Date(run.time)) + " · " +
        reviewLabel(run.trigger) + " · " + run.model + " · Saved " + easternTime.format(new Date(run.completed));
    el("review-detail-description").textContent = run.description || "";
    const summary = run.summary;
    if ("cost" in summary) el("review-detail-meta").textContent += " \u00b7 " + openaiCost(summary);
    el("review-metrics").replaceChildren(...[
        ["Tickers reviewed", summary.reviewed_tickers], ["Holdings reviewed", summary.held_tickers],
        ["Buy decisions", summary.buy_tickers], ["Sell decisions", summary.sell_tickers],
        ["Recorded cash", money(summary.cash_usd)],
    ].map(([label, value]) => {
        const tile = node("div");
        tile.append(node("span", label, "meta"), node("strong", value ?? "—"));
        return tile;
    }));
    el("review-decision-table").hidden = !run.decisions.length;
    el("review-decisions-empty").hidden = Boolean(run.decisions.length);
    el("review-decision-rows").replaceChildren(...run.decisions.map(item => {
        const line = node("tr");
        const decision = node("td");
        decision.append(reviewPill(item.decision || item.status));
        if (item.decision_changed) {
            line.classList.add("review-decision-changed");
            decision.append(node("span", "Changed from " + reviewLabel(item.previous_decision), "review-change-label"));
        }
        const reason = node("td", item.description);
        const change = item.evidence.decision_change;
        if (change?.accepted) {
            reason.prepend(node("p", "Why the decision changed · " + change.reason, "review-change-label"));
        } else if (change) {
            reason.append(node("p", "Proposed " + reviewLabel(change.proposed) + " was rejected. " + change.reason, "meta"));
        } else if (item.decision_changed) {
            reason.append(node("p", "This historical run did not record a verified reason for the change.", "meta"));
        }
        const assessment = item.evidence.assessment;
        if (assessment) {
            const confidence = assessment.confidence;
            reason.append(node("p", assessment.comparison + " ? Evidence coverage " +
                confidence.coverage_checks_passed + "/" + Object.keys(confidence.coverage_checks).length, "meta"));
            if (assessment.recommendation_changed) {
                reason.append(node("p", "Previous recommendation: " + assessment.previous_decision +
                    " ? " + easternTime.format(new Date(assessment.previous_review_utc)), "meta"));
            }
            if (assessment.material_inputs.factors) {
                const risk = assessment.material_inputs.risk;
                reason.append(node("p", "Market outlook " + assessment.outlook + " · Score " +
                    (assessment.score == null ? "Unavailable" : reportNumber.format(assessment.score)) +
                    (assessment.previous_score == null ? "" : " · Previous " + reportNumber.format(assessment.previous_score)), "meta"));
                reason.append(intelligenceRows("Factors and portfolio checks", [
                    ...Object.entries(assessment.material_inputs.factors).map(([name, factor]) =>
                        row(name, (factor.score == null ? "Unavailable" : reportNumber.format(factor.score)) + " · " + factor.basis)),
                    ...risk.blocks.map(block => row("Buy constraint", block)),
                    ...assessment.material_inputs.near_events.map(([day, title]) => row("Upcoming risk", day + " · " + title)),
                    row("Position and sector weight",
                        (risk.position_weight == null ? "Unavailable" : percent(100 * risk.position_weight)) + " · " +
                        (risk.sector_weight == null ? "Unavailable" : percent(100 * risk.sector_weight))),
                    row("Saved exit review level", money(risk.saved_exit_review_level)),
                ]));
            }
            const changes = Object.entries(assessment.changed_inputs);
            if (changes.length) {
                const audit = node("details");
                audit.append(node("summary", "Changed inputs"));
                const list = node("ul");
                for (const [field, values] of changes) {
                    list.append(node("li", field.replaceAll("_", " ") + ": " + JSON.stringify(values.before) +
                        " ? " + JSON.stringify(values.after)));
                }
                audit.append(list);
                reason.append(audit);
            }
            if (["buy", "sell"].includes(item.decision) && !assessment.trade_eligible) {
                reason.append(node("p", "Reference signal only. Trade or sizing checks did not pass.", "meta"));
            }
        }
        const sources = item.evidence.cited_sources || [];
        const stories = [...(item.evidence.news || []), ...(item.evidence.company_evidence || [])];
        if (stories.length) {
            const details = node("details");
            details.append(node("summary", "Company evidence (" + stories.length + ")"));
            const links = node("ul");
            stories.forEach(story => {
                const entry = node("li");
                const date = story.published ? easternTime.format(new Date(story.published)) : story.date;
                entry.append(linkFor(story), node("span", " · " + date +
                    (sources.some(source => source.id === story.id) ? " · Cited" : ""), "meta"));
                links.append(entry);
            });
            details.append(links);
            reason.append(details);
        } else {
            reason.append(node("p", item.evidence.news_status === "unavailable" ? "News feed unavailable" : "No headline evidence", "meta"));
        }
        const checks = tradeCheckDetails(item.evidence);
        if (checks) reason.append(checks);
        const price = node("td", money(item.price));
        if (item.evidence.price_time) {
            price.append(node("div", easternTime.format(new Date(item.evidence.price_time)), "meta"),
                node("div", "Alpaca " + item.evidence.price_feed.toUpperCase() +
                    (item.evidence.price_usable ? "" : " · older trade"), "meta"));
        } else if (item.price_date) {
            price.append(node("div", item.price_date + " · daily close" + (item.evidence.price_usable ? "" : " · stale"), "meta"));
        }
        const suggested = item.suggested_shares ?? (item.decision === "sell" ? item.held_shares : null);
        if (item.evidence.sizing_note) reason.append(node("p", item.evidence.sizing_note, "meta"));
        line.append(node("th", item.symbol), decision, node("td", reportNumber.format(item.held_shares)),
            node("td", suggested == null || (assessment?.trade_eligible === false && item.decision !== "sell")
                ? "—" : reportNumber.format(suggested)), price, reason);
        line.firstElementChild.scope = "row";
        return line;
    }));
    el("review-detail-title").focus();
}

async function loadReviews(page = 1) {
    const request = ++reviewRequest;
    const params = new URLSearchParams({...reviewFilters, page});
    const status = el("review-history-status");
    status.textContent = "Loading run history…";
    for (const id of ["review-history-table", "review-pagination", "review-detail", "review-changes"]) el(id).hidden = true;
    try {
        const {runs, has_next} = await api("news-reviews?" + params);
        if (request !== reviewRequest) return;
        reviewPage = page;
        renderReviewChanges(runs[0]);
        el("review-history-rows").replaceChildren(...runs.map(run => {
            const row = node("tr");
            const state = node("td");
            state.append(reviewPill(run.status));
            const details = node("td");
            const button = node("button", "View decisions", "secondary-button");
            button.type = "button";
            button.addEventListener("click", () => openReview(run));
            details.append(button, node("p", run.model, "meta"));
            if ("cost" in run.summary) details.append(node("p", openaiCost(run.summary), "meta"));
            row.append(node("td", easternTime.format(new Date(run.time))), node("td", reviewLabel(run.trigger)),
                state, node("td", run.summary.reviewed_tickers), node("td", run.summary.buy_tickers),
                node("td", run.summary.sell_tickers), details);
            return row;
        }));
        status.textContent = runs.length ? "" : "No runs match these filters.";
        el("review-history-table").hidden = !runs.length;
        el("review-pagination").hidden = page === 1 && !has_next;
        el("review-page").textContent = "Page " + page;
        el("review-previous").disabled = page === 1;
        el("review-next").disabled = !has_next;
    } catch (error) {
        if (request === reviewRequest) status.textContent = error.message;
    }
}

bind("review-filters", data => {
    reviewFilters = Object.fromEntries(Object.entries(data).filter(([, value]) => value.trim()));
    return loadReviews();
});
el("reset-review-filters").addEventListener("click", () => {
    el("review-filters").reset();
    reviewFilters = {};
    void loadReviews();
});
el("review-previous").addEventListener("click", () => void loadReviews(reviewPage - 1));
el("review-next").addEventListener("click", () => void loadReviews(reviewPage + 1));
for (const id of ["run-news-review", "run-extended-review"]) el(id).addEventListener("click", async event => {
    const button = event.currentTarget;
    const feedback = el("review-feedback");
    el("run-news-review").disabled = el("run-extended-review").disabled = true;
    feedback.textContent = "Collecting news and analyzing your stocks…";
    try {
        await api("news-reviews/run" + (button.id === "run-extended-review" ? "?extended=true" : ""), {});
        void refreshCredit();
        feedback.textContent = Object.keys(reviewFilters).length
            ? "Run saved. Clear filters if it is outside your current view."
            : "Run saved. Open its decisions in Run history.";
        await loadReviews();
    } catch (error) {
        feedback.textContent = error.message;
    } finally {
        el("run-news-review").disabled = el("run-extended-review").disabled = false;
    }
});

bind("watch-form", save("watchlist"));
function trendLine(values, label, {miniature = false, dates, formatValue, onPoint} = {}) {
    const canvas = node("canvas", null, miniature ? "quarter-trend" : "ticker-price-trend");
    canvas.width = miniature ? 240 : 680;
    canvas.height = miniature ? 84 : 270;
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", label);
    const context = canvas.getContext("2d");
    const min = Math.min(...values);
    const max = Math.max(...values);
    const tickCount = miniature ? 2 : 4;
    const roughStep = (max - min || Math.max(1, Math.abs(max) * 0.02)) / tickCount;
    const magnitude = 10 ** Math.floor(Math.log10(roughStep));
    const step = ([1, 2, 2.5, 5, 10].find(value => value * magnitude >= roughStep) || 10) * magnitude;
    const low = Math.floor(min / step) * step;
    const high = Math.max(low + step, Math.ceil(max / step) * step);
    const left = miniature ? 53 : 79;
    const right = canvas.width - 14;
    const top = 10;
    const baseline = canvas.height - (miniature ? 22 : 29);
    const y = value => top + (baseline - top) * (high - value) / (high - low);
    const x = index => left + index * (right - left) / Math.max(1, values.length - 1);
    context.font = miniature ? "13px system-ui" : "15px system-ui";
    context.fillStyle = "#506761";
    context.lineWidth = 1;
    context.textAlign = "right";
    context.textBaseline = "middle";
    for (let index = 0; index <= Math.round((high - low) / step); index++) {
        const value = low + index * step;
        const at = y(value);
        context.strokeStyle = "#d9e4df";
        context.beginPath();
        context.moveTo(left, at);
        context.lineTo(right, at);
        context.stroke();
        context.fillText(formatValue(value), left - 5, at);
    }
    context.strokeStyle = "#82968d";
    context.beginPath();
    context.moveTo(left, top);
    context.lineTo(left, baseline);
    context.lineTo(right, baseline);
    context.stroke();
    const last = dates.length - 1;
    const ticks = [...new Set(Array.from({length: miniature ? 3 : 5}, (_, i) =>
        Math.round(i * last / (miniature ? 2 : 4))))];
    for (const index of ticks) {
        context.textAlign = index === 0 ? "left" : index === last ? "right" : "center";
        context.fillText(dates[index], x(index), baseline + (miniature ? 11 : 15));
    }
    context.strokeStyle = values.at(-1) >= values[0] ? "#277356" : "#ad473b";
    context.lineWidth = miniature ? 3 : 2.5;
    context.beginPath();
    values.forEach((value, index) => {
        if (index === 0) context.moveTo(x(index), y(value));
        else context.lineTo(x(index), y(value));
    });
    context.stroke();
    context.fillStyle = context.strokeStyle;
    context.beginPath();
    context.arc(x(values.length - 1), y(values.at(-1)), 3, 0, 2 * Math.PI);
    context.fill();
    if (onPoint) {
        canvas.addEventListener("pointermove", event => {
            const bounds = canvas.getBoundingClientRect();
            const position = (event.clientX - bounds.left) * canvas.width / bounds.width;
            const index = Math.round((position - left) * last / (right - left));
            onPoint(Math.max(0, Math.min(last, index)));
        });
    }
    return canvas;
}

function changeBadge(value) {
    const label = value > 0 ? "▲ +" : value < 0 ? "▼ " : "";
    return node("strong", label + percent(value), value > 0 ? "portfolio-gain" : value < 0 ? "portfolio-loss" : "");
}

const tickerDialog = el("ticker-details");
const detailDate = new Intl.DateTimeFormat("en-US", {timeZone: "America/New_York",
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short"});
const chartTime = new Intl.DateTimeFormat("en-US", {timeZone: "America/New_York", hour: "numeric", minute: "2-digit"});
const chartDate = new Intl.DateTimeFormat("en-US", {timeZone: "America/New_York", month: "short", day: "numeric"});
const chartYearDate = new Intl.DateTimeFormat("en-US", {timeZone: "UTC", month: "short", year: "2-digit"});
let detailSymbol;
let trendRequest = 0;

async function loadTickerTrend(period) {
    const request = ++trendRequest;
    const status = el("ticker-details-status");
    const chart = el("ticker-details-chart");
    for (const button of el("ticker-details-periods").querySelectorAll("button")) {
        button.setAttribute("aria-pressed", String(button.dataset.period === period));
    }
    status.textContent = "Loading price history…";
    chart.replaceChildren();
    try {
        const result = await api("watchlist/trend/" + encodeURIComponent(detailSymbol) +
            "?" + new URLSearchParams({period}));
        if (request !== trendRequest || !tickerDialog.open) return;
        if (!result.points.length) {
            status.textContent = "No completed price bars are available for this period.";
            return;
        }
        const first = result.points[0];
        const last = result.points.at(-1);
        const formatTime = value => value.includes("T") ? detailDate.format(new Date(value)) : value;
        const returnText = result.change_pct == null ? "" : " · " + percent(result.change_pct) + " over this range";
        status.textContent = result.source + " · " + result.interval;
        if (result.change_pct != null) status.append(document.createTextNode(" · "), changeBadge(result.change_pct));
        const dateLabel = value => {
            if (period === "day") return chartTime.format(new Date(value));
            if (period === "week") return chartDate.format(new Date(value)) + " " + chartTime.format(new Date(value));
            if (period === "year") return chartYearDate.format(new Date(value));
            return value.slice(5).replace("-", "/");
        };
        const point = node("p", null, "meta");
        const showPoint = index => {
            const selected = result.points[index];
            point.textContent = formatTime(selected.time) + " · " + money(selected.price);
        };
        showPoint(result.points.length - 1);
        chart.append(trendLine(result.points.map(point => point.price),
            "Price trend from " + money(first.price) + " to " + money(last.price) + returnText,
            {dates: result.points.map(point => dateLabel(point.time)), formatValue: money, onPoint: showPoint}), point);
    } catch (error) {
        if (request === trendRequest && tickerDialog.open) status.textContent = error.message;
    }
}

function openTickerDetails(symbol, item) {
    detailSymbol = symbol;
    el("ticker-details-title").textContent = item ? symbol + " · " + item.name : symbol;
    const evidence = el("ticker-details-evidence");
    evidence.replaceChildren();
    if (item) {
        evidence.append(node("p", "Screen evidence · 20 sessions " + percent(item.return_20_pct) +
            " vs. SPY " + percent(item.benchmark_20_pct) + " · 63 sessions " + percent(item.return_63_pct) +
            " · Volatility " + percent(item.volatility_20_pct) + " · Drawdown " + percent(item.drawdown_63_pct) +
            " · Avg. daily dollar volume " + money(item.average_dollar_volume), "meta"));
        if (item.filing) evidence.append(linkFor(item.filing), document.createTextNode(" · " + item.filing.date));
    }
    tickerDialog.showModal();
    void loadTickerTrend("month");
}

for (const button of el("ticker-details-periods").querySelectorAll("button")) {
    button.addEventListener("click", () => void loadTickerTrend(button.dataset.period));
}
el("ticker-details-analyze").addEventListener("click", async () => {
    tickerDialog.close();
    try { await openAnalysis(detailSymbol); }
    catch (error) { notice(error.message, true); }
});

async function loadWatchSuggestions() {
    const button = el("load-watch-suggestions");
    if (button.disabled) return;
    const status = el("watch-suggestions-status");
    const container = el("watch-suggestions");
    button.disabled = true;
    status.textContent = "Screening companies…";
    container.replaceChildren();
    try {
        const result = await api("watchlist/suggestions");
        status.textContent = result.candidates.length
            ? result.source + " daily bars through " + result.as_of + " · " + result.covered + "/" + result.screened + " companies with complete history"
            : result.message;
        const existing = new Set([...(workspace.state.watchlist || []), ...Object.keys(workspace.state.holdings || {})]);
        for (const item of result.candidates.filter(candidate => !existing.has(candidate.symbol))) {
            const card = node("div", null, "row suggestion-row");
            const info = node("div");
            info.append(node("strong", item.symbol + " · " + money(item.price)),
                node("p", item.name, "meta"), node("p",
                item.price_time ? easternTime.format(new Date(item.price_time)) + " · Alpaca " + item.price_feed.toUpperCase()
                    : "Daily close · " + result.as_of, "meta"));
            info.append(node("p", "Beat SPY by " + item.relative_20_points.toFixed(1) +
                " points over 20 sessions with a " + percent(item.drawdown_63_pct) + " quarter drawdown.", "meta"));
            card.dataset.symbol = item.symbol;
            const trend = node("div");
            const quarter = node("div", "Quarter ", "meta");
            quarter.append(changeBadge(item.return_63_pct));
            trend.append(quarter,
                trendLine([0, ...item.quarter_trend], "Quarter return " + percent(item.return_63_pct), {
                    miniature: true, dates: item.quarter_trend_dates.map(value => value.slice(5).replace("-", "/")),
                    formatValue: value => value.toFixed(1).replace(/\.0$/, "") + "%",
                }));
            const actions = node("div", null, "suggestion-actions");
            actions.append(action("Details", () => openTickerDetails(item.symbol, item)),
                action("Add", async () => {
                    await api("watchlist", {symbol: item.symbol});
                    card.remove();
                    notice(item.symbol + " added to your watchlist.");
                    await refresh();
                }));
            actions.lastElementChild.setAttribute("aria-label", "Add " + item.symbol + " to Watchlist");
            card.append(info, trend, actions);
            container.append(card);
        }
    } catch (error) {
        status.textContent = error.message;
    } finally {
        button.disabled = false;
    }
}
el("load-watch-suggestions").addEventListener("click", loadWatchSuggestions);
el("cancel-holding-edit").addEventListener("click", () => setHoldingEditor());
bind("holding-form", async data => {
    if (!(data.shares > 0)) throw Error("Enter positive shares. Use Delete to remove a holding.");
    const edit = editingHolding;
    await api("holdings", {...data, ...(edit
        ? {original_symbol: edit.symbol, original_updated_at: edit.updated_at}
        : {create_only: true})});
    if (editingHolding === edit) setHoldingEditor();
    notice(edit ? "Holding updated." : "Holding added.");
    await refresh();
}, ["shares", "cost"]);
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
        node("p", openaiCost(result), "meta"),
        ...references.map(source => { const line = node("p"); line.append(linkFor(source)); return line; }));
});

function securityTable(labels, rows) {
    const wrapper = node("div", null, "table-wrap");
    const table = node("table", null, "report-table");
    const heading = table.createTHead().insertRow();
    for (const label of labels) {
        const th = node("th", label);
        th.scope = "col";
        heading.append(th);
    }
    const body = table.createTBody();
    for (const values of rows) {
        const row = body.insertRow();
        for (const value of values) {
            const cell = row.insertCell();
            if (value instanceof Node) cell.append(value);
            else cell.textContent = value;
        }
    }
    wrapper.append(table);
    return wrapper;
}

async function showUserPortfolio(user) {
    const result = await api("admin/users/" + user.id + "/portfolio");
    el("admin-portfolio").hidden = false;
    el("admin-portfolio-title").textContent = user.username + " · Portfolio";
    el("admin-portfolio-rows").replaceChildren(
        node("p", "Recorded cash · " + money(result.cash), "meta"),
        result.rows.length ? securityTable(["Ticker", "Shares", "Average cost", "Value", "Unrealized P/L"],
            result.rows.map(item => [item.symbol, item.shares, money(item.cost), money(item.value), money(item.pnl)]))
            : node("p", "No holdings recorded.", "meta"),
    );
    el("admin-portfolio-title").focus();
}

async function loadUsers() {
    const users = await api("admin/users");
    el("admin-users").replaceChildren(securityTable(["User", "Email", "Role", "Status", "Sessions", "Actions"],
        users.map(user => {
            const buttons = node("div", null, "holding-actions");
            buttons.append(action("View portfolio", () => showUserPortfolio(user)));
            if (user.id !== workspace.user.id) {
                const change = body => async () => {
                    await api("admin/users/" + user.id + "/security", body);
                    await loadUsers();
                };
                buttons.append(action(user.enabled ? "Disable" : "Enable", change({enabled: !user.enabled})),
                    action("Revoke sessions", change({revoke_sessions: true})));
            }
            return [user.username, user.email, user.admin ? "Admin" : "User",
                user.enabled ? (user.verified ? "Verified" : "Email pending") : "Disabled", user.sessions, buttons];
        })));
}

el("sign-out").addEventListener("click", async () => {
    try {
        await api("auth/logout", {});
        window.location.replace("/login");
    } catch (error) {
        notice(error.message, true);
    }
});

for (const button of document.querySelectorAll("nav button[data-tab]")) {
    button.addEventListener("click", async () => {
        show(button.dataset.tab);
        notice("");
        if (button.dataset.tab === "today") void refreshNews();
        if (button.dataset.tab === "news-reviews") void loadReviews(reviewPage);
        if (button.dataset.tab === "model-comparison") void loadComparisons();
        try {
            await refresh();
            if (["news-reviews", "model-comparison"].includes(button.dataset.tab)) void refreshCredit();
            if (button.dataset.tab === "today") void loadWatchSuggestions();
            if (button.dataset.tab === "security") await loadUsers();
        } catch (error) { notice(error.message, true); }
    });
}
show("today");
el("refresh-news").addEventListener("click", refreshNews);
void refreshNews();
setInterval(() => {
    if (!document.hidden && !el("today").hidden) void refreshNews();
}, 60_000);
refresh().then(loadWatchSuggestions).catch(error => notice(error.message, true));
