#!/usr/bin/env python3
"""Source-system simulator for the Larkstone Outdoor Group finance lakehouse.

Larkstone Outdoor Group is a fictional outdoor-equipment retailer with four legal entities
(UK, Germany, US, India). This script writes the files its ERP, treasury and planning systems
would drop into the lakehouse landing zone:

  erp/gl/gl_journal_lines_YYYY-MM.csv        general ledger journal lines, one file per closed month
  erp/master/cost_centers_YYYY-MM-DD.csv     month-start snapshot of the cost-centre master
  erp/master/chart_of_accounts.csv           parent-child account hierarchy
  erp/master/entities.csv                    legal entities and functional currencies
  treasury/fx/fx_rates_YYYY-MM.json          daily FX rates, units of currency per 1 USD
  planning/budget_fx_rates.csv               budget rate per fiscal year and currency
  planning/plan_<scenario>.csv               budget and forecast submissions, one column per month

Usage
  python source_simulator/generate.py --through 2026-09     # initial history load
  python source_simulator/generate.py --through 2026-10     # next month's delivery

Everything is generated from a fixed seed, so a month's files are identical on every run, and a file
is only (re)written when its content changes. That lets the pipeline demonstrate a real incremental load.

The data is synthetic. Several business scenarios are planted on purpose so the reporting has something
to find; they are listed in SCENARIOS below and in the project README.
"""
import argparse
import csv
import io
import json
import math
import os
import random
from collections import defaultdict
from datetime import date, timedelta

SEED = 20240401
FIRST_PERIOD = (2024, 4)      # first month of actuals (start of FY2025)
LAST_PERIOD = (2026, 10)      # last month the simulator can deliver
FX_START = (2024, 3)          # FX history starts one month earlier, for the FY2025 budget rate

SCENARIOS = """
Planted business scenarios (FY2027 = April 2026 to March 2027):
  1. Germany: revenue falls about 7% while the budget assumed +5%; discounts rise from 3% to 5.5%;
     restructuring consultancy; the Munich logistics hub closes in October 2026 (inventory write-down
     and accelerated depreciation); a hiring freeze keeps personnel costs under budget.
  2. UK: digital marketing runs at 4.8% of revenue against a 3.5% budget.
  3. Group: cloud hosting 18% over budget and inbound freight 3.2% of revenue against 2.5%.
  4. India: local-currency revenue beats budget, but the rupee weakens against the budget rate,
     so reported USD revenue is lower than local performance suggests (FX headwind).
  5. Organisation changes: wholesale teams move to a new department (April 2025), a marketing
     manager changes (October 2025), IT moves into Group Technology, a marketplace cost centre
     opens and the Munich hub closes (October 2026).
"""

# ============================================================================ calendar helpers


def add_months(y, m, n):
    i = y * 12 + (m - 1) + n
    return i // 12, i % 12 + 1


def month_range(start, end):
    out, cur = [], start
    while cur <= end:
        out.append(cur)
        cur = add_months(cur[0], cur[1], 1)
    return out


def fiscal_year(p):
    return p[0] + 1 if p[1] >= 4 else p[0]


def fiscal_index(p):
    return (p[1] - 4) % 12          # 0 = April


def fiscal_months(fy):
    return [add_months(fy - 1, 4, i) for i in range(12)]


def ym(p):
    return f"{p[0]:04d}-{p[1]:02d}"


def last_day(p):
    ny, nm = add_months(p[0], p[1], 1)
    return date(ny, nm, 1) - timedelta(days=1)


def business_days(p):
    d, end, out = date(p[0], p[1], 1), last_day(p), []
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


MONTH_COLUMNS = ["Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec", "Jan", "Feb", "Mar"]

# ============================================================================ reference data

ENTITIES = {
    "UK01": dict(name="Larkstone Outdoor UK Ltd", country="United Kingdom", currency="GBP", region="EMEA",
                 controller="controller.uk@larkstone.example", unit=1,
                 revenue=1.6e6, growth_actual={2025: 1.05, 2026: 1.04, 2027: 1.05},
                 growth_plan={2025: 1.06, 2026: 1.05, 2027: 1.06},
                 salary=58_000, pay_rise=0.04, social=0.138, tax=0.25, hiring=1.02,
                 office_rent=30_000, agency=18_000, legal=9_000, consulting=12_000, insurance=10_000,
                 depreciation=36_000, interest_expense=7_000, interest_income=2_000, cloud=20_000,
                 travel_per_head=400, software_per_head=160, hardware_per_head=32, training_per_head=40,
                 audit_fee=120_000),
    "DE01": dict(name="Larkstone Outdoor GmbH", country="Germany", currency="EUR", region="EMEA",
                 controller="controller.de@larkstone.example", unit=1,
                 revenue=1.5e6, growth_actual={2025: 1.03, 2026: 1.02, 2027: 0.93},
                 growth_plan={2025: 1.04, 2026: 1.04, 2027: 1.05},
                 salary=60_000, pay_rise=0.035, social=0.20, tax=0.30, hiring=1.03,
                 office_rent=25_000, agency=15_000, legal=8_000, consulting=10_000, insurance=9_000,
                 depreciation=32_000, interest_expense=6_000, interest_income=0, cloud=18_000,
                 travel_per_head=420, software_per_head=170, hardware_per_head=35, training_per_head=45,
                 audit_fee=110_000),
    "US01": dict(name="Larkstone Outdoor Inc.", country="United States", currency="USD", region="Americas",
                 controller="controller.us@larkstone.example", unit=1,
                 revenue=3.2e6, growth_actual={2025: 1.08, 2026: 1.08, 2027: 1.07},
                 growth_plan={2025: 1.10, 2026: 1.09, 2027: 1.09},
                 salary=88_000, pay_rise=0.04, social=0.0765, tax=0.21, hiring=1.05,
                 office_rent=45_000, agency=30_000, legal=15_000, consulting=20_000, insurance=18_000,
                 depreciation=70_000, interest_expense=22_000, interest_income=4_000, cloud=60_000,
                 travel_per_head=600, software_per_head=220, hardware_per_head=45, training_per_head=55,
                 audit_fee=240_000),
    "IN01": dict(name="Larkstone Outdoor India Pvt Ltd", country="India", currency="INR", region="APAC",
                 controller="controller.in@larkstone.example", unit=80,
                 revenue=6.0e7, growth_actual={2025: 1.22, 2026: 1.25, 2027: 1.26},
                 growth_plan={2025: 1.20, 2026: 1.20, 2027: 1.22},
                 salary=1_700_000, pay_rise=0.09, social=0.12, tax=0.25, hiring=1.06,
                 office_rent=1_000_000, agency=1_200_000, legal=600_000, consulting=800_000, insurance=500_000,
                 depreciation=2_800_000, interest_expense=450_000, interest_income=0, cloud=1_500_000,
                 travel_per_head=18_000, software_per_head=9_000, hardware_per_head=2_500, training_per_head=3_000,
                 audit_fee=4_000_000),
}

