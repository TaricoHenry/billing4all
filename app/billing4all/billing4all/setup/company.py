"""Set up a site for one company from a file in companies/. Safe to run again after editing the file.

bench --site <site> execute billing4all.setup.company.apply --kwargs '{"path": "/path/to/company.json"}'
"""

import json
import os

import frappe
from frappe.utils import flt, now_datetime

from billing4all import billing
from billing4all.setup import fields
from billing4all.vat import EXEMPT, STANDARD, ZERO, template_name


def apply(path):
    with open(path, encoding="utf-8") as handle:
        conf = json.load(handle)
    finish_erpnext_setup(conf["company"])
    fields.ensure()
    company = conf["company"]["name"]
    if conf["company"].get("currency_symbol"):
        frappe.db.set_value("Currency", conf["company"]["currency"], "symbol", conf["company"]["currency_symbol"])
    vat_setup(company, flt(conf["settings"].get("vat_rate", 14)))
    settings = frappe.get_single("Billing4All Settings")
    settings.update({**conf["settings"], "company": company})
    if conf.get("logo_file"):
        settings.logo = logo(os.path.join(os.path.dirname(path), conf["logo_file"]))
    settings.save()
    frappe.db.set_single_value("CRM Settings", "default_valid_till", str(conf.get("quote_valid_days", 30)))
    billing.ensure_year(now_datetime())
    for line in conf.get("business_lines", []):
        save("Business Line", line["line_name"], line)
        line_accounts(line["line_name"], company)
        if not frappe.db.exists("Item Group", line["line_name"]):
            frappe.get_doc({"doctype": "Item Group", "item_group_name": line["line_name"],
                            "parent_item_group": root("Item Group")}).insert()
    for item in conf.get("items", []):
        save("Item", item["item_code"], {
            "item_name": item["item_code"], "stock_uom": "Nos", "is_stock_item": 0,
            "item_group": item["business_line"],
            "item_defaults": [{"company": company, **line_accounts(item["business_line"], company)}], **item})
    for plan in conf.get("plans", []):
        if not frappe.db.exists("Billing Plan", plan["plan_name"]):  # staff change prices on the plan, so never reset them
            save("Billing Plan", plan["plan_name"], plan)
    for mode in conf.get("payment_methods", []):
        payment_method(mode, company)
    for doctype, layout in (("Sales Invoice", "Billing4All Invoice"), ("Quotation", "Billing4All Quote")):
        frappe.make_property_setter({"doctype": doctype, "doctype_or_field": "DocType",
                                     "property": "default_print_format", "value": layout})
    frappe.db.commit()
    print(f"{company} is ready")


def logo(path):
    """Public, because it is printed on papers that go to customers."""
    with open(path, "rb") as handle:
        content = handle.read()
    existing = frappe.db.get_value("File", {"file_name": os.path.basename(path), "is_private": 0}, "file_url")
    if existing and frappe.get_doc("File", {"file_url": existing}).get_content() == content:
        return existing
    return frappe.get_doc({"doctype": "File", "file_name": os.path.basename(path), "is_private": 0, "content": content}).insert().file_url


def finish_erpnext_setup(company):
    if frappe.db.exists("Company", company["name"]):
        return
    from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

    year = now_datetime().year
    result = setup_complete({
        "language": "English", "country": company["country"], "timezone": company["timezone"],
        "currency": company["currency"], "company_name": company["name"], "company_abbr": company["abbr"],
        "chart_of_accounts": "Standard", "fy_start_date": f"{year}-01-01", "fy_end_date": f"{year}-12-31",
        "setup_demo": 0, "enable_telemetry": 0})
    if not frappe.db.exists("Company", company["name"]):
        frappe.throw(f"ERPNext setup did not finish: {result}")
    # A new site starts on India time, so to a company further west its background jobs look like they were made
    # in the future, and none would run for hours.
    frappe.clear_cache()
    frappe.db.sql("update `tabScheduled Job Type` set creation = %s where creation > %s", (now_datetime(), now_datetime()))
    frappe.db.set_single_value("System Settings", "enable_scheduler", 1)


def vat_setup(company, rate):
    parent = frappe.db.get_value("Account", {"company": company, "account_name": "Duties and Taxes"})
    account = ensure_account("VAT Payable", company, parent, account_type="Tax", tax_rate=rate)
    purchases = ensure_account("VAT on Purchases", company, frappe.db.get_value("Account", account, "parent_account"),
                               account_type="Tax", tax_rate=rate)
    # Chosen on a supplier's bill only when the supplier charged VAT.
    save("Purchase Taxes and Charges Template", template_name("VAT", company), {
        "title": "VAT", "company": company,
        "taxes": [{"charge_type": "On Net Total", "category": "Total", "add_deduct_tax": "Add",
                   "account_head": purchases, "description": f"VAT {rate:g}%", "rate": rate}]})
    save("Sales Taxes and Charges Template", template_name("VAT", company), {
        "title": "VAT", "company": company,
        "taxes": [{"charge_type": "On Net Total", "account_head": account, "description": f"VAT {rate:g}%", "rate": rate}]})
    for kind in (ZERO, EXEMPT):
        save("Item Tax Template", template_name(kind, company), {
            "title": kind, "company": company, "taxes": [{"tax_type": account, "tax_rate": 0}, {"tax_type": purchases, "tax_rate": 0}]})


def payment_method(name, company):
    """Cash uses the cash account; anything else gets its own bank-type account, so balances can be checked."""
    if name == "Cash":
        account = frappe.db.get_value("Account", {"company": company, "account_type": "Cash", "is_group": 0})
    else:
        parent = frappe.db.get_value("Account", {"company": company, "account_type": "Bank", "is_group": 1})
        account = ensure_account(name, company, parent, account_type="Bank")
    save("Mode of Payment", name, {"mode_of_payment": name, "enabled": 1, "type": "Cash" if name == "Cash" else "Bank",
                                   "accounts": [{"company": company, "default_account": account}]})


def line_accounts(line, company):
    """Each business line has its own sales and cost accounts, so profit and loss shows them separately."""
    income = frappe.db.get_value("Account", {"company": company, "account_name": "Direct Income", "is_group": 1})
    costs = frappe.db.get_value("Account", {"company": company, "account_name": "Direct Expenses", "is_group": 1})
    return {
        "income_account": ensure_account(f"{line} Sales", company, income, account_type="Income Account"),
        "expense_account": ensure_account(f"{line} Costs", company, costs, account_type="Expense Account"),
    }


def ensure_account(name, company, parent, **values):
    existing = frappe.db.get_value("Account", {"company": company, "account_name": name, "is_group": 0})
    if existing:
        return existing
    if not parent:
        frappe.throw(f"No parent account found for {name}")
    return frappe.get_doc({"doctype": "Account", "company": company, "account_name": name,
                           "parent_account": parent, **values}).insert().name


def root(doctype):
    return frappe.db.get_value(doctype, {"is_group": 1, "parent_" + frappe.scrub(doctype): ("in", ("", None))})


def save(doctype, name, values):
    doc = frappe.get_doc(doctype, name) if frappe.db.exists(doctype, name) else frappe.new_doc(doctype)
    doc.update(values)
    doc.save()
    return doc
