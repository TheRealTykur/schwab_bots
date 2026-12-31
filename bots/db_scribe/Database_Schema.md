# Finance Dashboard - PostgreSQL Database Schema

## Overview

This database supports a personal finance application built with
PostgreSQL and Flask.

It tracks:

-   Investment and brokerage accounts
-   Investment transactions and holdings
-   Current market prices
-   Bank accounts and cash balances
-   401(k) retirement investment accounts
-   Loans and other debts
-   Historical debt payments
-   Monthly net worth snapshots

The database uses relational tables, primary keys, foreign keys, and
constraints to maintain data integrity.

------------------------------------------------------------------------

# 1. Database Relationships

``` text
accounts
   |
   | 1-to-many
   |
transactions
   |
   | ticker symbol
   |
market_prices


bank_accounts
   (independent)


"401k_fund_snapshots"
   |
   | 1-to-many
   |
"401k_holdings"
   (dated fund quantities by contribution type)


debts
   |
   | 1-to-many
   |
debt_payments


net_worth_history
   (independent historical snapshots)
```

  -----------------------------------------------------------------------
  Parent Table      Child Table       Relationship      Description
  ----------------- ----------------- ----------------- -----------------
  `accounts`        `transactions`    One-to-many       One investment
                                                        account can have
                                                        multiple
                                                        transactions.

  `debts`           `debt_payments`   One-to-many       One debt can have
                                                        multiple payment
                                                        records.

  `transactions`    `market_prices`   Symbol-based      Transactions use
                                                        ticker symbols
                                                        corresponding to
                                                        cached market
                                                        prices.
  -----------------------------------------------------------------------

`bank_accounts` is independent of the brokerage account structure. The
`"401k_fund_snapshots"` and `"401k_holdings"` tables store dated retirement
fund prices and quantities by contribution type. Their latest snapshot is
included in investment assets for net-worth calculations.

------------------------------------------------------------------------

# 2. Tables

## 2.1 `accounts`

Stores investment and brokerage accounts, such as Roth IRAs, Traditional
IRAs, HSAs, and taxable brokerage accounts.

  -----------------------------------------------------------------------
  Column            Data Type         Constraints       Description
  ----------------- ----------------- ----------------- -----------------
  `id`              SERIAL            Primary Key       Automatically
                                                        generated account
                                                        ID.

  `name`            TEXT              NOT NULL, UNIQUE  Account display
                                                        name.

  `account_type`    TEXT              NOT NULL          Account
                                                        classification.

  `cash_balance`    NUMERIC(18,2)     NOT NULL, DEFAULT Available
                                      0, CHECK \>= 0    uninvested cash.
  -----------------------------------------------------------------------

Notes: - Account names must be unique. - `cash_balance` represents cash
available in the investment account. - Buying investments reduces the
account's cash balance. - An account referenced by transactions cannot
be deleted because of its foreign key relationship.

Example account types: `roth_ira`, `traditional_ira`, `brokerage`,
`hsa`.

## 2.2 `transactions`

Stores investment transactions. The current application supports buy
transactions.

  -----------------------------------------------------------------------
  Column            Data Type         Constraints       Description
  ----------------- ----------------- ----------------- -----------------
  `id`              SERIAL            Primary Key       Automatically
                                                        generated
                                                        transaction ID.

  `account_id`      INTEGER           NOT NULL, Foreign References
                                      Key               `accounts.id`.

  `symbol`          TEXT              NOT NULL          Investment ticker
                                                        symbol.

  `quantity`        NUMERIC(18,4)     NOT NULL, CHECK   Number of shares
                                      \> 0              purchased.

  `price`           NUMERIC(18,4)     NOT NULL, CHECK   Price per share.
                                      \>= 0             

  `trade_date`      DATE              NOT NULL          Date the
                                                        transaction
                                                        occurred.

  `created_at`      TIMESTAMPTZ       NOT NULL, DEFAULT Timestamp when
                                      NOW()             the record was
                                                        created.
  -----------------------------------------------------------------------

Notes: - Fractional shares are supported. - The total transaction cost
is `quantity * price`. - The application deducts the purchase amount
from the associated account's `cash_balance`. - Transactions currently
represent purchases only; selling investments is not yet implemented.

Indexes: - `idx_transactions_account_id` - `idx_transactions_symbol`

## 2.3 `market_prices`

