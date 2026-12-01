SET XACT_ABORT ON;
BEGIN TRANSACTION;

IF OBJECT_ID(N'dbo.MarketBar', N'U') IS NULL
CREATE TABLE dbo.MarketBar (
    Symbol varchar(12) NOT NULL,
    Provider varchar(24) NOT NULL,
    Feed varchar(24) NOT NULL,
    Adjustment varchar(32) NOT NULL,
    Timeframe varchar(8) NOT NULL,
    BarAtUtc datetime2(0) NOT NULL,
    SessionDate date NOT NULL,
    [Open] float NOT NULL,
    High float NOT NULL,
    Low float NOT NULL,
    [Close] float NOT NULL,
    Volume float NOT NULL,
    Vwap float NULL,
    RetrievedAtUtc datetime2(0) NOT NULL,
    PRIMARY KEY (Symbol, Provider, Feed, Adjustment, Timeframe, BarAtUtc),
    CHECK (Low > 0 AND High >= [Open] AND High >= [Close] AND Low <= [Open] AND Low <= [Close] AND Volume >= 0)
);

IF OBJECT_ID(N'dbo.MarketHistorySync', N'U') IS NULL
CREATE TABLE dbo.MarketHistorySync (
    Symbol varchar(12) NOT NULL, Provider varchar(24) NOT NULL, Feed varchar(24) NOT NULL,
    Adjustment varchar(32) NOT NULL, Timeframe varchar(8) NOT NULL,
    WindowStartUtc datetime2(0) NOT NULL, CheckedThroughUtc datetime2(0) NOT NULL,
    Quality nvarchar(max) NOT NULL CHECK (ISJSON(Quality) = 1),
    PRIMARY KEY (Symbol, Provider, Feed, Adjustment, Timeframe)
);

IF OBJECT_ID(N'dbo.TechnicalSnapshot', N'U') IS NULL
CREATE TABLE dbo.TechnicalSnapshot (
    Symbol varchar(12) NOT NULL, Provider varchar(24) NOT NULL, Feed varchar(24) NOT NULL,
    Adjustment varchar(32) NOT NULL, Timeframe varchar(8) NOT NULL,
    Version varchar(24) NOT NULL, InputHash char(64) NOT NULL,
    BarAtUtc datetime2(0) NOT NULL, CalculatedAtUtc datetime2(0) NOT NULL DEFAULT SYSUTCDATETIME(),
    Indicators nvarchar(max) NOT NULL CHECK (ISJSON(Indicators) = 1),
    PRIMARY KEY (Symbol, Provider, Feed, Adjustment, Timeframe, Version, InputHash)
);

IF OBJECT_ID(N'dbo.MarketCorporateAction', N'U') IS NULL
CREATE TABLE dbo.MarketCorporateAction (
    Symbol varchar(12) NOT NULL, Provider varchar(24) NOT NULL, ActionId varchar(48) NOT NULL,
    Kind varchar(40) NOT NULL, ProcessDate date NULL, EffectiveDate date NULL,
    FirstSeenUtc datetime2(0) NOT NULL DEFAULT SYSUTCDATETIME(),
    RetrievedAtUtc datetime2(0) NOT NULL DEFAULT SYSUTCDATETIME(),
    Evidence nvarchar(max) NOT NULL CHECK (ISJSON(Evidence)=1),
    PRIMARY KEY (Symbol, Provider, ActionId)
);

IF OBJECT_ID(N'dbo.TickerRelationship', N'U') IS NULL
CREATE TABLE dbo.TickerRelationship (
    Symbol varchar(12) NOT NULL, Kind varchar(10) NOT NULL, RelatedSymbol varchar(12) NOT NULL,
    PRIMARY KEY (Symbol, Kind, RelatedSymbol),
    CHECK (Kind IN ('market', 'sector', 'peer') AND Symbol <> RelatedSymbol)
);

IF OBJECT_ID(N'dbo.TickerIndustry', N'U') IS NULL
CREATE TABLE dbo.TickerIndustry (
    Symbol varchar(12) PRIMARY KEY, Industry varchar(40) NOT NULL
);

IF OBJECT_ID(N'dbo.IndustryCriterion', N'U') IS NULL
CREATE TABLE dbo.IndustryCriterion (
    Industry varchar(40) NOT NULL, Criterion nvarchar(100) NOT NULL,
    EvidenceUrl nvarchar(500) NULL, Note nvarchar(500) NULL, ObservedAtUtc datetime2(0) NULL,
    PRIMARY KEY (Industry, Criterion)
);

IF OBJECT_ID(N'dbo.MacroObservation', N'U') IS NULL
CREATE TABLE dbo.MacroObservation (
    SeriesId varchar(24) NOT NULL, ObservationDate date NOT NULL,
    VintageAsOf date NOT NULL, RealtimeStart date NOT NULL, RealtimeEnd date NOT NULL,
    [Value] float NULL, RetrievedAtUtc datetime2(0) NOT NULL DEFAULT SYSUTCDATETIME(),
    PRIMARY KEY (SeriesId, ObservationDate, VintageAsOf)
);

