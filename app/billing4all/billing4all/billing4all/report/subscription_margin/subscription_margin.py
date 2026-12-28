"""What each running subscription brings in and costs per month, so different terms can be compared."""

import frappe
from frappe import _
from frappe.utils import cint, flt


def execute(filters=None):
    low = flt(frappe.db.get_single_value("Billing4All Settings", "low_margin"))
    rows = []
    for name in frappe.get_all("Billing Subscription", {"status": ("!=", "Cancelled"), **(filters or {})}, pluck="name", order_by="customer, name"):
        sub = frappe.get_doc("Billing Subscription", name)
        listed, term = sub.plan_doc().price_for(sub.term_months), cint(sub.term_months)
        price = flt(sub.unit_price() * sub.quantity / term, 2)
        row = {"subscription": name, "customer": sub.customer, "plan": sub.plan, "term_months": term, "quantity": sub.quantity,
               "status": sub.status, "price": price}
        if listed and listed.cost:
            row["cost"] = flt(listed.cost * sub.quantity / term, 2)
            row["margin"] = flt(price - row["cost"], 2)
            row["percent"] = flt(100 * row["margin"] / price, 1) if price else -100
            row["check"] = _("Loss") if row["margin"] < 0 else _("Low") if row["percent"] < low else ""
        else:
            row["check"] = _("No cost entered")
        rows.append(row)
    rows.sort(key=lambda r: r.get("percent", -1000))
    money = {"fieldtype": "Currency", "width": 130}
    return [
        {"fieldname": "subscription", "label": _("Subscription"), "fieldtype": "Link", "options": "Billing Subscription", "width": 130},
        {"fieldname": "customer", "label": _("Customer"), "fieldtype": "Link", "options": "Customer", "width": 180},
        {"fieldname": "plan", "label": _("Plan"), "fieldtype": "Link", "options": "Billing Plan", "width": 180},
        {"fieldname": "term_months", "label": _("Term"), "fieldtype": "Data", "width": 60},
        {"fieldname": "quantity", "label": _("Seats"), "fieldtype": "Int", "width": 60},
        {"fieldname": "status", "label": _("Status"), "fieldtype": "Data", "width": 90},
        {"fieldname": "price", "label": _("Price per month"), **money},
        {"fieldname": "cost", "label": _("Cost per month"), **money},
        {"fieldname": "margin", "label": _("Margin per month"), **money},
        {"fieldname": "percent", "label": _("Margin %"), "fieldtype": "Data", "width": 80},
        {"fieldname": "check", "label": _("Check"), "fieldtype": "Data", "width": 130},
    ], rows
