-- MailGate synthetic automotive schema (target "original" tables).
-- Run against an empty database, e.g.:  sqlcmd -S localhost\SQLEXPRESS -E -i sql\001_automotive_schema.sql
-- _mg_* columns carry MailGate lineage (batch + source row); NULL for seeded reference data.

IF DB_ID(N'MailGate') IS NULL CREATE DATABASE MailGate;
GO
USE MailGate;
GO

IF OBJECT_ID(N'dbo.Sale', N'U') IS NOT NULL DROP TABLE dbo.Sale;
IF OBJECT_ID(N'dbo.RegionalTarget', N'U') IS NOT NULL DROP TABLE dbo.RegionalTarget;
IF OBJECT_ID(N'dbo.Dealership', N'U') IS NOT NULL DROP TABLE dbo.Dealership;
IF OBJECT_ID(N'dbo.Vehicle', N'U') IS NOT NULL DROP TABLE dbo.Vehicle;
IF OBJECT_ID(N'dbo.Customer', N'U') IS NOT NULL DROP TABLE dbo.Customer;
IF OBJECT_ID(N'dbo.Region', N'U') IS NOT NULL DROP TABLE dbo.Region;
GO

CREATE TABLE dbo.Region (
    RegionID        INT           NOT NULL CONSTRAINT PK_Region PRIMARY KEY,
    RegionName      NVARCHAR(50)  NOT NULL CONSTRAINT UQ_Region_Name UNIQUE,
    Country         NVARCHAR(50)  NOT NULL,
    _mg_batch_id    UNIQUEIDENTIFIER NULL,
    _mg_source_row  INT           NULL
);

CREATE TABLE dbo.Dealership (
    DealershipID    INT           NOT NULL CONSTRAINT PK_Dealership PRIMARY KEY,
    DealershipName  NVARCHAR(100) NOT NULL CONSTRAINT UQ_Dealership_Name UNIQUE,
    City            NVARCHAR(60)  NOT NULL,
    RegionID        INT           NOT NULL CONSTRAINT FK_Dealership_Region REFERENCES dbo.Region(RegionID),
    OpenedDate      DATE          NULL,
    _mg_batch_id    UNIQUEIDENTIFIER NULL,
    _mg_source_row  INT           NULL
);

CREATE TABLE dbo.Customer (
    CustomerID      INT           NOT NULL CONSTRAINT PK_Customer PRIMARY KEY,
    FullName        NVARCHAR(100) NOT NULL,
    CustomerType    NVARCHAR(20)  NOT NULL CONSTRAINT CK_Customer_Type CHECK (CustomerType IN (N'Retail', N'Fleet', N'Corporate')),
    City            NVARCHAR(60)  NULL,
    Email           NVARCHAR(120) NULL,
    _mg_batch_id    UNIQUEIDENTIFIER NULL,
    _mg_source_row  INT           NULL
);

CREATE TABLE dbo.Vehicle (
    VehicleID       INT           NOT NULL CONSTRAINT PK_Vehicle PRIMARY KEY,
    VIN             CHAR(17)      NOT NULL CONSTRAINT UQ_Vehicle_VIN UNIQUE,
    Model           NVARCHAR(50)  NOT NULL,
    Segment         NVARCHAR(20)  NOT NULL CONSTRAINT CK_Vehicle_Segment CHECK (Segment IN (N'SUV', N'Sedan', N'Hatchback', N'Pickup', N'Van')),
    FuelType        NVARCHAR(20)  NOT NULL CONSTRAINT CK_Vehicle_Fuel CHECK (FuelType IN (N'Petrol', N'Diesel', N'Hybrid', N'Electric')),
    ModelYear       SMALLINT      NOT NULL,
    MSRP            DECIMAL(12,2) NOT NULL CONSTRAINT CK_Vehicle_MSRP CHECK (MSRP > 0),
    _mg_batch_id    UNIQUEIDENTIFIER NULL,
    _mg_source_row  INT           NULL
);

CREATE TABLE dbo.Sale (
    SaleID          INT           NOT NULL CONSTRAINT PK_Sale PRIMARY KEY,
    SaleDate        DATE          NOT NULL,
    DealershipID    INT           NOT NULL CONSTRAINT FK_Sale_Dealership REFERENCES dbo.Dealership(DealershipID),
    CustomerID      INT           NOT NULL CONSTRAINT FK_Sale_Customer REFERENCES dbo.Customer(CustomerID),
    VehicleID       INT           NOT NULL CONSTRAINT FK_Sale_Vehicle REFERENCES dbo.Vehicle(VehicleID),
    SalePrice       DECIMAL(12,2) NOT NULL CONSTRAINT CK_Sale_Price CHECK (SalePrice > 0),
    DiscountAmount  DECIMAL(12,2) NOT NULL CONSTRAINT DF_Sale_Discount DEFAULT (0) CONSTRAINT CK_Sale_Discount CHECK (DiscountAmount >= 0),
    PaymentType     NVARCHAR(20)  NOT NULL CONSTRAINT CK_Sale_Payment CHECK (PaymentType IN (N'Cash', N'Loan', N'Lease')),
    _mg_batch_id    UNIQUEIDENTIFIER NULL,
    _mg_source_row  INT           NULL
);
CREATE INDEX IX_Sale_Date ON dbo.Sale(SaleDate);

CREATE TABLE dbo.RegionalTarget (
    TargetID        INT           NOT NULL CONSTRAINT PK_RegionalTarget PRIMARY KEY,
    RegionID        INT           NOT NULL CONSTRAINT FK_RegionalTarget_Region REFERENCES dbo.Region(RegionID),
    TargetMonth     DATE          NOT NULL CONSTRAINT CK_RegionalTarget_Month CHECK (DAY(TargetMonth) = 1),
    TargetUnits     INT           NOT NULL CONSTRAINT CK_RegionalTarget_Units CHECK (TargetUnits >= 0),
    TargetRevenue   DECIMAL(14,2) NOT NULL CONSTRAINT CK_RegionalTarget_Revenue CHECK (TargetRevenue >= 0),
    _mg_batch_id    UNIQUEIDENTIFIER NULL,
    _mg_source_row  INT           NULL,
    CONSTRAINT UQ_RegionalTarget UNIQUE (RegionID, TargetMonth)
);
GO
