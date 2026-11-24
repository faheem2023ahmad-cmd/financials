IF COL_LENGTH('dbo.NewsReviewRun', 'TriggerType') IS NULL
    ALTER TABLE dbo.NewsReviewRun ADD TriggerType varchar(12) NOT NULL
        CONSTRAINT DF_NewsReviewRun_TriggerType DEFAULT 'scheduled'
        CONSTRAINT CK_NewsReviewRun_TriggerType CHECK (TriggerType IN ('scheduled', 'manual'));
