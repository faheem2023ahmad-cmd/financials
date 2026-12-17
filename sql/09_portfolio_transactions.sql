SET XACT_ABORT ON;
BEGIN TRANSACTION;
IF OBJECT_ID(N'dbo.UserPortfolioTransaction', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.UserPortfolioTransaction (
        Id bigint IDENTITY(1,1) PRIMARY KEY,
        UserId int NOT NULL REFERENCES dbo.AdvisorUser(UserId),
        Revision bigint NOT NULL,
        RecordedAtUtc datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
        Symbol varchar(32) NOT NULL,
        Side varchar(4) NOT NULL CHECK (Side IN ('buy','sell')),
        Shares decimal(20,8) NOT NULL CHECK (Shares > 0),
        Price decimal(20,8) NOT NULL CHECK (Price > 0),
        Total decimal(36,16) NOT NULL CHECK (Total > 0),
        CashBefore decimal(36,16) NOT NULL,
        CashAfter decimal(36,16) NOT NULL,
        RealizedPnL decimal(36,16) NULL,
        UNIQUE (UserId, Revision),
        CHECK ((Side='buy' AND RealizedPnL IS NULL) OR (Side='sell' AND RealizedPnL IS NOT NULL))
    );
    CREATE INDEX IX_PortfolioTransaction_UserId_Id ON dbo.UserPortfolioTransaction(UserId, Id DESC);
END;
COMMIT;