Stores the latest retrieved market price for each investment ticker.

  --------------------------------------------------------------------------
  Column               Data Type         Constraints       Description
  -------------------- ----------------- ----------------- -----------------
  `id`                 SERIAL            Primary Key       Automatically
                                                           generated ID.

  `symbol`             TEXT              NOT NULL, UNIQUE, Investment ticker
                                         UPPERCASE         symbol.

  `current_price`      NUMERIC(18,4)     NOT NULL, CHECK   Most recently
                                         \>= 0             retrieved price.

  `currency_code`      CHAR(3)           NOT NULL, DEFAULT Currency of the
                                         'USD'             quoted price.

  `price_updated_at`   TIMESTAMPTZ       NOT NULL, DEFAULT Last successful
                                         NOW()             intraday price
                                                           retrieval time.

  `closing_price`      NUMERIC(18,4)     NULL, CHECK       Latest completed
                                         >= 0              daily closing price.

  `closing_price_date` DATE              NULL              Trading date for
                                                           `closing_price`.

  `closing_price_updated_at` TIMESTAMPTZ NULL              Time the daily
                                                           close was stored.

  `created_at`         TIMESTAMPTZ       NOT NULL, DEFAULT Date the ticker
                                         NOW()             was first added.
  --------------------------------------------------------------------------

Notes: - Each ticker has one record. - Multiple transactions can use the same ticker. - Symbols must be uppercase. - Prices are retrieved through the Schwab API by db-scribe. - During regular US market hours, db-scribe refreshes `current_price` from Schwab quotes every 15 minutes. - After the close, it stores the latest completed daily candle separately in `closing_price` and `closing_price_date`, once per trading date. - For mutual funds, db-scribe uses a dated Schwab NAV quote because Schwab price history does not provide mutual-fund candles. - A price of zero may be used as an initial placeholder until the first successful retrieval. - `price_updated_at` and `closing_price_updated_at` record retrieval times, not exact quote times.

## 2.4 `bank_accounts`

Stores manually maintained bank account information. This table is
separate from the investment `accounts` table.

  -----------------------------------------------------------------------
  Column            Data Type         Constraints       Description
  ----------------- ----------------- ----------------- -----------------
  `id`              INTEGER IDENTITY  Primary Key       Automatically
                                                        generated ID.

  `account_name`    TEXT              NOT NULL          Bank account
                                                        display name.

  `account_last4`   CHAR(4)           NOT NULL, exactly Last four digits
                                      four digits       of the bank
                                                        account number.

  `cash_balance`    NUMERIC(18,2)     NOT NULL, DEFAULT Current bank
                                      0                 account balance.

  `created_at`      TIMESTAMPTZ       NOT NULL, DEFAULT Record creation
                                      NOW()             timestamp.

  `updated_at`      TIMESTAMPTZ       NOT NULL, DEFAULT Last application
                                      NOW()             update timestamp.
  -----------------------------------------------------------------------

Notes: - Account names and cash balances can be edited. - Account
last-four digits cannot be changed after creation. - Account last-four
digits are not unique. - Negative balances are permitted to support
overdrafts.

A database trigger prevents changes to `account_last4`. The application
only permits changes to the account name and cash balance.

## 2.5 `"401k_fund_snapshots"`

Stores one price and descriptive record per fund per 401(k) snapshot date.

| Column | Data Type | Constraints | Description |
|---|---|---|---|
| `snapshot_date` | DATE | PRIMARY KEY (with symbol) | Date of the complete Schwab snapshot. |
| `symbol` | TEXT | PRIMARY KEY (with snapshot_date), uppercase | Fund ticker/symbol. |
| `fund_name` | TEXT | NOT NULL | Fund name from Schwab. |
| `price` | NUMERIC(18,4) | NOT NULL, CHECK > 0 | Price per share on the snapshot. |
| `created_at` | TIMESTAMPTZ | NOT NULL, DEFAULT NOW() | Import timestamp. |

## 2.6 `"401k_holdings"`

Stores quantity by contribution category for each fund and snapshot date.

| Column | Data Type | Constraints | Description |
|---|---|---|---|
| `snapshot_date` | DATE | Composite foreign key | Snapshot date. |
| `symbol` | TEXT | Composite foreign key | Fund symbol. |
| `contribution_type` | TEXT | Primary key component; constrained values | Employee Pre-tax, Safe Harbor Company Match, or Employee Roth. |
| `quantity` | NUMERIC(18,6) | NOT NULL, CHECK >= 0 | Shares held for the contribution category. |