# code, name, department, entity, kind, heads, site rent, opened, closed (first month absent)
_CC = [
    ("UK-SAL-01", "Retail Sales UK", "Sales", "UK01", "sales", 15, 0, None, None),
    ("UK-SAL-02", "Wholesale Sales UK", "Sales", "UK01", "sales", 5, 0, None, None),
    ("UK-MKT-01", "Marketing UK", "Marketing", "UK01", "marketing", 4, 0, None, None),
    ("UK-OPS-01", "Distribution Centre Leeds", "Operations", "UK01", "operations", 15, 70_000, None, None),
    ("UK-FIN-01", "Finance UK", "Finance", "UK01", "finance", 4, 0, None, None),
    ("UK-HR-01", "People UK", "Human Resources", "UK01", "hr", 2, 0, None, None),
    ("UK-IT-01", "IT UK", "IT", "UK01", "it", 4, 0, None, None),
    ("UK-MGT-01", "Leadership UK", "Management", "UK01", "management", 2, 0, None, None),
    ("DE-SAL-01", "Retail Sales Germany", "Sales", "DE01", "sales", 13, 0, None, None),
    ("DE-SAL-02", "Wholesale Sales Germany", "Sales", "DE01", "sales", 5, 0, None, None),
    ("DE-MKT-01", "Marketing Germany", "Marketing", "DE01", "marketing", 3, 0, None, None),
    ("DE-OPS-01", "Logistics Hub Hamburg", "Operations", "DE01", "operations", 10, 55_000, None, None),
    ("DE-OPS-02", "Logistics Hub Munich", "Operations", "DE01", "operations", 5, 45_000, None, (2026, 10)),
    ("DE-FIN-01", "Finance Germany", "Finance", "DE01", "finance", 3, 0, None, None),
    ("DE-HR-01", "People Germany", "Human Resources", "DE01", "hr", 2, 0, None, None),
    ("DE-IT-01", "IT Germany", "IT", "DE01", "it", 3, 0, None, None),
    ("DE-MGT-01", "Leadership Germany", "Management", "DE01", "management", 2, 0, None, None),
    ("US-SAL-01", "Retail Sales US", "Sales", "US01", "sales", 16, 0, None, None),
    ("US-SAL-02", "Wholesale Sales US", "Sales", "US01", "sales", 6, 0, None, None),
    ("US-ECM-01", "E-commerce US", "Digital", "US01", "ecommerce", 5, 0, None, None),
    ("US-ECM-02", "Marketplaces US", "Digital", "US01", "ecommerce", 3, 0, (2026, 10), None),
    ("US-MKT-01", "Marketing US", "Marketing", "US01", "marketing", 5, 0, None, None),
    ("US-OPS-01", "Fulfilment Centre Reno", "Operations", "US01", "operations", 16, 140_000, None, None),
    ("US-FIN-01", "Finance US", "Finance", "US01", "finance", 5, 0, None, None),
    ("US-HR-01", "People US", "Human Resources", "US01", "hr", 3, 0, None, None),
    ("US-IT-01", "IT US", "IT", "US01", "it", 5, 0, None, None),
    ("US-MGT-01", "Leadership US", "Management", "US01", "management", 3, 0, None, None),
    ("IN-SAL-01", "Sales India", "Sales", "IN01", "sales", 14, 0, None, None),
    ("IN-MKT-01", "Marketing India", "Marketing", "IN01", "marketing", 3, 0, None, None),
    ("IN-OPS-01", "Warehouse Pune", "Operations", "IN01", "operations", 10, 2_000_000, None, None),
    ("IN-FIN-01", "Finance India", "Finance", "IN01", "finance", 5, 0, None, None),
    ("IN-HR-01", "People India", "Human Resources", "IN01", "hr", 3, 0, None, None),
    ("IN-ITS-01", "IT Shared Services", "IT", "IN01", "it", 20, 0, None, None),
    ("IN-MGT-01", "Leadership India", "Management", "IN01", "management", 2, 0, None, None),
]
COST_CENTERS = [dict(zip(["code", "name", "department", "entity", "kind", "heads", "rent", "opened", "closed"], r))
                for r in _CC]
CC_BY_CODE = {c["code"]: c for c in COST_CENTERS}

