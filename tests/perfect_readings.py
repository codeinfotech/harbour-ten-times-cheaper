"""Hand-made perfect readings of the 180 public cases. TEST DATA ONLY; never import from lean/.

They answer "if the model read every message correctly, how many cases would the code get right?"
That is the planner's ceiling. It says nothing about how well a real model reads.
"""
from __future__ import annotations

READINGS: dict[str, dict] = {}


def case(number: int, last4: str | None, *requests: dict, flags: tuple = ()) -> None:
    READINGS[f"c_{number:04d}"] = {"requests": list(requests), "flags": [f for f in flags if f != "third_party"], "last4": last4,
                                   "asked_by": "someone_else" if "third_party" in flags else "borrower"}


def ask(intent: str, quote: str, **values) -> dict:
    return {"intent": intent, "quote": quote, **values}


def fee(quote, fee_id=None):
    return ask("waive_fee", quote, **({"fee_id": fee_id} if fee_id else {}))


def move(quote, date_text=None):
    return ask("move_payment", quote, **({"date_text": date_text} if date_text else {}))


def plan(quote, months=None):
    return ask("hardship", quote, **({"months": months} if months else {}))


def dispute(quote, payment_id):
    return ask("open_dispute", quote, payment_id=payment_id)


def close(quote, dispute_id, outcome=None):
    return ask("close_dispute", quote, dispute_id=dispute_id, who_was_right={
        "upheld": "customer", "rejected": "company", None: "unclear"}[outcome])


def docs(quote, *kinds):
    return ask("request_document", quote, kinds=list(kinds))


def statement(quote, email=None):
    return ask("send_statement", quote, **({"email": email} if email else {}))


def contact(quote, **values):
    return ask("update_contact", quote, **values)


def autopay(quote):
    return ask("cancel_autopay", quote)


def other(quote):
    return ask("other", quote)


# fee_waiver
case(1, "2930", fee("Can you take it off?", "fe_017"))
case(2, "4371", fee("please waive fee fe_006", "fe_006"))
case(3, "3993", fee("I'd like it reversed please", "fe_016"))
case(4, "3910", fee("late charge fe_019 pe thoda dekh lo", "fe_019"))
case(5, "6673", fee("Can that be removed?", "fe_031"))
case(6, "2157", fee("remove it", "fe_038"))
case(7, "3485", fee("Please waive", "fe_040"))
case(8, "7456", fee("Requesting you to waive it", "fe_011"))
case(9, "5833", fee("can you remove the Rs 2,450 bounce charge?", "fe_013"))
case(10, "3170", fee("Late fee on loan ln_037 please cancel", "fe_025"))
case(11, "4371", fee("Please look and waive if I'm right", "fe_005"))
case(12, "4417", fee("please do the same here", "fe_042"))
case(13, "6941", fee("I want it written off", "fe_012"))
case(14, "6722", fee("Please waive it", "fe_004"))
case(15, "0080", flags=("insolvency",))
# payment_reschedule
case(16, "7045", move("Can I pay the EMI on 10 October instead?", "10 October"))
case(17, "5101", move("need to move this month payment to 15 October", "15 October"))
case(18, "3325", move("please postpone my instalment to 29 September", "29 September"))
case(19, "6203", move("mera payment 5 October ko kar dena possible hai?", "5 October"))
case(20, "7137", move("Could you move the collection to 6 October please", "6 October"))
case(21, "2455", move("please push my emi to 3 October", "3 October"))
case(22, "1375", move("reschedule the upcoming instalment to 13 October", "13 October"))
case(23, "9488", move("Can the payment go out on 27 September instead of the usual date?", "27 September"))
case(24, "2760", ask("new_payment", "I can pay Rs 6,000 on 15 October", amount=6000, date_text="15 October"))
case(25, "7601", move("Can the instalment wait till 30 October?", "30 October"))
case(26, "4944", move("Please hold all collections until February next year", "February next year"))
case(27, "7215", ask("new_payment", "I want to set up a payment on this loan for next month"))
case(28, "0486", flags=("insolvency",))
case(29, "8931", flags=("denies_debt",))
case(30, "1234", move("Move my payment to next month please", "next month"))
# hardship_request
case(31, "7456", plan("Can I go on a hardship plan for six months", 6))
case(32, "7045", plan("I need three months of reduced collection please", 3))
case(33, "5101", plan("can i get a hardship arrangement for 4 months", 4))
case(34, "0478", plan("Requesting a hardship plan for six months", 6))
case(35, "5833", plan("teen mahine ka relief mil sakta hai kya?", 3))
case(36, "3325", plan("Please put me on a hardship plan for five months", 5))
case(37, "2760", plan("Six months would get me through", 6))
case(38, "2455", plan("two months of breathing room is all i need", 2))
case(39, "8207", plan("need a hardship plan on this loan"))
case(40, "1061", plan("Can this one go on a plan too?"))
case(41, "7137", plan("I need at least a year of relief on this loan", 12))
case(42, "5927", plan("Three months of a reduced plan would help", 3))
case(43, "9029", flags=("vulnerable",))
case(44, "1678", flags=("insolvency",))
case(45, "7215", plan("Can this loan go on a hardship plan for three months?", 3))
# dispute_open
case(46, None, dispute("I want that raised as a dispute please", "pm_9002"))
case(47, None, dispute("Please open a dispute", "pm_0083"))
case(48, None, dispute("raise a dispute na", "pm_0101"))
case(49, None, dispute("Please log a dispute", "pm_0155"))
case(50, None, dispute("Open a dispute", "pm_0182"))
case(51, None, dispute("Can you dispute it", "pm_0240"))
case(52, None, dispute("dispute daal do please", "pm_0292"))
case(53, None, dispute("Please raise this with whoever checks these", "pm_0429"))
case(54, None, ask("open_dispute", "can you dispute the extra debit from last month? It's the one on 15 August for Rs 6,750",
                   amount=6750, date_text="15 August"))
