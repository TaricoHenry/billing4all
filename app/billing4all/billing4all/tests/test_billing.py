"""Scenarios on the sample company. Run on the test site only:
bench --site test.localhost run-tests --module billing4all.tests.test_billing
"""

import unittest
from datetime import date

import frappe
from frappe.utils import getdate

from billing4all import billing

BASIC, STANDARD = "Office Suite Basic", "Office Suite Standard"


class TestBilling(unittest.TestCase):
    def setUp(self):
        if frappe.db.get_single_value("Billing4All Settings", "company") != "Sample Trading Co":
            self.skipTest("needs the sample company")
        frappe.set_user("Administrator")
        self.year = getdate().year
        self.customer = self.new_customer("Test")

    def tearDown(self):
        frappe.db.rollback()
        frappe.clear_document_cache("Billing4All Settings", "Billing4All Settings")
        frappe.clear_cache(doctype="Item")

    def new_customer(self, name):
        return frappe.get_doc(
            {"doctype": "Customer", "customer_name": f"{name} {frappe.generate_hash(length=8)}"}
        ).insert().name

    def subscribe(self, plan=BASIC, term="1", start=None, **more):
        return frappe.get_doc(
            {"doctype": "Billing Subscription", "customer": self.customer, "plan": plan, "term_months": term,
             "start_date": start or date(self.year, 1, 15), "quantity": 1, **more}
        ).insert()

    def bill(self, *day):
        name = billing.bill_customer(self.customer, date(*day))
        return frappe.get_doc("Sales Invoice", name) if name else None

    def sell(self, *lines, **more):
        doc = frappe.get_doc(
            {"doctype": "Sales Invoice", "customer": self.customer, "company": "Sample Trading Co",
             "disable_rounded_total": 1, "items": [{"item_code": i, "qty": q, "rate": r} for i, q, r in lines], **more})
        doc.insert()
        doc.submit()
        return doc

    # ---- terms and dates
    def test_every_term_has_its_own_price_and_period(self):
        for term, price, end in (("1", 2000, (2, 14)), ("3", 5900, (4, 14)), ("6", 11500, (7, 14)), ("12", 22000, (1, 14))):
            with self.subTest(term=term):
                self.customer = self.new_customer("Term")
                self.subscribe(term=term, quantity=5)
                inv = self.bill(self.year, 1, 15)
                self.assertEqual(inv.grand_total, price * 5)
                year = self.year + 1 if term == "12" else self.year
                self.assertEqual(getdate(inv.items[0].period_end), date(year, *end))

    def test_month_end_start_returns_to_the_31st(self):
        sub = self.subscribe(start=date(self.year, 1, 31))
        self.bill(self.year, 3, 31)
        starts = [r.period_start for r in frappe.get_all(
            "Sales Invoice Item", {"billing_subscription": sub.name}, ["period_start"], order_by="period_start")]
        feb = 29 if self.year % 4 == 0 else 28
        self.assertEqual(starts, [date(self.year, 1, 31), date(self.year, 2, feb), date(self.year, 3, 31)])

    def test_nothing_is_billed_twice(self):
        self.subscribe()
        self.assertTrue(self.bill(self.year, 1, 15))
        self.assertIsNone(self.bill(self.year, 1, 15))
        self.assertIsNone(self.bill(self.year, 2, 14))
        self.assertTrue(self.bill(self.year, 2, 15))

    def test_rewound_counter_is_refused(self):
        sub = self.subscribe()
        self.bill(self.year, 1, 15)
        frappe.db.set_value("Billing Subscription", sub.name, "periods_billed", 0)
        with self.assertRaises(frappe.ValidationError):
            self.bill(self.year, 1, 15)

    def test_mistyped_start_date_is_refused(self):
        self.subscribe(start=date(self.year - 20, 1, 1))
        with self.assertRaises(frappe.ValidationError):
            self.bill(self.year, 1, 15)

    def test_suspended_cancelled_and_ended_are_not_billed(self):
        self.subscribe(status="Suspended")
        self.subscribe(status="Cancelled")
        self.subscribe(end_date=date(self.year, 2, 15))
        inv = self.bill(self.year, 3, 20)
        self.assertEqual(len(inv.items), 1)
        self.assertEqual(getdate(inv.items[0].period_start), date(self.year, 1, 15))

    def test_schedule_is_fixed_after_billing(self):
        sub = self.subscribe()
        self.bill(self.year, 1, 15)
        sub.reload()
        sub.term_months = "3"
        with self.assertRaises(frappe.ValidationError):
            sub.save()

    def test_custom_price_including_zero(self):
        self.subscribe(use_custom_price=1, custom_price=0)
        self.subscribe(use_custom_price=1, custom_price=1750, quantity=2)
        inv = self.bill(self.year, 1, 15)
        self.assertEqual(sorted(r.amount for r in inv.items), [0, 3500])
        self.assertEqual(inv.grand_total, 3500)

    # ---- VAT
    def test_mixed_invoice_charges_vat_only_where_it_applies(self):
        inv = self.sell(("Office Suite Basic licence", 2, 2000), ("Laptop 13 inch", 1, 300000), ("Logo Design", 1, 25000))
        self.assertEqual(inv.net_total, 329000)
        self.assertEqual(inv.total_taxes_and_charges, 45500)  # 14% of 325,000
        self.assertEqual([r.vat_treatment for r in inv.items], ["Exempt", "Standard", "Standard"])

    def test_subscriptions_in_two_lines_share_one_invoice(self):
        self.subscribe()
        self.subscribe(plan="Social Media Management")
        inv = self.bill(self.year, 1, 15)
        self.assertEqual(len(inv.items), 2)
        self.assertEqual(inv.total_taxes_and_charges, 8400)

    def test_item_can_override_its_business_line(self):
        frappe.get_doc("Item", "Air Freight").update({"vat_treatment": "Zero-rated"}).save()
        inv = self.sell(("Air Freight", 1, 10000), ("Laptop 13 inch", 1, 100))
        self.assertEqual(inv.total_taxes_and_charges, 14)
        self.assertEqual(inv.items[0].vat_treatment, "Zero-rated")

    def test_company_without_vat_registration_charges_none(self):
        frappe.get_doc("Billing4All Settings").update({"vat_registered": 0}).save()
        inv = self.sell(("Laptop 13 inch", 1, 300000))
        self.assertEqual((inv.grand_total, len(inv.taxes)), (300000, 0))

    def test_credit_note_reverses_the_vat(self):
        from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

        inv = self.sell(("Laptop 13 inch", 1, 100000), ("Office Suite Basic licence", 1, 2000))
        note = make_sales_return(inv.name)
        note.insert()
        note.submit()
        self.assertEqual(note.grand_total, -inv.grand_total)
        self.assertEqual(note.total_taxes_and_charges, -14000)

    # ---- payments and paper
    def test_payment_by_cash_and_mmg_clears_the_invoice(self):
        from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

        inv = self.sell(("Laptop 13 inch", 1, 100000))
        for mode, amount in (("Cash", 50000), ("Mobile Money", 64000)):
            pay = get_payment_entry("Sales Invoice", inv.name, party_amount=amount)
            pay.mode_of_payment = mode
            pay.paid_to = frappe.db.get_value("Mode of Payment Account", {"parent": mode}, "default_account")
            pay.reference_no, pay.reference_date = "TEST", getdate()
            pay.insert()
            pay.submit()
        inv.reload()
        self.assertEqual((inv.outstanding_amount, inv.status), (0, "Paid"))

    def test_printed_invoice_shows_what_a_tax_invoice_needs(self):
        inv = self.sell(("Laptop 13 inch", 1, 100000))
        html = frappe.get_print("Sales Invoice", inv.name, "Billing4All Invoice")
        for text in ("Tax Invoice", inv.name, "SAMPLE-000000", "VAT 14%", "14,000.00", "114,000.00", "Georgetown", "Mobile Money"):
            self.assertIn(text, html)

    # ---- the books
    def account(self, name):
        return frappe.db.get_value("Account", {"company": "Sample Trading Co", "account_name": name, "is_group": 0})

    def balance(self, name):
        return frappe.db.sql("select ifnull(sum(debit - credit), 0) from `tabGL Entry` where account = %s and is_cancelled = 0",
                             self.account(name))[0][0]

    def test_sales_supplier_bills_and_expenses_reach_the_reports(self):
        from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
        from erpnext.accounts.report.balance_sheet.balance_sheet import execute as balance_sheet
        from erpnext.accounts.report.profit_and_loss_statement.profit_and_loss_statement import execute as profit_and_loss

        filters = frappe._dict(company="Sample Trading Co", filter_based_on="Fiscal Year", from_fiscal_year=str(self.year),
                               to_fiscal_year=str(self.year), periodicity="Yearly", accumulated_values=1)
        names = ("Hardware Sales", "Subscriptions Sales", "Hardware Costs", "VAT Payable", "VAT on Purchases", "Mobile Money", "Office Rent")
        before = {n: self.balance(n) for n in names}

        def profit():
            rows = [r for r in profit_and_loss(filters)[1] if r and "Profit" in str(r.get("account_name") or r.get("account"))]
            return rows[-1]["total"] if rows else 0

        profit_before = profit()
        self.sell(("Laptop 13 inch", 1, 300000), ("Office Suite Basic licence", 2, 2000))
        supplier = frappe.get_doc({"doctype": "Supplier", "supplier_name": f"Test {frappe.generate_hash(length=8)}"}).insert()
        bill = frappe.get_doc({
            "doctype": "Purchase Invoice", "supplier": supplier.name, "company": "Sample Trading Co", "bill_no": "S-1",
            "bill_date": getdate(), "disable_rounded_total": 1, "taxes_and_charges": "VAT - STC",
            "items": [{"item_code": "Laptop 13 inch", "qty": 1, "rate": 240000}],
            "taxes": [{"charge_type": "On Net Total", "category": "Total", "add_deduct_tax": "Add", "rate": 14,
                       "account_head": self.account("VAT on Purchases"), "description": "VAT 14%"}]}).insert()
        bill.submit()
        pay = get_payment_entry("Purchase Invoice", bill.name)
        pay.mode_of_payment, pay.paid_from = "Mobile Money", self.account("Mobile Money")
        pay.reference_no, pay.reference_date = "TEST", getdate()
        pay.insert()
        pay.submit()
        cost_center = frappe.get_cached_value("Company", "Sample Trading Co", "cost_center")
        frappe.get_doc({"doctype": "Journal Entry", "company": "Sample Trading Co", "posting_date": getdate(), "accounts": [
            {"account": self.account("Office Rent"), "debit_in_account_currency": 20000, "cost_center": cost_center},
            {"account": self.account("Cash"), "credit_in_account_currency": 20000}]}).insert().submit()

        change = {n: self.balance(n) - before[n] for n in names}
        self.assertEqual(change, {"Hardware Sales": -300000, "Subscriptions Sales": -4000, "Hardware Costs": 240000,
                                  "VAT Payable": -42000, "VAT on Purchases": 33600, "Mobile Money": -273600, "Office Rent": 20000})
        self.assertEqual(profit() - profit_before, 44000)  # 304,000 sales less 240,000 costs less 20,000 rent
        totals = {str(r.get("account_name") or r.get("account")).strip("'"): r["total"] for r in balance_sheet(filters)[1] if r and "total" in r}
        assets = next(v for k, v in totals.items() if k.startswith("Total Asset"))
        other_side = next(v for k, v in totals.items() if k.startswith("Total (Credit)"))
        self.assertAlmostEqual(assets, other_side, 2)


