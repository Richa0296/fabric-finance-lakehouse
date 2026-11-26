# Data dictionary — gold layer

Larkstone Outdoor Group is fictional and all data is synthetic. Amounts are in USD unless the column says
`_local` (the entity's functional currency: GBP, EUR, USD or INR). The fiscal year starts on 1 April:
*FY2027* is April 2026 to March 2027. Keys ending in `_key` are integer surrogate keys.

**Sign conventions.** `amount_local` in `fact_gl_lines` follows the ledger: debit positive, credit negative.
Every `pl_amount_*` column and every amount in `fact_pl_monthly` is in **P&L sign**: revenue and income
positive, costs negative.

## Dimensions

### dim_date — one row per day, 1 April 2024 to 31 March 2027
| Column | Type | Description |
|---|---|---|
| `date_key` | int | Primary key, `yyyymmdd` |
| `date` | date | Calendar date (mark as date table) |
| `calendar_year`, `calendar_month` | int | Calendar parts |
| `month_name`, `month_short` | string | `October`, `Oct` |
| `month_start_date` | date | First day of the month |
| `fiscal_year_number`, `fiscal_year` | int, string | `2027`, `FY2027` |
| `fiscal_period` | int | 1 = April … 12 = March |
| `fiscal_period_label` | string | `P07 Oct` |
| `fiscal_quarter` | string | `Q1` = April to June |
| `fiscal_year_period_key`, `fiscal_year_period` | int, string | `202707`, `FY2027 P07` |
| `is_closed_period` | boolean | The month has actuals (up to the last closed period) |
| `is_month_end` | boolean | Last day of the month |

### dim_entity — one row per legal entity
`entity_key` (PK), `entity_code` (UK01, DE01, US01, IN01), `entity_name`, `country`, `region`,
`functional_currency`, `finance_controller_email` (used by the Entity Controller security role).

### dim_account — one row per GL account (45)
| Column | Type | Description |
|---|---|---|
| `account_key` | int | Primary key |
| `account_code`, `account_name`, `account_label` | string | `6320`, `Cloud hosting`, `6320 Cloud hosting` |
| `normal_balance` | string | Debit or Credit; drives the P&L sign of plan data |
| `statement` | string | Level 1: Profit and loss / Balance sheet |
| `level_2`, `level_3` | string | Hierarchy groups; `level_3` is empty where the hierarchy is shallower (ragged) |
| `hierarchy_depth` | int | Number of group levels above the account |
| `hierarchy_path` | string | `Profit and loss > Operating expenses > IT and software` |
| `report_line_key` | int | P&L report line; empty for balance-sheet accounts |
| `sort_order` | int | Chart-of-accounts order |

### dim_report_line — the P&L layout (17 lines)
`report_line_key` (PK), `line_order` (10, 20, …), `line_name`, `line_type` (Detail / Subtotal), `is_subtotal`.
Subtotals (Gross profit, EBITDA, Operating profit, Profit before tax, Net profit) have no accounts; their value
is the sum of all detail lines above them.

### dim_cost_center — one row per cost-centre version (SCD type 2)
| Column | Type | Description |
|---|---|---|
| `cost_center_key` | int | Primary key; one version of one cost centre |
| `cost_center_code` | string | Business key, e.g. `UK-IT-01` |
| `cost_center_name`, `department`, `manager_email` | string | Attributes **as they were** during this version |
| `entity_code` | string | Owning entity |
| `version_no` | int | 1 = oldest |
| `valid_from`, `valid_to` | date | Version window, `valid_from` inclusive; first version opens at 1900-01-01, current one ends 9999-12-31 |
| `is_current` | boolean | Version in force today |
| `cost_center_name_current`, `department_current`, `manager_email_current` | string | Today's values repeated on every version, for *as-is* reporting |
| `is_open` | boolean | False once the cost centre is closed (no version is current) |
| `is_latest_version` | boolean | Last version of the cost centre; plan lines after a closure map here |

### dim_scenario — Actual, budgets and forecasts
`scenario_key` (PK), `scenario_id` (`ACTUAL`, `BUD_FY2027`, `FC_FY2027_6_6`, …), `scenario_type`
(Actual / Budget / Forecast), `scenario_name`, `fiscal_year`, `months_actual` (6 for a 6+6 forecast),
`is_latest_forecast` (the most recent forecast of its fiscal year).

## Facts

### fact_pl_monthly — month × entity × cost-centre version × account × scenario
| Column | Type | Description |
|---|---|---|
| `period_date_key` | int | First day of the month |
| `entity_key`, `cost_center_key`, `account_key`, `scenario_key` | int | Foreign keys; the cost-centre version is the one valid in the month |
| `amount_local` | decimal | P&L sign, functional currency |
| `amount_usd` | decimal | Actuals at the month's average rate; plans at the budget rate |
| `amount_usd_budget_rate` | decimal | Every row at the fiscal year's budget rate (*constant currency*) |

P&L accounts only. Actuals come from `fact_gl_lines`; plans from the planning submissions.

### fact_gl_lines — one row per journal line (all accounts, actuals only)
| Column | Type | Description |
|---|---|---|
| `journal_id`, `line_no` | string, int | Degenerate key |
| `period_date_key` | int | Accounting period (first day of month) |
| `posting_date_key` | int | Date the journal was posted; later than the period for prior-period adjustments |
| `entity_key`, `account_key`, `cost_center_key` | int | Foreign keys |
| `source` | string | AR, AP, Payroll, Inventory, Accrual, Fixed assets, Bank, Manual |
| `description` | string | Journal description |
| `is_prior_period_adjustment` | boolean | Posted after its period had ended |
| `debit_local`, `credit_local`, `amount_local` | decimal | Ledger amounts; `amount_local = debit − credit` |
| `amount_usd` | decimal | `amount_local` at the average rate (P&L accounts) or closing rate (balance sheet) |
| `pl_amount_local`, `pl_amount_usd` | decimal | P&L sign; empty for balance-sheet accounts |

### fact_fx_rates — month × currency
`month_date_key`, `currency`, `avg_rate`, `closing_rate`, `budget_rate`. All rates are units of currency per
1 USD, so a USD amount is `local / rate`. Rates are synthetic.

## Supporting tables (exported for a data quality page)

| Table | Purpose |
|---|---|
| `silver_dq_results` | One row per check per run: failed rows, total rows, severity, status |
| `silver_gl_quarantine` | Journal lines held back, with `quarantine_reason` and `journal_imbalance` |

## Silver and bronze tables (in the lakehouse, not exported)

| Table | Purpose |
|---|---|
| `bronze_file_manifest` | Every landing file ingested: path, size, modification time, batch, row count |
| `bronze_*` | Raw deliveries, append-only, with `_batch_id`, `_source_file`, `_ingested_at` |
| `silver_watermarks` | Last bronze batch processed per source |
| `silver_gl_journal_lines` | Validated ledger |
| `silver_cost_centers` | SCD2 history of the cost-centre master |
| `silver_fx_daily`, `silver_fx_monthly`, `silver_fx_budget_rates` | FX rates |
| `silver_plan_lines`, `silver_scenarios` | Unpivoted plans in P&L sign, scenario metadata |
