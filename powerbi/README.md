# Power BI build guide

How to build the finance semantic model and report on top of the gold layer in Power BI Desktop.
Save the result in this folder as both `larkstone_finance.pbix` and a Power BI Project
(`File > Save as > .pbip`) so the model and measures are readable on GitHub.

## 1. Load the gold tables

Recommended source: the Parquet files in `gold_export/parquet/`.

1. `Transform data > Manage parameters > New`: name `GoldFolder`, type Text, value = full path to `gold_export/parquet`.
2. For each table: `Get data > Parquet`, then replace the path in the formula bar with `GoldFolder & "\dim_date.parquet"` (and so on).
3. Name each query exactly as the file (`dim_date`, `fact_pl_monthly`, ...). The measure file relies on these names.

Load: `dim_date`, `dim_entity`, `dim_account`, `dim_report_line`, `dim_cost_center`, `dim_scenario`,
`fact_pl_monthly`, `fact_gl_lines`, `fact_fx_rates`, and optionally `silver_dq_results` and
`silver_gl_quarantine` for a data quality page.

Alternative: `gold_export/finance_gold.xlsx`. If you use Excel, set all `*_key` columns to **Whole number**
and `account_code` to **Text** in Power Query.

## 2. Relationships

All one-to-many and single direction, dimension filters fact.

| From (one) | To (many) | Active |
|---|---|---|
| `dim_date[date_key]` | `fact_pl_monthly[period_date_key]` | yes |
| `dim_date[date_key]` | `fact_gl_lines[period_date_key]` | yes |
| `dim_date[date_key]` | `fact_gl_lines[posting_date_key]` | **no** (used via `USERELATIONSHIP`) |
| `dim_date[date_key]` | `fact_fx_rates[month_date_key]` | yes |
| `dim_entity[entity_key]` | `fact_pl_monthly[entity_key]` | yes |
| `dim_entity[entity_key]` | `fact_gl_lines[entity_key]` | yes |
| `dim_account[account_key]` | `fact_pl_monthly[account_key]` | yes |
| `dim_account[account_key]` | `fact_gl_lines[account_key]` | yes |
| `dim_report_line[report_line_key]` | `dim_account[report_line_key]` | yes |
| `dim_cost_center[cost_center_key]` | `fact_pl_monthly[cost_center_key]` | yes |
| `dim_cost_center[cost_center_key]` | `fact_gl_lines[cost_center_key]` | yes |
| `dim_scenario[scenario_key]` | `fact_pl_monthly[scenario_key]` | yes |

`fact_gl_lines` holds actuals only, so it has no scenario relationship.

Model settings:

- Mark `dim_date` as a date table on `dim_date[date]`; turn off Auto date/time.
- Sort `fiscal_period_label` and `month_name` by `fiscal_period`; `fiscal_year_period` by `fiscal_year_period_key`;
  `line_name` by `line_order`; `account_label` by `sort_order`; `scenario_name` by `scenario_key`.
- Hierarchies:
  - `dim_date`: Fiscal year > Fiscal quarter > Fiscal period
  - `dim_account`: Statement > Level 2 > Level 3 > Account label
  - `dim_cost_center`: Department (current) > Cost centre
- The account hierarchy is **ragged** (for example *Discounts and returns* has no level 3). In Tabular Editor
  or TMDL, set *Hide members* to *Hide blank members* on the hierarchy so the matrix does not show empty rows.
- Hide every `*_key` column, `amount_*` columns (use measures), and the `_current` columns you do not expose.

## 3. Measures

Create an empty `_Measures` table (`Enter data`), then load [`measures.dax`](measures.dax) through DAX query view.

| Display folder | Measures | Format |
|---|---|---|
| Scenarios | Actual, Actual (Constant Currency), Budget, Budget (Closed Periods), Forecast, Outlook, Selected Scenario | `$#,0,"K"` (thousands) |
| Scenarios | Actual (Local Currency) | `#,0` (shown only for one currency) |
| Variances | Var vs Budget, Var vs Budget (Constant Currency), FX Impact, Outlook vs Budget | `+$#,0,"K";-$#,0,"K"` |
| Variances | Var vs Budget %, Outlook vs Budget % | `+0.0%;-0.0%` |
| P&L | P&L Actual, P&L Budget, P&L Outlook, P&L Full-Year Budget, P&L Var vs Budget | `$#,0,"K"` |
| P&L | P&L Var vs Budget %, P&L % of Net Revenue | `0.0%` |
| KPIs | Net Revenue, Gross Profit, EBITDA, Net Profit (and Budget / Outlook variants), Opex, Opex Budget, Opex Overspend | `$#,0.0,,"M"` (millions) |
| KPIs | Gross Margin %, EBITDA Margin %, Net Margin % | `0.0%` |
| Time | Actual YTD, Budget YTD, Var vs Budget YTD, Actual PY, Actual Rolling 12M | `$#,0,"K"` |
| Time | Actual YoY % | `0.0%` |
| Forecast quality | Selected Forecast, Forecast Error % | `$#,0,"K"` / `0.0%` |
| Ledger | GL Amount (P&L sign), Prior-Period Adjustments, GL Amount by Posting Date | `$#,0` |
| Ledger | GL Lines, GL Journals | `#,0` |
| FX | Average Rate, Closing Rate, Budget Rate | `0.0000` |
| FX | Rate vs Budget % | `+0.0%;-0.0%` |

