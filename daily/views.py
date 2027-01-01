from datetime import date, datetime, timedelta
from collections import defaultdict

from django.shortcuts import render, redirect
from django.contrib.auth import login, authenticate, logout
from django.contrib.auth.decorators import login_required

from rest_framework.views import APIView
from rest_framework.response import Response
from django.utils.decorators import method_decorator

from .forms import SignupForm, SigninForm
from .models import DailyRoutine
from .serializers import DailyRoutineSerializer


# ---------- AUTH ----------

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.views.decorators.http import require_POST
from .security import (client_ip, wait_message, SIGNIN_USER, SIGNIN_IP, SIGNUP_IP)


def signup_page(request):
    if request.method == "POST":
        form = SignupForm(request.POST)
        ip = client_ip(request)
        wait = SIGNUP_IP.blocked(ip)
        if wait:
            form.add_error(None, wait_message(wait))
        elif form.is_valid():
            user = form.save(commit=False)
            try:
                validate_password(form.cleaned_data["password"], user)
            except ValidationError as e:
                form.add_error("password", e)
            else:
                user.set_password(form.cleaned_data["password"])
                user.save()
                SIGNUP_IP.hit(ip)
                login(request, user)
                return redirect("/")
    else:
        form = SignupForm()
    return render(request, "daily/signup.html", {"form": form})


def signin_page(request):
    if request.method == "POST":
        form = SigninForm(request.POST)
        if form.is_valid():
            username = form.cleaned_data["username"].strip()
            password = form.cleaned_data["password"]
            ip = client_ip(request)
            user_key = f"{username.lower()}|{ip}"
            wait = SIGNIN_USER.blocked(user_key) or SIGNIN_IP.blocked(ip)
            if wait:
                return render(request, "daily/signin.html", {"form": form, "error": wait_message(wait)}, status=429)
            user = authenticate(request, username=username, password=password)
            if user:
                SIGNIN_USER.reset(user_key)
                login(request, user)
                return redirect("/")
            SIGNIN_USER.hit(user_key)
            SIGNIN_IP.hit(ip)
            return render(request, "daily/signin.html", {"form": form, "error": "Invalid username or password"})
    else:
        form = SigninForm()
    return render(request, "daily/signin.html", {"form": form})


@require_POST
def logout_user(request):
    # POST only, protected by CSRF, so other websites can't sign you out
    logout(request)
    return redirect("/signin/?bye=1")


# ---------- DAILY PAGE ----------

@login_required
def daily_page(request):
    """
    Simple page showing today's routine.
    Frontend JS will call the API to load/save data by date.
    """
    return render(request, "daily/daily.html")


# ---------- ROUTINE API (BY DATE) ----------

