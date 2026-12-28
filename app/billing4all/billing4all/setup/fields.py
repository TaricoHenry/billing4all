"""Fields this app adds to standard ERPNext records. Safe to run again."""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

VAT = "Standard\nZero-rated\nExempt"


def ensure():
    for role, desk in (("Billing API", 0), ("Billing Staff", 1)):
        if not frappe.db.exists("Role", role):
            frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": desk}).insert(ignore_permissions=True)
    staff_rights()
    create_custom_fields(
        {
            "Item": [
                {
                    "fieldname": "business_line",
                    "label": "Business line",
                    "fieldtype": "Link",
                    "options": "Business Line",
                    "insert_after": "item_group",
                    "in_standard_filter": 1,
                },
                {
                    "fieldname": "vat_treatment",
                    "label": "VAT treatment",
                    "fieldtype": "Select",
                    "options": "Use business line\n" + VAT,
                    "default": "Use business line",
                    "insert_after": "business_line",
                },
            ],
            "Quotation": [
                {"fieldname": "accepted_on", "label": "Accepted on", "fieldtype": "Datetime", "insert_after": "valid_till",
                 "read_only": 1, "no_copy": 1, "allow_on_submit": 1},
                {"fieldname": "work_status", "label": "Work", "fieldtype": "Select", "options": "\nTo install\nInstalled",
                 "insert_after": "accepted_on", "read_only": 1, "no_copy": 1, "allow_on_submit": 1, "in_list_view": 1,
                 "in_standard_filter": 1, "depends_on": "accepted_on"},
                {"fieldname": "accepted_customer", "label": "Billed to", "fieldtype": "Link", "options": "Customer",
                 "insert_after": "work_status", "read_only": 1, "no_copy": 1, "allow_on_submit": 1, "hidden": 1},
                {"fieldname": "accepted_invoice", "label": "Invoice", "fieldtype": "Link", "options": "Sales Invoice",
                 "insert_after": "accepted_customer", "read_only": 1, "no_copy": 1, "allow_on_submit": 1},
            ],
            "Quotation Item": [
                {"fieldname": "billing_plan", "label": "Subscription plan", "fieldtype": "Link", "options": "Billing Plan",
                 "insert_after": "item_code", "description": "Only for a subscription. Leave empty for a one-off sale."},
                {"fieldname": "term_months", "label": "Term (months)", "fieldtype": "Select", "options": "\n1\n3\n6\n12",
                 "insert_after": "billing_plan", "depends_on": "billing_plan", "mandatory_depends_on": "billing_plan"},
                {"fieldname": "vat_treatment", "label": "VAT treatment", "fieldtype": "Data",
                 "insert_after": "description", "read_only": 1},
            ],
            "Customer": [
                {"fieldname": "no_overdue_steps", "label": "Never remind or suspend automatically", "fieldtype": "Check",
                 "insert_after": "customer_group"},
            ],
            "Sales Invoice": [
                {"fieldname": "reminded_at_day", "label": "Last reminder (days overdue)", "fieldtype": "Int",
                 "insert_after": "due_date", "read_only": 1, "no_copy": 1, "allow_on_submit": 1, "depends_on": "reminded_at_day"},
            ],
            "Sales Invoice Item": [
                {
                    "fieldname": "billing_subscription",
                    "label": "Subscription",
                    "fieldtype": "Link",
                    "options": "Billing Subscription",
                    "insert_after": "description",
                    "read_only": 1,
                    "search_index": 1,
                },
                {"fieldname": "period_start", "label": "Period start", "fieldtype": "Date",
                 "insert_after": "billing_subscription", "read_only": 1},
                {"fieldname": "period_end", "label": "Period end", "fieldtype": "Date",
                 "insert_after": "period_start", "read_only": 1},
                {"fieldname": "vat_treatment", "label": "VAT treatment", "fieldtype": "Data",
                 "insert_after": "period_end", "read_only": 1},
            ],
        },
        ignore_validate=True,
    )


# Billing Staff look after customers and quotes, and read the rest. Money moves only through the buttons, which
# call the same checked actions as the API. Refunds, credit notes, prices and the books stay with managers.
STAFF = {
    "Customer": "write create email print", "Contact": "write create", "Address": "write create", "Lead": "write create",
    "Quotation": "write create submit email print", "Sales Invoice": "email print", "Payment Entry": "print",
    **dict.fromkeys(("Item", "Item Group", "Customer Group", "Territory", "Price List", "Currency", "Company", "UOM",
                     "Mode of Payment", "Sales Taxes and Charges Template", "Item Tax Template"), ""),
}


def staff_rights():
    from frappe.permissions import setup_custom_perms

    for doctype, rights in STAFF.items():
        setup_custom_perms(doctype)
        if not frappe.db.exists("Custom DocPerm", {"parent": doctype, "role": "Billing Staff"}):
            frappe.get_doc({"doctype": "Custom DocPerm", "parent": doctype, "role": "Billing Staff", "permlevel": 0, "read": 1,
                            "select": 1, "report": 1, **dict.fromkeys(rights.split(), 1)}).insert(ignore_permissions=True)
        frappe.clear_cache(doctype=doctype)