class TestBillRun(unittest.TestCase):
    """run() saves as it goes, so this removes what it made."""

    def test_one_failure_does_not_stop_the_others(self):
        frappe.set_user("Administrator")
        frappe.db.delete("Billing Charge", {"status": "Pending"})
        frappe.db.delete("Billing Subscription")
        frappe.db.commit()
        year, subs = getdate().year, []
        for label in ("Good A", "Bad", "Good B"):
            customer = frappe.get_doc({"doctype": "Customer", "customer_name": f"{label} {frappe.generate_hash(length=6)}"}).insert()
            subs.append(frappe.get_doc({"doctype": "Billing Subscription", "customer": customer.name, "plan": STANDARD,
                                        "term_months": "1", "start_date": date(year, 5, 1)}).insert())
        frappe.db.set_value("Billing Subscription", subs[1].name, "term_months", "3")  # no 3 month price on this plan
        frappe.db.commit()
        try:
            result = billing.run(date(year, 5, 1))
            self.assertEqual(result["failed"], [subs[1].customer])
            self.assertEqual(len(result["invoices"]), 2)
            self.assertEqual(billing.run(date(year, 5, 1))["invoices"], [])
        finally:
            frappe.db.delete("Billing Subscription", {"name": ("in", [s.name for s in subs])})
            frappe.db.commit()
