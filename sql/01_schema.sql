-- Run against the target Azure SQL database as a database administrator.
SET XACT_ABORT ON;
BEGIN TRANSACTION;
IF OBJECT_ID(N'dbo.FinancialAdvisorWorkspace', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.FinancialAdvisorWorkspace (
        Id tinyint NOT NULL PRIMARY KEY CHECK (Id = 1),
        Payload nvarchar(max) NOT NULL CHECK (ISJSON(Payload) = 1),
        Revision bigint NOT NULL DEFAULT (0),
        ModifiedUtc datetime2(3) NOT NULL DEFAULT (SYSUTCDATETIME())
    );
    INSERT dbo.FinancialAdvisorWorkspace (Id, Payload) VALUES (1, N'{}');
END;
COMMIT;
