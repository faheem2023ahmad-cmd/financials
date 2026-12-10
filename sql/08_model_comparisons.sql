SET XACT_ABORT ON;
BEGIN TRANSACTION;

IF OBJECT_ID(N'dbo.ModelComparisonRun', N'U') IS NULL
CREATE TABLE dbo.ModelComparisonRun (
    Id char(36) NOT NULL PRIMARY KEY,
    UserId int NOT NULL REFERENCES dbo.AdvisorUser(UserId),
    CreatedAtUtc datetime2(0) NOT NULL DEFAULT SYSUTCDATETIME(),
    InputHash char(64) NOT NULL,
    Evidence nvarchar(max) NOT NULL CHECK (ISJSON(Evidence)=1)
);

IF OBJECT_ID(N'dbo.ModelComparisonOpinion', N'U') IS NULL
CREATE TABLE dbo.ModelComparisonOpinion (
    RunId char(36) NOT NULL REFERENCES dbo.ModelComparisonRun(Id),
    Provider varchar(16) NOT NULL,
    Model nvarchar(128) NOT NULL,
    Status varchar(16) NOT NULL,
    Result nvarchar(max) NOT NULL CHECK (ISJSON(Result)=1),
    PRIMARY KEY (RunId, Provider)
);

COMMIT;