IF OBJECT_ID(N'dbo.MacroRelease', N'U') IS NULL
CREATE TABLE dbo.MacroRelease (
    ReleaseId int NOT NULL, ReleaseDate date NOT NULL, ReleaseName nvarchar(250) NOT NULL,
    RetrievedAtUtc datetime2(0) NOT NULL DEFAULT SYSUTCDATETIME(),
    PRIMARY KEY (ReleaseId, ReleaseDate)
);

IF OBJECT_ID(N'dbo.NewsEvent', N'U') IS NULL
CREATE TABLE dbo.NewsEvent (
    Symbol varchar(12) NOT NULL, HeadlineHash char(64) NOT NULL,
    DiscoveredAtUtc datetime2(0) NOT NULL, Evidence nvarchar(max) NOT NULL CHECK (ISJSON(Evidence) = 1),
    PRIMARY KEY (Symbol, HeadlineHash)
);

IF OBJECT_ID(N'dbo.InstrumentEvidenceSnapshot', N'U') IS NULL
CREATE TABLE dbo.InstrumentEvidenceSnapshot (
    Symbol varchar(12) NOT NULL, Section varchar(24) NOT NULL, EvidenceHash char(64) NOT NULL,
    FirstAvailableUtc datetime2(0) NOT NULL DEFAULT SYSUTCDATETIME(),
    Evidence nvarchar(max) NOT NULL CHECK (ISJSON(Evidence)=1),
    PRIMARY KEY (Symbol, Section, EvidenceHash)
);

IF OBJECT_ID(N'dbo.AuthorizedResearchExcerpt', N'U') IS NULL
CREATE TABLE dbo.AuthorizedResearchExcerpt (
    Id bigint IDENTITY PRIMARY KEY, Symbol varchar(12) NOT NULL,
    Title nvarchar(200) NOT NULL, SourceUrl nvarchar(600) NOT NULL,
    PublishedAtUtc datetime2(0) NOT NULL, AvailableAtUtc datetime2(0) NOT NULL DEFAULT SYSUTCDATETIME(),
    Excerpt nvarchar(2000) NOT NULL
);

INSERT dbo.TickerIndustry (Symbol, Industry)
SELECT s.Symbol, s.Industry FROM (VALUES ('MU','semiconductors'), ('AMD','semiconductors'),
    ('TSM','semiconductors'), ('NVDA','semiconductors'), ('INTC','semiconductors'), ('GFS','semiconductors'),
    ('GOOGL','communications'), ('META','communications'), ('MSFT','technology')) s(Symbol,Industry)
WHERE NOT EXISTS (SELECT 1 FROM dbo.TickerIndustry d WHERE d.Symbol=s.Symbol);

INSERT dbo.TickerRelationship (Symbol, Kind, RelatedSymbol)
SELECT s.Symbol, s.Kind, s.RelatedSymbol FROM (VALUES
    ('MU','market','SPY'), ('MU','market','QQQ'), ('MU','sector','SOXX'), ('MU','sector','SMH'),
    ('MU','peer','WDC'), ('MU','peer','SNDK'),
    ('AMD','market','SPY'), ('AMD','market','QQQ'), ('AMD','sector','SOXX'), ('AMD','sector','SMH'),
    ('AMD','peer','NVDA'), ('AMD','peer','INTC'),
    ('GOOGL','market','SPY'), ('GOOGL','market','QQQ'), ('GOOGL','sector','XLC'),
    ('GOOGL','peer','META'), ('GOOGL','peer','MSFT'),
    ('TSM','market','SPY'), ('TSM','market','QQQ'), ('TSM','sector','SOXX'), ('TSM','sector','SMH'),
    ('TSM','peer','INTC'), ('TSM','peer','GFS')
) s(Symbol,Kind,RelatedSymbol)
WHERE NOT EXISTS (SELECT 1 FROM dbo.TickerRelationship d
                  WHERE d.Symbol=s.Symbol AND d.Kind=s.Kind AND d.RelatedSymbol=s.RelatedSymbol);

INSERT dbo.IndustryCriterion (Industry, Criterion)
SELECT 'semiconductors', s.Criterion FROM (VALUES
    ('DRAM and NAND pricing'), ('HBM demand'), ('AI infrastructure spending'),
    ('Manufacturing capacity'), ('Inventory and supply-demand'), ('Competitor announcements'),
    ('Export restrictions'), ('Customer and supplier developments')
) s(Criterion)
WHERE NOT EXISTS (SELECT 1 FROM dbo.IndustryCriterion d
                  WHERE d.Industry='semiconductors' AND d.Criterion=s.Criterion);

COMMIT;
