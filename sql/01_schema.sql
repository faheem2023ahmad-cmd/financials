SET XACT_ABORT ON;

IF OBJECT_ID(N'dbo.AdvisorStateVersion', N'U') IS NULL
    CREATE TABLE dbo.AdvisorStateVersion (
        Id tinyint NOT NULL PRIMARY KEY CHECK (Id = 1),
        Revision bigint NOT NULL CHECK (Revision >= 0)
    );

IF OBJECT_ID(N'dbo.PortfolioHolding', N'U') IS NULL
    CREATE TABLE dbo.PortfolioHolding (
        symbol varchar(12) NOT NULL PRIMARY KEY, shares float NOT NULL CHECK (shares > 0),
        cost float NOT NULL CHECK (cost >= 0), updated_at datetime2(6) NOT NULL
    );

IF OBJECT_ID(N'dbo.PortfolioCash', N'U') IS NULL
    CREATE TABLE dbo.PortfolioCash (
        id tinyint NOT NULL PRIMARY KEY CHECK (id = 1), amount float NOT NULL CHECK (amount >= 0)
    );

IF OBJECT_ID(N'dbo.WatchlistTicker', N'U') IS NULL
    CREATE TABLE dbo.WatchlistTicker (symbol varchar(12) NOT NULL PRIMARY KEY, ordinal int NOT NULL);

IF OBJECT_ID(N'dbo.TradingPlan', N'U') IS NULL
    CREATE TABLE dbo.TradingPlan (
        symbol varchar(12) NOT NULL, horizon varchar(8) NOT NULL,
        thesis nvarchar(1500) NOT NULL, invalidation nvarchar(1500) NOT NULL,
        entry float NULL, [exit] float NULL, earnings_after date NULL, review_date date NULL,
        monitor bit NOT NULL, updated_at datetime2(6) NOT NULL,
        PRIMARY KEY (symbol, horizon)
    );

IF OBJECT_ID(N'dbo.PaperPosition', N'U') IS NULL
    CREATE TABLE dbo.PaperPosition (
        symbol varchar(12) NOT NULL PRIMARY KEY, shares float NOT NULL CHECK (shares >= 0)
    );

IF OBJECT_ID(N'dbo.DecisionJournal', N'U') IS NULL
    CREATE TABLE dbo.DecisionJournal (
        id char(32) NOT NULL PRIMARY KEY, ordinal int NOT NULL, symbol varchar(12) NOT NULL,
        horizon varchar(8) NOT NULL, action varchar(12) NOT NULL, reason nvarchar(1200) NOT NULL,
        shares float NULL, fill float NULL, at datetime2(6) NOT NULL, mode varchar(12) NOT NULL,
        snapshot nvarchar(max) NULL CHECK (ISJSON(snapshot) = 1),
        checks nvarchar(max) NOT NULL CHECK (ISJSON(checks) = 1),
        [plan] nvarchar(max) NULL CHECK (ISJSON([plan]) = 1)
    );

IF OBJECT_ID(N'dbo.RuleAlert', N'U') IS NULL
    CREATE TABLE dbo.RuleAlert (
        id nvarchar(160) NOT NULL PRIMARY KEY, ordinal int NOT NULL, symbol varchar(12) NOT NULL,
        horizon varchar(8) NOT NULL, as_of date NOT NULL, at datetime2(6) NOT NULL,
        [rule] nvarchar(max) NOT NULL CHECK (ISJSON([rule]) = 1)
    );

IF OBJECT_ID(N'dbo.RuleMonitorRun', N'U') IS NULL
    CREATE TABLE dbo.RuleMonitorRun (id tinyint NOT NULL PRIMARY KEY CHECK (id = 1), at datetime2(6) NOT NULL);

IF OBJECT_ID(N'dbo.RuleMonitorPlanStatus', N'U') IS NULL
    CREATE TABLE dbo.RuleMonitorPlanStatus (
        run_id tinyint NOT NULL DEFAULT 1 REFERENCES dbo.RuleMonitorRun(id),
        plan_key varchar(24) NOT NULL PRIMARY KEY, status nvarchar(100) NOT NULL
    );
