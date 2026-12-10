# Financial Advisor

A web application for reviewing U.S. stock decisions and tracking manually entered brokerage holdings. Verified users have separate portfolios and review histories. The browser UI, API, in-app rule monitor and shared notebook analysis run from one codebase. Azure SQL is required for application persistence in both demo and connected mode.

## What is included

- Watchlist, stock price chart, daily move alongside SPY, volume, moving averages, and source-linked news, earnings and quarterly results when covered by the provider.
- Short-term and long-term plans with thesis, invalidation notes, price thresholds, earnings condition, and review date.
- My Portfolio tracks ticker, fractional shares, average cost and optional cash. The screen separates position update times from market-data dates. Position value, unrealized gain/loss and concentration are based on tracked positions.
- A scenario calculator, separate simulated share balances, and a decision journal with saved plan checks and supporting evidence snapshots.
- A seven-day trading review, long-term plan review with due dates and position concentration, and in-app alerts based on connected daily closes.
- Optional OpenAI explanations and a Jupyter walkthrough that uses the same calculation code.

The app uses a browser frontend served by FastAPI and stores data in dedicated Azure SQL tables via ODBC Driver 18 and pyodbc. Holdings, cash, watchlist tickers, plans, paper positions, journal entries, and alerts have separate tables. Journal evidence and historical plan snapshots are kept as JSON on the associated entry. The app uses an optimistic revision check to keep related edits atomic across tables.

## 1. Prerequisites

