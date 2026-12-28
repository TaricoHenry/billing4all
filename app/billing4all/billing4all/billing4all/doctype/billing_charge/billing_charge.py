import frappe
from frappe import _
from frappe.model.document import Document


class BillingCharge(Document):
    """One line waiting for the customer's next invoice."""

    def on_trash(self):
        if self.status == "Billed":
            frappe.throw(_("This charge is on invoice {0}.").format(self.invoice))
