# Brokerage Transactions Schema

PostgreSQL schema for tracking buys across multiple investment accounts (Roth IRA, Brokerage, HSA, and any accounts added later).

## Overview

```
accounts 1 ──────< transactions
```

- One **account** has many **transactions**.
- Each transaction belongs to exactly one account, enforced by a foreign key.
- Adding a new account is a single `INSERT`. No schema change is needed.

---

## Tables

### `accounts`

| Column         | Type            | Constraints                          | Notes                                              |
|----------------|-----------------|--------------------------------------|----------------------------------------------------|
| `id`           | `SERIAL`        | Primary key                          | Auto-generated                                     |
| `name`         | `TEXT`          | `NOT NULL`, `UNIQUE`                 | Display name, e.g. `Roth IRA`                      |
| `account_type` | `TEXT`          | `NOT NULL`                           | Grouping key, e.g. `roth_ira`, `brokerage`, `hsa`  |
| `cash_balance` | `NUMERIC(18,2)` | `NOT NULL`, default `0`, `>= 0`      | Uninvested cash currently in the account           |

### `market_prices`

| Column             | Type            | Constraints                          | Notes                                                    |
|--------------------|-----------------|--------------------------------------|----------------------------------------------------------|
| `id`               | `SERIAL`        | Primary key                          | Auto-generated                                           |
| `symbol`           | `TEXT`          | `NOT NULL`, `UNIQUE`, uppercase       | Stock ticker, e.g. `AAPL`, `MSFT`                        |
| `current_price`    | `NUMERIC(18,4)` | `NOT NULL`, `>= 0`                    | Most recently retrieved market price                    |
| `currency_code`    | `CHAR(3)`       | `NOT NULL`, default `'USD'`           | Currency of the quoted price                             |
| `price_updated_at` | `TIMESTAMPTZ`   | `NOT NULL`, default `NOW()`           | Timestamp of the last successful price update            |
| `created_at`       | `TIMESTAMPTZ`   | `NOT NULL`, default `NOW()`           | Timestamp when the ticker was first added                |

### `transactions`

| Column       | Type            | Constraints                              | Notes                              |
|--------------|-----------------|------------------------------------------|------------------------------------|
| `id`         | `SERIAL`        | Primary key                              | Auto-generated                     |
| `account_id` | `INTEGER`       | `NOT NULL`, FK to `accounts(id)`         | Which account made the buy         |
| `symbol`     | `TEXT`          | `NOT NULL`                               | Ticker, e.g. `VTI`                 |
| `quantity`   | `NUMERIC(18,4)` | `NOT NULL`, `> 0`                        | Shares bought (fractional allowed) |
| `price`      | `NUMERIC(18,4)` | `NOT NULL`, `>= 0`                       | Price per share                    |
| `trade_date` | `DATE`          | `NOT NULL`                               | Date of the buy                    |
| `created_at` | `TIMESTAMPTZ`   | `NOT NULL`, default `now()`              | Row creation time                  |

Indexes: `idx_transactions_account_id` on `account_id`, `idx_transactions_symbol` on `symbol`.

---

## Create the schema

```sql
CREATE TABLE IF NOT EXISTS accounts (
    id            SERIAL PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    account_type  TEXT NOT NULL,
    cash_balance  NUMERIC(18,2) NOT NULL DEFAULT 0 CHECK (cash_balance >= 0),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS transactions (
    id          SERIAL PRIMARY KEY,
    account_id  INTEGER NOT NULL REFERENCES accounts(id),
    symbol      TEXT NOT NULL,
    quantity    NUMERIC(18,4) NOT NULL CHECK (quantity > 0),
    price       NUMERIC(18,4) NOT NULL CHECK (price >= 0),
    trade_date  DATE NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE market_prices (
    id              SERIAL PRIMARY KEY,
    symbol          TEXT NOT NULL UNIQUE,
    current_price   NUMERIC(18, 4) NOT NULL,
    currency_code   CHAR(3) NOT NULL DEFAULT 'USD',
    price_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT market_prices_positive_price
        CHECK (current_price >= 0),

    CONSTRAINT market_prices_symbol_uppercase
        CHECK (symbol = UPPER(symbol))
);

CREATE INDEX IF NOT EXISTS idx_transactions_account_id ON transactions(account_id);
CREATE INDEX IF NOT EXISTS idx_transactions_symbol ON transactions(symbol);

CREATE TABLE bank_accounts (
    id              INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_name    TEXT NOT NULL,
    account_last4   CHAR(4) NOT NULL
                    CHECK (account_last4 ~ '^[0-9]{4}$'),
    cash_balance    NUMERIC(18,2) NOT NULL DEFAULT 0.00,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE OR REPLACE FUNCTION prevent_bank_account_last4_change()
RETURNS TRIGGER AS $$
BEGIN
    IF NEW.account_last4 IS DISTINCT FROM OLD.account_last4 THEN
        RAISE EXCEPTION 'Bank account last four digits cannot be changed';
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_bank_account_last4_immutable
BEFORE UPDATE ON bank_accounts
FOR EACH ROW
EXECUTE FUNCTION prevent_bank_account_last4_change();


CREATE TABLE debts (
    id                  SERIAL PRIMARY KEY,
    debt_name           TEXT NOT NULL,
    date_opened         DATE NOT NULL,
    maturity_date       DATE,
    original_loan_amount NUMERIC(18,2) NOT NULL
                        CHECK (original_loan_amount > 0),
    term_months         INTEGER NOT NULL
                        CHECK (term_months > 0),
    interest_rate       NUMERIC(8,5) NOT NULL
                        CHECK (interest_rate >= 0),
    payment_amount      NUMERIC(18,2) NOT NULL
                        CHECK (payment_amount > 0),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CHECK (maturity_date IS NULL OR maturity_date >= date_opened)
);

CREATE TABLE debt_payments (
    id              SERIAL PRIMARY KEY,
    debt_id         INTEGER NOT NULL
                    REFERENCES debts(id) ON DELETE RESTRICT,
    payment_date    DATE NOT NULL,
    principal       NUMERIC(18,2) NOT NULL DEFAULT 0
                    CHECK (principal >= 0),
    interest        NUMERIC(18,2) NOT NULL DEFAULT 0
                    CHECK (interest >= 0),
    loan_balance    NUMERIC(18,2) NOT NULL
                    CHECK (loan_balance >= 0),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CHECK (principal + interest > 0)
);

CREATE INDEX idx_debt_payments_debt_id
    ON debt_payments(debt_id);

CREATE INDEX idx_debt_payments_payment_date
    ON debt_payments(payment_date);

```

