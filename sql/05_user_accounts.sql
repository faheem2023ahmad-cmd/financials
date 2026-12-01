SET XACT_ABORT ON;

IF OBJECT_ID(N'dbo.AdvisorUser', N'U') IS NULL
CREATE TABLE dbo.AdvisorUser (
    UserId int IDENTITY PRIMARY KEY,
    Username varchar(40) NOT NULL UNIQUE,
    Email nvarchar(254) NOT NULL UNIQUE,
    LastName nvarchar(80) NOT NULL,
    Phone nvarchar(32) NULL,
    PasswordHash varchar(200) NOT NULL,
    IsAdmin bit NOT NULL DEFAULT 0,
    IsEnabled bit NOT NULL DEFAULT 1,
    MustChangePassword bit NOT NULL DEFAULT 0,
    VerifiedAt datetime2 NULL,
    CreatedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME(),
    VerificationHash binary(32) NULL,
    VerificationExpires datetime2 NULL,
    VerificationSentAt datetime2 NULL
);

IF OBJECT_ID(N'dbo.AdvisorSession', N'U') IS NULL
CREATE TABLE dbo.AdvisorSession (
    TokenHash binary(32) PRIMARY KEY,
    UserId int NOT NULL REFERENCES dbo.AdvisorUser(UserId),
    ExpiresAt datetime2 NOT NULL
);

IF OBJECT_ID(N'dbo.UserStateVersion', N'U') IS NULL
CREATE TABLE dbo.UserStateVersion (
    UserId int PRIMARY KEY REFERENCES dbo.AdvisorUser(UserId),
    Revision bigint NOT NULL CHECK (Revision >= 0)
);
