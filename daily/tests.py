from django.test import TestCase

# Create your tests here.


from django.contrib.auth.models import User as _User
from django.test import TestCase as _TC


class AdminDashboardTests(_TC):
    def setUp(self):
        self.admin = _User.objects.create_user("boss", password="x-pass-123", is_staff=True)
        self.user = _User.objects.create_user("normal", password="x-pass-123")

    def test_regular_user_cannot_see_dashboard(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get("/dashboard/").status_code, 404)
        self.assertNotContains(self.client.get("/"), "Admin dashboard")

    def test_staff_sees_dashboard_and_link(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/"), 'href="/dashboard/"')
        r = self.client.get("/dashboard/")
        self.assertContains(r, "Admin control")
        self.assertContains(r, "normal")

    def test_toggle_user(self):
        self.client.force_login(self.admin)
        r = self.client.post(f"/dashboard/users/{self.user.pk}/toggle/")
        self.assertEqual(r.json(), {"active": False})
        self.assertEqual(self.client.post(f"/dashboard/users/{self.admin.pk}/toggle/").status_code, 400)


from django.core.files.uploadedfile import SimpleUploadedFile as _Up


class ProfilePhotoTests(_TC):
    JPG = b"\xff\xd8\xff\xe0" + b"0" * 200

    def setUp(self):
        self.u = _User.objects.create_user("pic", password="x-pass-123")
        self.client.force_login(self.u)

    def test_upload_view_remove(self):
        self.assertEqual(self.client.get("/api/photo/").status_code, 404)
        r = self.client.post("/api/photo/", {"photo": _Up("a.jpg", self.JPG, "image/jpeg")})
        self.assertEqual(r.status_code, 200)
        r = self.client.get("/api/photo/")
        self.assertEqual((r.status_code, r["Content-Type"], r.content), (200, "image/jpeg", self.JPG))
        self.assertEqual(self.client.delete("/api/photo/").status_code, 200)
        self.assertEqual(self.client.get("/api/photo/").status_code, 404)

    def test_rejects_non_images_and_big_files(self):
        r = self.client.post("/api/photo/", {"photo": _Up("a.jpg", b"<script>", "image/jpeg")})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/photo/", {"photo": _Up("a.jpg", self.JPG + b"0" * 400_000, "image/jpeg")})
        self.assertEqual(r.status_code, 400)

    def test_profile_page_has_picker(self):
        self.assertContains(self.client.get("/"), 'id="phFile"')


import json as _json
from daily.models import Expense as _Expense, Loan as _Loan


class ProfileEditTests(_TC):
    def setUp(self):
        self.u = _User.objects.create_user("plain", password="x-pass-123")
        _User.objects.create_user("taken", password="x-pass-123")
        self.client.force_login(self.u)

    def post(self, **data):
        return self.client.post("/api/profile/", _json.dumps(data), content_type="application/json")

    def test_regular_user_can_edit_profile(self):
        self.assertContains(self.client.get("/"), 'id="pfEditBtn"')
        r = self.post(name="Asha Menon", username="asha", email="asha@example.com")
        self.assertEqual(r.status_code, 200)
        self.u.refresh_from_db()
        self.assertEqual((self.u.first_name, self.u.last_name, self.u.username, self.u.email),
                         ("Asha", "Menon", "asha", "asha@example.com"))

    def test_rejects_taken_username_and_bad_email(self):
        self.assertEqual(self.post(name="", username="TAKEN", email="").status_code, 400)
        self.assertEqual(self.post(name="", username="plain", email="nope").status_code, 400)


class LoanEntryTests(_TC):
    def setUp(self):
        self.u = _User.objects.create_user("lender", password="x-pass-123")
        self.client.force_login(self.u)

    def entries(self):
        return sorted(_Expense.objects.filter(user=self.u).values_list("kind", "amount", "note"))

    def test_lend_is_expense_and_repayment_is_income(self):
        r = self.client.post("/api/loans/", {"kind": "lent", "person": "Ravi", "amount": "500"})
        loan = r.json()["id"]
        self.assertEqual(self.entries(), [("expense", 500, "Lent to Ravi")])
        self.client.put(f"/api/loans/{loan}/", _json.dumps({"settled": True}), content_type="application/json")
        self.assertEqual(self.entries(), [("expense", 500, "Lent to Ravi"), ("income", 500, "Ravi paid back")])
        self.client.put(f"/api/loans/{loan}/", _json.dumps({"settled": False}), content_type="application/json")
        self.assertEqual(self.entries(), [("expense", 500, "Lent to Ravi")])
        self.client.delete(f"/api/loans/{loan}/")
        self.assertEqual(self.entries(), [])

    def test_borrow_is_income_and_repayment_is_expense(self):
        loan = self.client.post("/api/loans/", {"kind": "borrowed", "person": "Anu", "amount": "200"}).json()["id"]
        self.assertEqual(self.entries(), [("income", 200, "Borrowed from Anu")])
        self.client.put(f"/api/loans/{loan}/", _json.dumps({"settled": True}), content_type="application/json")
        self.assertEqual(self.entries(), [("expense", 200, "Paid back Anu"), ("income", 200, "Borrowed from Anu")])

    def test_loan_entries_cannot_be_edited_from_expenses(self):
        self.client.post("/api/loans/", {"kind": "lent", "person": "Ravi", "amount": "50"})
        e = _Expense.objects.get(user=self.u)
        self.assertEqual(self.client.get("/api/expenses/").json()[0]["loan"], e.loan_id)
        self.assertEqual(self.client.delete(f"/api/expenses/{e.pk}/").status_code, 400)
        r = self.client.put(f"/api/expenses/{e.pk}/", _json.dumps({"amount": "1"}), content_type="application/json")
        self.assertEqual(r.status_code, 400)


from datetime import date as _date, timedelta as _td


class OverallBalanceTests(_TC):
    """The phone only loads recent entries; the wallet supplies totals for everything older."""

    def setUp(self):
        self.u = _User.objects.create_user("saver", password="x-pass-123")
        self.client.force_login(self.u)

    def add(self, kind, amount, days_ago, user=None):
        _Expense.objects.create(user=user or self.u, kind=kind, amount=amount, note="x",
                                date=_date.today() - _td(days=days_ago))

    def test_opening_plus_listed_entries_is_every_entry_once(self):
        for days_ago in (0, 119, 120, 121, 400):
            self.add("income", 100, days_ago)
            self.add("expense", 30, days_ago)
        self.add("income", 999, 400, user=_User.objects.create_user("other", password="x-pass-123"))
        w = self.client.get("/api/wallet/").json()
        self.assertEqual((float(w["opening_income"]), float(w["opening_expense"])), (200, 60))
        listed = self.client.get("/api/expenses/").json()
        self.assertTrue(all(e["date"] >= w["opening_before"] for e in listed))
        for kind, total in (("income", 500), ("expense", 150)):
            shown = sum(float(e["amount"]) for e in listed if e["kind"] == kind)
            self.assertEqual(float(w[f"opening_{kind}"]) + shown, total)

    def test_saving_settings_keeps_totals_and_new_user_is_zero(self):
        r = self.client.post("/api/wallet/", _json.dumps({"monthly_budget": 10}), content_type="application/json").json()
        self.assertEqual((float(r["opening_income"]), float(r["opening_expense"])), (0, 0))


from unittest import mock as _mock


class SalaryLedgerTests(_TC):
    def setUp(self):
        self.u = _User.objects.create_user("worker", password="x-pass-123")
        self.client.force_login(self.u)
        self.now = _date.today().strftime("%Y-%m")

    def post(self, url, **data):
        return self.client.post(url, _json.dumps(data), content_type="application/json")

    def setup_month(self, amount=30000):
        return self.post("/api/salary/", month=self.now, amount=amount).json()[0]

    def test_part_payments_reduce_balance_and_stay_out_of_income(self):
        m = self.setup_month()
        self.assertEqual(float(m["balance"]), 30000)
        self.post(f"/api/salary/{m['id']}/", amount="10000")
        m = self.post(f"/api/salary/{m['id']}/", amount="5000").json()[0]
        self.assertEqual((float(m["received"]), float(m["balance"]), len(m["payments"])), (15000, 15000, 2))
        self.assertEqual(self.client.get("/api/expenses/").json(), [])
        self.assertEqual(self.client.get(f"/api/expenses/?month={self.now}").json(), [])
        self.assertNotIn("Salary", self.client.get("/export.csv").content.decode())

    def test_old_salary_and_goal_ignore_salary_payments(self):
        self.post("/api/wallet/", goal_name="Bike", goal_amount="50000")
        m = self.setup_month()
        self.post(f"/api/salary/{m['id']}/", amount="10000")
        self.post(f"/api/salary/{m['id']}/", amount="5000", date="2025-01-01")
        w = self.client.get("/api/wallet/").json()
        self.assertEqual((float(w["opening_income"]), float(w["goal_saved"])), (0, 0))

    def test_deleting_month_never_turns_payments_into_income(self):
        m = self.setup_month()
        e = _Expense.objects.create(user=self.u, kind="income", amount=70, note="Salary", category="income")
        self.post(f"/api/salary/{m['id']}/", amount="100")
        self.post(f"/api/salary/{m['id']}/", entry=e.pk)
        self.client.delete(f"/api/salary/{m['id']}/")
        self.assertEqual([t["id"] for t in self.client.get("/api/expenses/").json()], [e.pk])

    def test_retry_does_not_add_payment_twice(self):
        m = self.setup_month()
        for _ in range(2):
            r = self.post(f"/api/salary/{m['id']}/", amount="100", client_key="k1")
        self.assertEqual(float(r.json()[0]["received"]), 100)

    def test_months_fill_forward_over_year_end(self):
        _User.objects.create_user("other", password="x-pass-123")

        class Jan(_date):
            @classmethod
            def today(cls):
                return cls(2027, 2, 3)
        with _mock.patch("daily.views.date", Jan):
            self.post("/api/salary/", month="2026-11", amount=20000)
            rows = self.client.get("/api/salary/").json()
        self.assertEqual([r["month"] for r in rows], ["2027-01", "2026-12", "2026-11"])
        self.assertTrue(all(float(r["amount"]) == 20000 for r in rows))

    def test_deleted_months_stay_deleted_and_next_one_still_comes(self):
        def on(y, mo):
            class Day(_date):
                @classmethod
                def today(cls):
                    return cls(y, mo, 1)
            return _mock.patch("daily.views.date", Day)

        def months(rows):
            return [r["month"] for r in rows.json()]
        with on(2027, 1):
            self.post("/api/salary/", month="2026-11", amount=15000)
            r = self.post("/api/salary/", month="2027-01", amount=15000)
            self.client.delete(f"/api/salary/{r.json()[1]['id']}/")
            r = self.client.get("/api/salary/")
            self.assertEqual(months(r), ["2027-01", "2026-11"])
            # running month can go too
            self.assertEqual(months(self.client.delete(f"/api/salary/{r.json()[0]['id']}/")), ["2026-11"])
            self.assertEqual(months(self.client.get("/api/salary/")), ["2026-11"])
        with on(2027, 2):
            self.assertEqual(months(self.client.get("/api/salary/")), ["2027-01", "2026-11"])

    def test_running_month_from_old_version_gives_way_to_last_month(self):
        u = self.u
        u.salary_months.create(month="2026-11", amount=15000)
        jan = u.salary_months.create(month="2027-01", amount=15000)

        class Jan(_date):
            @classmethod
            def today(cls):
                return cls(2027, 1, 1)
        with _mock.patch("daily.views.date", Jan):
            self.client.get("/api/salary/")
            rows = self.client.delete(f"/api/salary/{jan.pk}/").json()
        self.assertEqual([r["month"] for r in rows], ["2026-12", "2026-11"])

    def test_linked_income_still_counts_as_income(self):
        m = self.setup_month()
        e = _Expense.objects.create(user=self.u, kind="income", amount=30000, note="Salary", category="income")
        m = self.post(f"/api/salary/{m['id']}/", entry=e.pk).json()[0]
        self.assertEqual(float(m["balance"]), 0)
        self.assertEqual([t["id"] for t in self.client.get("/api/expenses/").json()], [e.pk])
        self.assertEqual(self.post(f"/api/salary/{m['id']}/", entry=e.pk).status_code, 404)
        m = self.client.delete(f"/api/salary/payments/{e.pk}/").json()[0]
        self.assertEqual(float(m["balance"]), 30000)
        self.assertEqual([t["id"] for t in self.client.get("/api/expenses/").json()], [e.pk])

    def test_ledger_payment_is_only_changed_in_the_ledger(self):
        m = self.setup_month()
        p = self.post(f"/api/salary/{m['id']}/", amount="10").json()[0]["payments"][0]["id"]
        url = f"/api/expenses/{p}/"
        self.assertEqual(self.client.put(url, '{"amount": "20"}', content_type="application/json").status_code, 404)
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.client.delete(f"/api/salary/payments/{p}/")
        self.assertFalse(_Expense.objects.filter(pk=p).exists())

    def test_editing_linked_income(self):
        m = self.setup_month()
        e = _Expense.objects.create(user=self.u, kind="income", amount=100, note="Salary", category="income")
        self.post(f"/api/salary/{m['id']}/", entry=e.pk)

        def put(**d):
            self.client.put(f"/api/expenses/{e.pk}/", _json.dumps(d), content_type="application/json")
            return (len(self.client.get("/api/expenses/").json()),
                    float(self.client.get("/api/salary/").json()[0]["received"]))
        self.assertEqual(put(amount="200", category="salary"), (1, 200))
        self.assertEqual(put(kind="expense"), (1, 0))

    def test_old_linked_income_in_totals_but_not_ledger_payment(self):
        m = self.setup_month()
        old = _date(2025, 1, 1)
        e = _Expense.objects.create(user=self.u, kind="income", amount=700, note="Salary", category="income", date=old)
        self.post(f"/api/salary/{m['id']}/", entry=e.pk)
        self.post(f"/api/salary/{m['id']}/", amount="50", date="2025-01-01")
        self.assertEqual(float(self.client.get("/api/wallet/").json()["opening_income"]), 700)

    def test_admin_income_skips_ledger_payments(self):
        m = self.setup_month()
        e = _Expense.objects.create(user=self.u, kind="income", amount=700, note="Salary", category="income")
        self.post(f"/api/salary/{m['id']}/", entry=e.pk)
        self.post(f"/api/salary/{m['id']}/", amount="50")
        _User.objects.filter(pk=self.u.pk).update(is_staff=True)
        r = self.client.get("/dashboard/")
        self.assertEqual(float(r.context["stats"]["income_month"]), 700)
        self.assertEqual([t.pk for t in r.context["feed"]], [e.pk])

    def test_bad_input_and_other_users(self):
        m = self.setup_month()
        for bad in ({"month": "2027-13", "amount": 1}, {"month": self.now, "amount": "x"},
                    {"month": self.now, "amount": -1}, {"month": self.now, "amount": "NaN"}, {}):
            self.assertEqual(self.post("/api/salary/", **bad).status_code, 400, bad)
        self.assertEqual(self.post(f"/api/salary/{m['id']}/", amount="0").status_code, 400)
        p = self.post(f"/api/salary/{m['id']}/", amount="5").json()[0]["payments"][0]["id"]
        self.client.force_login(_User.objects.create_user("nosy", password="x-pass-123"))
        self.assertEqual(self.client.get("/api/salary/").json(), [])
        self.assertEqual(self.post(f"/api/salary/{m['id']}/", amount="5").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/salary/{m['id']}/").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/salary/payments/{p}/").status_code, 404)

    def test_deduction_settles_month_without_touching_money(self):
        m = self.setup_month(10000)
        url = f"/api/salary/{m['id']}/"
        self.post(url, amount="9788")
        for bad in ("213", "0", "-5", "x", "NaN"):
            self.assertEqual(self.post(url, deduct=bad).status_code, 400, bad)
        m = self.post(url, deduct="212", reason="Leave").json()[0]
        self.assertEqual((float(m["received"]), float(m["deducted"]), float(m["balance"])), (9788, 212, 0))
        self.assertEqual(m["deductions"][0]["reason"], "Leave")
        self.assertEqual(self.post(url, deduct="1").status_code, 400)
        self.assertEqual(_Expense.objects.filter(user=self.u).count(), 1)
        cut = f"/api/salary/deductions/{m['deductions'][0]['id']}/"
        self.client.force_login(_User.objects.create_user("nosy2", password="x-pass-123"))
        self.assertEqual(self.client.delete(cut).status_code, 404)
        self.client.force_login(self.u)
        self.assertEqual(float(self.client.delete(cut).json()[0]["balance"]), 212)

    def test_backup_restores_ledger(self):
        m = self.setup_month()
        self.post(f"/api/salary/{m['id']}/", amount="12000")
        self.post(f"/api/salary/{m['id']}/", deduct="500", reason="Late")
        backup = self.client.get("/backup.json").json()
        self.client.force_login(_User.objects.create_user("newphone", password="x-pass-123"))
        self.post("/api/restore/", **backup)
        self.assertEqual(float(self.client.get("/api/salary/").json()[0]["balance"]), 17500)
