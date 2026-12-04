#!/usr/bin/env python3
"""Generates the bank policy documents in sample-docs/ (PDF, DOCX and TXT with real page
breaks, so RAG citations carry exact page numbers).

Tamarind Bay Bank is FICTIONAL; every number below is invented for this capstone and the
evaluation set (eval/eval_set.json) is written against these documents.

    docker run --rm -v "$PWD":/w -w /w python:3.12-slim sh -c \
      "pip install -q fpdf2==2.8.1 python-docx==1.1.2 && python scripts/generate_sample_docs.py"
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "sample-docs"
BANK = "Tamarind Bay Bank Ltd."

DOCS = {
    # ------------------------------------------------------------------ 1. savings terms (PDF, 3 pages)
    "savings-account-terms.pdf": ("Savings Account Terms and Conditions (version 4.2, effective 1 April 2026)", [
        """1. Account variants and minimum balance
Tamarind Bay Bank offers three savings account variants.
Classic Savings: customers must maintain a minimum Average Monthly Balance (AMB) of INR 7,500 in metro and urban branches, INR 5,000 in semi-urban branches and INR 2,500 in rural branches.
Salary Savings: zero minimum balance as long as a salary credit is received every month. If no salary is credited for 3 consecutive months, the account is converted to Classic Savings and the Classic minimum balance applies.
Senior Citizen Savings (age 60 and above): minimum AMB of INR 5,000 at every branch.

2. Opening an account
Accounts can be opened at any branch or online through video KYC. Customers must provide officially valid KYC documents and a recent photograph. The minimum initial deposit is INR 1,000 for Classic Savings and nil for Salary Savings.""",
        """3. Charges for not maintaining the minimum balance
If the Average Monthly Balance falls below the required minimum, a non-maintenance charge is levied at the end of each quarter. The charge is 6% of the shortfall, subject to a maximum of INR 350 plus GST per quarter for metro and urban branches and INR 150 plus GST per quarter for semi-urban and rural branches.
The bank sends an SMS and email alert at least 30 days before levying the charge so the customer can restore the balance. Non-maintenance charges will never make the account balance negative.

4. Interest
Interest is calculated on the daily closing balance.
Balances up to INR 5 lakh earn 3.25% per annum.
The portion of the balance above INR 5 lakh earns 3.75% per annum.
Interest is credited quarterly, on the last day of June, September, December and March.
Interest rates are variable and may be revised; customers are informed 30 days before any reduction.""",
        """5. Cash withdrawals and limits
Classic Savings customers get 5 free cash withdrawals per month at Tamarind Bay Bank ATMs. The default daily ATM withdrawal limit on the Classic debit card is INR 50,000 and the daily point-of-sale (shopping) limit is INR 1,00,000.

6. Dormant (inoperative) accounts
An account becomes inoperative (dormant) if there are no customer-initiated transactions for 24 months. Interest continues to be credited. To reactivate a dormant account, the customer must submit fresh KYC documents at any branch. Reactivation is free of charge.

7. Nomination
Customers may register up to 4 nominees and can change nominees at any time through the mobile app or a branch.

8. Closing the account
Closure within 14 days of opening: free. Closure after 14 days but within 12 months of opening: INR 500 plus GST. Closure after 12 months: free.""",
    ]),
    # ------------------------------------------------------------------ 2. fees (PDF, 2 pages)
    "fees-and-charges-schedule.pdf": ("Schedule of Fees and Charges - Retail Banking (effective 1 April 2026)", [
        """A. Debit cards
Annual fee: Classic debit card INR 199 plus GST; Platinum debit card INR 599 plus GST. The annual fee is charged on the card's anniversary month.
Replacement of a lost or damaged card: INR 200 plus GST.

B. Overseas and foreign-currency card transactions
Any card transaction in a foreign currency, including purchases at overseas merchants and international online shopping, attracts a cross-currency mark-up of 3.5% of the transaction amount plus GST.
Cash withdrawal at an overseas ATM: INR 150 per withdrawal plus the 3.5% cross-currency mark-up, plus GST.
Balance enquiry at an overseas ATM: INR 25 per enquiry.

C. ATM usage in India
Tamarind Bay Bank ATMs: 5 free financial transactions per month for Classic Savings.
Other banks' ATMs: 3 free transactions per month in metro cities and 5 in non-metro locations. After the free limit, INR 21 per financial transaction and INR 10 per non-financial transaction (such as balance enquiry), plus GST.
A transaction declined at an ATM due to insufficient balance is charged INR 25 plus GST.""",
        """D. Payments and transfers