The composite primary key is (`snapshot_date`, `symbol`, `contribution_type`).
The composite foreign key references `"401k_fund_snapshots"` and cascades on
snapshot deletion. Market value is calculated as `quantity * price`; election
percentage, reported market value, and percent of account are not stored.

The previous manually maintained `"401k"` table is renamed to
`"401k_legacy_balances"` by migration `002_create_401k_holdings.sql` so its
values are retained but not double-counted in active reports.

## 2.7 `debts`

Stores individual loans and other debts, such as mortgages, auto loans,
personal loans, and student loans.

  ------------------------------------------------------------------------------
  Column                   Data Type         Constraints       Description
  ------------------------ ----------------- ----------------- -----------------
  `id`                     SERIAL            Primary Key       Automatically
                                                               generated debt
                                                               ID.

  `debt_name`              TEXT              NOT NULL          Name or
                                                               description of
                                                               the debt.

  `account_number`         TEXT              NOT NULL          Account or loan
                                                               number associated
                                                               with the debt.

  `payment_day`            SMALLINT          NOT NULL, BETWEEN Recurring monthly
                                             1 AND 31          payment day.

  `date_opened`            DATE              NOT NULL          Date the loan was
                                                               opened.

  `maturity_date`          DATE              NOT NULL          Expected loan
                                                               maturity date.

  `original_loan_amount`   NUMERIC(18,2)     NOT NULL, CHECK   Original loan
                                             \> 0              principal.

  `term_months`            INTEGER           NOT NULL, CHECK   Original loan
                                             \> 0              term in months.

  `interest_rate`          NUMERIC(8,5)      NOT NULL, CHECK   Annual interest
                                             \>= 0             rate, expressed
                                                               as a percentage.

  `payment_amount`         NUMERIC(18,2)     NOT NULL, CHECK   Scheduled payment
                                             \> 0              amount.

  `created_at`             TIMESTAMPTZ       NOT NULL, DEFAULT Record creation
                                             NOW()             timestamp.
  ------------------------------------------------------------------------------

Notes: - `account_number` stores the account identifier associated with
the loan. - `payment_day` is a recurring day of the month, not a
complete date. Valid values are 1 through 31. - `interest_rate` is
stored as a percentage: `6.25000` means 6.25%. - `term_months` stores
the loan duration in months. - `payment_amount` represents the scheduled
payment amount. - The current outstanding balance is determined from the
most recent payment record, or the original loan amount if no payments
exist.

Example mortgage:

  Field                  Example
  ---------------------- ------------
  debt_name              Mortgage
  account_number         1234567890
  payment_day            1
  original_loan_amount   250000.00
  term_months            360
  interest_rate          6.25000
  payment_amount         1539.29

## 2.8 `debt_payments`

Stores payment history for each debt. Each record captures how much went
toward principal and interest.

  -----------------------------------------------------------------------
  Column            Data Type         Constraints       Description
  ----------------- ----------------- ----------------- -----------------
  `id`              SERIAL            Primary Key       Automatically
                                                        generated payment
                                                        ID.

  `debt_id`         INTEGER           NOT NULL, Foreign References
                                      Key               `debts.id`.

  `payment_date`    DATE              NOT NULL          Date the payment
                                                        was made.

  `principal`       NUMERIC(18,2)     NOT NULL, DEFAULT Amount applied to
                                      0, CHECK \>= 0    principal.

  `interest`        NUMERIC(18,2)     NOT NULL, DEFAULT Amount applied to
                                      0, CHECK \>= 0    interest.

  `loan_balance`    NUMERIC(18,2)     NOT NULL, CHECK   Remaining
                                      \>= 0             principal
                                                        immediately after
                                                        payment.

  `created_at`      TIMESTAMPTZ       NOT NULL, DEFAULT Record creation
                                      NOW()             timestamp.
  -----------------------------------------------------------------------

Notes: - Each payment must belong to an existing debt. - A debt can have
multiple payment records. - Principal and interest are stored
separately. - Interest does not reduce the outstanding principal
balance. - `loan_balance` stores the remaining principal after the
payment. - The relationship uses `ON DELETE RESTRICT`, protecting
historical payment records.

Example payment:

  Description                Amount
  ------------------- -------------
  Previous Balance      \$25,000.00
  Principal Paid           \$350.00
  Interest Paid            \$150.00
  Total Payment            \$500.00
  Remaining Balance     \$24,650.00