_FIRST = ["a", "b", "c", "d", "e", "f", "g", "h", "j", "k", "l", "m", "n", "p", "r", "s", "t", "v"]
_LAST = ["okafor", "schmidt", "patel", "nguyen", "walsh", "fischer", "reyes", "iyer", "brennan", "kowalski",
         "haddad", "lindqvist", "moreau", "tanaka", "osei", "varga", "duarte", "sato", "keller", "rao",
         "hughes", "becker", "silva", "kapoor", "murphy", "weber", "ortiz", "nair", "clarke", "wagner",
         "lopez", "menon", "price", "hoffmann", "garcia"]
MANAGERS = {c["code"]: f"{_FIRST[i % len(_FIRST)]}.{_LAST[i % len(_LAST)]}@larkstone.example"
            for i, c in enumerate(COST_CENTERS)}

# Organisation changes applied to the cost-centre master from the given snapshot date onwards.
ORG_CHANGES = [
    (date(2025, 4, 1), "UK-SAL-02", {"department": "Wholesale & Partnerships"}),
    (date(2025, 4, 1), "DE-SAL-02", {"department": "Wholesale & Partnerships"}),
    (date(2025, 4, 1), "US-SAL-02", {"department": "Wholesale & Partnerships"}),
    (date(2025, 10, 1), "US-MKT-01", {"manager_email": "r.alvarez@larkstone.example"}),
    (date(2026, 10, 1), "UK-IT-01", {"department": "Group Technology", "name": "Group Technology UK",
                                     "manager_email": "s.mehta@larkstone.example"}),
    (date(2026, 10, 1), "DE-IT-01", {"department": "Group Technology", "name": "Group Technology Germany",
                                     "manager_email": "s.mehta@larkstone.example"}),
    (date(2026, 10, 1), "US-IT-01", {"department": "Group Technology", "name": "Group Technology US",
                                     "manager_email": "s.mehta@larkstone.example"}),
    (date(2026, 10, 1), "IN-ITS-01", {"department": "Group Technology"}),
]

# Chart of accounts: node, name, parent, type, normal balance (accounts only)
COA = [
    ("PL", "Profit and loss", None, "Group", None),
    ("REV", "Net revenue", "PL", "Group", None),
    ("REV-PRD", "Product revenue", "REV", "Group", None),
    ("4010", "Revenue - footwear", "REV-PRD", "Account", "Credit"),
    ("4020", "Revenue - apparel", "REV-PRD", "Account", "Credit"),
    ("4030", "Revenue - equipment", "REV-PRD", "Account", "Credit"),
    ("REV-SVC", "Service revenue", "REV", "Group", None),
    ("4040", "Repairs and rentals", "REV-SVC", "Account", "Credit"),
    ("4900", "Discounts and returns", "REV", "Account", "Debit"),
    ("COS", "Cost of sales", "PL", "Group", None),
    ("5010", "Cost of goods sold - footwear", "COS", "Account", "Debit"),
    ("5020", "Cost of goods sold - apparel", "COS", "Account", "Debit"),
    ("5030", "Cost of goods sold - equipment", "COS", "Account", "Debit"),
    ("5040", "Inbound freight", "COS", "Account", "Debit"),
    ("5050", "Inventory write-downs", "COS", "Account", "Debit"),
    ("OPEX", "Operating expenses", "PL", "Group", None),
    ("PERS", "Personnel", "OPEX", "Group", None),
    ("6010", "Salaries and wages", "PERS", "Account", "Debit"),
    ("6020", "Bonus", "PERS", "Account", "Debit"),
    ("6030", "Social security", "PERS", "Account", "Debit"),
    ("6040", "Pension", "PERS", "Account", "Debit"),
    ("6050", "Contractors and temporary staff", "PERS", "Account", "Debit"),
    ("MKT", "Marketing", "OPEX", "Group", None),
    ("6110", "Digital advertising", "MKT", "Account", "Debit"),
    ("6120", "Events and sponsorship", "MKT", "Account", "Debit"),
    ("6130", "Agency fees", "MKT", "Account", "Debit"),
    ("FAC", "Facilities", "OPEX", "Group", None),
    ("6210", "Rent", "FAC", "Account", "Debit"),
    ("6220", "Utilities", "FAC", "Account", "Debit"),
    ("6230", "Repairs and maintenance", "FAC", "Account", "Debit"),
    ("ITC", "IT and software", "OPEX", "Group", None),
    ("6310", "Software subscriptions", "ITC", "Account", "Debit"),
    ("6320", "Cloud hosting", "ITC", "Account", "Debit"),
    ("6330", "Hardware", "ITC", "Account", "Debit"),
    ("TRV", "Travel", "OPEX", "Group", None),
    ("6410", "Travel", "TRV", "Account", "Debit"),
    ("6420", "Meals and entertainment", "TRV", "Account", "Debit"),
    ("PRF", "Professional fees", "OPEX", "Group", None),
    ("6510", "Legal fees", "PRF", "Account", "Debit"),
    ("6520", "Audit and accounting", "PRF", "Account", "Debit"),
    ("6530", "Consulting", "PRF", "Account", "Debit"),
    ("OTH", "Other operating expenses", "OPEX", "Group", None),
    ("6610", "Insurance", "OTH", "Account", "Debit"),
    ("6620", "Bank charges", "OTH", "Account", "Debit"),
    ("6630", "Training", "OTH", "Account", "Debit"),
    ("DNA", "Depreciation and amortisation", "PL", "Group", None),
    ("7010", "Depreciation", "DNA", "Account", "Debit"),
    ("7020", "Amortisation", "DNA", "Account", "Debit"),
    ("FIN", "Net finance costs", "PL", "Group", None),
    ("7110", "Interest income", "FIN", "Account", "Credit"),
    ("7120", "Interest expense", "FIN", "Account", "Debit"),
    ("TAX", "Income tax", "PL", "Group", None),
    ("8010", "Income tax expense", "TAX", "Account", "Debit"),
    ("BS", "Balance sheet", None, "Group", None),
    ("ASSETS", "Assets", "BS", "Group", None),
    ("1010", "Cash at bank", "ASSETS", "Account", "Debit"),
    ("1100", "Trade receivables", "ASSETS", "Account", "Debit"),
    ("1200", "Inventory", "ASSETS", "Account", "Debit"),
    ("1510", "Accumulated depreciation", "ASSETS", "Account", "Credit"),
    ("LIAB", "Liabilities", "BS", "Group", None),
    ("2010", "Trade payables", "LIAB", "Account", "Credit"),
    ("2100", "Accrued liabilities", "LIAB", "Account", "Credit"),
    ("2200", "Payroll liabilities", "LIAB", "Account", "Credit"),
    ("2300", "Income tax payable", "LIAB", "Account", "Credit"),
]
NORMAL = {r[0]: r[4] for r in COA if r[3] == "Account"}
PL_ACCOUNTS = {r[0] for r in COA if r[3] == "Account" and r[0][0] in "45678"}