@method_decorator(login_required, name="dispatch")
class RoutineByDateApi(APIView):
    """
    GET  /routine/<date_str>/  -> returns routine for date, creates if not exists
    POST /routine/<date_str>/  -> partial update routine for that date
    date_str = 'YYYY-MM-DD'
    """

    def get(self, request, date_str):
        date_obj = datetime.strptime(date_str, "%Y-%m-%d").date()
        routine, _ = DailyRoutine.objects.get_or_create(
            user=request.user,
            date=date_obj,
        )
        serializer = DailyRoutineSerializer(routine)
        return Response(serializer.data)

    def post(self, request, date_str):
        date_obj = datetime.strptime(date_str, "%Y-%m-%d").date()
        routine, _ = DailyRoutine.objects.get_or_create(
            user=request.user,
            date=date_obj,
        )
        serializer = DailyRoutineSerializer(routine, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


# ---------- CALENDAR PAGE ----------

@login_required
def calendar_page(request, year=None, month=None):
    today = date.today()
    year = year or today.year
    month = month or today.month

    first_day = date(year, month, 1)
    # compute last day of month
    if month == 12:
        last_day = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        last_day = date(year, month + 1, 1) - timedelta(days=1)

    routines = DailyRoutine.objects.filter(
        user=request.user,
        date__range=[first_day, last_day],
    )

    routines_dict = {r.date: r for r in routines}

    calendar_data = []
    current = first_day
    while current <= last_day:
        routine = routines_dict.get(current)
        calendar_data.append({
            "date": current,
            "completed_tasks": routine.completed_count() if routine else 0,
            "has_data": routine is not None,
        })
        current += timedelta(days=1)

    prev_month = month - 1 if month > 1 else 12
    prev_year = year if month > 1 else year - 1
    next_month = month + 1 if month < 12 else 1
    next_year = year if month < 12 else year + 1

    return render(request, "daily/calendar_v2.html", {
        "calendar_data": calendar_data,
        "current_month": month,
        "current_year": year,
        "month_name": first_day.strftime("%B"),
        "prev_month": prev_month,
        "prev_year": prev_year,
        "next_month": next_month,
        "next_year": next_year,
    })


# ---------- PROFILE PAGE ----------

def _calculate_days_active(user):
    return DailyRoutine.objects.filter(user=user).values("date").distinct().count()

def _calculate_streak(user):
    streak = 0
    current_date = date.today()
    
    # Check if today has an entry, if not check yesterday (to allow for current day gap)
    if not DailyRoutine.objects.filter(user=user, date=current_date).exists():
        current_date -= timedelta(days=1)

    while True:
        try:
            routine = DailyRoutine.objects.get(user=user, date=current_date)
            # count as part of streak if at least 1 task is done? or just entry exists?
            # strict: if routine.completed_count() == 0: break
            if routine.completed_count() == 0:
                break
            streak += 1
            current_date -= timedelta(days=1)
        except DailyRoutine.DoesNotExist:
            break

    return streak

def _calculate_completion_rate(user):
    routines = DailyRoutine.objects.filter(user=user)
    if not routines.exists():
        return 0
    
    total_possible_tasks = routines.count() * 4
    total_completed = sum(r.completed_count() for r in routines)
    
    if total_possible_tasks == 0:
        return 0
        
    return int((total_completed / total_possible_tasks) * 100)

def _calculate_level(user):
    # Simple gamification: Level = 1 + (Total Tasks / 10)
    routines = DailyRoutine.objects.filter(user=user)
    total_completed = sum(r.completed_count() for r in routines)
    return 1 + (total_completed // 10)

def _calculate_best_streak(user):
    # Simplified best streak calculation
    # In a real app, this might be expensive to calc on the fly every time
    # For now, we'll just return the current streak as a placeholder or max of current
    return _calculate_streak(user)


@login_required
def profile_page(request):
    user = request.user
    # "shows everything" -> all routines, newest first
    all_routines = DailyRoutine.objects.filter(user=user).order_by("-date")
    
    total_entries = all_routines.count()
    first_entry_date = all_routines.last().date if all_routines.exists() else None
    
    days_active = _calculate_days_active(user)
    
    context = {
        "user": user,
        "total_entries": total_entries,
        "first_entry_date": first_entry_date,
        "days_active": days_active,
        "current_streak": _calculate_streak(user),
        "best_streak": _calculate_best_streak(user),
        "completion_rate": _calculate_completion_rate(user),
        "level": _calculate_level(user),
        "routine_history": all_routines, # passed as routine_history
        "consistency_rate": int((days_active / ((date.today() - first_entry_date).days + 1)) * 100) if first_entry_date else 100, 
    }
    return render(request, "daily/profile.html", context)


# ---------- EXPENSE TRACKER ----------

import csv
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from .models import Expense, WalletSettings
from .serializers import ExpenseSerializer, WalletSettingsSerializer


@login_required
def expense_page(request):
    return render(request, "daily/expense.html")


# payments added in the salary ledger; an income typed in and then linked keeps its own category
LEDGER_ONLY = Q(salary__isnull=False, category="salary")


def wallet_entries(user):
    """Normal income and spending, without payments that exist only in the salary ledger."""
    return Expense.objects.filter(user=user).exclude(LEDGER_ONLY)


def recent_cutoff():
    """Oldest date the app loads by default; older entries reach it only as totals."""
    return date.today() - timedelta(days=120)


@method_decorator(login_required, name="dispatch")
class ExpenseListApi(APIView):
    """GET ?month=YYYY-MM (default: everything since recent_cutoff()) ; POST create."""

    def get(self, request):
        apply_recurring(request.user)   # add any salary/rent etc. that became due
        qs = wallet_entries(request.user)
        month = request.GET.get("month")
        if month:
            try:
                y, m = map(int, month.split("-"))
                if not (2000 <= y <= 2100 and 1 <= m <= 12):
                    raise ValueError
            except ValueError:
                return Response({"detail": "month must look like YYYY-MM"}, status=400)
            qs = qs.filter(date__year=y, date__month=m)
        else:
            qs = qs.filter(date__gte=recent_cutoff())
        return Response(ExpenseSerializer(qs, many=True).data)

    def post(self, request):
        from django.db import IntegrityError, transaction
        from django.utils import timezone

        # Idempotency: the phone sends a unique key per entry, stored in the DB,
        # so retries (double taps, flaky network, offline sync) never duplicate.
        key = str(request.data.get("client_key") or "")[:64] or None
        if key:
            obj = Expense.objects.filter(user=request.user, client_key=key).first()
            if obj:
                return Response(ExpenseSerializer(obj).data, status=200)

        s = ExpenseSerializer(data=request.data)
        s.is_valid(raise_exception=True)

        if not key:
            # Old app versions without a key: identical entry in last 2 min = repeat.
            v = s.validated_data
            dup = Expense.objects.filter(
                user=request.user, kind=v.get("kind", "expense"), amount=v["amount"],
                note=v.get("note", ""), date=v.get("date", date.today()),
                created_at__gte=timezone.now() - timedelta(minutes=2),
            ).first()
            if dup:
                return Response(ExpenseSerializer(dup).data, status=200)

        try:
            with transaction.atomic():
                s.save(user=request.user, client_key=key)
        except IntegrityError:
            # two copies arrived at the same moment; return the one that won
            obj = Expense.objects.get(user=request.user, client_key=key)
            return Response(ExpenseSerializer(obj).data, status=200)
        return Response(s.data, status=201)


@method_decorator(login_required, name="dispatch")
class ExpenseDetailApi(APIView):
    def put(self, request, pk):
        obj = get_object_or_404(wallet_entries(request.user), pk=pk)
        if obj.loan_id:
            return Response({"detail": LOAN_ENTRY_MSG}, status=400)
        s = ExpenseSerializer(obj, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        if obj.salary_id and s.validated_data.get("kind", obj.kind) != "income":
            s.save(salary=None)             # a spend can't pay a salary
        elif obj.salary_id:
            s.save(category=obj.category)   # still a linked income
        else:
            s.save()
        return Response(s.data)

    def delete(self, request, pk):
        obj = get_object_or_404(wallet_entries(request.user), pk=pk)
        if obj.loan_id:
            return Response({"detail": LOAN_ENTRY_MSG}, status=400)
        obj.delete()
        return Response(status=204)


def wallet_payload(user, wallet):
    """Settings plus goal progress and the totals of entries too old to be in the default list."""
    cutoff = recent_cutoff()
    old = wallet_entries(user).filter(date__lt=cutoff).aggregate(
        income=Sum("amount", filter=Q(kind="income")), expense=Sum("amount", filter=Q(kind="expense")))
    return {
        **WalletSettingsSerializer(wallet).data,
        "goal_saved": str(goal_progress(user, wallet)),
        "opening_before": cutoff.isoformat(),
        "opening_income": str(old["income"] or 0),
        "opening_expense": str(old["expense"] or 0),
    }


@method_decorator(login_required, name="dispatch")
class WalletSettingsApi(APIView):
    def get(self, request):
        w, _ = WalletSettings.objects.get_or_create(user=request.user)
        return Response(wallet_payload(request.user, w))

    def post(self, request):
        w, _ = WalletSettings.objects.get_or_create(user=request.user)
        data = dict(request.data)
        # setting a new goal (or changing its target) restarts progress from today
        data.pop("goal_since", None)          # only the server sets this
        if "goal_amount" in data and str(data.get("goal_amount")) != str(w.goal_amount):
            try:
                amount = float(data.get("goal_amount") or 0)
            except (TypeError, ValueError):
                return Response({"goal_amount": ["Enter a number."]}, status=400)
            data["goal_since"] = date.today().isoformat() if amount > 0 else None
        s = WalletSettingsSerializer(w, data=data, partial=True)
        s.is_valid(raise_exception=True)
        s.save()
        return Response(wallet_payload(request.user, w))


@login_required
def export_expenses_csv(request):
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = 'attachment; filename="expenses.csv"'
    w = csv.writer(resp)
    w.writerow(["date", "type", "name", "amount"])
    for e in wallet_entries(request.user).order_by("date"):
        w.writerow([e.date, e.kind, _csv_safe(e.note), e.amount])
    return resp


def _csv_safe(text):
    """Stop spreadsheet formula injection: cells starting with = + - @ are treated as text."""
    text = text or ""
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


# ---------- PWA (installable app) ----------

from django.http import JsonResponse
from django.template.loader import render_to_string
from django.views.decorators.cache import cache_control


@cache_control(max_age=3600)
def web_manifest(request):
    data = {
        "id": "/?app=chilavu",
        "name": "Chilavu",
        "short_name": "Chilavu",
        "description": "Daily expense tracker. Track every rupee, every day.",
        "start_url": "/?source=pwa",
        "scope": "/",
        "display": "standalone",
        "display_override": ["standalone", "minimal-ui"],
        "orientation": "portrait",
        "background_color": "#f5f6fa",
        "theme_color": "#ffffff",
        "categories": ["finance", "productivity"],
        "prefer_related_applications": False,
        "icons": [
            {"src": "/static/daily/icons/icon-192.png?v=2", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/static/daily/icons/icon-512.png?v=2", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/static/daily/icons/maskable-192.png?v=2", "sizes": "192x192", "type": "image/png", "purpose": "maskable"},
            {"src": "/static/daily/icons/maskable-512.png?v=2", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
        "shortcuts": [
            {"name": "Add a spend", "short_name": "Add", "url": "/?add=1",
             "icons": [{"src": "/static/daily/icons/icon-192.png?v=2", "sizes": "192x192", "type": "image/png"}]}
        ],
    }
    resp = JsonResponse(data, json_dumps_params={"ensure_ascii": False})
    resp["Content-Type"] = "application/manifest+json"
    return resp


@cache_control(no_cache=True)
def service_worker(request):
    resp = HttpResponse(render_to_string("daily/sw.js"), content_type="application/javascript")
    resp["Service-Worker-Allowed"] = "/"
    return resp


# ---------- RECURRING ENTRIES (salary, rent, EMI…) ----------

import calendar
import json
import secrets
from decimal import Decimal, InvalidOperation

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import User as AuthUser
from django.db.models import Sum
from .models import Recurring
from .serializers import RecurringSerializer


def _month_key(d):
    return f"{d.year:04d}-{d.month:02d}"


def _due_date(rec, d):
    """The date this recurring entry falls on in d's month (day clamped to month length)."""
    last = calendar.monthrange(d.year, d.month)[1]
    return date(d.year, d.month, min(rec.day, last))


def apply_recurring(user, today=None):
    """Add this month's recurring entries that are due and not added yet."""
    today = today or date.today()
    key = _month_key(today)
    for rec in Recurring.objects.filter(user=user, active=True).exclude(last_applied=key):
        due = _due_date(rec, today)
        if today >= due:
            Expense.objects.create(user=user, kind=rec.kind, amount=rec.amount, note=rec.note,
                                   category="recurring", date=due)
            rec.last_applied = key
            rec.save(update_fields=["last_applied"])


@method_decorator(login_required, name="dispatch")
class RecurringListApi(APIView):
    def get(self, request):
        return Response(RecurringSerializer(Recurring.objects.filter(user=request.user), many=True).data)

    def post(self, request):
        s = RecurringSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        rec = s.save(user=request.user)
        today = date.today()
        # If this month's date has already passed, only add it now when asked to
        # (avoids a duplicate when this month's salary was already entered by hand).
        if today >= _due_date(rec, today) and not request.data.get("add_now"):
            rec.last_applied = _month_key(today)
            rec.save(update_fields=["last_applied"])
        apply_recurring(request.user)
        rec.refresh_from_db()
        return Response(RecurringSerializer(rec).data, status=201)


@method_decorator(login_required, name="dispatch")
class RecurringDetailApi(APIView):
    def put(self, request, pk):
        rec = get_object_or_404(Recurring, pk=pk, user=request.user)
        s = RecurringSerializer(rec, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        s.save()
        return Response(s.data)

    def delete(self, request, pk):
        get_object_or_404(Recurring, pk=pk, user=request.user).delete()
        return Response(status=204)


def goal_progress(user, wallet):
    """Money saved since the goal was set: income minus spending."""
    if not wallet.goal_since or not wallet.goal_amount:
        return 0
    qs = wallet_entries(user).filter(date__gte=wallet.goal_since)
    inc = qs.filter(kind="income").aggregate(s=Sum("amount"))["s"] or 0
    exp = qs.filter(kind="expense").aggregate(s=Sum("amount"))["s"] or 0
    return max(Decimal(0), inc - exp)


# ---------- BACKUP / RESTORE ----------

@login_required
def backup_download(request):
    u = request.user
    w, _ = WalletSettings.objects.get_or_create(user=u)
    data = {
        "app": "chilavu", "version": 1, "exported": date.today().isoformat(), "username": u.username,
        "settings": {"monthly_budget": str(w.monthly_budget), "currency": w.currency,
                     "goal_name": w.goal_name, "goal_amount": str(w.goal_amount),
                     "goal_since": w.goal_since.isoformat() if w.goal_since else None},
        "entries": [{"kind": e.kind, "amount": str(e.amount), "note": e.note, "date": e.date.isoformat(),
                     "category": e.category, "salary": e.salary.month if e.salary else None}
                    for e in Expense.objects.filter(user=u).select_related("salary").order_by("date", "id")],
        "salary": [{"month": m.month, "amount": str(m.amount),
                    "deductions": [{"amount": str(c.amount), "reason": c.reason} for c in m.deductions.all()]}
                   for m in SalaryMonth.objects.filter(user=u).prefetch_related("deductions")],
        "loans": [{"kind": l.kind, "person": l.person, "amount": str(l.amount), "note": l.note, "date": l.date.isoformat(), "settled": l.settled} for l in Loan.objects.filter(user=u)],
        "recurring": [{"kind": r.kind, "amount": str(r.amount), "note": r.note, "day": r.day,
                       "active": r.active, "last_applied": r.last_applied}
                      for r in Recurring.objects.filter(user=u)],
    }
    resp = HttpResponse(json.dumps(data, ensure_ascii=False, indent=1), content_type="application/json")
    resp["Content-Disposition"] = f'attachment; filename="chilavu-backup-{date.today().isoformat()}.json"'
    return resp


@method_decorator(login_required, name="dispatch")
class RestoreApi(APIView):
    """Merge a backup file into this account. Entries already present are skipped."""

    def post(self, request):
        data = request.data
        if not isinstance(data, dict) or data.get("app") != "chilavu":
            return Response({"detail": "This is not a Chilavu backup file."}, status=400)
        u = request.user
        for m in data.get("salary", [])[:1200]:   # before entries, which point at these
            try:
                month, amt = _salary_input(m)
            except (ValueError, AttributeError):
                continue
            row, created = SalaryMonth.objects.get_or_create(user=u, month=month, defaults={"amount": amt})
            cuts = m.get("deductions")
            for c in cuts[:100] if created and isinstance(cuts, list) else []:
                try:
                    cut, reason = _salary_amount(c.get("amount")), str(c.get("reason") or "Deduction")[:100]
                except (ValueError, AttributeError):
                    continue
                SalaryDeduction.objects.create(salary=row, amount=cut, reason=reason)
        months = {m.month: m for m in SalaryMonth.objects.filter(user=u)}
        existing = set(Expense.objects.filter(user=u).values_list("kind", "amount", "note", "date"))
        added = skipped = 0
        new = []
        for e in data.get("entries", [])[:20000]:
            try:
                kind = "income" if e.get("kind") == "income" else "expense"
                amt = Decimal(str(e["amount"])).quantize(Decimal("0.01"))
                d = datetime.strptime(e["date"], "%Y-%m-%d").date()
                note = str(e.get("note", ""))[:200]
            except (KeyError, ValueError, TypeError, InvalidOperation):
                skipped += 1
                continue
            if amt <= 0 or (kind, amt, note, d) in existing:
                skipped += 1
                continue
            existing.add((kind, amt, note, d))
            new.append(Expense(user=u, kind=kind, amount=amt, note=note, date=d,
                               category=str(e.get("category", "other"))[:30],
                               salary=months.get(str(e.get("salary"))) if kind == "income" else None))
            added += 1
        Expense.objects.bulk_create(new)

        have = set(Recurring.objects.filter(user=u).values_list("kind", "note", "day"))
        rec_added = 0
        for r in data.get("recurring", [])[:200]:
            try:
                key = ("income" if r.get("kind") == "income" else "expense", str(r["note"])[:200], int(r["day"]))
                amt = Decimal(str(r["amount"]))
            except (KeyError, ValueError, TypeError, InvalidOperation):
                continue
            if key in have or amt <= 0 or not 1 <= key[2] <= 31:
                continue
            Recurring.objects.create(user=u, kind=key[0], note=key[1], day=key[2], amount=amt,
                                     active=bool(r.get("active", True)),
                                     last_applied=str(r.get("last_applied", ""))[:7])
            have.add(key)
            rec_added += 1
        from .models import Loan
        have_l = set(Loan.objects.filter(user=u).values_list("kind", "person", "amount", "date"))
        for l in data.get("loans", [])[:5000]:
            try:
                kind = "borrowed" if l.get("kind") == "borrowed" else "lent"
                person = str(l["person"]).strip()[:60]
                amt = Decimal(str(l["amount"])).quantize(Decimal("0.01"))
                d = datetime.strptime(l["date"], "%Y-%m-%d").date()
            except (KeyError, ValueError, TypeError, InvalidOperation):
                continue
            if not person or amt <= 0 or (kind, person, amt, d) in have_l:
                continue
            Loan.objects.create(user=u, kind=kind, person=person, amount=amt, date=d,
                                note=str(l.get("note", ""))[:200], settled=bool(l.get("settled")))
            have_l.add((kind, person, amt, d))
        return Response({"added": added, "skipped": skipped, "recurring_added": rec_added})


# ---------- RECOVERY CODE (forgot password without email) ----------

def _new_recovery_code():
    raw = secrets.token_hex(6).upper()            # 12 hex characters
    return "-".join(raw[i:i + 4] for i in range(0, 12, 4))


@method_decorator(login_required, name="dispatch")
class RecoveryCodeApi(APIView):
    def get(self, request):
        w, _ = WalletSettings.objects.get_or_create(user=request.user)
        return Response({"has_code": bool(w.recovery_hash)})

    def post(self, request):
        """Create (or replace) the recovery code. The plain code is shown only once."""
        w, _ = WalletSettings.objects.get_or_create(user=request.user)
        code = _new_recovery_code()
        w.recovery_hash = make_password(code)
        w.save(update_fields=["recovery_hash"])
        return Response({"code": code})


def forgot_password_page(request):
    ctx = {}
    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        code = request.POST.get("code", "").strip().upper().replace(" ", "")
        if code and "-" not in code and len(code) == 12:
            code = "-".join(code[i:i + 4] for i in range(0, 12, 4))
        pw1, pw2 = request.POST.get("password", ""), request.POST.get("password2", "")
        ctx["username"] = username
        from .security import FORGOT_USER, FORGOT_IP
        ip = client_ip(request)
        wait = FORGOT_USER.blocked(username.lower()) or FORGOT_IP.blocked(ip)
        if wait:
            ctx["error"] = wait_message(wait)
            return render(request, "daily/forgot.html", ctx, status=429)
        user = AuthUser.objects.filter(username__iexact=username).first()
        w = WalletSettings.objects.filter(user=user).first() if user else None
        pw_error = None
        if user and pw1:
            try:
                validate_password(pw1, user)
            except ValidationError as e:
                pw_error = " ".join(e.messages)
        if not (user and w and w.recovery_hash and check_password(code, w.recovery_hash)):
            FORGOT_USER.hit(username.lower())
            FORGOT_IP.hit(ip)
            ctx["error"] = "Username or recovery code is not correct."
        elif pw_error:
            ctx["error"] = pw_error
        elif pw1 != pw2:
            ctx["error"] = "The two passwords do not match."
        else:
            FORGOT_USER.reset(username.lower())
            user.set_password(pw1)
            user.save()
            w.recovery_hash = ""                       # a code works only once
            w.save(update_fields=["recovery_hash"])
            login(request, user)
            return redirect("/?recovered=1")
    return render(request, "daily/forgot.html", ctx)


# ---------- LEND & BORROW ----------

from django.db import transaction
from .models import Loan, sync_loan_entries
from .serializers import LoanSerializer

LOAN_ENTRY_MSG = "This entry comes from Lend & borrow. Change or delete it there."


@method_decorator(login_required, name="dispatch")
class LoanListApi(APIView):
    def get(self, request):
        return Response(LoanSerializer(Loan.objects.filter(user=request.user), many=True).data)

    def post(self, request):
        s = LoanSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        with transaction.atomic():
            loan = s.save(user=request.user)
            sync_loan_entries(loan)
        return Response(s.data, status=201)


@method_decorator(login_required, name="dispatch")
class LoanDetailApi(APIView):
    def put(self, request, pk):
        loan = get_object_or_404(Loan, pk=pk, user=request.user)
        data = dict(request.data)
        if "settled" in data:
            data["settled_on"] = date.today().isoformat() if data["settled"] else None
        s = LoanSerializer(loan, data=data, partial=True)
        s.is_valid(raise_exception=True)
        with transaction.atomic():
            sync_loan_entries(s.save())
        return Response(s.data)

    def delete(self, request, pk):
        # its income/expense entries go with it (on_delete=CASCADE)
        get_object_or_404(Loan, pk=pk, user=request.user).delete()
        return Response(status=204)


# ---------- SALARY LEDGER ----------

from .models import SalaryMonth, SalaryDeduction


def _salary_amount(value):
    """A valid amount of 0 or more; raises ValueError."""
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError("Enter an amount.")
    if not amount.is_finite() or not 0 <= amount < Decimal("1e10"):
        raise ValueError("Enter an amount.")
    return amount


def _salary_input(data):
    """Validated (month, amount) from a request or backup row; raises ValueError."""
    month = str(data.get("month") or "")
    if len(month) != 7 or not 2000 <= datetime.strptime(month, "%Y-%m").year <= 2100:
        raise ValueError("Pick a month.")
    return month, _salary_amount(data.get("amount"))


def _fill_salary_months(user):
    """Carry the latest salary forward to every finished month.

    Salary is paid the month after, so the running month is not added until it ends."""
    last = SalaryMonth.objects.filter(user=user).first()   # newest first
    if not last:
        return
    end, new = _month_key(date.today().replace(day=1) - timedelta(days=1)), []
    if last.month > end:
        return
    wallet, _ = WalletSettings.objects.get_or_create(user=user)
    if wallet.salary_filled >= end:
        return   # already done; a month deleted since then stays deleted
    y, m = map(int, max(last.month, wallet.salary_filled).split("-"))
    while True:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        key = f"{y:04d}-{m:02d}"
        if key > end:
            break
        new.append(SalaryMonth(user=user, month=key, amount=last.amount))
    if new:
        SalaryMonth.objects.bulk_create(new, ignore_conflicts=True)
    WalletSettings.objects.filter(pk=wallet.pk).update(salary_filled=end)


def salary_ledger(user):
    _fill_salary_months(user)
    out = []
    for m in SalaryMonth.objects.filter(user=user).prefetch_related("payments", "deductions"):
        paid, cuts = list(m.payments.all()), list(m.deductions.all())
        received = sum((p.amount for p in paid), Decimal(0))
        deducted = sum((c.amount for c in cuts), Decimal(0))
        out.append({
            "id": m.id, "month": m.month, "amount": str(m.amount),
            "received": str(received), "deducted": str(deducted),
            "balance": str(m.amount - received - deducted),
            "deductions": [{"id": c.id, "amount": str(c.amount), "reason": c.reason} for c in cuts],
            "payments": [{"id": p.id, "amount": str(p.amount), "date": p.date.isoformat(), "note": p.note,
                          "linked": p.category != "salary"} for p in reversed(paid)],
        })
    return out


@method_decorator(login_required, name="dispatch")
class SalaryListApi(APIView):
    """GET the ledger; POST {month, amount} sets that month's salary."""

    def get(self, request):
        return Response(salary_ledger(request.user))

    def post(self, request):
        try:
            month, amount = _salary_input(request.data)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        SalaryMonth.objects.update_or_create(user=request.user, month=month, defaults={"amount": amount})
        return Response(salary_ledger(request.user))


@method_decorator(login_required, name="dispatch")
class SalaryDetailApi(APIView):
    """POST adds a payment: {amount, date, client_key}, or {entry: id} to link an existing income,
    or {deduct: amount, reason} for salary that was cut.
    DELETE removes the month and its payments; linked incomes are only unlinked."""

    def post(self, request, pk):
        month = get_object_or_404(SalaryMonth, pk=pk, user=request.user)
        if "deduct" in request.data:
            try:
                amount = _salary_amount(request.data["deduct"])
            except ValueError as e:
                return Response({"detail": str(e)}, status=400)
            with transaction.atomic():
                # locked, so two taps can't both settle the same balance
                month = SalaryMonth.objects.select_for_update().get(pk=month.pk)
                left = month.amount - sum(month.payments.values_list("amount", flat=True)) \
                    - sum(month.deductions.values_list("amount", flat=True))
                if not 0 < amount <= left:
                    return Response({"detail": "The deduction can't be more than the balance."}, status=400)
                reason = str(request.data.get("reason") or "").strip()[:100] or "Deduction"
                SalaryDeduction.objects.create(salary=month, amount=amount, reason=reason)
            return Response(salary_ledger(request.user))
        if "entry" in request.data:
            try:
                entry_id = int(request.data["entry"])
            except (TypeError, ValueError):
                return Response({"detail": "Unknown entry."}, status=400)
            e = get_object_or_404(Expense, pk=entry_id, user=request.user, kind="income",
                                  loan=None, salary=None)
            e.salary = month
            e.save(update_fields=["salary"])
            return Response(salary_ledger(request.user))
        label = datetime.strptime(month.month, "%Y-%m").strftime("%b %Y")
        s = ExpenseSerializer(data={"kind": "income", "category": "salary", "note": f"Salary {label}",
                                    "amount": request.data.get("amount"),
                                    "date": request.data.get("date") or date.today().isoformat()})
        s.is_valid(raise_exception=True)
        key = str(request.data.get("client_key") or "")[:64] or None
        if key:   # a retry of the same payment never adds it twice
            Expense.objects.get_or_create(user=request.user, client_key=key,
                                          defaults={**s.validated_data, "salary": month})
        else:
            s.save(user=request.user, salary=month)
        return Response(salary_ledger(request.user))

    def delete(self, request, pk):
        month = get_object_or_404(SalaryMonth, pk=pk, user=request.user)
        with transaction.atomic():
            month.payments.filter(category="salary").delete()   # else they would turn into income
            month.delete()
            if not SalaryMonth.objects.filter(user=request.user).exists():   # starting over
                WalletSettings.objects.filter(user=request.user).update(salary_filled="")
        return Response(salary_ledger(request.user))


@method_decorator(login_required, name="dispatch")
class SalaryPaymentApi(APIView):
    """DELETE: a payment added in the ledger is deleted; a linked income is only unlinked."""

    def delete(self, request, pk):
        e = get_object_or_404(Expense, pk=pk, user=request.user, salary__isnull=False)
        if e.category == "salary":
            e.delete()
        else:
            e.salary = None
            e.save(update_fields=["salary"])
        return Response(salary_ledger(request.user))


@method_decorator(login_required, name="dispatch")
class SalaryDeductionApi(APIView):
    def delete(self, request, pk):
        get_object_or_404(SalaryDeduction, pk=pk, salary__user=request.user).delete()
        return Response(salary_ledger(request.user))


# ---------- ADMIN DASHBOARD (staff only) ----------

from django.contrib.auth import get_user_model
from django.db.models import Count, Sum, Max, Q, Exists, OuterRef
from django.http import Http404, JsonResponse
from .models import Loan, Recurring, ProfilePhoto


def _staff_only(request):
    if not (request.user.is_authenticated and request.user.is_staff):
        raise Http404()


@login_required
def admin_dashboard(request):
    _staff_only(request)
    User = get_user_model()
    today = date.today()
    month_start = today.replace(day=1)
    week_ago = today - timedelta(days=6)

    start14 = today - timedelta(days=13)

    # 1) every user with their entry stats (one query, list reused for counts below)
    users = list(User.objects
                 .annotate(entries=Count("expenses"),
                           month_entries=Count("expenses", filter=Q(expenses__date__gte=month_start)),
                           last_entry=Max("expenses__date"),
                           has_photo=Exists(ProfilePhoto.objects.filter(user=OuterRef("pk"))))
                 .order_by("-date_joined"))

    # 2) all expense-wide numbers in one query
    ex = Expense.objects.aggregate(
        entries=Count("id"),
        entries_today=Count("id", filter=Q(created_at__date=today)),
        active_week=Count("user", distinct=True, filter=Q(date__gte=week_ago)),
        spent=Sum("amount", filter=Q(kind="expense", date__gte=month_start, date__lte=today)),
        income=Sum("amount", filter=Q(kind="income", date__gte=month_start, date__lte=today) & ~LEDGER_ONLY),
    )

    # 3) entries per day for the last 14 days
    entries_by_day = dict(Expense.objects.filter(created_at__date__gte=start14)
                          .values_list("created_at__date").annotate(n=Count("id")))

    # 4) top categories this month
    cats = list(Expense.objects.filter(kind="expense", date__gte=month_start, date__lte=today)
                .values("category").annotate(total=Sum("amount")).order_by("-total")[:6])

    # 5–6) open loans and active repeats
    loans_open = Loan.objects.filter(settled=False).count()
    recurring = Recurring.objects.filter(active=True).count()

    signups = defaultdict(int)
    for u in users:
        signups[u.date_joined.date()] += 1
    days = []
    for i in range(14):
        d = start14 + timedelta(days=i)
        days.append({"d": d, "signups": signups.get(d, 0), "entries": entries_by_day.get(d, 0)})
    peak = max([x["entries"] for x in days] + [1])
    for x in days:
        x["pct"] = round(x["entries"] * 100 / peak)

    # sparkline points for the 14-day entries line (viewBox 0..280 x 0..60)
    spark = " ".join(f"{i * 280 / 13:.1f},{56 - x['pct'] * 0.5:.1f}" for i, x in enumerate(days))

    # donut segments for top categories
    palette = ["#2f5bd6", "#16c25f", "#f5a524", "#f04463", "#8b5cf6", "#06b6d4"]
    cat_sum = float(sum(c["total"] for c in cats)) or 1.0
    donut, offset = [], 0.0
    for i, c in enumerate(cats):
        share = float(c["total"]) * 100 / cat_sum
        c["color"], c["share"] = palette[i % len(palette)], round(share)
        donut.append({"color": c["color"], "len": f"{share:.2f}", "off": f"{-offset:.2f}"})
        offset += share

    # most active users this month
    leaders = sorted([u for u in users if u.month_entries], key=lambda u: -u.month_entries)[:5]
    lead_peak = max([u.month_entries for u in leaders] + [1])
    for u in leaders:
        u.lead_pct = round(u.month_entries * 100 / lead_peak)

    # 7) latest activity feed
    feed = list(Expense.objects.exclude(LEDGER_ONLY).select_related("user").order_by("-created_at")[:8])
    inactive = sum(1 for u in users if not u.entries)
    active_pct = round(ex["active_week"] * 100 / len(users)) if users else 0

    cat_peak = max([c["total"] for c in cats] + [1])
    for c in cats:
        c["pct"] = round(float(c["total"]) * 100 / float(cat_peak))

    ctx = {
        "users": users,
        "stats": {
            "users": len(users),
            "new_month": sum(1 for u in users if u.date_joined.date() >= month_start),
            "active_week": ex["active_week"],
            "staff": sum(1 for u in users if u.is_staff),
            "entries": ex["entries"],
            "entries_today": ex["entries_today"],
            "spent_month": ex["spent"] or 0,
            "income_month": ex["income"] or 0,
            "loans_open": loans_open,
            "recurring": recurring,
        },
        "days": days,
        "cats": cats,
        "month": today.strftime("%B %Y"),
        "today": today,
        "spark": spark,
        "donut": donut,
        "leaders": leaders,
        "feed": feed,
        "inactive": inactive,
        "active_pct": active_pct,
    }
    return render(request, "daily/admin_dashboard.html", ctx)


@login_required
@require_POST
def admin_toggle_user(request, pk):
    _staff_only(request)
    User = get_user_model()
    target = get_object_or_404(User, pk=pk)
    if target.pk == request.user.pk or target.is_superuser:
        return JsonResponse({"error": "You can't disable this account"}, status=400)
    target.is_active = not target.is_active
    target.save(update_fields=["is_active"])
    return JsonResponse({"active": target.is_active})


# ---------- PROFILE PHOTO ----------

from django.views.decorators.cache import cache_control
from .models import ProfilePhoto

PHOTO_MAX_BYTES = 300 * 1024
_PHOTO_TYPES = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG": "image/png", b"RIFF": "image/webp"}


@login_required
@cache_control(private=True, no_cache=True)
def profile_photo(request):
    if request.method == "GET":
        p = ProfilePhoto.objects.filter(user=request.user).first()
        if not p:
            raise Http404()
        return HttpResponse(bytes(p.image), content_type=p.content_type)
    if request.method == "DELETE":
        ProfilePhoto.objects.filter(user=request.user).delete()
        return JsonResponse({"ok": True})
    if request.method == "POST":
        f = request.FILES.get("photo")
        if not f or f.size > PHOTO_MAX_BYTES:
            return JsonResponse({"error": "Photo is too large"}, status=400)
        data = f.read()
        ctype = next((t for sig, t in _PHOTO_TYPES.items() if data.startswith(sig)), None)
        if not ctype or (ctype == "image/webp" and data[8:12] != b"WEBP"):
            return JsonResponse({"error": "Please choose a JPG, PNG or WebP image"}, status=400)
        ProfilePhoto.objects.update_or_create(user=request.user, defaults={"image": data, "content_type": ctype})
        return JsonResponse({"ok": True})
    return HttpResponse(status=405)


@login_required
@cache_control(private=True, max_age=300)
def admin_user_photo(request, pk):
    _staff_only(request)
    p = get_object_or_404(ProfilePhoto, user_id=pk)
    return HttpResponse(bytes(p.image), content_type=p.content_type)


# ---------- EDIT PROFILE (every user) ----------

from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.validators import validate_email


@login_required
@require_POST
def profile_update(request):
    """Let any signed-in user change their own name, username and email."""
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse({"error": "Bad request"}, status=400)
    u = request.user
    errors = {}

    name = str(data.get("name", "")).strip()
    first, _, last = name.partition(" ")
    if len(first) > 150 or len(last.strip()) > 150:
        errors["name"] = "Name is too long."

    username = str(data.get("username", u.username)).strip()
    if not username:
        errors["username"] = "Username can't be empty."
    elif len(username) > 150:
        errors["username"] = "Username is too long."
    else:
        try:
            UnicodeUsernameValidator()(username)
        except ValidationError:
            errors["username"] = "Use only letters, numbers and @ . + - _"
        else:
            taken = get_user_model().objects.filter(username__iexact=username).exclude(pk=u.pk).exists()
            if taken:
                errors["username"] = "That username is already taken."

    email = str(data.get("email", "")).strip()
    if email:
        try:
            validate_email(email)
        except ValidationError:
            errors["email"] = "Enter a valid email."

    if errors:
        return JsonResponse({"error": next(iter(errors.values())), "fields": errors}, status=400)

    u.first_name, u.last_name = first, last.strip()
    u.username, u.email = username, email
    u.save(update_fields=["first_name", "last_name", "username", "email"])
    return JsonResponse({"name": u.get_full_name(), "username": u.username, "email": u.email})