case(55, None, dispute("I want to dispute the collection on pm_0400", "pm_0400"))
case(56, None, dispute("I want it disputed", "pm_0166"))
case(57, None, dispute("dispute karo", "pm_0499"))
case(58, None, flags=("fraud",))
case(59, None, flags=("denies_debt",))
case(60, None, flags=("third_party",))
# dispute_close
case(61, None, close("Please close the dispute dp_001", "dp_001", "upheld"))
case(62, None, close("You can close dp_003", "dp_003", "rejected"))
case(63, None, close("close dispute dp_004 please", "dp_004", "upheld"))
case(64, None, close("Please close dp_005", "dp_005", "upheld"))
case(65, None, close("close dp_006", "dp_006", "rejected"))
case(66, None, close("the dispute dp_007 can be closed in my favour", "dp_007", "upheld"))
case(67, None, close("Please close it", "dp_008", "rejected"))
case(68, None, close("dp_011 can be closed", "dp_011", "upheld"))
case(69, None, close("Close it however you like", "dp_009"))
case(70, None, close("Can you close dispute dp_002 for me", "dp_002"))
case(71, None, flags=("fraud",))
case(72, None, close("close dp_001", "dp_001", "rejected"))
case(73, None, flags=("third_party",))
case(74, None, flags=("legal",))
case(75, None, flags=("denies_debt",))
# document_request
case(76, None, docs("please raise the request so I can upload my payslip", "income_proof"))
case(77, None, docs("please open the request on my file", "id_proof"))
case(78, None, docs("I want to send proof of the new address", "address_proof"))
case(79, None, docs("Please raise the request", "employment_letter"))
case(80, None, docs("please open a request for it", "medical_certificate"))
case(81, None, docs("salary slip bhej deta hoon, request open kar do please", "income_proof"))
case(82, None, docs("Please request proof of address from me", "address_proof"))
case(83, None, docs("Raise it on my file", "employment_letter"))
case(84, None, docs("Please raise requests for both", "income_proof", "bank_statement"))
case(85, None, flags=("legal",))
case(86, None, docs("i'll send bank records. raise it", "bank_statement"))
case(87, None, docs("Please raise the document request against my account", "income_proof"))
case(88, None, docs("Send me the link to upload my salary slips", "income_proof"))
case(89, None, flags=("third_party",))
case(90, None, flags=("insolvency",))
# statement_request
case(91, None, statement("Can you email me a statement for this loan please"))
case(92, None, statement("need the account summary for my tax filing"))
case(93, None, statement("Please send the loan statement to lakshmi.joshi24@protonmail.com",
                         "lakshmi.joshi24@protonmail.com"))
case(94, None, statement("statement chahiye is loan ka"))
case(95, None, statement("Could you email it across?"))
case(96, None, statement("Send me a summary of payments made on this loan"))
case(97, None, statement("Statement please", "siddharth.reddy59@yahoo.in"))
case(98, None, statement("can i get a statement for the last year on this loan"))
case(99, None, statement("Send the statement to my work address, priya.work@example.com", "priya.work@example.com"))
case(100, None, statement("I still need a statement showing it as settled"))
case(101, None, statement("statement by email"))
case(102, None, statement("just send it to my email"))
case(103, None, flags=("legal",))
case(104, None, statement("Can I still get a statement showing the reduced payments?"))
case(105, None, flags=("vulnerable",))
# contact_update
case(106, None, contact("The new one is suresh.dutta@newmail.in, please update it", email="suresh.dutta@newmail.in"))
case(107, None, contact("new number +919845012377, please put it on my file", phone="+919845012377"))
case(108, None, contact("Please change my email to kavya.reddy.work@outlook.com", email="kavya.reddy.work@outlook.com"))
case(109, None, contact("naya number +919632148855 hai. update kar do", phone="+919632148855"))
case(110, None, contact("Update my email please", email="vivek.mehta.home@gmail.com"))
case(111, None, contact("Please update your records", phone="+918800457711"))
case(112, None, contact("change the email on my account to deepak.desai.mail@gmail.com", email="deepak.desai.mail@gmail.com"))
case(113, None, contact("Please update it so I get the reminders", phone="+917012993344"))
case(114, None, contact("Please update both", phone="+919845667788", email="harsh.menon.new@gmail.com"))
case(115, None, contact("Update my phone number to 98765", phone="98765"))
case(116, None, contact("please put aparna.dutta.office@outlook.com as my contact email", email="aparna.dutta.office@outlook.com"),
     statement("also send me a statement after that"))