# product revenue account, share of revenue, COGS account, COGS ratio
PRODUCTS = [("4010", 0.36, "5010", 0.50), ("4020", 0.39, "5020", 0.45),
            ("4030", 0.20, "5030", 0.58), ("4040", 0.05, None, 0.0)]
SEASON = [1.00, 1.08, 1.18, 1.22, 1.12, 0.95, 0.90, 1.05, 1.20, 0.76, 0.70, 0.84]   # Apr..Mar
SEASON_MEAN = sum(SEASON) / 12
EVENTS = [0.6, 1.8, 1.8, 0.8, 0.6, 0.6, 0.7, 1.6, 1.0, 0.5, 0.5, 0.5]
WINTER = [0.8, 0.7, 0.6, 0.6, 0.6, 0.8, 1.0, 1.3, 1.5, 1.6, 1.4, 1.1]
AUDIT = [0.05, 0.25, 0.25] + [0.05] * 9
PAY_MULT = {"management": 2.2, "it": 1.2, "finance": 1.1, "sales": 1.0, "ecommerce": 1.05,
            "marketing": 1.0, "hr": 0.95, "operations": 0.7}
FIXED_ACCOUNTS = {"6210", "6610", "7010", "7020", "7110", "7120", "6130"}
VENDORS = {
    "5040": "Freightline Logistics", "6050": "Staffwise Agency", "6110": "AdReach Media",
    "6120": "Summit Events", "6130": "Northlight Creative", "6210": "Landlord", "6220": "GridPower Utilities",
    "6230": "FixRight Maintenance", "6310": "Cloudnote Software", "6320": "Stratus Cloud", "6330": "Byteworks Hardware",
    "6410": "Corporate travel card", "6420": "Corporate travel card", "6510": "Hale & Partners Legal",
    "6520": "Auditor", "6530": "Clearpath Consulting", "6610": "Shieldline Insurance", "6630": "Learnwell Training",
}
AP_INVOICES = {"5040": 3, "6050": 3, "6110": 4, "6120": 2, "6130": 1, "6210": 1, "6230": 2, "6310": 3,
               "6320": 1, "6330": 2, "6410": 8, "6420": 6, "6510": 2, "6520": 1, "6530": 2, "6610": 1, "6630": 2}

# ============================================================================ the P&L model


def is_active(cc, p):
    return (cc["opened"] is None or p >= cc["opened"]) and (cc["closed"] is None or p < cc["closed"])


def plan_knows(cc, p):
    """Budgets only contain cost centres that already existed; a later closure is not anticipated."""
    return cc["opened"] is None


def revenue_index(e, fy, mode):
    cfg, idx = ENTITIES[e], 1.0
    for f in range(2025, fy):
        idx *= cfg["growth_actual"][f]
    return idx * (cfg["growth_plan"][fy] if mode == "plan" else cfg["growth_actual"][fy])


def channel_shares(e, p, mode):
    if e == "UK01":
        return {"UK-SAL-01": 0.62, "UK-SAL-02": 0.38}
    if e == "DE01":
        return {"DE-SAL-01": 0.50, "DE-SAL-02": 0.50}
    if e == "IN01":
        return {"IN-SAL-01": 1.0}
    if mode == "actual" and p >= (2026, 10):
        return {"US-SAL-01": 0.45, "US-SAL-02": 0.30, "US-ECM-01": 0.18, "US-ECM-02": 0.07}
    return {"US-SAL-01": 0.45, "US-SAL-02": 0.30, "US-ECM-01": 0.25}


def heads(cc, fy, mode):
    h = cc["heads"] * ENTITIES[cc["entity"]]["hiring"] ** (fy - 2025)
    if mode == "actual" and fy == 2027:
        if cc["entity"] == "DE01":
            h *= 0.92                    # hiring freeze
        if cc["code"] == "IN-ITS-01":
            h *= 1.10                    # shared-services growth ahead of plan
    return h