UPI: free.
NEFT and RTGS through internet or mobile banking: free.
NEFT at a branch: INR 2.50 up to INR 10,000; INR 5 for INR 10,001 to INR 1 lakh; INR 15 for INR 1 lakh to INR 2 lakh; INR 25 above INR 2 lakh (plus GST).
RTGS at a branch: INR 20 for INR 2 lakh to INR 5 lakh; INR 45 above INR 5 lakh (plus GST).
IMPS: free up to INR 1,000; INR 5 per transaction from INR 1,001 to INR 1 lakh; INR 15 per transaction above INR 1 lakh up to INR 5 lakh (plus GST).

E. Cheques and branch services
Cheque book: the first 25 cheque leaves in a financial year are free; thereafter INR 4 per leaf.
Stop payment instruction: INR 100 per cheque.
Cheque returned unpaid for insufficient funds: INR 500 per instance.
Duplicate account statement: INR 100 per request.
SMS alerts: INR 15 per quarter.
Cash deposits at a branch: 4 free deposits per month; thereafter INR 50 per deposit.
All charges are subject to GST at the applicable rate.""",
    ]),
    # ------------------------------------------------------------------ 3. loan policy (DOCX, 2 pages)
    "loan-eligibility-policy.docx": ("Personal Loan Eligibility Policy (version 3.0, effective 1 June 2026)", [
        """1. Who can apply
Salaried applicants: age 21 to 60 years (age at loan maturity must not exceed 60). Minimum net monthly income of INR 25,000, or INR 30,000 for applicants living in metro cities. Minimum total work experience of 2 years, including at least 6 months with the current employer.
Self-employed applicants: age 25 to 65 years, business in operation for at least 3 years, and income tax returns for the last 2 years showing an annual income of at least INR 4 lakh.

2. Credit assessment
A credit score (CIBIL) of 700 or above is required.
The Fixed Obligation to Income Ratio (FOIR) must not exceed 50% of net monthly income, including the EMI of the new loan.

