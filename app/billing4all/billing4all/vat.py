"""VAT on invoices. The item decides if it sets its own treatment, otherwise its business line does."""

import frappe
from frappe import _

STANDARD, ZERO, EXEMPT = "Standard", "Zero-rated", "Exempt"
FROM_LINE = "Use business line"


def treatment(item_code):
    item = frappe.get_cached_doc("Item", item_code)
    if item.get("vat_treatment") and item.vat_treatment != FROM_LINE:
        return item.vat_treatment
    if not item.get("business_line"):
        frappe.throw(_("Item {0} needs a business line, so its VAT is known.").format(item_code))
    return frappe.get_cached_value("Business Line", item.business_line, "vat_treatment")


def template_name(kind, company):
    return f"{kind} - {frappe.get_cached_value('Company', company, 'abbr')}"


def apply_to_invoice(doc, method=None):
    settings = frappe.get_cached_doc("Billing4All Settings")
    if not settings.company or doc.company != settings.company:
        return
    if doc.get("is_return") and doc.get("return_against"):
        return  # a credit note keeps the VAT of the invoice it reverses
    doc.taxes_and_charges = None
    doc.set("taxes", [])
    for row in doc.items:
        if not row.item_code:
            frappe.throw(_("Row {0}: choose an item.").format(row.idx))
        kind = treatment(row.item_code)
        row.vat_treatment = kind if settings.vat_registered else None
        row.item_tax_template = (
            template_name(kind, doc.company) if settings.vat_registered and kind != STANDARD else None
        )
    if settings.vat_registered:
        doc.taxes_and_charges = template_name("VAT", doc.company)
        for tax in frappe.get_cached_doc("Sales Taxes and Charges Template", doc.taxes_and_charges).taxes:
            doc.append(
                "taxes",
                {
                    "charge_type": tax.charge_type,
                    "account_head": tax.account_head,
                    "description": tax.description,
                    "rate": tax.rate,
                },
            )