## 2.9 `net_worth_history`

Stores one historical net worth value for each monthly snapshot date.

| Column | Data Type | Constraints | Description |
|---|---|---|---|
| `record_date` | DATE | PRIMARY KEY | Eastern-local date of the snapshot, normally the 13th. |
| `net_worth` | NUMERIC(18,2) | NOT NULL | Total assets minus outstanding loan balances. |

Notes:
- The snapshot service records the value on the 13th at 11:59 PM
  `America/New_York` time.
- The table intentionally contains only the date and net worth value.
- The current report value is calculated dynamically and is not written
  to this table except when the scheduled snapshot runs.
- A snapshot is withheld if any investment holding is missing a usable price.


------------------------------------------------------------------------

# 3. Complete SQL Table Creation

Run these statements in order when setting up a new database. They
represent the current table definitions.

## 3.1 Investment Accounts

``` sql
CREATE TABLE IF NOT EXISTS accounts (
    id            SERIAL PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    account_type  TEXT NOT NULL,
    cash_balance  NUMERIC(18,2) NOT NULL DEFAULT 0
                  CHECK (cash_balance >= 0)
);
```

## 3.2 Transactions

``` sql
CREATE TABLE IF NOT EXISTS transactions (
    id          SERIAL PRIMARY KEY,
    account_id  INTEGER NOT NULL REFERENCES accounts(id),
    symbol      TEXT NOT NULL,
    quantity    NUMERIC(18,4) NOT NULL CHECK (quantity > 0),
    price       NUMERIC(18,4) NOT NULL CHECK (price >= 0),
    trade_date  DATE NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_transactions_account_id
    ON transactions(account_id);

CREATE INDEX IF NOT EXISTS idx_transactions_symbol
    ON transactions(symbol);
```

## 3.3 Market Prices

