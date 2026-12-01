SET XACT_ABORT ON;
BEGIN TRANSACTION;

IF OBJECT_ID(N'dbo.StrategyConfiguration', N'U') IS NULL
CREATE TABLE dbo.StrategyConfiguration (
    Strategy varchar(12) NOT NULL, Version int NOT NULL,
    Configuration nvarchar(max) NOT NULL CHECK (ISJSON(Configuration)=1),
    CreatedAtUtc datetime2(0) NOT NULL DEFAULT SYSUTCDATETIME(),
    PRIMARY KEY (Strategy, Version),
    CHECK (Strategy IN ('short','medium','long') AND Version > 0)
);

INSERT dbo.StrategyConfiguration (Strategy, Version, Configuration)
SELECT s.Strategy, 1, CONCAT(
    '{"weights":{"technical":25,"fundamental":15,"relative":15,"catalysts":15,"earnings":10,"macro":10,"options":5,"portfolio":5}',
    ',"buy_threshold":0.3,"sell_threshold":-0.3,"minimum_coverage":0.5',
    ',"position_limit":0.2,"sector_limit":0.4,"lookback":',s.Lookback,'}')
FROM (VALUES ('short',20), ('medium',60), ('long',252)) s(Strategy,Lookback)
WHERE NOT EXISTS (SELECT 1 FROM dbo.StrategyConfiguration d WHERE d.Strategy=s.Strategy AND d.Version=1);

IF OBJECT_ID(N'dbo.BacktestResult', N'U') IS NULL
CREATE TABLE dbo.BacktestResult (
    Id bigint IDENTITY PRIMARY KEY, UserId int NOT NULL REFERENCES dbo.AdvisorUser(UserId),
    CreatedAtUtc datetime2(0) NOT NULL DEFAULT SYSUTCDATETIME(),
    Configuration nvarchar(max) NOT NULL CHECK (ISJSON(Configuration)=1),
    Metrics nvarchar(max) NOT NULL CHECK (ISJSON(Metrics)=1)
);

COMMIT;