### Adding `cash_balance` to an existing `accounts` table

```sql
ALTER TABLE accounts
    ADD COLUMN IF NOT EXISTS cash_balance NUMERIC(18,2) NOT NULL DEFAULT 0
    CHECK (cash_balance >= 0);
```

---

## Examples

### Add an account

```sql
INSERT INTO accounts (name, account_type, cash_balance)
VALUES ('Roth IRA', 'roth_ira', 1000.00);

-- Several at once, safe to re-run
INSERT INTO accounts (name, account_type) VALUES
    ('Brokerage', 'brokerage'),
    ('HSA',       'hsa')
ON CONFLICT (name) DO NOTHING;
```

### Add a transaction (a buy)

The account is looked up by name, so you never hardcode IDs:

```sql
INSERT INTO transactions (account_id, symbol, quantity, price, trade_date)
SELECT id, 'VTI', 10, 245.50, '2026-12-14'
FROM accounts
WHERE name = 'Roth IRA';
```

### Add a transaction and deduct the cash in one step

`cash_balance` is a stored value, so it only stays correct if you update it whenever cash moves. Wrapping the buy and the deduction in one transaction keeps them in sync. If the account lacks the cash, the `CHECK` constraint fails and the whole thing rolls back.

```sql
BEGIN;

INSERT INTO transactions (account_id, symbol, quantity, price, trade_date)
SELECT id, 'VTI', 10, 245.50, '2026-12-14'
FROM accounts
WHERE name = 'Roth IRA';

UPDATE accounts
SET cash_balance = cash_balance - (10 * 245.50)
WHERE name = 'Roth IRA';

COMMIT;
```

### Deposit cash

```sql
UPDATE accounts
SET cash_balance = cash_balance + 500.00
WHERE name = 'Brokerage';
```

### Insert into market_prices

```sql
INSERT INTO market_prices (symbol, current_price)
VALUES ('AAPL', 0)
ON CONFLICT (symbol) DO NOTHING;
```

### Add a bank account

```sql
INSERT INTO bank_accounts (
    account_name,
    account_last4,
    cash_balance
)
VALUES ( 'Foodtility', '1234', 123.45 );
```

---

## Useful queries

### All transactions with account names

```sql
SELECT a.name, t.symbol, t.quantity, t.price, t.trade_date
FROM transactions t
JOIN accounts a ON a.id = t.account_id
ORDER BY t.trade_date DESC;
```

### Holdings per account

```sql
SELECT a.name,
       t.symbol,
       SUM(t.quantity)                                   AS shares,
       ROUND(SUM(t.quantity * t.price) / SUM(t.quantity), 4) AS avg_cost
FROM transactions t
JOIN accounts a ON a.id = t.account_id
GROUP BY a.name, t.symbol
ORDER BY a.name, t.symbol;
```

### Cash and total invested per account

```sql
SELECT a.name,
       a.cash_balance,
       COALESCE(SUM(t.quantity * t.price), 0) AS total_invested
FROM accounts a
LEFT JOIN transactions t ON t.account_id = a.id
GROUP BY a.id, a.name, a.cash_balance
ORDER BY a.name;
```

---

## Notes

- **Money types:** `NUMERIC` is used for all money to avoid floating-point rounding errors.
- **Foreign key protection:** an account with transactions can't be deleted, and a transaction can't reference an account that doesn't exist.
- **Buys only:** the schema has no sell side yet. To add sells later, add a `side` column (`'buy'` or `'sell'`) rather than using negative quantities. Dividends and fees are cleaner in their own tables.
- **Cash drift:** if you ever insert a transaction without adjusting `cash_balance`, the two will disagree. A trigger on `transactions` can automate the deduction if you want that guarantee.