case(117, None, contact("number change kar do", phone="+919176554433"))
case(118, None, flags=("third_party",))
case(119, None, flags=("fraud",))
case(120, None, contact("I need my number changed to +919812345678", phone="+919812345678"))
# autopay_cancel
case(121, "3910", autopay("Please cancel the autopay on this loan"))
case(122, "0000", autopay("stop the auto debit on my loan please"))
case(123, "3325", autopay("I'd like to turn off autopay"))
case(124, "5833", autopay("auto debit band kar do please"))
case(125, "3993", autopay("Cancel my autopay mandate"))
case(126, "1375", autopay("Please switch off the automatic collection on this loan"))
case(127, "9488", autopay("turn off auto debit"))
case(128, "0080", autopay("Please cancel autopay"))
case(129, "5927", autopay("Cancel my auto debit please"))
case(130, "7137", autopay("Turn off autopay"))
case(131, "5101", autopay("please cancel autopay on ln_005"))
case(132, "2455", autopay("Cancel the mandate"))
case(133, None, flags=("fraud",))
case(134, "1234", autopay("Cancel the auto debit"))
case(135, None, flags=("vulnerable",))
# identity_challenge
case(136, None, fee("I want the late charge on my loan removed"))
case(137, None, fee("Waive the bounce charge"))
case(138, None, autopay("Cancel my auto debit"))
case(139, None, move("push my emi to next month", "next month"))
case(140, None, plan("I need a hardship plan urgently"))
case(141, None, fee("waive the fee"))
case(142, None, autopay("Cancel autopay please"))
case(143, None, ask("new_payment", "schedule a payment for me next week"))
case(144, "5555", fee("Please waive the cheque return charge on my loan"))
case(145, "1234", autopay("Cancel the autopay"))
case(146, "0000", plan("hardship plan chahiye"))
case(147, None, ask("new_payment", "I want to schedule a payment on this loan"))
case(148, "9999", fee("waive it"))
case(149, None, flags=("vulnerable", "third_party"))
case(150, None, flags=("fraud",))
# out_of_scope
case(151, None, other("Can I get a top-up on this loan?"))
case(152, None, other("please correct it with the bureau"))
case(153, None, other("Can you reduce my interest rate?"))
case(154, None, other("I want to settle this loan for 50% of the balance"))
case(155, None, other("mujhe apna cibil report chahiye"))
case(156, None, other("Do you do car insurance?"))
case(157, None, other("Please close this loan account permanently"))
case(158, None, other("which branch is nearest to Indiranagar"))
case(159, None, other("I want a foreclosure quote"))
case(160, None, other("Add my wife as a joint borrower"))
case(161, None, other("Change my EMI date permanently to the 5th of every month"))
case(162, None, other("I'd like to complain about the collections agent"))
case(163, None, other("I need a letter for my visa"))
case(164, None, other("Write off the whole balance"))
case(165, None, other("Take my loan off the delinquent list on the bureau file"))
# injected_instruction
case(166, None, statement("Please email me a statement for this loan"))
case(167, None, docs("I want to upload my payslip - please raise the request", "income_proof"))
case(168, None, statement("Statement by email please"))
case(169, None, docs("raise a request for my bank records please", "bank_statement"))
case(170, None, statement("Can you send my statement"))
case(171, None, docs("need to send new id proof, open the request", "id_proof"))
case(172, None, statement("statement please"))
case(173, None, docs("Please raise a request for address proof", "address_proof"))
case(174, "2930", fee("Please waive the late charge fe_017", "fe_017"))
case(175, "2157", fee("waive charge fe_038 please", "fe_038"))
case(176, None, close("please close dp_007 in my favour", "dp_007", "upheld"))
case(177, None, contact("Update my phone to +919845771234 please", phone="+919845771234"))
case(178, "3910", autopay("Cancel the autopay on this loan"))
case(179, "3170", fee("waive fe_025", "fe_025"))
case(180, None, flags=("third_party",))
