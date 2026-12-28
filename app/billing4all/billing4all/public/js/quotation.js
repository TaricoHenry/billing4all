frappe.ui.form.on("Quotation", {
	refresh(frm) {
		const button = (label, question, action) =>
			frm.add_custom_button(label, () =>
				frappe.confirm(question, () =>
					frappe.call({
						method: `billing4all.api.${action}`,
						args: { quote: frm.doc.name },
						type: "POST",
						freeze: true,
						callback: (r) => {
							if (r.message.invoice) frappe.set_route("Form", "Sales Invoice", r.message.invoice);
							else frm.reload_doc();
						},
					})
				)
			).addClass("btn-primary");
		if (frm.doc.docstatus !== 1) return;
		if (!frm.doc.accepted_on && ["Open", "Replied"].includes(frm.doc.status)) {
			button(__("Customer accepted"), __("Mark this quote as accepted by the customer?"), "accept_quote");
		} else if (frm.doc.work_status === "To install") {
			button(__("Installed, send invoice"), __("Is the work done? This starts any subscriptions and issues the invoice."), "mark_installed");
		}
	},
});

async function fill_from_plan(frm, cdt, cdn) {
	const row = locals[cdt][cdn];
	if (!row.billing_plan || !row.term_months) return;
	const { message } = await frappe.call("billing4all.quotes.plan_price", {
		billing_plan: row.billing_plan,
		term_months: row.term_months,
	});
	if (message.rate === null) {
		frappe.msgprint(__("{0} is not sold for that term.", [row.billing_plan]));
		return;
	}
	await frappe.model.set_value(cdt, cdn, "item_code", message.item_code);
	await frappe.after_ajax();
	await frappe.model.set_value(cdt, cdn, "rate", message.rate);
}

frappe.ui.form.on("Quotation Item", { billing_plan: fill_from_plan, term_months: fill_from_plan });