**Why every variance is "positive = good".** Amounts are stored in P&L sign (revenue positive, costs negative).
Spending less than budget on a cost line gives a less negative actual, so `actual − budget` is positive; selling
more than budget is positive too. One rule, one colour measure (`Variance Colour`), no per-line sign logic.

## 4. Model features worth showing

**Calculation group `Time Intelligence`** (Model view > Calculation group), fiscal year ending 31 March:

```dax
Current = SELECTEDMEASURE ()
MTD     = CALCULATE ( SELECTEDMEASURE (), DATESMTD ( dim_date[date] ) )
QTD     = CALCULATE ( SELECTEDMEASURE (), DATESQTD ( dim_date[date] ) )
YTD     = CALCULATE ( SELECTEDMEASURE (), DATESYTD ( dim_date[date], "3/31" ) )
PY      = CALCULATE ( SELECTEDMEASURE (), SAMEPERIODLASTYEAR ( dim_date[date] ) )
YoY %   = VAR _py = CALCULATE ( SELECTEDMEASURE (), SAMEPERIODLASTYEAR ( dim_date[date] ) )
          RETURN DIVIDE ( SELECTEDMEASURE () - _py, ABS ( _py ) )          -- format string: "0.0%"
```

**Calculation group `P&L Logic`** (optional, replaces the four `P&L ...` measures with one item):

```dax
Apply layout =
VAR _order = SELECTEDVALUE ( dim_report_line[line_order] )
RETURN IF ( SELECTEDVALUE ( dim_report_line[is_subtotal] ),
            CALCULATE ( SELECTEDMEASURE (), REMOVEFILTERS ( dim_report_line ), dim_report_line[line_order] < _order ),
            SELECTEDMEASURE () )
```

**Row-level security** (Modeling > Manage roles):

| Role | Table | Filter | Who |
|---|---|---|---|
| Entity Controller | `dim_entity` | `[finance_controller_email] = USERPRINCIPALNAME ()` | sees one legal entity |
| Cost Centre Manager | `dim_cost_center` | `[manager_email_current] = USERPRINCIPALNAME ()` | sees their cost centres, **including history from before they took over** |
| Group Finance | — | no filter | everything |

The cost-centre role filters on the **current** manager on purpose: a manager who inherits a cost centre needs its
history to manage the budget. Filtering on `manager_email` instead would show each manager only their own tenure.
Test with `Modeling > View as > Other user`, for example `r.alvarez@larkstone.example` (took over US marketing in
October 2025) or `controller.de@larkstone.example`.

**As-was versus as-is organisation.** Put `dim_cost_center[department]` on a matrix for *as-was* (the organisation
at the time of each posting) and `[department_current]` for *as-is* (today's organisation applied to all history).
A field parameter over the two columns lets users switch.

**Field parameters**: one for the comparison (`Budget`, `Forecast`, `Actual PY`) and one for the breakdown
(`Entity`, `Department (current)`, `Report line`, `Account`), so one variance chart serves many questions.

## 5. Report pages

| Page | Question it answers | Key visuals |
|---|---|---|
| Executive summary | Are we on plan, and where will we land? | KPI cards (Net revenue, EBITDA, Net profit) with Var vs Budget; Outlook vs Budget; monthly Actual / Budget / Forecast line |
| Income statement | Which lines drive the gap? | Matrix on `dim_report_line[line_name]` with P&L Actual, Budget, Var, Var %, % of revenue; subtotal rows in bold via conditional formatting on `is_subtotal` |
| Variance bridge | How do we get from budget to actual? | Waterfall: Budget EBITDA → variance by report line → Actual EBITDA |
| Entities and FX | Is it performance or currency? | Table per entity: Actual, Actual (Constant Currency), FX Impact, Var vs Budget (Constant Currency); rate vs budget line per currency |
| Cost centres | Who is over budget? | Opex vs Opex Budget by department (as-was / as-is switch), top overspends, drill to accounts |
| Forecast | How good are our forecasts? | Budget vs 3+9 vs 6+6 vs Outlook by month; Forecast Error % |
| Ledger detail (drill-through) | Which journals are behind this number? | `fact_gl_lines` table: journal, posting date, source, description, amount; prior-period adjustments flagged |
| Data quality | Can I trust it? | `silver_dq_results` by run; quarantined journals by reason |

## In Fabric instead of Desktop

With a Fabric capacity, skip step 1: create a Direct Lake semantic model on the lakehouse with the `dim_*` and
`fact_*` tables, and apply steps 2 to 5 unchanged.