Install Python 3.12, [Microsoft ODBC Driver 18](https://learn.microsoft.com/en-us/sql/connect/odbc/download-odbc-driver-for-sql-server), and a SQL client such as SSMS or VS Code with the MSSQL extension. On Windows, use the same architecture for Python and the ODBC driver. For cloud deployment, you need access to an Azure subscription, Azure CLI, and permission to create or configure Azure SQL Database, Container Registry, and Linux App Service. The cloud build uses ACR; it can build the image without local Docker. Azure resources and API calls can incur charges.

## 2. Prepare Azure SQL

1. Use an existing Azure SQL Database or create one from **Azure SQL → SQL databases → Create**. Record the logical server name and database name. For a new database, select a tier and region appropriate for the expected usage and cost.
2. On the logical server, open **Networking**. For a public-endpoint setup, enable selected networks and add your current public client IP as a firewall rule. If the server uses a private endpoint, connect through its approved network and DNS path instead.
3. Stop any app instances before upgrading existing storage. With the administrator connection configured, run `python -m sql.migrate_workspace` once from the project directory. It creates the normalized tables, copies existing data in one transaction, verifies the copied rows, and marks the migration complete. It can also initialize a new database. The original table is retained for verification.
4. In the same database, create a dedicated local-development user and grant access with the templates in `sql/02_app_permissions.sql`. Substitute a strong generated password before execution. SQL password authentication requires a server configuration that permits it.

```sql
CREATE USER [financial_advisor_app] WITH PASSWORD = 'REPLACE_WITH_GENERATED_PASSWORD';
```

If the user already exists, run only the grant. On an Entra-only server, use an Entra user with the same table grants. On Windows, an ODBC connection using `Authentication=ActiveDirectoryInteractive;UID=your-user@your-domain` can prompt for sign-in. Use a different database or test workspace for experiments if you want to keep your real journal separate.

## 3. Run locally on Windows

From PowerShell, change to the extracted project folder containing this guide:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Open `.env` in a local editor. Use the actual names and credentials. Enclose passwords containing ODBC delimiters in braces and follow ODBC escaping rules. Keep the outer dotenv quotes around the full connection string.

```dotenv
AZURE_SQL_CONNECTION_STRING="Driver={ODBC Driver 18 for SQL Server};Server=tcp:YOUR_SERVER.database.windows.net,1433;Database=YOUR_DATABASE;UID=financial_advisor_app;PWD={YOUR_DB_PASSWORD};Encrypt=yes;TrustServerCertificate=no;Connection Timeout=10;"
SMTP_USERNAME=
SMTP_APP_PASSWORD=
MARKET_MODE=connected
MARKET_PROVIDER=alpaca
ALPACA_API_KEY=PKCTXMDRIG7UTUCNFTB7RW2CAW
ALPACA_API_SECRET=Hbn98wk3JWUFBS4coHV3MrjBFj9DLJrHWwk2sCxLQAch
ALPACA_DATA_FEED=iex
SEC_USER_AGENT=Financial Advisor faheem2023@ahmad@gmail.com
NEWS_PROVIDER=none
EARNINGS_PROVIDER=none
OPENAI_API_KEY=
OPENAI_MODEL=gpt-4o-mini
FMP_API_KEY=
ALERT_INTERVAL_SECONDS=900
```

After preparing the workspace schema and news review tables, run `python -m sql.migrate_users` with `BOOTSTRAP_ADMIN_EMAIL`, `BOOTSTRAP_ADMIN_LAST_NAME`, and `BOOTSTRAP_ADMIN_PHONE` set in the shell. The migration retains the original rows and copies them to the `faheem` administrator. The temporary password is written to `.venv/faheem-local-login.txt`. The administrator verifies the email and changes that password before opening the workspace.

For Gmail delivery, set `SMTP_USERNAME` and `SMTP_APP_PASSWORD` in the local environment. Users activate their registered accounts by entering an emailed code. Administrators can view portfolios and manage account access from **Users & Security**.

Test and start:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -c "from dotenv import load_dotenv; load_dotenv(); from advisor.store import read; read(); print('Azure SQL workspace is readable')"
.\.venv\Scripts\python.exe -m uvicorn advisor.main:app --host 127.0.0.1 --port 8000
```

On macOS or Linux use `python3.12 -m venv .venv`, `cp .env.example .env`, and replace the executable in the test and launch commands with `./.venv/bin/python`. Install Driver 18 for your OS before testing the connection.

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) and sign in with the app username and password, which are separate from your Azure SQL credentials. Open **My Portfolio**, enter 3 shares of GOOGL at a sample cost of $180 and 3 shares of MU at $100. The portfolio shows fictional marks in demo mode. Reopen the app after a restart and verify the figures you entered are still present. Under the scenario calculator, enter 3 shares, a reference price of $90, and a scenario of $81. The result should be a $27 decrease. Under **Journal & Practice** record a paper buy and verify the actual share counts have stayed at 3.

For your own account, use the exact ticker, fractional or whole share count, and average cost shown in your brokerage. Use **Edit** to change the ticker or values on an existing row, and **Delete** to remove a position. Cash is optional and blank clears it. Portfolio P/L is an estimate using the average cost supplied and excludes dividends, fees, realized results and tax-lot details. Brokerage sync, statement imports, and order execution are outside this version.

## 4. Enable the optional services

- **Alpaca + SEC EDGAR:** Set `MARKET_MODE=connected`, `MARKET_PROVIDER=alpaca`, `ALPACA_API_KEY`, and `ALPACA_API_SECRET`, then restart. The default `ALPACA_DATA_FEED=iex` uses IEX prices and volume. Set `ALPACA_DATA_FEED=sip` if your account supports that feed. The app requests split-adjusted daily bars through the previous UTC date. See the [Alpaca historical bars reference](https://docs.alpaca.markets/us/reference/stockbarsingle-1).
- **SEC EDGAR:** In Alpaca mode, set `SEC_USER_AGENT="Financial Advisor your-email@example.com"` using your contact email. EDGAR requires no API key. The app links recent filings and shows USD revenue, net income, and operating income where standard US GAAP tags are available for the reported period. See the [SEC EDGAR APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) and [SEC access guidelines](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data).
- **Optional news and earnings:** In Alpaca mode, set `NEWS_PROVIDER=fmp` and/or `EARNINGS_PROVIDER=fmp` with an entitled `FMP_API_KEY` to add either feed. Each defaults to `none`. Unavailable evidence feeds appear as coverage gaps. The earnings rule uses reported earnings from the calendar feed when available.
- **Today news:** With Alpaca credentials configured, Today shows general financial headlines and a separate feed matched to tickers with positive shares in My Portfolio. Only the ticker symbols are sent to Alpaca for matching. Both tables refresh every minute while Today is visible. [Alpaca News API](https://docs.alpaca.markets/us/reference/news-3)
- **Scheduled news reviews** follow the Alpaca exchange calendar with `NEWS_REVIEW_ENABLED=true`. The default runs at market open, every hour from the open, and at market close, all in Eastern Time. Exchange holidays are skipped and early closes use the session's published close. Set `NEWS_REVIEW_INTERVAL_MINUTES` to change the intraday cadence. Manual reviews remain available at any time. Apply the user-account migration in section 2 and grant access to `dbo.UserNewsReviewRun` and `dbo.UserNewsReviewDecision`.
- **Recommendation rules** use the latest eligible reference trade. For a held ticker, meeting the saved exit-review threshold yields Sell. Buy requires 20 daily bars, company evidence, positive five-session performance that matches or exceeds SPY, at least 2:1 reward to planned downside, compliance with the saved entry ceiling, and no tracked earnings or economic release on the reference trade date or the next calendar day. A failed entry check yields Hold when the required evidence is available. Missing core entry inputs yield Insufficient evidence. News is deduplicated by normalized headline and URL and contributes to company evidence availability. The policy assigns no sentiment score to headlines.
- **Sizing and data quality** are shown with the review. Buy sizing uses remaining recorded cash in ticker order, with an optional `NEWS_REVIEW_MAX_TRADE_LOSS_USD` cap. Sell sizing uses the held quantity. The page displays quantities only for trades within 30 minutes from a feed other than delayed SIP. An older trade can keep the same reference recommendation with its age and coverage gaps displayed. Confidence reports the number of objective coverage checks passed. The app places no orders.
- **FMP:** Set `MARKET_MODE=connected`, `MARKET_PROVIDER=fmp`, and `FMP_API_KEY` to use FMP for daily prices, news, earnings, and quarterly financials. See the [FMP quickstart](https://site.financialmodelingprep.com/developer/docs/quickstart) for endpoint access.
- **Demo mode:** Set `MARKET_MODE=demo` for sample prices and evidence for GOOG, GOOGL, MU, MSFT and SPY. Connected mode uses a four-calendar-day stale check and monitors daily closes.
- **OpenAI:** Set `OPENAI_API_KEY` and a chat model with JSON-mode support available to your project in `OPENAI_MODEL`. Restart and try **Ask the Analyst**. The request sends the selected stock evidence, selected plan and that ticker's tracked holding to OpenAI. Use sample holdings or leave the feature disabled if you prefer to avoid sharing those inputs. No key is rendered to the browser.
- **Monitoring:** Save a plan with **Monitor configured rules** selected and a threshold. Connected mode polls on startup and then every `ALERT_INTERVAL_SECONDS` while running. Alerts remain available in **Today** and duplicates for the same rule and data date are suppressed. Refresh the Today tab to see new entries. A met entry rule does not imply an independent earnings rule was met. The UI supports rule review, and no broker orders are sent.

### Reliability and intelligence gap analysis

| Area | Existing behavior at review | Required extension and affected components |
| --- | --- | --- |
| Architecture and recommendations | FastAPI serves the browser from the same process. Azure SQL isolates accounts, plans, journals and review history. Startup jobs monitor saved rules and optionally run hourly news reviews. `rules-v1` replaced repeated LLM decisions with price, risk, catalyst and relative-performance checks. Ask the Analyst sends evidence to OpenAI for explanation. | Preserve the decision audit and use validated market inputs. The old daily feed cached close and volume in memory only. Missing bars or changing feed coverage could change even a deterministic assessment. |
| Market history and technicals | Alpaca was the default. FMP remained optional. Legacy analysis kept up to 252 closes and a few rolling statistics. | Add provider-backed OHLCV storage and backfill, regular-session validation, retries, corporate-action adjustment handling and versioned Python indicators. |
| Fundamentals and earnings | EDGAR provided a small selection of filings and USD facts. Optional FMP provided earnings. | Expand point-in-time company facts and valuations, add optional consensus providers and present earnings risk separately. |
| Market, sector and peers | SPY and a SIC-based sector rule supplied a five-session comparison. | Store configurable relationships and compute aligned return, beta, correlation and peer valuations. |
| Macro | Major BLS dates were available. | Add FRED observations, vintage metadata and release calendars. |
| Ownership, options and industry | Limited SEC filing links. No options chain or industry dataset framework. | Add dated public disclosures, optional options data and configurable industry evidence with explicit coverage gaps. |
| News | Alpaca supplied ticker-tagged headlines. Reviews deduplicated by headline and URL and used company evidence availability. | Capture structured event categories, timing and provenance. Preserve uncertain or unknown classifications explicitly. |

### Compare model opinions

Apply [08_model_comparisons.sql](sql/08_model_comparisons.sql) and the matching runtime grants in [02_app_permissions.sql](sql/02_app_permissions.sql). The migration adds two tables and preserves all existing reviews.

Put the keys in the project's local `.env` file, using [.env.example](.env.example) for the variable names. In Azure App Service, set the same names in **Environment variables**, or use existing Key Vault references. Restart after changing server-side settings.

| Provider | Key variable | Optional model setting and default |
| --- | --- | --- |
| OpenAI | `OPENAI_API_KEY` | `NEWS_REVIEW_OPENAI_MODEL`, then `OPENAI_MODEL`, then `gpt-4o-mini` |
| Gemini | `GEMINI_API_KEY` | `GEMINI_MODEL=gemini-3.1-flash-lite` |
| NVIDIA Nemotron 3.5 Super VL via OpenRouter | `OPENROUTER_API_KEY` | `nvidia/nemotron-3.5-super-vl:free` |
| Meta Muse Ember 1.1 via OpenRouter | `OPENROUTER_API_KEY` | `meta/muse-ember-1.1:free` |

In **Model Comparison**, select one or more providers. Each selected provider receives the same public evidence for the workspace ticker set. Cash, share counts, cost basis and private plan details stay on the server. Saved results show each model's opinion, rationale and cited sources. Provider failures and quota limits appear in the affected columns. The app does not retry model requests automatically.

**News Reviews** shows OpenAI opinions only. An OpenAI result from a comparison appears there as part of the same save. The original **Run OpenAI analysis** button uses the same path, and either page reuses successful opinions for unchanged evidence and the same configured model. Scheduled OpenAI calls are opt-in through `NEWS_REVIEW_OPENAI_SCHEDULED=true` alongside `NEWS_REVIEW_ENABLED=true`. The existing deterministic and hybrid review data remain available for backtests.

When a scheduled OpenAI review changes a ticker's decision from its previous completed OpenAI review, Financial Advisor sends one email listing all changed tickers to the account's verified email address. First decisions, failed reviews, and manual runs send no notification. Delivery uses the same SMTP settings as account verification.

Gemini's Flash-Lite API has a free tier subject to project limits. Both OpenRouter models share the same key and use rate-limited free endpoints. OpenAI API access follows the billing and credits on its API project. [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing) · [OpenRouter free models](https://openrouter.ai/collections/free-models/)

### Backtest recorded reviews

Run `python -m advisor.backtest --user-id 123 --prices closes.csv --policy hybrid-v1 --strategy short --symbol MU --start 2026-01-01 --benchmark SPY --cost-bps 10 --save`. Supply complete, consistently adjusted daily closes with the columns `symbol,date,close` and dates in `YYYY-MM-DD` format. Include the benchmark in the same file. Repeat `--symbol` for a ticker set. Specify `--end` for an exclusive UTC bound and repeat `--horizon` to override the default 5, 20 and 60 sessions. Omit `--save` for a read-only replay. Saved reports appear under **Reviews**.

The replay enters on the first close dated after the review's UTC completion date and exits after the chosen number of trading sessions. It excludes overlapping directional windows in each ticker, uses gross price direction for accuracy and false signals, applies symmetric fees and slippage to simulated Buy trades, and measures benchmark excess over matched entry and exit sessions. Drawdown uses daily closing marks. Hold and Insufficient evidence count toward stability and coverage. Sell measures the subsequent loss avoided by reducing exposure. The portfolio curve gives each ticker equal starting capital, with unused capital held in cash. The Buy-and-hold and SMA20 references use the same available price range.

Use `--evaluation-window-months` to report chronological windows whose outcomes end within the corresponding window. Use `--config-json` to rerun the directional scoring on saved hybrid snapshots with different weights, thresholds or minimum coverage, and `--disable-factor` to test a coverage change. The replay keeps the original lookback, portfolio checks and evidence. It requires connected reviews, suitable price coverage and observable outcomes. No predictive model or performance estimate has been validated.

### Enable market intelligence

1. Install the current requirements and apply [06_market_intelligence.sql](sql/06_market_intelligence.sql) followed by [07_decision_strategy.sql](sql/07_decision_strategy.sql) in the existing Azure SQL database. Both scripts are additive and rerunnable. Keep the current app revision available for rollback.
2. Apply the market-intelligence grants in [02_app_permissions.sql](sql/02_app_permissions.sql) to the existing app principal. Configure mappings, research and strategy versions through the administrator database principal.
3. Set `INTELLIGENCE_ENABLED=true` in connected mode. Under **Analyze**, choose an interval and load **Market intelligence**. On a first read, the service fetches a backfill. Enable `HISTORY_INGEST_ENABLED` for periodic prefetch of watched or held tickers and configured comparators. Set the intervals and cadence using the environment template.
4. For scheduled hybrid reviews, set `NEWS_REVIEW_STRATEGY=short`, `medium`, or `long`. Leaving the strategy empty keeps the existing rules policy. Use saved backtest reports to evaluate these policies. The News Reviews page displays OpenAI opinions.
5. Use the same Docker image and Azure App Service deployment path documented below. Add configured keys to App Service environment settings or existing Key Vault references. Restart the app after changing settings. Deploying the prior image or disabling the new settings preserves the SQL records for later inspection.

#### Data providers and calculation methods

| Integration | Settings and behavior |
| --- | --- |
| Alpaca | Use the configured stock feed with explicit split and dividend adjustments. Daily coverage defaults to about five years, hourly to 92 days, 15-minute to 30 days and one-minute to five days. SQL keys isolate provider, feed, adjustment and timeframe. The exchange calendar supplies holidays and early closes. Intraday history includes only bars contained in the regular session. An hourly bar straddling the session open is excluded. Daily bars are provider aggregates. Corporate-action changes and adjusted overlap revisions trigger a refresh of the selected window. [Bars](https://docs.alpaca.markets/us/reference/stockbars) · [Calendar](https://docs.alpaca.markets/us/reference/legacycalendar) · [Corporate actions](https://docs.alpaca.markets/us/reference/corporateactions-1) |
| Technical analysis | The Python engine uses SMA-seeded EMA, Wilder smoothing for RSI, ATR and ADX, a 14-bar stochastic with three-value smoothing, and 20-bar Bollinger Bands with two population standard deviations. Support and resistance use the preceding 20 lows and highs. VWAP uses volume-weighted provider bar VWAPs for available intraday bars. Returns use closes, with 252 sessions as the approximate trading year. Beta, correlation and residual moves use aligned stock and comparator dates. Snapshots record indicator version and input hash. |
| SEC EDGAR | Set `SEC_USER_AGENT`. Company Facts normalizes common USD US-GAAP tags with filing provenance. Some quarterly cash-flow values are derived from fiscal year-to-date differences. Foreign and issuer-specific tags can leave gaps. Filing links identify candidate guidance documents. Form 4 separates transaction date, filing date and publication timestamp. 13D/G links provide disclosure evidence. [EDGAR APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) |
| FRED and ALFRED | Set `FRED_API_KEY` to record economic observations, as-of dates, real-time interval fields and an upcoming release calendar. For a historical vintage call `advisor.macro.refresh(as_of, observation_start, False)` with Python date values and configured credentials. Use the vintage date for point-in-time analysis and the release calendar for dated events. Day-level vintage data has no intraday publication precision. [Observations and vintages](https://fred.stlouisfed.org/docs/api/fred/series_observations.html) · [Releases](https://fred.stlouisfed.org/docs/api/fred/) |
| Earnings and consensus | Configure `ALPHA_VANTAGE_API_KEY` or `FINNHUB_API_KEY` only for authorized use. The integrations return provider-specific gaps for denied or unavailable endpoints. Earnings surprises use actual minus expected divided by the absolute estimate. Earnings reactions use the provider session hint where available. Finnhub ownership is a delayed disclosure view. FMP remains optional in the legacy routes. [Alpha Vantage](https://www.alphavantage.co/documentation/) · [Finnhub API](https://finnhub.io/docs/api) |
| FINRA and options | Enable FINRA daily short-sale volume explicitly. Its reported volume has a different meaning from outstanding short interest. Set `ALPACA_OPTIONS_FEED` to `indicative` or the subscribed `opra` feed. Options show paired at-the-money implied volatility, straddle midpoint as a percentage of spot, approximate strike-based skew, expiry and quote timestamps. Enable `ALPACA_OPTIONS_ACTIVITY_ENABLED` to sample up to 100 nearby contracts for dated put/call ratios and volume outliers, subject to provider coverage. [FINRA dataset](https://developer.finra.org/catalog) · [Alpaca option chain](https://docs.alpaca.markets/us/reference/optionchain) · [Option contracts](https://docs.alpaca.markets/us/reference/get-options-contracts) |
| Yahoo | The supplied chart endpoint has no verified automation authorization for this application. An authorized provider can implement the history interface when documentation and permissions are available. [Yahoo API terms](https://legal.yahoo.com/us/en/yahoo/terms/product-atos/apitnc/index.html) |
| News and optional retrieval | Alpaca ticker tags retain their provenance. Normalized headlines and canonical URLs deduplicate obvious repeats. Unverified items remain uncertain and unscored. Populate industry criteria and authorized research excerpts from approved sources. Enable `RESEARCH_RETRIEVAL_ENABLED` to retrieve a bounded set of published excerpts for **Ask the Analyst**. The existing explanation prompt treats passages as untrusted data and validates source IDs. |

#### Strategy scoring and audit

`hybrid-v1` stores factor inputs and observations, the versioned strategy configuration, portfolio inputs, evidence coverage, previous recommendation and score, changed fields and new rationale in the existing review history. The material hash ignores execution time. Event windows and evidence expiration can change the assessed inputs when relevant. The engine assigns a direction first and applies portfolio controls separately. Ask the Analyst has a versioned explanation prompt and never writes the recommendation.

| Factor | Initial weight | Score and coverage basis |
| --- | ---: | --- |
| Technical | 25 | Close distance from the strategy SMA, divided by 10 percentage points and clipped to −1 to +1. |
| Fundamental | 15 | Latest reported quarterly revenue growth, divided by 20 percentage points and clipped. |
| Sector relative strength | 15 | Mean configured sector excess return over the strategy lookback, divided by 10 percentage points and clipped. |
| Company catalysts | 15 | Mean signed impact of distinct confirmed events in the last seven days. Current headline-only events remain unscored. |
| Earnings | 10 | Latest available EPS surprise, divided by 20 percentage points and clipped. |
| Macro | 10 | (20 − VIX) / 15, clipped. The score represents the selected risk regime. |
| Options | 5 | Supplementary evidence. This policy assigns no directional score. |
| Portfolio | 5 | Separate suitability and risk overrides. The directional average excludes this weight. |

Strategies use 20, 60 or 252-session lookbacks. Short is intended for a one-to-three-month holding period. Available directional weights are normalized and need at least 50% of configured directional weight by default. Initial Buy and Sell thresholds are +0.30 and −0.30. The strategy can override an entry at 20% position concentration, 40% sector concentration, unavailable buying power, a saved risk constraint or an imminent event. Directional scores and coverage are descriptive metrics. No probability model has been validated.

#### Verification and remaining coverage

- Live checks compared the November 28 SPCX reviews at 10 and 11 p.m. Eastern. Both had $133.17, matching holdings and cash, and the same normalized news. Only the recorded news slot flags and model citations differed. The complete legacy prompt was unavailable.
- The local suite passed 20 tests. It covers the existing workspace, hourly stability, deduplication, exchange-calendar handling, provider pagination and rate limits, formula reference values, EDGAR as-of filtering, risk overrides and replay. JavaScript syntax and the local HTTP smoke checks also passed.
- Live checks returned Alpaca exchange sessions and adjusted MU bars, and SEC Company Facts for MU. Azure SQL accepted both migrations twice in a rolled-back transaction. A separate rollback-only test read back 10 stored MU bars identically and verified that two writes created one indicator snapshot.
- Provider account entitlements for configured consensus, FRED and options still need validation when credentials are available. Structured guidance extraction, reliable cross-publisher event matching and calibrated event impact, comprehensive issuer-level 13F matching, settlement short interest, days to cover, realized brokerage P&L, and portfolio walk-forward validation with changing holdings remain open. Research retrieval supports curated authorized excerpts. Provider health reports HTTP attempts in the new clients, with vendor billing outside these counts.

## 5. Run the notebook

From PowerShell in the application folder:

```powershell
.\.venv\Scripts\python.exe -m pip install jupyterlab
.\.venv\Scripts\python.exe -m jupyter lab
```

Open `agent.ipynb`, select the project environment if prompted, and run all cells. The default notebook uses sample data and does not write to Azure SQL. Enable each connection switch only after configuring the relevant key. Keep the notebook beside the `advisor` package, as packaged.

## 6. Deploy to Linux Azure App Service

This walkthrough uses a private Azure Container Registry, an App Service system-assigned identity for registry pulls and SQL access, and account sign-in over HTTPS. App Service and SQL may be in different resource groups. Keep the SQL server administrator configured for Microsoft Entra so you can create the workload's database principal.

1. From the extracted project directory, sign in with `az login` and select your subscription with `az account set --subscription "<subscription>"`. In PowerShell, choose globally unique names and an available region:

```powershell
$group = "rg-financial-advisor"
$region = "eastus"
$acr = "REPLACEWITHUNIQUELOWERCASEACR"
$app = "replace-with-unique-app-name"
az group create --name $group --location $region
az acr create --name $acr --resource-group $group --sku Basic
az acr build --registry $acr --image financial-advisor:1 .
```

Keep ACR admin access disabled. The `.dockerignore` excludes `.env` from the Docker build context. Do not add real secrets elsewhere in the project folder.

2. In Azure Portal create a **Web App** in the resource group with **Publish = Container**, **Operating System = Linux**, and an App Service plan supporting **Always On** (for example Basic B1, subject to availability). Select a temporary public quickstart container if the wizard requires an image before the app identity exists. Turn on **HTTPS Only** and **Always On** in the app's settings. Use one app instance and one Uvicorn worker for this release.
3. In the app's **Identity** pane enable **System assigned**. In ACR **Access control (IAM)** grant the app identity **AcrPull** for a registry using classic RBAC. If the registry uses ABAC repository permissions, use the corresponding **Container Registry Repository Reader** role. Then configure the main application container via App Service Deployment Center using ACR, tag `financial-advisor:1`, and managed identity. Follow [Microsoft's custom container instructions](https://learn.microsoft.com/en-us/azure/app-service/configure-custom-container) for the portal's current image settings. If the portal offers the sidecar-based container flow, set the main container target port to `8000`. With the classic container flow, set `WEBSITES_PORT=8000` as an app setting.
4. In App Service **Properties**, copy the outbound IP addresses. In Azure SQL logical server **Networking**, allow the relevant outbound IPs as individual firewall rules if using the public SQL endpoint. Check the additional possible IPs before a tier or infrastructure change. If SQL uses private access, configure VNet integration and private DNS for the SQL endpoint instead. See [App Service outbound IP addresses](https://learn.microsoft.com/en-us/azure/app-service/app-service-ip-addresses).
5. As the Azure SQL administrator, initialize the database with the migration in section 2. Then create the app identity's user using the actual identity name and apply the grants in `sql/02_app_permissions.sql`:

```sql
CREATE USER [REPLACE_WITH_APP_SERVICE_NAME] FROM EXTERNAL PROVIDER;
```

6. In App Service **Environment variables → App settings**, add the settings below. Enter the real settings directly in the portal or configure Key Vault references. Generate a unique long app password. Use the same database if you intend the Azure and local apps to view the same workspace. Stop your local alert worker when the Azure worker takes over.

| Name | Value |
|---|---|
| AZURE_SQL_CONNECTION_STRING | `Driver={ODBC Driver 18 for SQL Server};Server=tcp:YOUR_SERVER.database.windows.net,1433;Database=YOUR_DATABASE;Authentication=ActiveDirectoryMsi;Encrypt=yes;TrustServerCertificate=no;Connection Timeout=10;` |
| APP_USERNAME | Your chosen sign-in name |
| SMTP_USERNAME, SMTP_APP_PASSWORD | Gmail sender and its App Password for email verification |
| MARKET_MODE | Start with `demo`; use `connected` after provisioning the provider |
| MARKET_PROVIDER | `alpaca` (default, with SEC EDGAR evidence) or `fmp` |
| ALPACA_API_KEY, ALPACA_API_SECRET | Alpaca credentials for connected prices |
| ALPACA_DATA_FEED | `iex` by default or an entitled feed such as `sip` |
| SEC_USER_AGENT | App name and contact email for public EDGAR requests |
| NEWS_PROVIDER, EARNINGS_PROVIDER | In Alpaca mode, each defaults to `none` and also accepts `fmp` |
| FMP_API_KEY | Required for any enabled FMP feed |
| OPENAI_API_KEY | Optional OpenAI project key |
| OPENAI_MODEL | A compatible model available to the project |
| ALERT_INTERVAL_SECONDS | `900` by default |

7. Save changes and restart the app. For a private endpoint or otherwise restricted site, use the appropriate access path. You can add App Service inbound access restrictions for known client networks. Open the default hostname shown on **Overview** using HTTPS. Check `/healthz`, sign in, then load **Today** and **My Portfolio**. The health endpoint checks that the process is responding. Successful sign-in plus a workspace load and a test write verify SQL access. Under **Health check**, you can use `/healthz` for process availability.
8. Upgrade by building a new tag with `az acr build --registry $acr --image financial-advisor:2 .` and changing the image tag in Deployment Center. Apply any storage migrations and permissions before starting the new app. Use Azure SQL backups or point-in-time restore for application data.

## 7. Troubleshooting

| Symptom | Check |
|---|---|
| Email verification code does not arrive | Verify the SMTP settings and request a fresh code from the sign-in screen. |
| Workspace unavailable | Verify target database, schema, table grant, connection string, ODBC driver, and SQL firewall. Check the host's outbound path and SQL principal. |
| Azure SQL managed identity fails | Confirm App Service identity is enabled, the database user was created in the target database by an Entra administrator, and the name matches the identity. |
| Container startup or image-pull failure | Inspect Deployment Center and Log stream. Verify the ACR pull role, exact repository/tag, and classic or sidecar port configuration. |
| Connected charts or evidence fail | Check provider entitlement, quota and key. Return to demo mode to isolate market-data issues. |
| Ask the Analyst is disabled or errors | Confirm the key and compatible model, project quota, and outbound connectivity. The other app functions stay available. |
| App reports a write conflict | Reload the workspace and retry the edit. Avoid running multiple alert workers against the same database. |

## Verification included

Run the unit and API workflow tests with `python -m unittest discover -s tests -v`. They exercise the application using synthetic market data and a mocked store. The real SQL read/write, market-provider access, OpenAI requests, and Azure host deployment require your configured environment. Follow the smoke checks above before using the app with real holdings.
