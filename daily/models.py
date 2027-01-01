from django.db import models
from django.contrib.auth import get_user_model
from datetime import date

User = get_user_model()

class DailyRoutine(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    date = models.DateField(default=date.today)

    podcast_done = models.BooleanField(default=False)
    podcast_review = models.TextField(blank=True)

    dsa_done = models.BooleanField(default=False)
    dsa_notes = models.TextField(blank=True)

    reading_done = models.BooleanField(default=False)
    reading_notes = models.TextField(blank=True)

    journal_done = models.BooleanField(default=False)
    journal = models.TextField(blank=True)

    class Meta:
        unique_together = ("user", "date")  # 1 entry per user per day

    def __str__(self):
        return f"{self.user.username} - {self.date}"

    def completed_count(self):
        return sum([
            1 if self.podcast_done else 0,
            1 if self.dsa_done else 0,
            1 if self.reading_done else 0,
            1 if self.journal_done else 0,
        ])


class Expense(models.Model):
    KIND_CHOICES = [("expense", "Expense"), ("income", "Income")]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="expenses")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default="expense")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    category = models.CharField(max_length=30, default="other")
    note = models.CharField(max_length=200, blank=True)
    date = models.DateField(default=date.today)
    created_at = models.DateTimeField(auto_now_add=True)
    # unique per-entry key sent by the phone, so retries never create duplicates
    client_key = models.CharField(max_length=64, blank=True, null=True, editable=False)
    # set when this entry was made by Lend & borrow (money given/taken or paid back)
    loan = models.ForeignKey("Loan", on_delete=models.CASCADE, null=True, blank=True,
                             related_name="entries", editable=False)
    # set when this is a payment in the salary ledger. Payments added in the ledger
    # (category "salary") are kept out of normal income, balance and history; incomes
    # only linked to it still count (see wallet_entries in views)
    salary = models.ForeignKey("SalaryMonth", on_delete=models.SET_NULL, null=True, blank=True,
                               related_name="payments", editable=False)

    class Meta:
        ordering = ["-date", "-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["user", "client_key"], name="uniq_expense_client_key"),
        ]

    def __str__(self):
        return f"{self.user.username} {self.kind} {self.amount} ({self.category})"


class WalletSettings(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="wallet")
    monthly_budget = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    currency = models.CharField(max_length=5, default="₹")

    # savings goal (progress = income − spending since goal_since)
    goal_name = models.CharField(max_length=60, blank=True)
    goal_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    goal_since = models.DateField(null=True, blank=True)

    # hashed recovery code for "forgot password" (no email needed)
    recovery_hash = models.CharField(max_length=128, blank=True)

    # last "YYYY-MM" the salary ledger added by itself, so a deleted month stays deleted
    salary_filled = models.CharField(max_length=7, blank=True, default="", editable=False)

    def __str__(self):
        return f"{self.user.username} wallet"


class Recurring(models.Model):
    """An entry that is added automatically every month (salary, rent, EMI…)."""
    KIND_CHOICES = Expense.KIND_CHOICES

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="recurring")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default="income")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    note = models.CharField(max_length=200)
    day = models.PositiveSmallIntegerField(default=1)  # day of month (1–31; clamped to month length)
    active = models.BooleanField(default=True)
    last_applied = models.CharField(max_length=7, blank=True)  # "YYYY-MM" of the last month it was added
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["day", "created_at"]

    def __str__(self):
        return f"{self.user.username} {self.kind} {self.amount} on day {self.day}"


class Loan(models.Model):
    """Money lent to someone or borrowed from someone."""
    KIND_CHOICES = [("lent", "Lent"), ("borrowed", "Borrowed")]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="loans")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default="lent")
    person = models.CharField(max_length=60)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    note = models.CharField(max_length=200, blank=True)
    date = models.DateField(default=date.today)
    settled = models.BooleanField(default=False)
    settled_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["settled", "-date", "-created_at"]

    def __str__(self):
        return f"{self.user.username} {self.kind} {self.amount} {self.person}"


class SalaryMonth(models.Model):
    """The salary due for one month; payments are Expense rows pointing here."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="salary_months")
    month = models.CharField(max_length=7)  # "YYYY-MM"
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["-month"]
        constraints = [models.UniqueConstraint(fields=["user", "month"], name="uniq_salary_month")]

    def __str__(self):
        return f"{self.user.username} salary {self.month} {self.amount}"


class SalaryDeduction(models.Model):
    """Part of a month's salary that will never be paid (leave, late, tax...). Not income or spending."""
    salary = models.ForeignKey(SalaryMonth, on_delete=models.CASCADE, related_name="deductions")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.CharField(max_length=100)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.salary} -{self.amount} {self.reason}"


class ProfilePhoto(models.Model):
    """Small profile picture (resized on the phone), kept in the DB because Vercel has no disk."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="photo")
    image = models.BinaryField()
    content_type = models.CharField(max_length=20, default="image/jpeg")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} photo"


def sync_loan_entries(loan):
    """Keep a loan's income/expense entries in step with the loan.

    Lent:     giving the money is an expense, getting it back is income.
    Borrowed: taking the money is income, paying it back is an expense.
    """
    lent = loan.kind == "lent"
    out_kind, back_kind = ("expense", "income") if lent else ("income", "expense")
    category = "lent" if lent else "borrowed"
    opening_note = f"Lent to {loan.person}" if lent else f"Borrowed from {loan.person}"
    back_note = f"{loan.person} paid back" if lent else f"Paid back {loan.person}"

    # entries are matched by kind, so a loan that switches lent/borrowed is still handled
    Expense.objects.update_or_create(
        user=loan.user, loan=loan, kind=out_kind,
        defaults={"amount": loan.amount, "date": loan.date, "note": opening_note[:200], "category": category},
    )
    if loan.settled:
        Expense.objects.update_or_create(
            user=loan.user, loan=loan, kind=back_kind,
            defaults={"amount": loan.amount, "date": loan.settled_on or date.today(),
                      "note": back_note[:200], "category": category},
        )
    else:
        loan.entries.filter(kind=back_kind).delete()