``` sql
CREATE TABLE IF NOT EXISTS market_prices (
    id               SERIAL PRIMARY KEY,
    symbol           TEXT NOT NULL UNIQUE
                     CHECK (symbol = UPPER(symbol)),
    current_price    NUMERIC(18,4) NOT NULL
                     CHECK (current_price >= 0),
    currency_code    CHAR(3) NOT NULL DEFAULT 'USD',
    price_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closing_price    NUMERIC(18,4)
                     CHECK (closing_price IS NULL OR closing_price >= 0),
    closing_price_date DATE,
    closing_price_updated_at TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

## 3.4 Bank Accounts

``` sql
CREATE TABLE IF NOT EXISTS bank_accounts (
    id              INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_name    TEXT NOT NULL,
    account_last4   CHAR(4) NOT NULL
                    CHECK (account_last4 ~ '^[0-9]{4}$'),
    cash_balance    NUMERIC(18,2) NOT NULL DEFAULT 0.00,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

### Bank Account Protection Trigger

``` sql
CREATE OR REPLACE FUNCTION prevent_bank_account_last4_change()
RETURNS TRIGGER AS $$
BEGIN
    IF NEW.account_last4 IS DISTINCT FROM OLD.account_last4 THEN
        RAISE EXCEPTION
            'Bank account last four digits cannot be changed';
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_bank_account_last4_immutable
    ON bank_accounts;

CREATE TRIGGER trg_bank_account_last4_immutable
BEFORE UPDATE ON bank_accounts
FOR EACH ROW
EXECUTE FUNCTION prevent_bank_account_last4_change();
```

## 3.5 401(k) Holdings Snapshots

```sql
CREATE TABLE IF NOT EXISTS "401k_fund_snapshots" (
    snapshot_date DATE NOT NULL,
    symbol TEXT NOT NULL CHECK (symbol = UPPER(BTRIM(symbol))),
    fund_name TEXT NOT NULL,
    price NUMERIC(18,4) NOT NULL CHECK (price > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (snapshot_date, symbol)
);

CREATE TABLE IF NOT EXISTS "401k_holdings" (
    snapshot_date DATE NOT NULL,
    symbol TEXT NOT NULL,
    contribution_type TEXT NOT NULL CHECK (contribution_type IN (
        'Employee Pre-tax', 'Safe Harbor Company Match', 'Employee Roth'
    )),
    quantity NUMERIC(18,6) NOT NULL CHECK (quantity >= 0),
    PRIMARY KEY (snapshot_date, symbol, contribution_type),
    FOREIGN KEY (snapshot_date, symbol)
        REFERENCES "401k_fund_snapshots" (snapshot_date, symbol)
        ON DELETE CASCADE
);
```

Run `migrations/002_create_401k_holdings.sql` for an existing installation.
The former manually maintained `"401k"` balance table is renamed to
`"401k_legacy_balances"` so its data is preserved but is no longer counted.

## 3.6 Debts

``` sql
CREATE TABLE IF NOT EXISTS debts (
    id                   SERIAL PRIMARY KEY,
    debt_name            TEXT NOT NULL,
    account_number       TEXT NOT NULL,
    payment_day          SMALLINT NOT NULL
                         CHECK (payment_day BETWEEN 1 AND 31),
    date_opened          DATE NOT NULL,
    maturity_date        DATE NOT NULL,
    original_loan_amount NUMERIC(18,2) NOT NULL
                         CHECK (original_loan_amount > 0),
    term_months          INTEGER NOT NULL
                         CHECK (term_months > 0),
    interest_rate        NUMERIC(8,5) NOT NULL
                         CHECK (interest_rate >= 0),
    payment_amount       NUMERIC(18,2) NOT NULL
                         CHECK (payment_amount > 0),
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CHECK (maturity_date >= date_opened)
);
```

## 3.7 Debt Payments

``` sql
CREATE TABLE IF NOT EXISTS debt_payments (
    id             SERIAL PRIMARY KEY,
    debt_id        INTEGER NOT NULL
                   REFERENCES debts(id) ON DELETE RESTRICT,
    payment_date   DATE NOT NULL,
    principal      NUMERIC(18,2) NOT NULL DEFAULT 0
                   CHECK (principal >= 0),
    interest       NUMERIC(18,2) NOT NULL DEFAULT 0
                   CHECK (interest >= 0),
    loan_balance   NUMERIC(18,2) NOT NULL
                   CHECK (loan_balance >= 0),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CHECK (principal + interest > 0)
);

CREATE INDEX IF NOT EXISTS idx_debt_payments_debt_id
    ON debt_payments(debt_id);

CREATE INDEX IF NOT EXISTS idx_debt_payments_payment_date
    ON debt_payments(payment_date);
```

## 3.8 Net Worth History

``` sql
CREATE TABLE IF NOT EXISTS net_worth_history (
    record_date DATE PRIMARY KEY,
    net_worth   NUMERIC(18,2) NOT NULL
);
```

------------------------------------------------------------------------

# 4. Existing Database Migration

If the database already contains the original `debts` table, do not drop
and recreate it.

Use this migration to add the newer fields while preserving existing
debt records:

``` sql
ALTER TABLE debts
    ADD COLUMN IF NOT EXISTS account_number TEXT,
    ADD COLUMN IF NOT EXISTS payment_day SMALLINT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'debts_payment_day_range_check'
          AND conrelid = 'debts'::regclass
    ) THEN
        ALTER TABLE debts
            ADD CONSTRAINT debts_payment_day_range_check
            CHECK (
                payment_day IS NULL
                OR payment_day BETWEEN 1 AND 31
            );
    END IF;
END $$;
```

Existing records will have NULL values for the new fields until they are
updated. The migration intentionally allows NULL values for existing
records. The fresh-install table definition requires both fields.

The migration above is also maintained separately in
`DEBT_COLUMNS_MIGRATION.sql`.

------------------------------------------------------------------------

# 5. Common SQL Operations

## 5.1 Add an Investment Account

``` sql
INSERT INTO accounts (
    name,
    account_type,
    cash_balance
)
VALUES (
    'Roth IRA',
    'roth_ira',
    1000.00
);
```

## 5.2 Add a Bank Account

``` sql
INSERT INTO bank_accounts (
    account_name,
    account_last4,
    cash_balance
)
VALUES (
    'Primary Checking',
    '1234',
    2500.00
);
```

## 5.3 Add a Debt

``` sql
INSERT INTO debts (
    debt_name,
    account_number,
    payment_day,
    date_opened,
    maturity_date,
    original_loan_amount,
    term_months,
    interest_rate,
    payment_amount
)
VALUES (
    'Mortgage',
    '1234567890',
    1,
    '2024-01-01',
    '2054-01-01',
    250000.00,
    360,
    6.25000,
    1539.29
);
```

## 5.4 Update Debt Information

Use the debt's unique ID when updating an existing record.

``` sql
UPDATE debts
SET
    account_number = '1234567890',
    payment_day = 1
WHERE id = 1;
```

## 5.5 Add a Debt Payment

``` sql
INSERT INTO debt_payments (
    debt_id,
    payment_date,
    principal,
    interest,
    loan_balance
)
VALUES (
    1,
    '2026-12-01',
    350.00,
    150.00,
    24650.00
);
```

## 5.6 Deposit Cash Into an Investment Account

``` sql
UPDATE accounts
SET cash_balance = cash_balance + 500.00
WHERE id = 1;
```

## 5.7 Update a Bank Account Balance

``` sql
UPDATE bank_accounts
SET
    cash_balance = 3000.00,
    updated_at = NOW()
WHERE id = 1;
```

------------------------------------------------------------------------

# 6. Useful Queries

## 6.1 Investment Accounts and Cash Balances

``` sql
SELECT
    id,
    name,
    account_type,
    cash_balance
FROM accounts
ORDER BY name;
```

## 6.2 All Transactions With Account Names

``` sql
SELECT
    t.id,
    a.name AS account_name,
    t.symbol,
    t.quantity,
    t.price,
    t.quantity * t.price AS transaction_total,
    t.trade_date
FROM transactions t
JOIN accounts a
    ON a.id = t.account_id
ORDER BY t.trade_date DESC;
```

## 6.3 Current Holdings Per Account

``` sql
SELECT
    a.name AS account_name,
    t.symbol,
    SUM(t.quantity) AS total_shares,
    ROUND(
        SUM(t.quantity * t.price) / NULLIF(SUM(t.quantity), 0),
        4
    ) AS average_cost
FROM transactions t
JOIN accounts a
    ON a.id = t.account_id
GROUP BY
    a.name,
    t.symbol
ORDER BY
    a.name,
    t.symbol;
```

## 6.4 Current Investment Values

``` sql
WITH holdings AS (
    SELECT
        account_id,
        UPPER(BTRIM(symbol)) AS symbol,
        SUM(quantity) AS shares
    FROM transactions
    GROUP BY
        account_id,
        UPPER(BTRIM(symbol))
)
SELECT
    a.name AS account_name,
    a.cash_balance,
    h.symbol,
    h.shares,
    mp.current_price,
    h.shares * mp.current_price AS current_holding_value,
    mp.price_updated_at
FROM accounts a
LEFT JOIN holdings h
    ON h.account_id = a.id
LEFT JOIN market_prices mp
    ON UPPER(BTRIM(mp.symbol)) = h.symbol
ORDER BY
    a.name,
    h.symbol;
```

## 6.5 Current Debt Balances

Returns the most recent recorded loan balance for each debt.

``` sql
SELECT
    d.id,
    d.debt_name,
    d.account_number,
    d.payment_day,
    d.original_loan_amount,
    COALESCE(
        latest.loan_balance,
        d.original_loan_amount
    ) AS current_balance
FROM debts d
LEFT JOIN LATERAL (
    SELECT dp.loan_balance
    FROM debt_payments dp
    WHERE dp.debt_id = d.id
    ORDER BY
        dp.payment_date DESC,
        dp.id DESC
    LIMIT 1
) latest ON TRUE
ORDER BY d.debt_name;
```

## 6.6 Debt Payment History

``` sql
SELECT
    d.debt_name,
    d.account_number,
    dp.payment_date,
    dp.principal,
    dp.interest,
    dp.principal + dp.interest AS total_payment,
    dp.loan_balance
FROM debt_payments dp
JOIN debts d
    ON d.id = dp.debt_id
ORDER BY
    d.debt_name,
    dp.payment_date DESC;
```

## 6.7 Total Principal and Interest Paid Per Debt

``` sql
SELECT
    d.debt_name,
    SUM(dp.principal) AS total_principal_paid,
    SUM(dp.interest) AS total_interest_paid,
    SUM(dp.principal + dp.interest) AS total_paid
FROM debts d
LEFT JOIN debt_payments dp
    ON dp.debt_id = d.id
GROUP BY
    d.id,
    d.debt_name
ORDER BY d.debt_name;
```

------------------------------------------------------------------------

# 7. Data Types and Design Decisions

### Monetary values

Monetary values use PostgreSQL `NUMERIC` rather than floating-point
types. This avoids floating-point precision errors when storing
balances, prices, and payments.

### Dates and timestamps

-   `DATE` is used for trade dates, payment dates, loan opening dates,
    and maturity dates.
-   `TIMESTAMPTZ` is used for record creation and update timestamps.

### Primary keys

Tables use automatically generated integer identifiers. Application
forms should display human-readable names while submitting the
corresponding primary key.

### Foreign keys

Foreign keys enforce relationships between records. For example, a
transaction cannot reference an investment account that does not exist.

### Historical records

Debt payments are stored individually rather than overwriting a debt's
current balance. This preserves payment history and allows the
application to calculate the remaining balance from the latest payment.

------------------------------------------------------------------------

# 8. Current Application Responsibilities

  -----------------------------------------------------------------------
  Feature                 Database Tables         Description
  ----------------------- ----------------------- -----------------------
  Investment Account      `accounts`,             Displays cash,
  Summary                 `transactions`,         holdings, and estimated
                          `market_prices`         current investment
                                                  values.

  Investment Transactions `accounts`,             Records investment
                          `transactions`          purchases and adjusts
                                                  cash balances.

  Market Price Updates    `transactions`,         Retrieves and caches
                          `market_prices`         ticker prices.

  Bank Accounts           `bank_accounts`         Tracks manually
                                                  maintained bank account
                                                  balances.

  401(k) Holdings        `"401k_fund_snapshots"`, Stores fund prices and
                          `"401k_holdings"`       quantities by contribution
                                                  type as investment assets.

  Debt Management         `debts`                 Stores loan details and
                                                  scheduled payment
                                                  information.

  Debt Payments           `debts`,                Records principal,
                          `debt_payments`         interest, and remaining
                                                  balances.
  -----------------------------------------------------------------------

------------------------------------------------------------------------

# 9. Future Expansion

Potential future additions include:

-   Investment sells
-   Dividends
-   Investment fees
-   Transfers between accounts
-   Automatic bank transaction imports
-   Historical investment prices
-   Net worth history
-   Debt payoff projections
-   Recurring transaction schedules
-   Multiple currencies and foreign exchange rates

New functionality should generally be implemented through additional
tables and relationships rather than overloading existing tables with
unrelated data.

------------------------------------------------------------------------

# 10. Important Notes

1.  The Flask application does not automatically create or migrate
    database tables. SQL changes must be applied to PostgreSQL
    separately.
2.  Existing databases should use `DEBT_COLUMNS_MIGRATION.sql` when
    adding the newer debt fields.
3.  The full debt table definitions for a fresh installation are in
    `DEBT_TABLES.sql`.
4.  Market prices are cached and may be delayed or unavailable.
5.  Investment account cash balances must be updated whenever cash is
    deposited, withdrawn, or used for purchases.
6.  Bank account balances are maintained separately from investment
    account balances.
7.  Debt payment history should be preserved. Do not overwrite
    historical payments when updating loan information.



## 3.9 Utilities Bills

```sql
CREATE TABLE IF NOT EXISTS public.utilities_bills (
    id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    bill_month date NOT NULL UNIQUE,
    water numeric(18,2),
    electric numeric(18,2),
    gas numeric(18,2),
    internet numeric(18,2),
    sewer numeric(18,2),
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT utilities_bills_month_first_day CHECK (EXTRACT(DAY FROM bill_month) = 1),
    CONSTRAINT utilities_bills_at_least_one_amount CHECK (
        water IS NOT NULL OR electric IS NOT NULL OR gas IS NOT NULL
        OR internet IS NOT NULL OR sewer IS NOT NULL
    ),
    CONSTRAINT utilities_bills_water_nonnegative CHECK (water IS NULL OR water >= 0),
    CONSTRAINT utilities_bills_electric_nonnegative CHECK (electric IS NULL OR electric >= 0),
    CONSTRAINT utilities_bills_gas_nonnegative CHECK (gas IS NULL OR gas >= 0),
    CONSTRAINT utilities_bills_internet_nonnegative CHECK (internet IS NULL OR internet >= 0),
    CONSTRAINT utilities_bills_sewer_nonnegative CHECK (sewer IS NULL OR sewer >= 0)
);
```

`bill_month` is stored as the first day of the month and is unique. Nullable utility amounts support entering a month incrementally. A complete month has all five utility amounts populated. The page calculates each monthly total and averages only complete monthly totals.
