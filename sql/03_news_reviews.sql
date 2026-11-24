SET XACT_ABORT ON;
BEGIN TRANSACTION;

IF OBJECT_ID(N'dbo.NewsReviewRun', N'U') IS NULL
CREATE TABLE dbo.NewsReviewRun (
    ScheduledAtUtc datetime2(0) NOT NULL PRIMARY KEY,
    CompletedAtUtc datetime2(0) NOT NULL DEFAULT SYSUTCDATETIME(),
    Model nvarchar(128) NOT NULL,
    Status varchar(16) NOT NULL,
    Description nvarchar(500) NULL,
    PortfolioSummary nvarchar(max) NOT NULL CHECK (ISJSON(PortfolioSummary) = 1),
    ModelResponse nvarchar(max) NULL
);

IF OBJECT_ID(N'dbo.NewsReviewDecision', N'U') IS NULL
CREATE TABLE dbo.NewsReviewDecision (
    ScheduledAtUtc datetime2(0) NOT NULL REFERENCES dbo.NewsReviewRun(ScheduledAtUtc),
    Symbol varchar(12) NOT NULL,
    OnWatchlist bit NOT NULL,
    HeldShares float NOT NULL,
    Price float NULL,
    PriceDate date NULL,
    Status varchar(16) NOT NULL,
    Decision varchar(24) NULL CHECK (Decision IN ('buy', 'sell', 'hold', 'insufficient_evidence')),
    SuggestedShares float NULL CHECK (SuggestedShares > 0),
    Description nvarchar(1000) NOT NULL,
    Evidence nvarchar(max) NOT NULL CHECK (ISJSON(Evidence) = 1),
    PRIMARY KEY (ScheduledAtUtc, Symbol)
);

COMMIT;

-- If the app uses a separate least-privilege database user, substitute its name:
-- GRANT SELECT, INSERT ON OBJECT::dbo.NewsReviewRun TO [YOUR_DATABASE_USER];
-- GRANT SELECT, INSERT ON OBJECT::dbo.NewsReviewDecision TO [YOUR_DATABASE_USER];