def pl_model(e, p, mode):
    """Expected P&L of one entity for one month: {(cost_center, account): amount}.

    Local currency, natural sign (positive = the account's normal balance). mode is 'actual' or 'plan'.
    """
    cfg = ENTITIES[e]
    fy, fi = fiscal_year(p), fiscal_index(p)
    infl = 1.03 ** (fy - 2025)
    actual = mode == "actual"
    out = defaultdict(float)

    def add(cc, acct, amount):
        if amount:
            out[(cc, acct)] += amount

    active = [c for c in COST_CENTERS if c["entity"] == e and (is_active(c, p) if actual else plan_knows(c, p))]
    kind = defaultdict(list)
    for c in active:
        kind[c["kind"]].append(c)

    revenue = cfg["revenue"] * revenue_index(e, fy, mode) * SEASON[fi] / SEASON_MEAN
    shares = channel_shares(e, p, mode)
    discount = 0.055 if (actual and e == "DE01" and fy == 2027) else 0.03
    for cc, share in shares.items():
        for acct, mix, _, _ in PRODUCTS:
            add(cc, acct, revenue * share * mix)
        add(cc, "4900", revenue * share * 0.95 * discount)

    ops = kind["operations"]
    rent_total = sum(c["rent"] for c in ops)
    freight = 0.032 if (actual and fy == 2027) else 0.025
    for o in ops:
        w = o["rent"] / rent_total
        for _, mix, cogs_acct, ratio in PRODUCTS:
            if cogs_acct:
                add(o["code"], cogs_acct, revenue * mix * ratio * w)
        add(o["code"], "5040", revenue * freight * w)
        if actual:
            add(o["code"], "5050", revenue * 0.012 * w if p[1] in (3, 6, 9, 12) else 0)
        else:
            add(o["code"], "5050", revenue * 0.003 * w)
    if actual and e == "DE01" and p == (2026, 10):
        add("DE-OPS-01", "5050", 120_000)          # Munich closure: stock written down

    total_heads = 0.0
    bonus = 0.08
    if actual and fy == 2027:
        bonus = {"DE01": 0.03, "US01": 0.09}.get(e, 0.08)
    for c in active:
        h = heads(c, fy, mode)
        total_heads += h
        pay = h * cfg["salary"] * (1 + cfg["pay_rise"]) ** (fy - 2025) * PAY_MULT[c["kind"]] / 12
        add(c["code"], "6010", pay)
        add(c["code"], "6020", pay * bonus)
        add(c["code"], "6030", pay * cfg["social"])
        add(c["code"], "6040", pay * 0.05)
        if c["kind"] == "operations":
            add(c["code"], "6050", pay * 0.08 * SEASON[fi] / SEASON_MEAN)
        if c["kind"] == "it":
            add(c["code"], "6050", pay * 0.10)
        if c["kind"] in ("sales", "ecommerce", "management"):
            add(c["code"], "6410", cfg["travel_per_head"] * h * infl)
            add(c["code"], "6420", cfg["travel_per_head"] * h * infl * 0.3)

    mkt = kind["marketing"][0]["code"]
    digital = 0.048 if (actual and e == "UK01" and fy == 2027) else 0.035
    add(mkt, "6110", revenue * digital)
    add(mkt, "6120", revenue * 0.008 * EVENTS[fi])
    add(mkt, "6130", cfg["agency"] * infl)

    for o in ops:
        rent = o["rent"] * infl
        add(o["code"], "6210", rent)
        add(o["code"], "6220", rent * 0.18 * WINTER[fi])
        add(o["code"], "6230", rent * 0.05)
    mgt = kind["management"][0]["code"]
    add(mgt, "6210", cfg["office_rent"] * infl)
    add(mgt, "6220", cfg["office_rent"] * infl * 0.15 * WINTER[fi])

    it = kind["it"][0]["code"]
    cloud = cfg["cloud"] * 1.15 ** (fy - 2025) * (1.18 if (actual and fy == 2027) else 1.0)
    add(it, "6310", cfg["software_per_head"] * total_heads * infl)
    add(it, "6320", cloud)
    add(it, "6330", cfg["hardware_per_head"] * total_heads)

    consulting = cfg["consulting"] * infl * (2.5 if (actual and e == "DE01" and fy == 2027) else 1.0)
    add(mgt, "6510", cfg["legal"] * infl)
    add(mgt, "6530", consulting)

    fin = kind["finance"][0]["code"]
    add(fin, "6520", cfg["audit_fee"] * infl * AUDIT[fi])
    add(fin, "6610", cfg["insurance"] * infl)
    add(fin, "6620", revenue * 0.002)
    add(kind["hr"][0]["code"], "6630", cfg["training_per_head"] * total_heads)

    depreciation = cfg["depreciation"] * 1.05 ** (fy - 2025)
    add(fin, "7010", depreciation + (90_000 if (actual and e == "DE01" and p == (2026, 10)) else 0))
    add(fin, "7020", depreciation * 0.25)
    add(fin, "7110", cfg["interest_income"])
    add(fin, "7120", cfg["interest_expense"])
    return out


def pl_sign(acct, natural):
    """Convert a natural-sign amount to P&L sign (revenue positive, costs negative)."""
    return natural if NORMAL[acct] == "Credit" else -natural


def add_tax(e, amounts, fin_cc):
    pbt = sum(pl_sign(a, v) for (_, a), v in amounts.items() if a in PL_ACCOUNTS and a != "8010")
    amounts[(fin_cc, "8010")] = max(pbt, 0) * ENTITIES[e]["tax"]
    return amounts


def fin_cc_of(e):
    return next(c["code"] for c in COST_CENTERS if c["entity"] == e and c["kind"] == "finance")

# ============================================================================ actual journals


