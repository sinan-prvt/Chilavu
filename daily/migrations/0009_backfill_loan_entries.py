from datetime import date

from django.db import migrations


def backfill(apps, schema_editor):
    """Add income/expense entries for loans made before loans were linked to entries."""
    Loan = apps.get_model("daily", "Loan")
    Expense = apps.get_model("daily", "Expense")
    for loan in Loan.objects.all():
        if Expense.objects.filter(loan=loan).exists():
            continue
        lent = loan.kind == "lent"
        category = "lent" if lent else "borrowed"
        Expense.objects.create(
            user_id=loan.user_id, loan=loan, kind="expense" if lent else "income",
            amount=loan.amount, date=loan.date, category=category,
            note=(f"Lent to {loan.person}" if lent else f"Borrowed from {loan.person}")[:200],
        )
        if loan.settled:
            Expense.objects.create(
                user_id=loan.user_id, loan=loan, kind="income" if lent else "expense",
                amount=loan.amount, date=loan.settled_on or loan.date, category=category,
                note=(f"{loan.person} paid back" if lent else f"Paid back {loan.person}")[:200],
            )


class Migration(migrations.Migration):
    dependencies = [("daily", "0008_expense_loan")]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
