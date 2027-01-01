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
