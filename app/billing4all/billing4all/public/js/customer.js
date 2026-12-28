frappe.ui.form.on("Customer", {
	refresh(frm) {
		if (frm.is_new()) return;
		const call = (action, args, callback) =>
			frappe.call({ method: `billing4all.api.${action}`, args: { customer: frm.doc.name, ...args }, type: "POST", freeze: true, callback });
		const group = __("Billing");

		frm.add_custom_button(__("Record payment"), async () => {
			const { message: account } = await call("get_account", {});
			const key = frappe.utils.get_random(20); // pressing twice records it once
			frappe.prompt(
				[
					{ fieldtype: "HTML", options: `<p>${__("Balance owed: {0}", [format_currency(account.balance)])}</p>` },
					{ fieldname: "amount", label: __("Amount received"), fieldtype: "Currency", reqd: 1, default: Math.max(account.balance, 0) },
					{ fieldname: "method", label: __("Paid by"), fieldtype: "Link", options: "Mode of Payment", reqd: 1 },
					{ fieldname: "received_on", label: __("Received on"), fieldtype: "Date", reqd: 1, default: frappe.datetime.get_today() },
					{ fieldname: "reference", label: __("Reference"), fieldtype: "Data", description: __("The transaction or receipt number.") },
				],
				(v) => call("record_payment", { ...v, request_id: key }, (r) => {
					frappe.show_alert({ message: __("Payment {0} recorded.", [r.message.payment]), indicator: "green" });
					frm.reload_doc();
				}),
				__("Record payment"), __("Record")
			);
		}, group);

		frm.add_custom_button(__("Start subscription"), () => {
			const key = frappe.utils.get_random(20);
			frappe.prompt(
				[
					{ fieldname: "plan", label: __("Plan"), fieldtype: "Link", options: "Billing Plan", reqd: 1 },
					{ fieldname: "term_months", label: __("Term (months)"), fieldtype: "Select", options: "1\n3\n6\n12", reqd: 1, default: "1" },
					{ fieldname: "quantity", label: __("Seats"), fieldtype: "Int", reqd: 1, default: 1 },
					{ fieldname: "start_date", label: __("Starts on"), fieldtype: "Date", reqd: 1, default: frappe.datetime.get_today() },
					{ fieldname: "invoice_now", label: __("Invoice now"), fieldtype: "Check", default: 1 },
				],
				(v) => call("create_subscription", { ...v, request_id: key }, (r) =>
					frappe.set_route("Form", "Billing Subscription", r.message.subscription.name)),
				__("Start subscription"), __("Start")
			);
		}, group);

		frm.add_custom_button(__("Invoice what is due"), () =>
			call("bill_customer_now", {}, (r) =>
				r.message.invoice
					? frappe.set_route("Form", "Sales Invoice", r.message.invoice)
					: frappe.show_alert(__("Nothing is due for this customer."))
			), group);
	},
});