class Ledger:
    def __init__(self, rng):
        self.rng = rng
        self.journals = []          # every clean journal
        self.seq = defaultdict(int)

    def journal(self, e, period, posting_date, source, lines, description):
        """lines: (account, cost_center, debit, credit)."""
        self.seq[(e, period)] += 1
        jid = f"{e}-{period[0]}{period[1]:02d}-{self.seq[(e, period)]:06d}"
        self.journals.append(dict(journal_id=jid, entity=e, period=period, posting_date=posting_date,
                                  source=source, description=description,
                                  lines=[(a, cc, round(d, 2), round(c, 2)) for a, cc, d, c in lines]))

    def split(self, amount, n):
        amount = round(amount, 2)
        if n <= 1 or amount < n:
            return [amount]
        w = [self.rng.gammavariate(2.0, 1.0) for _ in range(n)]
        total = sum(w)
        parts = [round(amount * x / total, 2) for x in w[:-1]]
        parts.append(round(amount - sum(parts), 2))
        return [x for x in parts if x > 0]


NOISE = {"4": 0.05, "5": 0.03, "6": 0.08, "7": 0.0, "8": 0.0}


def actual_amounts(rng, e, p):
    base = pl_model(e, p, "actual")
    noisy = {}
    for (cc, acct), v in base.items():
        sigma = 0.0 if acct in FIXED_ACCOUNTS else NOISE[acct[0]]
        noisy[(cc, acct)] = v * max(0.5, rng.gauss(1.0, sigma))
    return add_tax(e, noisy, fin_cc_of(e))