3. Loan amount, tenure and interest
Loan amount: INR 50,000 to INR 25 lakh.
Tenure: 12 to 60 months.
Interest rate: from 10.75% per annum (fixed), based on the applicant's credit profile.""",
        """4. Documents required
All applicants: PAN card (mandatory); one proof of identity and address (Aadhaar, passport, voter ID or driving licence); one recent passport-size photograph.
Salaried applicants: salary slips for the last 3 months; bank statements for the last 6 months showing salary credits; Form 16 or income tax returns for the last 2 years.
Self-employed applicants: income tax returns with computation of income for the last 2 years; audited financial statements for the last 2 years; bank statements for the last 12 months; proof of business such as GST registration.

5. Fees and charges
Processing fee: 1.5% of the loan amount, minimum INR 1,999 and maximum INR 15,000, plus GST.
Prepayment or foreclosure is allowed after 12 EMIs have been paid, with a foreclosure charge of 3% of the outstanding principal.
Late EMI payment: penal charge of 2% per month on the overdue EMI amount.

6. Turnaround time
In-principle approval within 2 working days of receiving complete documents. Disbursement within 3 working days of signing the loan agreement.""",
    ]),
    # ------------------------------------------------------------------ 4. disputes (TXT, 2 pages)
    "card-dispute-procedure.txt": ("Card Transaction Dispute Procedure (version 2.1, effective 1 May 2026)", [
        """1. Scope
This procedure applies to Tamarind Bay Bank debit cards and credit cards.

2. Time limit to raise a dispute
A customer must raise a dispute within 45 days from the date of the transaction. Disputes raised after 45 days may not be eligible for a chargeback under card network rules.

3. How to raise a dispute
- Mobile app: Cards > Select card > Dispute a transaction.
- Internet banking: Service requests > Card dispute.
- Any branch, using the card dispute form.
- The 24x7 helpline printed on the back of the card.
Provide: the last 4 digits of the card, the transaction date and amount, the merchant name, the reason for the dispute and any supporting documents (for example a cancellation receipt or a screenshot).

4. Suspected fraud
If a transaction was not made by you, block the card immediately through the mobile app or the helpline, then raise the dispute. A replacement card is issued free of charge when a card is blocked because of fraud.""",
        """5. Customer liability for unauthorised electronic transactions
Zero liability: if the customer reports the unauthorised transaction within 3 working days of receiving the transaction alert.
Limited liability: if reported within 4 to 7 working days, the customer's liability is capped at INR 10,000 for savings accounts and INR 25,000 for credit cards with a limit of up to INR 5 lakh.
Reported after 7 working days: liability is decided according to the bank's board-approved customer protection policy.

6. Temporary credit
For unauthorised electronic transactions, the disputed amount is credited to the customer's account as a temporary (shadow) credit within 10 working days of reporting.

7. Resolution
Disputes are investigated with the card network (chargeback process) and resolved within 90 days of the date the dispute was raised. The customer receives SMS and email updates at every stage.

8. Escalation
If the customer is not satisfied with the resolution, or receives no reply within 30 days, they may write to the bank's Grievance Redressal Officer. If the complaint is still unresolved, it can be escalated to the Banking Ombudsman.""",
    ]),
    # ------------------------------------------------------------------ 5. privacy (TXT, 2 pages)
    "privacy-policy.txt": ("Customer Privacy Policy (version 5.0, effective 1 January 2026)", [
        """1. Information we collect
Identity and KYC details, contact details, account and transaction data, device and log data when you use our mobile app, and conversations with our AI assistant (stored with personal data masked).

2. Why we use it
To open and operate your accounts, process payments, prevent fraud, meet legal and regulatory obligations, and - only with your consent - to send you offers.

3. Who we share it with
Credit information companies, regulators and law-enforcement agencies when required by law, card networks and payment systems to process your transactions, and service providers bound by confidentiality contracts. We never sell your personal data.""",
        """4. How long we keep it
KYC documents and transaction records are kept for 8 years after the account is closed, or longer if the law requires.
AI assistant conversations are stored with personal data masked and retained for 90 days for quality and audit purposes.

5. Your choices and rights
You can opt out of marketing messages at any time in the mobile app (Profile > Communication preferences) or at a branch; the change takes effect within 7 working days.
You can ask to access or correct your personal data. We reply to such requests within 30 days.

6. Security
Data is encrypted in transit and at rest, and access is limited to authorised staff. If a personal-data breach occurs, we notify the relevant authorities within 72 hours and inform affected customers without undue delay.

7. Contact
Data Protection Officer, Tamarind Bay Bank Ltd., email dpo@tamarindbay.example.""",
    ]),
    # ------------------------------------------------------------------ 6. held back for the live demo
    "demo-upload/safe-deposit-locker-policy.pdf": ("Safe Deposit Locker Policy (version 1.4, effective 1 July 2026)", [
        """1. Annual locker rent (metro and urban branches, plus GST)
Small locker: INR 2,000 per year.
Medium locker: INR 4,500 per year.
Large locker: INR 9,000 per year.
Extra-large locker: INR 15,000 per year.
Semi-urban and rural branches charge 25% less than the rents above.
Rent is payable annually in advance.

2. Security deposit
At allotment, the customer opens a term deposit equal to 3 years' rent plus the charges for breaking open the locker. The term deposit earns normal interest.

3. Visits
Each locker includes 12 free visits per year. Every additional visit costs INR 100 plus GST.""",
        """4. Lost key
If a locker key is lost, the customer pays INR 3,000 plus the actual break-open and lock replacement charges.

5. Bank's liability
The bank is liable for loss of locker contents caused by fire, theft, burglary, building collapse or fraud by bank employees, up to 100 times the annual rent of the locker. The bank is not liable for loss caused by natural calamities such as earthquakes or floods.

6. Allotment and nomination
Lockers are allotted in order of a branch-wise waiting list. Customers may nominate up to 2 nominees for a locker.

7. Unpaid rent
If rent is unpaid for 3 years, the bank may break open the locker after sending notice, in the presence of two independent witnesses.""",
    ]),
}


def write_pdf(path: Path, title: str, pages: list[str]) -> None:
    from fpdf import FPDF
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(False)
    for i, text in enumerate(pages, 1):
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 14)
        pdf.multi_cell(0, 8, BANK, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "B", 12)
        pdf.multi_cell(0, 7, title, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)
        pdf.set_font("Helvetica", "", 10.5)
        for para in text.split("\n"):
            pdf.multi_cell(0, 5.6, para, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(1.2)
        pdf.set_y(-15)
        pdf.set_font("Helvetica", "I", 8)
        pdf.cell(0, 5, f"{BANK} - {title} - page {i} of {len(pages)}", align="C")
    pdf.output(str(path))


def write_docx(path: Path, title: str, pages: list[str]) -> None:
    import docx
    from docx.enum.text import WD_BREAK
    document = docx.Document()
    document.add_heading(BANK, level=1)
    document.add_heading(title, level=2)
    for i, text in enumerate(pages):
        if i:
            document.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        for para in text.split("\n"):
            document.add_paragraph(para)
    document.save(str(path))


def write_txt(path: Path, title: str, pages: list[str]) -> None:
    header = f"{BANK}\n{title}\n\n"
    path.write_text(header + "\n\f".join(pages) + "\n", encoding="utf-8")


def main() -> None:
    for name, (title, pages) in DOCS.items():
        path = ROOT / name
        path.parent.mkdir(parents=True, exist_ok=True)
        {".pdf": write_pdf, ".docx": write_docx, ".txt": write_txt}[path.suffix](path, title, pages)
        print(f"wrote {path.relative_to(ROOT.parent)} ({len(pages)} pages)")


if __name__ == "__main__":
    main()