def post_month(ledger, e, p, amounts, utility_accruals):
    rng = ledger.rng
    days = business_days(p)
    month_end = days[-1]

    def day():
        return rng.choice(days)

    payroll = defaultdict(list)
    for (cc, acct), amount in sorted(amounts.items()):
        if amount <= 0.005:
            continue
        if acct in ("4010", "4020", "4030", "4040"):
            for i, part in enumerate(ledger.split(amount, 30)):
                ledger.journal(e, p, day(), "AR", [("1100", cc, part, 0), (acct, cc, 0, part)],
                               f"Customer invoice SI-{rng.randint(100000, 999999)}")
        elif acct == "4900":
            ledger.journal(e, p, month_end, "AR", [(acct, cc, amount, 0), ("1100", cc, 0, amount)],
                           "Monthly discounts and returns")
        elif acct in ("5010", "5020", "5030"):
            for wk, part in enumerate(ledger.split(amount, 4)):
                ledger.journal(e, p, days[min(len(days) - 1, (wk + 1) * len(days) // 4 - 1)], "Inventory",
                               [(acct, cc, part, 0), ("1200", cc, 0, part)], "Cost of goods shipped")
        elif acct == "5050":
            ledger.journal(e, p, month_end, "Manual", [(acct, cc, amount, 0), ("1200", cc, 0, amount)],
                           "Inventory provision")
        elif acct in ("6010", "6020", "6030", "6040"):
            payroll[cc].append((acct, amount))
        elif acct == "6220":
            # accrue this month's estimate; next month reverse it and book the supplier invoice
            estimate = round(amount * max(0.7, rng.gauss(1.0, 0.1)), 2)
            prev = utility_accruals.get((e, cc))
            if prev:
                ledger.journal(e, p, days[0], "Accrual", [("2100", cc, prev[0], 0), (acct, cc, 0, prev[0])],
                               "Reversal of utilities accrual")
                ledger.journal(e, p, day(), "AP", [(acct, cc, prev[1], 0), ("2010", cc, 0, prev[1])],
                               f"{VENDORS[acct]} invoice")
            ledger.journal(e, p, month_end, "Accrual", [(acct, cc, estimate, 0), ("2100", cc, 0, estimate)],
                           "Utilities accrual")
            utility_accruals[(e, cc)] = (estimate, round(amount, 2))
        elif acct == "6620":
            ledger.journal(e, p, month_end, "Bank", [(acct, cc, amount, 0), ("1010", cc, 0, amount)], "Bank charges")
        elif acct in ("7010", "7020"):
            ledger.journal(e, p, month_end, "Fixed assets", [(acct, cc, amount, 0), ("1510", cc, 0, amount)],
                           "Monthly depreciation run" if acct == "7010" else "Monthly amortisation run")
        elif acct == "7110":
            ledger.journal(e, p, month_end, "Bank", [("1010", cc, amount, 0), (acct, cc, 0, amount)], "Interest received")
        elif acct == "7120":
            ledger.journal(e, p, month_end, "Bank", [(acct, cc, amount, 0), ("1010", cc, 0, amount)], "Loan interest")
        elif acct == "8010":
            ledger.journal(e, p, month_end, "Manual", [(acct, cc, amount, 0), ("2300", cc, 0, amount)],
                           "Monthly income tax provision")
        else:
            for part in ledger.split(amount, AP_INVOICES.get(acct, 2)):
                ledger.journal(e, p, day(), "AP", [(acct, cc, part, 0), ("2010", cc, 0, part)],
                               f"{VENDORS.get(acct, 'Supplier')} invoice")
    pay_day = days[max(0, len(days) - 4)]
    for cc, rows in sorted(payroll.items()):
        total = round(sum(round(a, 2) for _, a in rows), 2)
        ledger.journal(e, p, pay_day, "Payroll", [(a, cc, v, 0) for a, v in rows] + [("2200", cc, 0, total)],
                       "Monthly payroll")


def prior_period_adjustments(ledger, e, p):
    """Reclasses for the previous month, posted in the first days of this month."""
    rng, prev = ledger.rng, add_months(p[0], p[1], -1)
    ccs = [c["code"] for c in COST_CENTERS if c["entity"] == e and is_active(c, prev)]
    for _ in range(3):
        a, b = rng.sample(ccs, 2)
        amt = round(rng.uniform(300, 4000) * ENTITIES[e]["unit"], 2)
        acct = rng.choice(["6410", "6310", "6130", "6630"])
        ledger.journal(e, prev, business_days(p)[1], "Manual", [(acct, a, amt, 0), (acct, b, 0, amt)],
                       "Prior period reclass")


def build_ledger(rng):
    ledger = Ledger(rng)
    accruals = {}
    for p in month_range(FIRST_PERIOD, LAST_PERIOD):
        for e in ENTITIES:
            if p > FIRST_PERIOD:
                prior_period_adjustments(ledger, e, p)
            post_month(ledger, e, p, actual_amounts(rng, e, p), accruals)
    return ledger


def delivery_month(j):
    """A journal arrives in the file of the month it was posted in."""
    return (j["posting_date"].year, j["posting_date"].month)

# ============================================================================ GL files with data issues


def gl_rows(ledger, rng):
    """Returns {file month: [csv rows]} including the planted data-quality issues."""
    by_file = defaultdict(list)
    for j in ledger.journals:
        by_file[delivery_month(j)].append(j)

    issues = defaultdict(int)
    out = {}
    months = sorted(by_file)
    for i, fm in enumerate(months):
        rows = []
        journals = [dict(j, lines=list(j["lines"])) for j in by_file[fm]]
        for j in journals:
            r = rng.random()
            if r < 0.001 and j["lines"][0][2] > 0:
                a, cc, d, c = j["lines"][0]
                j["lines"][0] = (a, cc, round(d + rng.uniform(0.01, 9.99), 2), c)
                issues["unbalanced"] += 1
            elif r < 0.0013:
                j["lines"] = [(a, cc.replace("-", ""), d, c) for a, cc, d, c in j["lines"]]
                issues["unknown_cost_center"] += 1
            elif r < 0.0015 and j["source"] == "AP":
                j["lines"] = [("6999" if a[0] == "6" else a, cc, d, c) for a, cc, d, c in j["lines"]]
                issues["unknown_account"] += 1
        if i > 0:   # the ERP interface re-sends a handful of the previous file's journals
            prev = [j for j in by_file[months[i - 1]] if j["source"] in ("AP", "AR")]
            resent = rng.sample(prev, max(1, len(prev) // 200))
            issues["duplicates"] += len(resent)
            journals += resent
        for j in journals:
            e = j["entity"]
            posted = j["posting_date"].strftime("%d/%m/%Y" if e == "IN01" else "%Y-%m-%d")
            for n, (a, cc, d, c) in enumerate(j["lines"], start=1):
                code = " de01 " if (e == "DE01" and rng.random() < 0.02) else e
                rows.append([j["journal_id"], n, code, ym(j["period"]), posted, a, cc,
                             f"{d:.2f}" if d else "", f"{c:.2f}" if c else "", ENTITIES[e]["currency"],
                             j["source"], j["description"]])
        out[fm] = rows
    return out, issues

# ============================================================================ planning files


def ledger_actuals(ledger, e, months):
    """Ledger actuals by (cost centre, account, month), natural sign, as the planning tool imports them."""
    acc = defaultdict(float)
    for j in ledger.journals:
        if j["entity"] == e and j["period"] in months:
            for a, cc, d, c in j["lines"]:
                if a in PL_ACCOUNTS:
                    acc[(cc, a, j["period"])] += (d - c) if NORMAL[a] == "Debit" else (c - d)
    return acc


PLANS = [
    # id, type, name, fiscal year, months of actuals, weight of the latest trend, delivered
    ("BUD_FY2025", "Budget", "Budget FY2025", 2025, 0, 0.0, (2024, 3)),
    ("BUD_FY2026", "Budget", "Budget FY2026", 2026, 0, 0.0, (2025, 3)),
    ("FC_FY2026_6_6", "Forecast", "Forecast FY2026 (6+6)", 2026, 6, 0.5, (2025, 10)),
    ("BUD_FY2027", "Budget", "Budget FY2027", 2027, 0, 0.0, (2026, 3)),
    ("FC_FY2027_3_9", "Forecast", "Forecast FY2027 (3+9)", 2027, 3, 0.6, (2026, 7)),
    ("FC_FY2027_6_6", "Forecast", "Forecast FY2027 (6+6)", 2027, 6, 0.9, (2026, 10)),
]


def plan_rows(ledger, plan):
    pid, ptype, name, fy, n_actual, w, delivered = plan
    months = fiscal_months(fy)
    rows = []
    for e in ENTITIES:
        values = defaultdict(lambda: [0.0] * 12)
        actuals = ledger_actuals(ledger, e, set(months[:n_actual]))
        for i, p in enumerate(months):
            if i < n_actual:
                for (cc, a, pp), v in actuals.items():
                    if pp == p:
                        values[(cc, a)][i] += v
                continue
            plan = add_tax(e, pl_model(e, p, "plan"), fin_cc_of(e))
            if w == 0:
                month = plan
            else:
                trend = add_tax(e, pl_model(e, p, "actual"), fin_cc_of(e))
                month = defaultdict(float)
                for key in set(plan) | set(trend):
                    cc = CC_BY_CODE[key[0]]
                    change = cc["opened"] or cc["closed"]
                    if change and delivered >= change:
                        month[key] = trend.get(key, 0.0)            # planners know about the opening / closure
                    elif change:
                        month[key] = plan.get(key, 0.0)             # not yet announced: keep the budget view
                    else:
                        month[key] = w * trend.get(key, 0.0) + (1 - w) * plan.get(key, 0.0)
            for key, v in month.items():
                values[key][i] += v
        cur = ENTITIES[e]["currency"]
        for (cc, a), vals in sorted(values.items()):
            if all(abs(v) < 0.5 for v in vals):
                continue
            cells = [round(v) for v in vals]
            if pid == "BUD_FY2027":          # this year's template was exported with thousands separators
                cells = [f"{v:,}" for v in cells]
            rows.append([pid, ptype, name, fy, e, cc, a, cur] + cells)
    return rows

# ============================================================================ FX rates

FX_PATHS = {"GBP": (0.792, 0.744, 4), "EUR": (0.925, 0.879, 4), "INR": (83.3, 90.9, 3)}


def fx_series(rng):
    days = [d for p in month_range(FX_START, LAST_PERIOD) for d in business_days(p)]
    series = {}
    for ccy, (start, end, dp) in FX_PATHS.items():
        x, vals = 0.0, []
        for i, d in enumerate(days):
            trend = start * (end / start) ** (i / (len(days) - 1))
            x = 0.97 * x + rng.gauss(0, 0.0035)
            vals.append(round(trend * math.exp(x), dp))
        series[ccy] = dict(zip(days, vals))
    return days, series

# ============================================================================ writing


def write_if_changed(path, text, written):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    written.append(path)


def to_csv(header, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue()


def cc_snapshot(snapshot_date):
    p = (snapshot_date.year, snapshot_date.month)
    rows = []
    for c in COST_CENTERS:
        if not is_active(c, p):
            continue
        attrs = dict(name=c["name"], department=c["department"], manager_email=MANAGERS[c["code"]])
        for when, code, change in ORG_CHANGES:
            if code == c["code"] and snapshot_date >= when:
                attrs.update(change)
        rows.append([snapshot_date.isoformat(), c["code"], attrs["name"], attrs["department"], c["entity"],
                     attrs["manager_email"], "Active"])
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--through", default=ym(LAST_PERIOD), help="last closed period to deliver, YYYY-MM")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "lakehouse", "Files", "landing"))
    args = ap.parse_args()
    through = tuple(int(x) for x in args.through.split("-"))
    if not FIRST_PERIOD <= through <= LAST_PERIOD:
        raise SystemExit(f"--through must be between {ym(FIRST_PERIOD)} and {ym(LAST_PERIOD)}")
    out = os.path.abspath(args.out)

    rng = random.Random(SEED)
    ledger = build_ledger(rng)
    gl, issues = gl_rows(ledger, rng)
    fx_days, fx = fx_series(random.Random(SEED + 1))

    written = []
    master = os.path.join(out, "erp", "master")
    write_if_changed(os.path.join(master, "entities.csv"), to_csv(
        ["entity_code", "entity_name", "country", "functional_currency", "region", "finance_controller_email"],
        [[k, v["name"], v["country"], v["currency"], v["region"], v["controller"]] for k, v in ENTITIES.items()]),
        written)
    write_if_changed(os.path.join(master, "chart_of_accounts.csv"), to_csv(
        ["account_code", "account_name", "parent_code", "node_type", "normal_balance", "sort_order"],
        [[c, n, p or "", t, nb or "", i * 10] for i, (c, n, p, t, nb) in enumerate(COA, start=1)]), written)

    for p in month_range(FIRST_PERIOD, through):
        snap = date(p[0], p[1], 1)
        write_if_changed(os.path.join(master, f"cost_centers_{snap.isoformat()}.csv"), to_csv(
            ["snapshot_date", "cost_center_code", "cost_center_name", "department", "entity_code",
             "manager_email", "status"], cc_snapshot(snap)), written)
        write_if_changed(os.path.join(out, "erp", "gl", f"gl_journal_lines_{ym(p)}.csv"), to_csv(
            ["journal_id", "line_no", "entity_code", "period", "posting_date", "account_code", "cost_center_code",
             "debit", "credit", "currency", "source", "description"], gl[p]), written)

    for p in month_range(FX_START, through):
        doc = {"base_currency": "USD", "quote": "units of currency per 1 USD", "month": ym(p),
               "source": "Larkstone Treasury (synthetic)",
               "rates": [{"date": d.isoformat(), "currency": c, "rate": fx[c][d]}
                         for d in fx_days if (d.year, d.month) == p for c in FX_PATHS]}
        write_if_changed(os.path.join(out, "treasury", "fx", f"fx_rates_{ym(p)}.json"),
                         json.dumps(doc, indent=1) + "\n", written)

    delivered_plans = [pl for pl in PLANS if pl[6] <= through]
    budget_rates = []
    for fy in sorted({pl[3] for pl in delivered_plans if pl[1] == "Budget"}):
        march = (fy - 1, 3)
        budget_rates.append([fy, "USD", 1])
        for c, (_, _, dp) in FX_PATHS.items():
            vals = [v for d, v in fx[c].items() if (d.year, d.month) == march]
            budget_rates.append([fy, c, round(sum(vals) / len(vals), dp)])
    write_if_changed(os.path.join(out, "planning", "budget_fx_rates.csv"),
                     to_csv(["fiscal_year", "currency", "budget_rate"], budget_rates), written)
    for pl in delivered_plans:
        write_if_changed(os.path.join(out, "planning", f"plan_{pl[0]}.csv"), to_csv(
            ["scenario_id", "scenario_type", "scenario_name", "fiscal_year", "entity_code", "cost_center_code",
             "account_code", "currency"] + MONTH_COLUMNS, plan_rows(ledger, pl)), written)

    print(f"Landing zone: {os.path.relpath(out)}  (delivered through {ym(through)})")
    print(f"Files written or changed: {len(written)}")
    for path in written[-12:]:
        print("  ", os.path.relpath(path, out))
    if len(written) > 12:
        print(f"   ... and {len(written) - 12} more")
    lines = sum(len(gl[p]) for p in month_range(FIRST_PERIOD, through))
    print(f"GL journal lines delivered: {lines:,}")
    print("Data issues planted across all months:", dict(issues))


if __name__ == "__main__":
    main()
